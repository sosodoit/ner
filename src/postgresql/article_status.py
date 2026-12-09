# -*- coding: utf-8 -*-
"""기사별 처리 상태. 호출한 실행만 기록하며 테이블 생성은 명시적으로 실행한다."""
from contextlib import contextmanager
from pathlib import Path

from psycopg import sql

from src.config import get_postgre_connect
from src.config.source_versions import source_version


STAGE_COLUMNS = {'rule': 'rule_status', 'decision': 'decision_status', 'response': 'response_status'}
STATUSES = {'대기', '진행중', '완료', '실패', '대상아님'}
SCHEMA_PATH = Path(__file__).with_name('schema') / 'ner_article_status.sql'


def create_table():
    with get_postgre_connect() as connection:
        connection.execute(SCHEMA_PATH.read_text(encoding='utf-8'))


def register_articles(connection, version, doc_ids=None, publisher=None, added_at=None):
    """최초 추가일과 기존 상태는 보존한다. 과거 데이터는 원본 load_dt만 사용한다."""
    source = source_version(version)
    connection.execute("""
        INSERT INTO public.ner_article_status (data_version, doc_id, publisher, added_at)
        SELECT data_version, doc_id, MIN(publisher), COALESCE(%s::timestamptz, MIN(load_dt)::timestamptz)
        FROM public.ner_documents
        WHERE data_version=%s AND (%s::text[] IS NULL OR doc_id=ANY(%s))
          AND (%s::text IS NULL OR publisher=%s)
        GROUP BY data_version, doc_id
        ON CONFLICT (data_version, doc_id) DO NOTHING
    """, (added_at, source, doc_ids, doc_ids, publisher, publisher))


def set_article_status(connection, version, stage, doc_ids, status, error=None, force=False, preserve_failures=False):
    """원본에 남아 있는 기사만 갱신한다. 완료 상태는 명시적 재실행 때만 변경한다."""
    column = STAGE_COLUMNS[stage]
    if status not in STATUSES:
        raise ValueError(f'지원하지 않는 처리 상태: {status}')
    source = source_version(version)
    register_articles(connection, source, doc_ids)
    prefix = stage + ': '
    query = sql.SQL("""
        UPDATE public.ner_article_status a SET {column}=%s,
            last_error=CASE WHEN %s::text IS NOT NULL THEN %s
                WHEN last_error LIKE %s THEN NULL ELSE last_error END,
            updated_at=CURRENT_TIMESTAMP
        WHERE a.data_version=%s AND a.doc_id=ANY(%s)
          AND (%s OR a.{column}<>'완료')
          AND (%s OR a.{column}<>'실패')
          AND EXISTS (SELECT 1 FROM public.ner_documents n
              WHERE n.data_version=a.data_version AND n.doc_id=a.doc_id)
    """).format(column=sql.Identifier(column))
    connection.execute(query, (status, error, prefix + str(error) if error is not None else None,
                               prefix + '%', source, list(doc_ids), force, not preserve_failures))


@contextmanager
def article_stage(version, stage, doc_ids=None, *, publisher=None, enabled=False, force=False,
                  preserve_failures=False, started_doc_ids=None):
    """실행 시작/예외를 기록한다. 정상 종료만으로 완료 처리하지 않고 DB 적재를 기다린다."""
    if not enabled:
        yield
        return
    source = source_version(version)
    with get_postgre_connect() as connection:
        register_articles(connection, source, doc_ids, publisher)
        ids = [row[0] for row in connection.execute("""
            SELECT a.doc_id FROM public.ner_article_status a
            WHERE a.data_version=%s AND (%s::text[] IS NULL OR a.doc_id=ANY(%s))
              AND (%s::text IS NULL OR a.publisher=%s)
              AND EXISTS (SELECT 1 FROM public.ner_documents n
                  WHERE n.data_version=a.data_version AND n.doc_id=a.doc_id)
        """, (source, doc_ids, doc_ids, publisher, publisher)).fetchall()]
        start_ids = ids if started_doc_ids is None else [doc_id for doc_id in ids if doc_id not in started_doc_ids]
        set_article_status(connection, source, stage, start_ids, '진행중', force=force,
                           preserve_failures=preserve_failures)
        if started_doc_ids is not None:
            started_doc_ids.update(start_ids)
    try:
        yield
    except BaseException as exc:
        with get_postgre_connect() as connection:
            set_article_status(connection, source, stage, ids, '실패', error=str(exc) or type(exc).__name__)
        raise


