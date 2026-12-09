# -*- coding: utf-8 -*-
"""리뷰 원본별 자동검수 목록. 같은 기사 ID도 원본별로 나누어 조회한다."""
from src.config.source_versions import source_version, selected_source_versions
from src.ner_review_app.modules.source_access import selected_source, selected_review_versions
from src.ner_review_app.modules.postgredb import get_review_read_connection
from src.ner_review_app.modules.review_snapshot import snapshot_expression
from src.ner_review_app.modules.reviewer_auth import ALL_REVIEWERS
from src.ner_review_app.modules.article_reviews import load_article_view


from src.ner_review_app.modules.review_lookup import article_list, doc_condition, press_versions


def scope(reviewer, press=None, doc=None, original=None, search=''):
    if original and original not in selected_source_versions(selected_source()):
        raise PermissionError('선택한 원본 범위를 벗어났습니다.')
    parts, params = [], []
    for storage,table in [('batch','ner_human_review'),('add','ner_human_review_add')]:
        versions = [v for v in selected_review_versions(press) if not original or source_version(v)==original]
        details = 'original_form,modified_form,is_modified,change_log,' if doc else ''
        query = f"""SELECT '{storage}' AS storage, data_version,press,doc_id,sentence_id,
            m.source_data_version,{details}review_status,assignee,updated_at,h.xmin::text AS row_version
            FROM public.{table} h JOIN unnest(%s::text[],%s::text[]) m(data_version,source_data_version)
            USING(data_version) WHERE h.data_version=ANY(%s)"""
        params.extend([versions,[source_version(v) for v in versions],versions])
        if storage=='batch':
            query += " AND review_method='일괄처리'"
        for field,value in [('press',press),('doc_id',doc)]:
            if value is not None:
                query += ' AND '+field+'=%s'
                params.append(value)
        condition, keys = doc_condition('h',search)
        query += condition
        params.extend(keys)
        parts.append(query)
    owner = '' if reviewer==ALL_REVIEWERS else ' WHERE assignee=%s'
    if owner:
        params.append(reviewer)
    return f"""WITH candidates AS ({' UNION ALL '.join(parts)}), latest AS (
        SELECT DISTINCT ON (press,doc_id,sentence_id,source_data_version,storage) c.*
        FROM candidates c WHERE EXISTS (
            SELECT 1 FROM public.ner_documents d WHERE d.publisher=c.press AND d.doc_id=c.doc_id
            AND d.sentence_id=c.sentence_id AND d.data_version=c.source_data_version OFFSET 0)
        ORDER BY press,doc_id,sentence_id,source_data_version,storage,updated_at DESC NULLS LAST,data_version DESC,row_version DESC
    ), validation AS (SELECT * FROM latest {owner}) """,params


def read(sql,params,cache=False):
    with get_review_read_connection() as c:
        c.execute("SET LOCAL statement_timeout='30s'")
        if cache:
            return article_list(c,sql,params)
        return c.execute(sql,params,prepare=False).fetchall()


def load_validation_presses(reviewer):
    return [{'press':p} for p in press_versions(selected_review_versions(),True)]


def load_validation_articles(reviewer,press,version,storage,status,search,after='',retained=None):
    sql,params = scope(reviewer,press,search=search)
    cursor = after or ('','')
    rows = read(sql+""", articles AS (
        SELECT doc_id,source_data_version,BOOL_AND(review_status IS NOT DISTINCT FROM '완료') AS completed,
               BOOL_OR(sentence_id ILIKE %s) AS matches
        FROM validation WHERE (%s::text IS NULL OR storage=%s)
        GROUP BY doc_id,source_data_version
    ), filtered AS (
        SELECT *,COUNT(*) OVER() AS article_count, COUNT(*) OVER(PARTITION BY doc_id) AS copies FROM articles a
        WHERE (%s='전체' OR completed=(%s='완료'))
          AND (%s='' OR doc_id ILIKE %s OR matches OR EXISTS (
              SELECT 1 FROM public.ner_documents d WHERE d.publisher=%s AND d.doc_id=a.doc_id
              AND d.data_version=a.source_data_version AND d.sentence_id ILIKE %s OFFSET 0))
    ) SELECT * FROM filtered WHERE (doc_id,source_data_version)>(%s,%s)
      ORDER BY doc_id,source_data_version LIMIT 11""",
      [*params,f'%{search}%',storage,storage,status,status,search,f'%{search}%',press,f'%{search}%',*cursor],cache=True)
    return rows[:10],len(rows)>10


def load_validation_sentences(reviewer,press,doc_id,version,storage,sentence_id=None,original=None):
    sql,params = scope(reviewer,press,doc_id,original)
    snap = snapshot_expression('v.press','v.doc_id','v.sentence_id','v.source_data_version')
    return read(sql+f"""SELECT v.*, {snap} AS review_snapshot, v.change_log->-1 AS last_change,
        v.data_version=v.source_data_version AS is_source_version,
        (SELECT jsonb_agg(to_jsonb(r) ORDER BY r.entity_id) FROM public.ner_rule_results_3 r
         WHERE r.data_version=v.data_version AND r.doc_id=v.doc_id AND r.sentence_id=v.sentence_id) AS rule_info
        FROM validation v WHERE (%s::text IS NULL OR storage=%s)
            AND (%s::text IS NULL OR data_version=%s) AND (%s::text IS NULL OR sentence_id=%s)
        ORDER BY sentence_id,storage""",[*params,storage,storage,version,version,sentence_id,sentence_id])


def complete(reviewer,press,doc,original,storage):
    sql,params=scope(reviewer,press,doc,original)
    return read(sql+"SELECT BOOL_AND(review_status IS NOT DISTINCT FROM '완료') AS done FROM validation WHERE (%s::text IS NULL OR storage=%s)",
                [*params,storage,storage])[0]['done']


def context(press,doc,original):
    if original not in selected_source_versions(selected_source()):
        raise PermissionError('선택한 원본 범위를 벗어났습니다.')
    return load_article_view(press,doc,selected_source=original)


def responses(press,doc,original):
    from src.config.source_versions import response_press_sql
    if original not in selected_source_versions(selected_source()):
        raise PermissionError('선택한 원본 범위를 벗어났습니다.')
    rows = read(f"""SELECT DISTINCT v.sentence_id,v.entity_id,v.target_span,v.corrected_span,v.reason
        FROM public.ner_reviews v JOIN public.ner_runs run USING(run_id)
        WHERE v.source_data_version=%s AND v.doc_id=%s AND {response_press_sql('run')}=%s
          AND v.review_status='error' AND v.entity_id IS NOT NULL
        ORDER BY v.sentence_id,v.entity_id""",[original,doc,press])
    result = {}
    for row in rows:
        result.setdefault(row['sentence_id'],[]).append(row)
    return result
