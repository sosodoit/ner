# -*- coding: utf-8 -*-
"""검수 화면과 현황에서 사용하는 배정 문장, 개체 판정, 기사 판정."""

#---------------------------------------------------------------------------------------------------------
# 기본 설정 - 검수방식 및 화면 표시 명칭
#---------------------------------------------------------------------------------------------------------
from src.config.source_versions import visible_version_sql, response_press_sql

HUMAN_REVIEW_METHOD = "LLM검수"
METHOD_DISPLAY_NAMES = {"일괄처리": "자동검수", HUMAN_REVIEW_METHOD: "휴먼검수", "휴먼검수": "계엄기사"}
LEGACY_RULE_ACTIVITY = "COALESCE((to_jsonb(r)->>'has_active_rule')::boolean, TRUE)"

#---------------------------------------------------------------------------------------------------------
# 공통 쿼리 - 조회 범위 및 문장별 판정과 기사별 최종 판정
#---------------------------------------------------------------------------------------------------------
# 파라미터는 언론사, 데이터 버전 목록, 기사 ID 순서이며 NULL은 전체 범위다.
REVIEW_SCOPE = """
    scope AS NOT MATERIALIZED (
        SELECT %s::text AS press, %s::text[] AS versions, %s::text AS doc_id
    )
"""
REVIEW_SENTENCE_SCOPE = f"""
    {visible_version_sql('h.data_version')}
      AND (p.press IS NULL OR h.press = p.press)
      AND (p.versions IS NULL OR h.data_version = ANY(p.versions))
      AND (p.doc_id IS NULL OR h.doc_id = p.doc_id)
"""
REVIEW_SENTENCE_COLUMNS = """
    h.data_version, h.press, h.doc_id, h.sentence_id, h.review_method,
    h.review_status, h.assignee, v.sentence_result, r.doc_id IS NOT NULL AS rule_detected,
    h.review_method = 'LLM검수' AND v.sentence_result = 'error' AS human_error,
    h.review_method = 'LLM검수' AND h.review_status = '완료'
        AND h.change_log @> '[{"작업":"언론사 자동정제","이후상태":"완료"}]'::jsonb AS auto_completed,
    h.review_method = 'LLM검수' AND h.review_status = '미완료'
        AND h.change_log -> -1 ->> '작업' = '언론사 자동정제'
        AND h.change_log -> -1 -> '보류사유' -> 0 IS NOT NULL AS needs_human_review
"""
ARTICLE_VERDICT_CTES = """
    human_articles AS (
        SELECT press, doc_id,
               CASE WHEN BOOL_OR(sentence_result = 'error') THEN 'error'
                    WHEN BOOL_OR(sentence_result = 'normal') THEN 'normal' END AS article_result
        FROM review_sentences WHERE review_method = 'LLM검수'
        GROUP BY press, doc_id
    ), rule_articles AS (
        SELECT press, doc_id,
               CASE WHEN BOOL_OR(human_error) THEN 'error' ELSE 'normal' END AS final_result
        FROM review_sentences
        GROUP BY press, doc_id
        HAVING BOOL_OR(rule_detected)
    ), human_review_sentences AS (
        SELECT s.* FROM review_sentences s
        LEFT JOIN rule_articles r USING (press, doc_id)
        WHERE (r.final_result = 'error' AND s.human_error)
           OR (r.final_result = 'normal' AND s.rule_detected)
           OR s.auto_completed
           OR s.needs_human_review
    )
"""

REVIEW_SCOPE_CTES = f"""
    {REVIEW_SCOPE}, entity_verdicts AS (
        SELECT run.data_version, {response_press_sql('run')} AS press, v.doc_id, v.sentence_id,
               CASE WHEN BOOL_OR(v.review_status = 'error') THEN 'error' ELSE 'normal' END AS sentence_result
        FROM public.ner_reviews v JOIN public.ner_runs run USING (run_id) CROSS JOIN scope p
        WHERE v.entity_id IS NOT NULL AND v.review_status IN ('error', 'normal')
          AND {visible_version_sql('run.data_version')}
          AND (p.press IS NULL OR {response_press_sql('run')} = p.press)
          AND (p.versions IS NULL OR run.data_version = ANY(p.versions))
          AND (p.doc_id IS NULL OR v.doc_id = p.doc_id)
        GROUP BY 1, 2, 3, 4
    ), rule_keys AS (
        SELECT DISTINCT r.data_version, r.doc_id, r.sentence_id
        FROM public.ner_rule_results_3 r CROSS JOIN scope p
        WHERE {visible_version_sql('r.data_version')}
          AND (p.versions IS NULL OR r.data_version = ANY(p.versions))
          AND {LEGACY_RULE_ACTIVITY}
          AND (p.doc_id IS NULL OR r.doc_id = p.doc_id)
    ), review_sentences AS (
        SELECT {REVIEW_SENTENCE_COLUMNS}
        FROM public.ner_human_review h
        LEFT JOIN entity_verdicts v USING (data_version, doc_id, sentence_id, press)
        LEFT JOIN rule_keys r USING (data_version, doc_id, sentence_id)
        CROSS JOIN scope p
        WHERE {REVIEW_SENTENCE_SCOPE}
    ), {ARTICLE_VERDICT_CTES}
"""