def record_article_failure(version, stage, doc_ids, error):
    with get_postgre_connect() as connection:
        set_article_status(connection, version, stage, doc_ids, '실패', error=str(error))


def refresh_article_status(connection, version, stage, doc_ids=None, *, response_run_ids=None):
    """같은 실행의 모든 대상이 DB에 저장된 기사만 완료 처리한다. 누락으로 실패를 추측하지 않는다."""
    source = source_version(version)
    register_articles(connection, source, doc_ids)
    # 원본에 남아 있는 문장만 대상으로 삼아 삭제된 기사·문장의 과거 결과는 제외한다.
    scope = """
        WITH originals AS (
            SELECT n.doc_id, n.sentence_id FROM public.ner_documents n
            WHERE n.data_version=%s AND (%s::text[] IS NULL OR n.doc_id=ANY(%s))
        ), rules AS (
            SELECT DISTINCT r.doc_id, r.sentence_id, r.entity_id, r.review_candidate
            FROM public.ner_rule_results_3 r
            JOIN originals n USING (doc_id, sentence_id)
            WHERE r.data_version=%s AND r.source_data_version=%s
        ), articles AS (SELECT DISTINCT doc_id FROM originals)
    """
    params = [source, doc_ids, doc_ids, version, source]
    if stage == 'rule':
        query = scope + """
            SELECT a.doc_id, '완료' FROM articles a
            WHERE NOT EXISTS (SELECT 1 FROM originals n WHERE n.doc_id=a.doc_id
                AND NOT EXISTS (SELECT 1 FROM rules r
                    WHERE r.doc_id=n.doc_id AND r.sentence_id=n.sentence_id))
        """
    elif stage == 'decision':
        query = scope + """
            , targets AS (SELECT DISTINCT doc_id, sentence_id FROM rules WHERE review_candidate IS TRUE)
            SELECT a.doc_id, CASE WHEN EXISTS (SELECT 1 FROM targets t WHERE t.doc_id=a.doc_id)
                THEN '완료' ELSE '대상아님' END
            FROM articles a JOIN public.ner_article_status s ON s.data_version=%s AND s.doc_id=a.doc_id
            WHERE s.rule_status='완료' AND NOT EXISTS (
                SELECT 1 FROM targets t WHERE t.doc_id=a.doc_id AND NOT EXISTS (
                    SELECT 1 FROM public.ner_decision_results d
                    JOIN public.ner_llm_decision l USING (run_id, data_version, press, doc_id, sentence_id)
                    WHERE d.data_version=%s AND d.doc_id=t.doc_id AND d.sentence_id=t.sentence_id
                      AND l.status='completed'))
        """
        params += [source, version]
    elif stage == 'response':
        query = scope + """
            , targets AS (
                SELECT r.doc_id, r.sentence_id, r.entity_id FROM rules r
                JOIN public.ner_decision_results d USING (doc_id, sentence_id)
                WHERE d.data_version=%s AND d.review_candidate IS TRUE
            )
            SELECT a.doc_id, CASE WHEN EXISTS (SELECT 1 FROM targets t WHERE t.doc_id=a.doc_id)
                THEN '완료' ELSE '대상아님' END
            FROM articles a JOIN public.ner_article_status s ON s.data_version=%s AND s.doc_id=a.doc_id
            WHERE s.decision_status IN ('완료','대상아님') AND NOT EXISTS (
                SELECT 1 FROM targets t WHERE t.doc_id=a.doc_id AND NOT EXISTS (
                    SELECT 1 FROM public.ner_reviews v JOIN public.ner_runs run USING (run_id)
                    WHERE run.data_version=%s AND v.source_data_version=%s
                      AND (%s::text[] IS NULL OR v.run_id=ANY(%s))
                      AND v.doc_id=t.doc_id AND v.sentence_id=t.sentence_id
                      AND v.entity_id IS NOT DISTINCT FROM t.entity_id AND v.llm_review_status='reviewed'))
        """
        params += [version, source, version, source, response_run_ids, response_run_ids]
    else:
        raise ValueError(f'지원하지 않는 처리 단계: {stage}')
    statuses = connection.execute(query, params).fetchall()
    for status in ('완료', '대상아님'):
        ids = [doc_id for doc_id, value in statuses if value == status]
        if ids:
            set_article_status(connection, source, stage, ids, status, force=True)
    return len(statuses)
