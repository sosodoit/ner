# -*- coding: utf-8 -*-
"""자동검수와 검수현황의 공통 최신 문장 및 고유 기사 판정."""
from src.config.source_versions import VISIBLE_SOURCE_VERSION, visible_review_versions, visible_version_sql


AUTOMATIC_REVIEW_ROWS_CTE = f"""
    automatic_candidates AS (
        SELECT 'batch'::text AS storage,h.data_version,h.press,h.doc_id,h.sentence_id,
               h.original_form,h.modified_form,h.review_status,h.is_modified,
               h.assignee,h.change_log,h.updated_at,h.xmin::text AS row_version
        FROM public.ner_human_review h
        WHERE {visible_version_sql('h.data_version')} AND h.review_method='일괄처리'
        UNION ALL
        SELECT 'add'::text,a.data_version,a.press,a.doc_id,a.sentence_id,
               a.original_form,a.modified_form,a.review_status,a.is_modified,
               a.assignee,a.change_log,a.updated_at,a.xmin::text
        FROM public.ner_human_review_add a WHERE {visible_version_sql('a.data_version')}
    ), automatic_review_rows AS (
        SELECT DISTINCT ON (c.press,c.doc_id,c.sentence_id,c.storage) c.*
        FROM automatic_candidates c
        WHERE EXISTS (SELECT 1 FROM public.ner_documents n
            WHERE n.data_version='all_pass_ner_tagged_5' AND n.publisher=c.press
              AND n.doc_id=c.doc_id AND n.sentence_id=c.sentence_id)
        ORDER BY c.press,c.doc_id,c.sentence_id,c.storage,
                 c.updated_at DESC NULLS LAST,c.data_version DESC,c.row_version DESC
    )
"""


def automatic_lookup_ctes(press=None, doc_id=None, details=True, bounds=None):
    """최신 기록 선택 전에 언론사·기사 키로 조회 범위를 줄인다."""
    versions = ','.join("'" + version.replace("'", "''") + "'"
                        for version in [VISIBLE_SOURCE_VERSION, *visible_review_versions(press)])
    conditions = []
    params = []
    if press is not None:
        conditions.append('press=%s')
        params.append(press)
    if doc_id is not None:
        conditions.append('doc_id=%s')
        params.append(doc_id)
    if bounds:
        conditions.extend(['doc_id>=%s','doc_id<%s'])
        params.extend(bounds)
    query = AUTOMATIC_REVIEW_ROWS_CTE
    for alias in ('h', 'a'):
        predicate = f'{alias}.data_version IN ({versions})'
        for condition in conditions:
            predicate += f' AND {alias}.{condition}'
        query = query.replace(visible_version_sql(f'{alias}.data_version'), predicate)
        if not details:
            query = query.replace(f'{alias}.original_form,{alias}.modified_form,', '')
            query = query.replace(f'{alias}.is_modified,', '')
            query = query.replace(f'{alias}.change_log,', '')

    return query, params * 2


def automatic_status_ctes(rows='automatic_review_rows'):
    """같은 문장이 양쪽 출처에 있으면 모든 유효 기록이 완료되어야 완료다."""
    return f"""
        automatic_sentences AS (
            SELECT press,doc_id,sentence_id,
                   BOOL_AND(review_status IS NOT DISTINCT FROM '완료') AS completed
            FROM {rows} GROUP BY press,doc_id,sentence_id
        ), automatic_articles AS (
            SELECT press,doc_id,COUNT(*) AS sentence_count,
                   COUNT(*) FILTER (WHERE completed) AS completed_sentences,
                   COUNT(*) FILTER (WHERE NOT completed) AS pending_sentences,
                   BOOL_AND(completed) AS completed
            FROM automatic_sentences GROUP BY press,doc_id
        )
    """