# 검수 페이지는 배정 문장 키에서 시작한다. 룰은 존재 여부만 확인하고 판정은 해당 키의 결과만 집계한다.
REVIEW_PAGE_SCOPE_CTES = f"""
    {REVIEW_SCOPE}, review_sentences AS (
        SELECT {REVIEW_SENTENCE_COLUMNS}
        FROM public.ner_human_review h CROSS JOIN scope p
        LEFT JOIN LATERAL (
            SELECT CASE WHEN BOOL_OR(e.review_status = 'error') THEN 'error'
                        WHEN COUNT(*) > 0 THEN 'normal' END AS sentence_result
            FROM public.ner_runs run JOIN public.ner_reviews e USING (run_id)
            WHERE run.data_version = h.data_version AND {response_press_sql('run')} = h.press
              AND (h.review_method = 'LLM검수' OR p.doc_id IS NOT NULL)
              AND e.doc_id = h.doc_id AND e.sentence_id = h.sentence_id
              AND e.entity_id IS NOT NULL AND e.review_status IN ('error', 'normal')
        ) v ON TRUE
        LEFT JOIN LATERAL (
            SELECT r.doc_id FROM public.ner_rule_results_3 r
            WHERE r.data_version = h.data_version AND r.doc_id = h.doc_id AND r.sentence_id = h.sentence_id
              AND r.has_active_rule IS DISTINCT FROM FALSE
            LIMIT 1
        ) r ON TRUE
        WHERE {REVIEW_SENTENCE_SCOPE}
          AND h.doc_id IN (SELECT doc_id FROM owned_review_docs)
    ), {ARTICLE_VERDICT_CTES}
"""

# 전체 현황과 샘플 현황의 공통 경계. 검수방식이 겹쳐도 기사는 한 번만 집계한다.
REVIEW_TARGET_CTES = REVIEW_SCOPE_CTES + """,
    target_sentences AS (
        SELECT s.* FROM review_sentences s
        LEFT JOIN rule_articles r USING (press, doc_id)
        WHERE s.review_method <> 'LLM검수'
           OR (r.final_result = 'error' AND s.human_error)
    ), target_articles AS (
        SELECT press, doc_id,
               BOOL_AND(review_status IS NOT DISTINCT FROM '완료') AS completed
        FROM target_sentences GROUP BY press, doc_id
    )
"""


def method_target_condition(final_result='r.final_result'):
    return f"(s.review_method <> 'LLM검수' OR ({final_result}='error' AND s.human_error))"


METHOD_TARGET_ROWS_CTE = f"""
    method_target_rows AS (
        SELECT s.*,r.final_result FROM review_sentences s
        LEFT JOIN rule_articles r USING (press,doc_id)
        WHERE {method_target_condition()}
    )
"""


def method_status_ctes(rows='method_target_rows'):
    return f"""
        method_sentences AS (
            SELECT press,doc_id,review_method,sentence_id,
                   BOOL_AND(review_status IS NOT DISTINCT FROM '완료') AS completed
            FROM {rows} GROUP BY press,doc_id,review_method,sentence_id
        ), method_articles AS (
            SELECT press,doc_id,review_method,COUNT(*) AS target_sentences,
                   COUNT(*) FILTER (WHERE completed) AS completed_sentences,
                   BOOL_AND(completed) AS completed
            FROM method_sentences GROUP BY press,doc_id,review_method
        )
    """
METHOD_SCOPE_CTES = f"""
    {REVIEW_SCOPE}, error_keys AS (
        SELECT DISTINCT run.data_version, {response_press_sql('run')} AS press, v.doc_id, v.sentence_id
        FROM public.ner_reviews v JOIN public.ner_runs run USING (run_id) CROSS JOIN scope p
        WHERE v.entity_id IS NOT NULL AND v.review_status = 'error'
          AND {visible_version_sql('run.data_version')}
          AND (p.press IS NULL OR {response_press_sql('run')} = p.press)
          AND (p.versions IS NULL OR run.data_version = ANY(p.versions))
          AND (p.doc_id IS NULL OR v.doc_id = p.doc_id)
    ), rule_keys AS (
        SELECT DISTINCT r.data_version, r.doc_id, r.sentence_id
        FROM public.ner_rule_results_3 r CROSS JOIN scope p
        WHERE {visible_version_sql('r.data_version')}
          AND r.has_active_rule IS DISTINCT FROM FALSE
          AND (p.versions IS NULL OR r.data_version = ANY(p.versions))
          AND (p.doc_id IS NULL OR r.doc_id = p.doc_id)
    ), review_sentences AS MATERIALIZED (
        SELECT h.data_version, h.press, h.doc_id, h.sentence_id, h.review_method, h.review_status,h.assignee,
               r.doc_id IS NOT NULL AS rule_detected,
               h.review_method = 'LLM검수' AND e.doc_id IS NOT NULL AS human_error
        FROM public.ner_human_review h
        LEFT JOIN error_keys e USING (data_version, press, doc_id, sentence_id)
        LEFT JOIN rule_keys r USING (data_version, doc_id, sentence_id)
        CROSS JOIN scope p
        WHERE {visible_version_sql('h.data_version')}
          AND (p.press IS NULL OR h.press = p.press)
          AND (p.versions IS NULL OR h.data_version = ANY(p.versions))
          AND (p.doc_id IS NULL OR h.doc_id = p.doc_id)
    ), rule_articles AS (
        SELECT press, doc_id, CASE WHEN BOOL_OR(human_error) THEN 'error' ELSE 'normal' END AS final_result
        FROM review_sentences GROUP BY press, doc_id HAVING BOOL_OR(rule_detected)
    )
"""
