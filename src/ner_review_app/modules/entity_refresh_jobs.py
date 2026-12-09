# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 언론사별 개체명 재집계 작업
# * 작성일: 2026-12-02
# * 설명: 대기 현황, 기사별 커밋, 단일 실행 및 DB 응답 기반 속도 조절
# ***************************************************
import json
from src.config.source_versions import VISIBLE_SOURCE_VERSION, source_version_sql, selected_source_versions
import time
import streamlit as st
from psycopg.errors import DeadlockDetected, LockNotAvailable, QueryCanceled, SerializationFailure

from src.ner_review_app.modules.entity_catalog import check_admin_password, check_catalog_source, refresh_article
from src.ner_review_app.modules.postgredb import get_postgre_connect


JOB_LOCK = 'ner_entity_catalog_refresh_job'
RETRY_ERRORS = (DeadlockDetected, LockNotAvailable, QueryCanceled, SerializationFailure)

# 담당자는 개체명에 영향을 주지 않으므로 원천 비교에서 제외한다.
CHANGES_SQL = f"""
    changes AS (
        SELECT press,doc_id,sentence_id,updated_at,
               jsonb_build_array('human',data_version,sentence_id)::text AS state_key,
               md5(jsonb_build_array(original_form,modified_form,updated_at)::text) AS state_value
        FROM public.ner_human_review
        WHERE {source_version_sql('data_version')}=%s AND review_status='완료' AND is_modified AND updated_at IS NOT NULL
          AND (%s::text IS NULL OR press=%s)
        UNION ALL
        SELECT press,doc_id,sentence_id,updated_at,
               jsonb_build_array('add',data_version,sentence_id)::text,
               md5(jsonb_build_array(original_form,modified_form,updated_at)::text)
        FROM public.ner_human_review_add
        WHERE {source_version_sql('data_version')}=%s AND review_status='완료' AND is_modified AND updated_at IS NOT NULL
          AND (%s::text IS NULL OR press=%s)
    )
"""


def tracking_ready(conn):
    return conn.execute("""SELECT COUNT(*)=2 AS ready FROM information_schema.columns
        WHERE table_schema='public' AND table_name='ner_entity_refresh_log'
          AND column_name IN ('source_state','source_press')""").fetchone()['ready']


def pending_query(conn, press=None, source_version=VISIBLE_SOURCE_VERSION):
    check_catalog_source(source_version)
    params = [source_version, source_version, press, press, source_version, press, press]
    prefix = "WITH logs AS (SELECT * FROM public.ner_entity_refresh_log WHERE data_version=%s), "
    if not tracking_ready(conn):
        return prefix + CHANGES_SQL + """, pending AS (
            SELECT c.press,c.doc_id,MAX(c.updated_at) AS changed_at,
                   COUNT(DISTINCT c.sentence_id) AS sentence_count
            FROM changes c LEFT JOIN logs l USING(doc_id)
            WHERE l.refreshed_at IS NULL OR l.refreshed_at<c.updated_at
            GROUP BY c.press,c.doc_id
        ) """, params
    params.extend([press, press])
    # 기존 이력의 대기 문장 수를 한 번에 집계한다. 기사마다 changes 전체를 다시 읽지 않는다.
    return prefix + CHANGES_SQL + """, states AS (
        SELECT r.press,r.doc_id,MAX(r.updated_at) AS changed_at,
               jsonb_object_agg(r.state_key,r.state_value) AS source_state,
               COUNT(DISTINCT r.sentence_id) FILTER (
                   WHERE l.source_state IS NULL
                     AND (l.refreshed_at IS NULL OR r.updated_at>l.refreshed_at)
               ) AS legacy_sentence_count
        FROM changes r LEFT JOIN logs l USING(doc_id)
        GROUP BY r.press,r.doc_id
    ), compared AS (
        SELECT COALESCE(s.press,l.source_press) AS press,COALESCE(s.doc_id,l.doc_id) AS doc_id,
               s.changed_at,COALESCE(s.source_state,'{}'::jsonb) AS current_state,
               l.source_state AS previous_state,l.refreshed_at,s.legacy_sentence_count
        FROM states s FULL JOIN logs l USING(doc_id)
        WHERE (%s::text IS NULL OR COALESCE(s.press,l.source_press)=%s)
          AND (s.doc_id IS NOT NULL OR l.source_state IS NOT NULL)
    ), pending AS (
        SELECT c.press,c.doc_id,c.changed_at,
            CASE WHEN c.previous_state IS NULL THEN COALESCE(c.legacy_sentence_count,0) ELSE (
                SELECT COUNT(DISTINCT (d.key::jsonb)->>2) FROM (
                    SELECT n.key FROM jsonb_each(c.current_state) n
                    WHERE n.value IS DISTINCT FROM c.previous_state->n.key
                    UNION
                    SELECT p.key FROM jsonb_each(c.previous_state) p
                    WHERE NOT c.current_state ? p.key
                ) d
            ) END AS sentence_count
        FROM compared c
        WHERE (c.previous_state IS NULL AND (c.refreshed_at IS NULL OR c.refreshed_at<c.changed_at))
           OR (c.previous_state IS NOT NULL AND c.current_state IS DISTINCT FROM c.previous_state)
    ) """, params


