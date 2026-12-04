# -*- coding: utf-8 -*-
"""검수 현황 조회와 캐시. 검수 저장 후에는 현황 캐시만 갱신한다."""
#---------------------------------------------------------------------------------------------------------
# 기본 설정 - 라이브러리 및 검수 집계 모듈
#---------------------------------------------------------------------------------------------------------
import pandas as pd
from src.config.source_versions import visible_version_sql, scoped_review_sql, VISIBLE_SOURCE_VERSION
import streamlit as st
from src.config.postgredb import get_postgre_connect
from src.ner_review_app.modules.review_targets import HUMAN_REVIEW_METHOD, REVIEW_SCOPE_CTES, REVIEW_TARGET_CTES


#---------------------------------------------------------------------------------------------------------
# 기능 - 쿼리 결과의 데이터프레임 변환
#---------------------------------------------------------------------------------------------------------
def _fetch_dataframe(cursor, query, params=None, source_version=VISIBLE_SOURCE_VERSION):
    cursor.execute(scoped_review_sql(query, source_version), params)
    rows = cursor.fetchall()
    columns = [column.name for column in cursor.description]
    return pd.DataFrame(rows, columns=columns)


#---------------------------------------------------------------------------------------------------------
# 데이터 조회 - 언론사별 원본 기사 수
#---------------------------------------------------------------------------------------------------------
@st.cache_data(ttl=3600, show_spinner=False)
def load_original_counts():
    with get_postgre_connect() as connection, connection.cursor() as cursor:
        return _fetch_dataframe(cursor, """
            SELECT publisher AS press, COUNT(DISTINCT doc_id) AS original_count
            FROM (SELECT * FROM public.ner_documents WHERE data_version='all_pass_ner_tagged_5') GROUP BY publisher
        """)


METHOD_QUERY = f"""
    WITH {REVIEW_SCOPE_CTES}, method_articles AS (
        SELECT s.press, s.doc_id, s.review_method,
               BOOL_AND(s.review_status IS NOT DISTINCT FROM '완료') FILTER (
                   WHERE s.review_method <> 'LLM검수' OR (r.final_result = 'error' AND s.human_error)
               ) AS completed,
               COUNT(*) FILTER (WHERE r.final_result = 'error' AND s.human_error) AS error_sentences,
               COUNT(*) AS assigned_sentences,
               COUNT(*) FILTER (
                   WHERE s.review_method <> 'LLM검수' OR (r.final_result = 'error' AND s.human_error)
               ) AS target_sentences,
               COUNT(*) FILTER (
                   WHERE (s.review_method <> 'LLM검수' OR (r.final_result = 'error' AND s.human_error))
                     AND s.review_status IS NOT DISTINCT FROM '완료'
               ) AS completed_sentences
        FROM review_sentences s
        LEFT JOIN rule_articles r USING (press, doc_id)
        GROUP BY s.press, s.doc_id, s.review_method
    ), rule_counts AS (
        SELECT press, COUNT(*) AS rule_count,
               COUNT(*) FILTER (WHERE final_result = 'error') AS rule_error_count,
               COUNT(*) FILTER (WHERE final_result = 'normal') AS rule_normal_count
        FROM rule_articles GROUP BY press
    ), rule_sentence_counts AS (
        SELECT press,COUNT(DISTINCT (data_version,doc_id,sentence_id)) AS rule_sentences
        FROM review_sentences WHERE rule_detected GROUP BY press
    )
    SELECT press, review_method, rule_count, rule_error_count, rule_normal_count, COUNT(*) AS assigned_count,
           COUNT(*) FILTER (WHERE completed IS NOT NULL) AS target_count,
           COUNT(*) FILTER (WHERE completed) AS completed_count,
           SUM(error_sentences)::bigint AS error_sentences,
           SUM(assigned_sentences)::bigint AS assigned_sentences,
           SUM(target_sentences)::bigint AS target_sentences,
           SUM(completed_sentences)::bigint AS completed_sentences,
           COALESCE(MAX(rule_sentences),0)::bigint AS rule_sentences
    FROM method_articles LEFT JOIN rule_counts USING (press)
    LEFT JOIN rule_sentence_counts USING (press)
    GROUP BY press, review_method, rule_count, rule_error_count, rule_normal_count ORDER BY press, review_method
"""


@st.cache_data(ttl=900, max_entries=32, show_spinner=False)
def load_method_data(press=None):
    with get_postgre_connect() as connection, connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION READ ONLY")
        return _fetch_dataframe(cursor, METHOD_QUERY, (press, None, None))


