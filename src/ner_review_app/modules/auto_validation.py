# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 자동수정검증 조회 및 저장
# * 작성일: 2026-12-01
# * 설명: 저장 출처를 유지한 일괄처리·추가검수 통합 조회
# ***************************************************
from src.config.source_versions import VISIBLE_SOURCE_VERSION, visible_review_versions, visible_version_sql
from src.ner_review_app.modules.postgredb import get_postgre_connect
from src.ner_review_app.modules.review_rows import invalidate_review_rows
from src.ner_review_app.modules.review_statistics import load_review_data
from src.ner_review_app.modules.review_snapshot import snapshot_expression, save_human_review
from src.ner_review_app.modules.article_reviews import load_article_view


VALIDATION_CTE = f"""
    WITH validation AS (
        SELECT 'batch'::text AS storage, h.data_version, h.press, h.doc_id, h.sentence_id,
               h.original_form, h.modified_form, h.review_status, h.is_modified,
               h.assignee, h.change_log, h.xmin::text AS row_version
        FROM public.ner_human_review h
        WHERE {visible_version_sql('h.data_version')} AND h.review_method = '일괄처리' AND %s IN (h.assignee, '김소희', '김주영')
        UNION ALL
        SELECT 'add'::text AS storage, a.data_version, a.press, a.doc_id, a.sentence_id,
               a.original_form, a.modified_form, a.review_status, a.is_modified,
               a.assignee, a.change_log, a.xmin::text AS row_version
        FROM public.ner_human_review_add a WHERE {visible_version_sql('a.data_version')} AND %s IN (a.assignee, '김소희', '김주영')
    )
"""

VALIDATION_VERSIONS = [VISIBLE_SOURCE_VERSION, *visible_review_versions()]


def validation_source(reviewer):
    return VALIDATION_CTE, [reviewer, reviewer]


def load_validation_scopes(reviewer):
    # 유일키의 (data_version, press) 순서를 이용해 같은 언론사의 행을 건너뛴다.
    scopes = []
    params = [VALIDATION_VERSIONS]
    for storage, table, condition in (
        ('batch', 'ner_human_review', "AND r.review_method = '일괄처리'"),
        ('add', 'ner_human_review_add', ''),
    ):
        lookup = f'''SELECT r.press FROM public.{table} r
            WHERE r.data_version = v.data_version AND r.press IS NOT NULL
            AND %s IN (r.assignee, '김소희', '김주영') {condition}'''
        scopes.append(f'''{storage}_scopes AS (
            SELECT v.data_version, first_press.press FROM versions v
            CROSS JOIN LATERAL ({lookup} ORDER BY r.press LIMIT 1) first_press
            UNION ALL
            SELECT v.data_version, next_press.press FROM {storage}_scopes v
            CROSS JOIN LATERAL ({lookup} AND r.press > v.press ORDER BY r.press LIMIT 1) next_press
        )''')
        params.extend([reviewer, reviewer])
    query = 'WITH RECURSIVE versions AS (SELECT unnest(%s::text[]) AS data_version), ' + ', '.join(scopes)
    with get_postgre_connect() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        return conn.execute(query + '''
            SELECT press, data_version, 'batch' AS storage FROM batch_scopes
            UNION ALL
            SELECT press, data_version, 'add' AS storage FROM add_scopes
            ORDER BY press, data_version DESC
        ''', params).fetchall()


def load_validation_articles(reviewer, press, version, storage, status, search, after='', retained=None):
    query, params = validation_source(reviewer)
    params.extend([VALIDATION_VERSIONS, press, version, version, storage, storage, search, f'%{search}%', f'%{search}%',
                   press, f'%{search}%', status, status, retained, after])
    with get_postgre_connect() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        rows = conn.execute(query + ''', matching_articles AS (
            SELECT doc_id, COUNT(*) AS sentence_count,
                   BOOL_AND(review_status IS NOT DISTINCT FROM '완료') AS completed
            FROM validation
            WHERE data_version = ANY(%s) AND press = %s AND (%s::text IS NULL OR data_version = %s)
              AND (%s::text IS NULL OR storage = %s)
            GROUP BY doc_id
            HAVING (%s = '' OR BOOL_OR(doc_id ILIKE %s OR sentence_id ILIKE %s)
                    OR EXISTS (SELECT 1 FROM (SELECT * FROM public.ner_documents WHERE data_version='all_pass_ner_tagged_5') n
                        WHERE n.publisher=%s AND n.doc_id=validation.doc_id AND n.sentence_id ILIKE %s))
               AND (%s = '전체' OR BOOL_AND(review_status IS NOT DISTINCT FROM '완료') = (%s = '완료')
                    OR doc_id = %s)
        ), counted_articles AS (
            SELECT *, COUNT(*) OVER () AS article_count FROM matching_articles
        )
            SELECT * FROM counted_articles WHERE doc_id > %s
            ORDER BY doc_id LIMIT 11
        ''', params).fetchall()
    return rows[:10], len(rows) > 10


def load_validation_sentences(reviewer, press, doc_id, version, storage, sentence_id=None):
    query, params = validation_source(reviewer)
    params.extend([press, doc_id, version, version, storage, storage, sentence_id, sentence_id])
    with get_postgre_connect() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        snapshot_sql = snapshot_expression('v.press','v.doc_id','v.sentence_id')
        return conn.execute(query + f'''
            SELECT v.*, {snapshot_sql} AS review_snapshot, v.change_log -> -1 AS last_change,
                   EXISTS (SELECT 1 FROM (SELECT * FROM public.ner_documents WHERE data_version='all_pass_ner_tagged_5') n
                       WHERE n.publisher=v.press AND n.doc_id=v.doc_id AND n.sentence_id=v.sentence_id
                         AND n.data_version=v.data_version AND n.form=v.original_form) AS is_source_version,
                   (SELECT jsonb_agg(to_jsonb(r) ORDER BY to_jsonb(r)->>'entity_id') FROM public.ner_rule_results_3 r
                    WHERE r.data_version=v.data_version AND r.doc_id=v.doc_id
                      AND r.sentence_id=v.sentence_id) AS rule_info
            FROM validation v
            WHERE press=%s AND doc_id=%s AND (%s::text IS NULL OR data_version=%s)
              AND (%s::text IS NULL OR storage=%s)
              AND (%s::text IS NULL OR sentence_id=%s)
            ORDER BY data_version DESC, sentence_id, storage
        ''', params).fetchall()


def load_validation_context(press, doc_id):
    return load_article_view(press, doc_id)


def save_batch_validation(row, form, status, reviewer):
    return save_human_review(row,form,status,reviewer,operation='자동검수 수정',required_method='일괄처리')