@st.cache_data(ttl=30, max_entries=32, show_spinner=False)
def load_pending_summary(press=None, source_version=VISIBLE_SOURCE_VERSION):
    with get_postgre_connect() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        conn.execute("SET LOCAL statement_timeout='20s'")
        totals = {}
        for source in selected_source_versions(source_version):
            query, params = pending_query(conn, press, source)
            for row in conn.execute(query + '''SELECT press,COUNT(*) AS article_count,
                SUM(sentence_count)::bigint AS sentence_count FROM pending GROUP BY press ORDER BY press
            ''', params).fetchall():
                current = totals.setdefault(row['press'], dict(press=row['press'],article_count=0,sentence_count=0))
                current['article_count'] += row['article_count']
                current['sentence_count'] += row['sentence_count']
        return [totals[key] for key in sorted(totals)]


def load_refresh_preview(press, limit=100, source_version=VISIBLE_SOURCE_VERSION):
    with get_postgre_connect() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        conn.execute("SET LOCAL statement_timeout='20s'")
        query, params = pending_query(conn, press, source_version)
        return conn.execute(query + '''SELECT doc_id,changed_at,sentence_count FROM pending
            ORDER BY changed_at DESC NULLS LAST,doc_id LIMIT %s''', [*params,limit]).fetchall()


def capture_source_state(conn, doc_id, source_version=VISIBLE_SOURCE_VERSION):
    check_catalog_source(source_version)
    rows = conn.execute('WITH ' + CHANGES_SQL + '''
        SELECT state_key,state_value FROM changes WHERE doc_id=%s
    ''', [source_version,None,None,source_version,None,None,doc_id]).fetchall()
    return {r['state_key']:r['state_value'] for r in rows}


