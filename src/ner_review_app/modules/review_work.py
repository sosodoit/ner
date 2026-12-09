# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 리뷰데이터 검수 작업 조회
# * 작성일: 2026-12-09
# * 설명: 선택 차수의 원본·실행 버전을 함께 유지한 목록·본문·판정 조회
# ***************************************************
from src.config.source_versions import source_version_sql, selected_source_versions, response_press_sql
from src.ner_review_app.modules.postgredb import get_review_read_connection
from src.ner_review_app.modules.source_access import selected_source, selected_review_versions
from src.ner_review_app.modules.review_snapshot import snapshot_expression


from src.config.source_versions import source_version
from src.ner_review_app.modules.review_lookup import article_list, press_versions, doc_condition


def work_scope(press, method, search='', doc_id=None, source=None):
    sources = selected_source_versions(selected_source())
    if source is not None and source not in sources:
        raise PermissionError('선택한 데이터 범위 밖의 기사입니다.')
    versions = [v for v in selected_review_versions(press) if source is None or source_version(v)==source]
    parts, params = [], []
    prefix = ''
    eligible = ''
    if method=='LLM검수':
        error_range,error_params = doc_condition('v',search,doc_id)
        prefix = f"""errors AS MATERIALIZED (
            SELECT DISTINCT run.data_version,v.doc_id,v.sentence_id
            FROM (SELECT run_id,data_version FROM public.ner_runs WHERE data_version=ANY(%s)) run
            CROSS JOIN LATERAL (
                SELECT v.doc_id,v.sentence_id FROM public.ner_reviews v
                WHERE v.run_id=run.run_id AND v.entity_id IS NOT NULL
                  AND v.review_status='error' {error_range} OFFSET 0
            ) v
        ), rule_docs AS MATERIALIZED (
            SELECT e.data_version,e.doc_id FROM (SELECT DISTINCT data_version,doc_id FROM errors) e
            WHERE EXISTS (SELECT 1 FROM public.ner_rule_results_3 r
               WHERE r.data_version=e.data_version AND r.doc_id=e.doc_id
               AND r.has_active_rule IS DISTINCT FROM FALSE OFFSET 0)
        ), """
        eligible = ' JOIN rule_docs USING(data_version,doc_id)'
        params.extend([versions,*error_params])
    tables = [('human','ner_human_review')]
    if method=='일괄처리':
        tables.append(('add','ner_human_review_add'))
    for storage,table in tables:
        condition,keys = doc_condition('h',search,doc_id)
        details = 'h.original_form,h.modified_form,h.is_modified,h.assignee,h.xmin::text AS row_version,' if doc_id else ''
        sql = f"""SELECT '{storage}'::text AS storage,h.data_version,h.press,h.doc_id,h.sentence_id,
               %s::text AS review_method,{details} h.review_status,h.updated_at,
               {source_version_sql('h.data_version')} AS source_data_version
            FROM public.{table} h WHERE h.data_version=ANY(%s) AND h.press=%s {condition}"""
        params.extend([method,versions,press,*keys])
        if storage=='human':
            sql += ' AND h.review_method=%s'
            params.append(method)
        if method=='LLM검수':
            sql += " AND EXISTS (SELECT 1 FROM errors) AND (h.data_version,h.doc_id,h.sentence_id) IN (SELECT * FROM errors)"
        parts.append(sql)
    return f"""WITH {prefix}candidates AS MATERIALIZED ({' UNION ALL '.join(parts)}), work AS (
        SELECT DISTINCT ON (c.storage,c.doc_id,c.sentence_id,c.source_data_version) c.*
        FROM candidates c {eligible}
        WHERE EXISTS (SELECT 1 FROM public.ner_documents d
            WHERE d.data_version=c.source_data_version AND d.publisher=c.press
              AND d.doc_id=c.doc_id AND d.sentence_id=c.sentence_id OFFSET 0)
        ORDER BY c.storage,c.doc_id,c.sentence_id,c.source_data_version,
                 c.updated_at DESC NULLS LAST,c.data_version DESC
    ) """,params


def load_work_presses(method=None):
    return list(press_versions(selected_review_versions(),method=='일괄처리'))


def load_work_articles(press, method, status, search='', after=('', '')):
    scope, params = work_scope(press, method,search=search)
    with get_review_read_connection() as connection:
        connection.execute("SET LOCAL statement_timeout='30s'")
        return article_list(connection,scope + ''' , articles AS (
            SELECT source_data_version,doc_id,COUNT(DISTINCT sentence_id) AS sentences,
                   BOOL_AND(review_status IS NOT DISTINCT FROM '완료') AS completed
            FROM work GROUP BY source_data_version,doc_id
            HAVING (%s='' OR BOOL_OR(doc_id ILIKE %s OR sentence_id ILIKE %s))
        ), filtered AS (
            SELECT *,COUNT(*) OVER() AS article_count FROM articles
            WHERE (%s='전체' OR completed=(%s='완료'))
        ) SELECT * FROM filtered WHERE (doc_id,source_data_version)>(%s,%s)
        ORDER BY doc_id,source_data_version LIMIT 11''',
            [*params,search,f'%{search}%',f'%{search}%',status,status,*after])


def load_work_sentences(press, method, doc_id, source):
    scope, params = work_scope(press, method,doc_id=doc_id,source=source)
    with get_review_read_connection() as connection:
        connection.execute("SET LOCAL statement_timeout='30s'")
        return connection.execute(scope + f'''SELECT w.*,
            (SELECT jsonb_agg(to_jsonb(r) ORDER BY to_jsonb(r)->>'entity_id')
             FROM public.ner_rule_results_3 r WHERE r.data_version=w.data_version
             AND r.doc_id=w.doc_id AND r.sentence_id=w.sentence_id) AS rule_info,
            {snapshot_expression('w.press','w.doc_id','w.sentence_id','w.source_data_version')} AS review_snapshot
            FROM work w WHERE doc_id=%s AND source_data_version=%s
            ORDER BY sentence_id,storage''', [*params,doc_id,source],prepare=False).fetchall()


def load_work_evidence(press, doc_id, source):
    selected_source()
    if source not in selected_source_versions(selected_source()):
        raise PermissionError('선택한 데이터 범위 밖의 기사입니다.')
    with get_review_read_connection() as connection:
        connection.execute("SET LOCAL statement_timeout='15s'")
        response = connection.execute(f'''SELECT v.sentence_id,v.entity_id,v.target_span,v.target_type,
            v.corrected_span,v.error_lv1,v.error_lv2,v.reason,v.review_status
            FROM public.ner_reviews v JOIN public.ner_runs run USING(run_id)
            WHERE v.source_data_version=%s AND v.doc_id=%s AND {response_press_sql('run')}=%s
            ORDER BY v.sentence_id,v.entity_id NULLS LAST,v.target_span''',(source,doc_id,press)).fetchall()
        decision = connection.execute(f'''SELECT sentence_id,tagging_error_type,tagging_merge_needed,review_candidate,review_reason
            FROM public.ner_llm_decision WHERE {source_version_sql('data_version')}=%s AND press=%s AND doc_id=%s
            ORDER BY executed_at DESC''',(source,press,doc_id)).fetchall()
    return response, decision