#---------------------------------------------------------------------------------------------------------
# 데이터 조회 - 검수 현황 및 담당자 배정 집계
#---------------------------------------------------------------------------------------------------------
@st.cache_data(ttl=900, show_spinner=False)
def load_review_data():
    with get_postgre_connect() as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        return collect_review_data(connection)


def collect_review_data(connection, source_version=VISIBLE_SOURCE_VERSION):
    """호출자가 관리하는 동일 DB 스냅샷에서 기존 현황과 교차 검증 결과를 계산한다."""
    # 처음에는 기사 단위만 집계한다. 상세 문장 집계는 언론사를 선택한 뒤 조회한다.
    method_query = """
        WITH method_articles AS (
            SELECT s.press,s.doc_id,s.review_method,
                   BOOL_AND(s.review_status IS NOT DISTINCT FROM '완료') FILTER (
                       WHERE s.review_method <> 'LLM검수' OR (r.final_result='error' AND s.human_error)
                   ) AS completed,
                   COUNT(*) FILTER (WHERE r.final_result='error' AND s.human_error) AS error_sentences
            FROM review_sentences s LEFT JOIN rule_articles r USING(press,doc_id)
            GROUP BY s.press,s.doc_id,s.review_method
        ), rule_counts AS (
            SELECT press,COUNT(*) AS rule_count,
                   COUNT(*) FILTER (WHERE final_result='error') AS rule_error_count,
                   COUNT(*) FILTER (WHERE final_result='normal') AS rule_normal_count
            FROM rule_articles GROUP BY press
        )
        SELECT press,review_method,rule_count,rule_error_count,rule_normal_count,
               COUNT(*) AS assigned_count,
               COUNT(*) FILTER (WHERE completed IS NOT NULL) AS target_count,
               COUNT(*) FILTER (WHERE completed) AS completed_count,
               SUM(error_sentences)::bigint AS error_sentences
        FROM method_articles LEFT JOIN rule_counts USING(press)
        GROUP BY press,review_method,rule_count,rule_error_count,rule_normal_count
        ORDER BY press,review_method
    """
    #---------------------------------------------------------------------------------------------------------
    # 집계 쿼리 - 검수방식별 대상 및 완료 기사
    #---------------------------------------------------------------------------------------------------------
    #---------------------------------------------------------------------------------------------------------
    # 집계 쿼리 - 원천 판정 기준 교차 확인
    #---------------------------------------------------------------------------------------------------------
    # 원천 개체 오류에서 출발하는 역방향 집계로 대상 누락, 중복, 부분 완료 오집계를 확인한다.
    check_query = f"""
        WITH evidence AS (
            SELECT DISTINCT h.press, h.doc_id, TRUE AS detected,
                   NULL::boolean AS completed, 0 AS error_sentences
            FROM public.ner_human_review h
            JOIN public.ner_rule_results_3 r USING (data_version, doc_id, sentence_id)
            WHERE {visible_version_sql('h.data_version')}
              AND COALESCE((to_jsonb(r)->>'has_active_rule')::boolean, TRUE)
            UNION ALL
            SELECT h.press, h.doc_id, FALSE, BOOL_AND(h.review_status = '완료'),
                   COUNT(DISTINCT (h.data_version, h.sentence_id))
            FROM public.ner_reviews v JOIN public.ner_runs run USING (run_id)
            JOIN public.ner_human_review h
              ON h.data_version = run.data_version AND h.press = SPLIT_PART(v.run_id, '_', 7)
             AND h.doc_id = v.doc_id AND h.sentence_id = v.sentence_id
            WHERE v.entity_id IS NOT NULL AND v.review_status = 'error' AND h.review_method = %s
              AND {visible_version_sql('h.data_version')}
            GROUP BY h.press, h.doc_id
        ), checked_articles AS (
            SELECT press, doc_id, BOOL_OR(completed) AS completed, SUM(error_sentences) AS error_sentences
            FROM evidence GROUP BY press, doc_id HAVING BOOL_OR(detected)
        )
        SELECT press, COUNT(completed) AS target_count,
               COUNT(*) FILTER (WHERE completed IS NULL) AS rule_normal_count,
               COUNT(*) FILTER (WHERE completed) AS completed_count, SUM(error_sentences) AS error_sentences
        FROM checked_articles GROUP BY press
    """
    #---------------------------------------------------------------------------------------------------------
    # 집계 쿼리 - 언론사 및 담당자별 배정 기사
    #---------------------------------------------------------------------------------------------------------
    assignment_query = f"""
        SELECT
            COALESCE(press, '미상') AS press,
            COALESCE(NULLIF(BTRIM(assignee), ''), '미배정') AS assignee,
            review_method,
            COUNT(DISTINCT (data_version, doc_id))::BIGINT AS article_count
        FROM ner_human_review
        WHERE {visible_version_sql('data_version')}
        GROUP BY
            COALESCE(press, '미상'),
            COALESCE(NULLIF(BTRIM(assignee), ''), '미배정'),
            review_method
        ORDER BY press, assignee, review_method
    """

    #---------------------------------------------------------------------------------------------------------
    # 집계 쿼리 - 전체검수대상 밖 원본 기사의 후처리 현황
    #---------------------------------------------------------------------------------------------------------
    sample_query = f"""
        WITH original_articles AS (
            SELECT DISTINCT publisher AS press, doc_id FROM (SELECT * FROM public.ner_documents WHERE data_version='all_pass_ner_tagged_5')
        ), latest_added_sentences AS (
            SELECT DISTINCT ON (a.press, a.doc_id, a.sentence_id)
                   a.press, a.doc_id, a.sentence_id, a.review_status
            FROM public.ner_human_review_add a
            WHERE {visible_version_sql('a.data_version')}
            ORDER BY a.press, a.doc_id, a.sentence_id,
                     a.updated_at DESC NULLS LAST, a.data_version DESC
        ), postprocessed_articles AS (
            SELECT a.press, a.doc_id,
                   BOOL_AND(a.review_status IS NOT DISTINCT FROM '완료') AS completed,
                   COUNT(*) FILTER (WHERE a.review_status IS DISTINCT FROM '완료') AS pending_sentences
            FROM latest_added_sentences a
            GROUP BY a.press, a.doc_id
        ), nonbatch_articles AS (
            SELECT press, doc_id,
                   BOOL_AND(review_status IS NOT DISTINCT FROM '완료') AS completed
            FROM target_sentences WHERE review_method <> '일괄처리'
            GROUP BY press, doc_id
        ), batch_articles AS (
            SELECT DISTINCT press, doc_id FROM review_sentences
            WHERE review_method = '일괄처리'
        )
        SELECT o.press, COUNT(*) AS original_count,
               COUNT(t.doc_id) AS target_count,
               COUNT(*) FILTER (WHERE t.completed) AS completed_count,
               COUNT(*) FILTER (WHERE t.doc_id IS NULL) AS sample_count,
               COUNT(*) FILTER (
                   WHERE t.doc_id IS NULL AND a.completed
               ) AS postprocessed_count,
               COUNT(*) FILTER (
                   WHERE t.doc_id IS NULL AND a.doc_id IS NOT NULL AND NOT a.completed
               ) AS postprocess_incomplete_count,
               COUNT(*) FILTER (
                   WHERE t.doc_id IS NULL AND a.doc_id IS NULL
               ) AS unregistered_result_count,
               COUNT(*) FILTER (WHERE a.completed OR b.doc_id IS NOT NULL) AS automatic_count,
               COUNT(*) FILTER (WHERE a.doc_id IS NOT NULL AND NOT a.completed) AS automatic_pending_count,
               COALESCE(SUM(a.pending_sentences),0)::bigint AS automatic_pending_sentences,
               COUNT(n.doc_id) AS human_target_count,
               COUNT(*) FILTER (
                   WHERE n.doc_id IS NOT NULL OR (a.doc_id IS NOT NULL AND NOT a.completed)
               ) AS display_target_count,
               COUNT(*) FILTER (
                   WHERE n.completed AND (a.doc_id IS NULL OR a.completed)
               ) AS display_completed_count
        FROM original_articles o
        LEFT JOIN target_articles t USING (press, doc_id)
        LEFT JOIN postprocessed_articles a USING (press, doc_id)
        LEFT JOIN nonbatch_articles n USING (press, doc_id)
        LEFT JOIN batch_articles b USING (press, doc_id)
        GROUP BY o.press ORDER BY o.press
    """

    #---------------------------------------------------------------------------------------------------------
    # 데이터 조회 - 동일 시점의 검수 현황 및 배정 결과
    #---------------------------------------------------------------------------------------------------------
    from functools import partial
    fetch = partial(_fetch_dataframe, source_version=source_version)
    with connection.cursor() as cursor:
        # 같은 문장·기사 판정을 두 현황에서 재사용한다.
        combined = fetch(cursor, f"""WITH {REVIEW_TARGET_CTES},
            method_stats AS ({method_query}), sample_stats AS ({sample_query})
            SELECT 'methods' AS kind,to_jsonb(m) AS value FROM method_stats m
            UNION ALL
            SELECT 'sample',to_jsonb(s) FROM sample_stats s
        """, (None,None,None))
        rows = combined.itertuples(index=False, name=None)
        grouped = {'methods': [], 'sample': []}
        for kind, value in rows:
            grouped[kind].append(value)
        methods = pd.DataFrame(grouped['methods'], columns=[
            'press','review_method','rule_count','rule_error_count','rule_normal_count',
            'assigned_count','target_count','completed_count','error_sentences',
        ])
        sample_summary = pd.DataFrame(grouped['sample'], columns=[
            'press','original_count','target_count','completed_count','sample_count',
            'postprocessed_count','postprocess_incomplete_count','unregistered_result_count',
            'automatic_count','automatic_pending_count','automatic_pending_sentences',
            'human_target_count','display_target_count','display_completed_count',
        ])
        expected = fetch(cursor, check_query, (HUMAN_REVIEW_METHOD,))
        assignments = fetch(cursor, assignment_query)

    # 고유 검수대상과 샘플대상이 원본 전체를 빠짐없이 분할하는지 확인한다.
    if not (
        (sample_summary["original_count"] == sample_summary["target_count"] + sample_summary["sample_count"])
        & (sample_summary["sample_count"] == sample_summary[[
            "postprocessed_count", "postprocess_incomplete_count", "unregistered_result_count",
        ]].sum(axis=1))
        & (sample_summary["completed_count"] <= sample_summary["target_count"])
    ).all():
        raise ValueError("고유 검수대상·샘플대상과 후처리 상태의 합계가 원본 기사 수와 다릅니다.")

    #---------------------------------------------------------------------------------------------------------
    # 집계 확인 - 원천 판정과 현황 집계의 일치 여부
    #---------------------------------------------------------------------------------------------------------
    human = methods[methods["review_method"] == HUMAN_REVIEW_METHOD].set_index("press")
    rules = methods.groupby("press")[["rule_count", "rule_error_count", "rule_normal_count"]].max()
    expected = expected.set_index("press").sort_index()
    actual = rules.loc[rules["rule_count"] > 0, ["rule_normal_count"]].join(
        human[["target_count", "completed_count", "error_sentences"]]
    ).fillna(0)[expected.columns]
    if not actual.sort_index().astype("int64").equals(expected.astype("int64")):
        raise ValueError("언론사별 오류·정상·완료 기사 수 또는 오류 문장 수가 원천 판정과 다릅니다.")

    #---------------------------------------------------------------------------------------------------------
    # 집계 구성 - 언론사별 원본 및 검수 진행 현황
    #---------------------------------------------------------------------------------------------------------
    # 원본·대상·완료를 같은 DB 스냅샷의 기사별 결과에서 가져온다.
    summary = sample_summary.set_index("press")[["original_count", "target_count", "completed_count"]]
    summary = summary.join(rules, how="outer")
    for method, column in (("일괄처리", "batch_count"), ("휴먼검수", "martial_count")):
        counts = methods.loc[methods["review_method"] == method].set_index("press")["assigned_count"]
        summary[column] = counts
    summary = summary.fillna(0).astype("int64")
    summary["incomplete_count"] = summary["target_count"] - summary["completed_count"]
    # 기존 대상·샘플 경계는 보존하고 관리자 화면에만 별도 집계 적용
    dashboard_summary = summary.copy()
    display_counts = sample_summary.set_index("press")
    for column in ("automatic_count", "automatic_pending_count", "automatic_pending_sentences", "human_target_count"):
        dashboard_summary[column] = display_counts[column]
    dashboard_summary["target_count"] = display_counts["display_target_count"]
    dashboard_summary["completed_count"] = display_counts["display_completed_count"]
    dashboard_summary = dashboard_summary.fillna(0).astype("int64")
    dashboard_summary["incomplete_count"] = dashboard_summary["target_count"] - dashboard_summary["completed_count"]
    if not (
        (dashboard_summary["completed_count"] <= dashboard_summary["target_count"])
        & (dashboard_summary["target_count"] <= dashboard_summary["original_count"])
        & (dashboard_summary["automatic_pending_count"] <= dashboard_summary["target_count"])
    ).all():
        raise ValueError("표시용 검수대상·완료·자동수정 미완료 기사 수가 올바르지 않습니다.")
    return {
        "summary": summary.sort_index().reset_index(), "methods": methods,
        "assignments": assignments, "sample_summary": sample_summary,
        "dashboard_summary": dashboard_summary.sort_index().reset_index(),
    }


#---------------------------------------------------------------------------------------------------------
# 기능 - 검수 현황 조회 캐시 초기화
#---------------------------------------------------------------------------------------------------------
def refresh_dashboard():
    load_original_counts.clear()
    load_review_data.clear()
    load_method_data.clear()