def refresh_press(press, password, *, limit=None, doc_id=None, on_progress=None, source_version=VISIBLE_SOURCE_VERSION):
    """실행 시점의 대상만 처리한다. 각 기사 커밋 후 잠금을 풀고 DB 응답에 맞춰 쉰다."""
    check_catalog_source(source_version)
    if not check_admin_password(password):
        raise ValueError('관리 비밀번호가 올바르지 않습니다.')
    result = dict(completed=0, failures=[], total=0, mentions=0)
    batch_size, pause = 25, 0.1
    with get_postgre_connect() as conn:
        conn.autocommit = True
        if not conn.execute('SELECT pg_try_advisory_lock_shared(hashtext(%s)) AS locked', (JOB_LOCK,)).fetchone()['locked']:
            raise ValueError('다른 개체명 재집계 작업이 진행 중입니다. 완료 후 실행하세요.')
        source_lock = JOB_LOCK + ':' + source_version
        source_locked = False
        try:
            source_locked = conn.execute('SELECT pg_try_advisory_lock(hashtext(%s)) AS locked', (source_lock,)).fetchone()['locked']
            if not source_locked:
                raise ValueError('선택 버전의 목록 생성 또는 재집계 작업이 진행 중입니다.')
            progress = conn.execute("SELECT status FROM public.ner_entity_build_progress WHERE data_version=%s AND job_name='ner_entity_mentions_full'", (source_version,)).fetchone()
            if progress and progress['status'] != 'completed':
                raise ValueError('중단된 전체 목록 생성을 먼저 재개해 완료하세요.')
            if not tracking_ready(conn):
                with conn.transaction():
                    conn.execute("SET LOCAL lock_timeout='1s'")
                    conn.execute('''ALTER TABLE public.ner_entity_refresh_log
                        ADD COLUMN IF NOT EXISTS source_state jsonb,
                        ADD COLUMN IF NOT EXISTS source_press text''')
            with conn.transaction():
                conn.execute("SET LOCAL statement_timeout='30s'")
                if doc_id is not None:
                    conn.execute('''CREATE TEMP TABLE catalog_refresh_queue ON COMMIT PRESERVE ROWS AS
                        SELECT DISTINCT doc_id FROM public.ner_documents WHERE data_version=%s AND publisher=%s AND doc_id=%s''',(source_version,press,doc_id))
                    if not conn.execute('SELECT COUNT(*) AS n FROM catalog_refresh_queue').fetchone()['n']:
                        raise ValueError('원본 기사에 없는 기사 ID입니다.')
                else:
                    query, params = pending_query(conn, press, source_version)
                    suffix = ' ORDER BY changed_at DESC NULLS LAST,doc_id' + (' LIMIT %s' if limit is not None else '')
                    if limit is not None:
                        params.append(limit)
                    conn.execute('CREATE TEMP TABLE catalog_refresh_queue ON COMMIT PRESERVE ROWS AS '
                                 + query + 'SELECT doc_id FROM pending' + suffix, params)
                conn.execute('CREATE UNIQUE INDEX ON catalog_refresh_queue(doc_id)')
                result['total'] = conn.execute('SELECT COUNT(*) AS n FROM catalog_refresh_queue').fetchone()['n']
            after, processed = '', 0
            while True:
                batch = conn.execute('''SELECT doc_id FROM catalog_refresh_queue
                    WHERE doc_id>%s ORDER BY doc_id LIMIT %s''',(after,batch_size)).fetchall()
                if not batch:
                    break
                batch_elapsed, busy = 0.0, False
                for row in batch:
                    current = row['doc_id']
                    started = time.monotonic()
                    for attempt in range(3):
                        try:
                            with conn.transaction():
                                conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
                                conn.execute("SET LOCAL lock_timeout='500ms'")
                                conn.execute("SET LOCAL statement_timeout='10s'")
                                state = capture_source_state(conn,current,source_version)
                                previous = conn.execute('''SELECT source_state FROM public.ner_entity_refresh_log
                                    WHERE data_version=%s AND doc_id=%s''',(source_version,current)).fetchone()
                                count = refresh_article(current,password,connection=conn,
                                    allow_unmodified=bool(previous and previous['source_state'] is not None), source_version=source_version)
                                conn.execute('''UPDATE public.ner_entity_refresh_log SET source_state=%s::jsonb,
                                    source_press=(SELECT publisher FROM public.ner_documents WHERE data_version=%s AND doc_id=%s LIMIT 1)
                                    WHERE data_version=%s AND doc_id=%s''',(json.dumps(state,ensure_ascii=False),source_version,current,source_version,current))
                            result['completed'] += 1
                            result['mentions'] += count
                            break
                        except RETRY_ERRORS as exc:
                            busy = True
                            if attempt == 2:
                                result['failures'].append({'기사ID':current,'실패 사유':str(exc)})
                            else:
                                time.sleep(0.25*(attempt+1))
                        except Exception as exc:
                            if conn.closed:
                                raise
                            result['failures'].append({'기사ID':current,'실패 사유':str(exc)})
                            break
                    elapsed = time.monotonic()-started
                    batch_elapsed += elapsed
                    # 긴 SQL/잠금 이후에는 다음 기사부터 즉시 부하를 낮춘다.
                    if busy or elapsed>1.0:
                        pause = min(2.0,max(0.2,pause*1.5))
                    processed += 1
                    after = current
                    if on_progress:
                        on_progress(processed,result['total'],result['completed'],len(result['failures']))
                    time.sleep(pause)
                average = batch_elapsed/len(batch)
                if busy or average>1.0:
                    batch_size = max(5,batch_size//2)
                elif average<0.25:
                    batch_size = min(100,batch_size+5)
                    pause = max(0.05,pause*0.8)
        finally:
            load_pending_summary.clear()
            if not conn.closed:
                try:
                    conn.execute('DROP TABLE IF EXISTS pg_temp.catalog_refresh_queue')
                finally:
                    if source_locked:
                        conn.execute('SELECT pg_advisory_unlock(hashtext(%s))',(source_lock,))
                    conn.execute('SELECT pg_advisory_unlock_shared(hashtext(%s))',(JOB_LOCK,))
    return result
