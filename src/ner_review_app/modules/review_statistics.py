# -*- coding: utf-8 -*-
"""검수 현황 조회와 캐시. 검수 저장 후에는 현황 캐시만 갱신한다."""
#---------------------------------------------------------------------------------------------------------
# 기본 설정 - 라이브러리 및 검수 집계 모듈
#---------------------------------------------------------------------------------------------------------
import re

import pandas as pd
from src.config.source_versions import (
    DERIVED_SOURCE_VERSIONS, VISIBLE_SOURCE_VERSION, scoped_review_sql, source_version_sql, visible_version_sql,
)
import streamlit as st
from src.config.postgredb import get_postgre_connect
from src.ner_review_app.modules.dashboard_snapshot import DASHBOARD_SENTENCE_COLUMNS
from src.ner_review_app.modules.review_targets import HUMAN_REVIEW_METHOD, REVIEW_SCOPE


#---------------------------------------------------------------------------------------------------------
# 기능 - 쿼리 결과의 데이터프레임 변환
#---------------------------------------------------------------------------------------------------------
def _dashboard_sql(query, source_version):
    query = scoped_review_sql(query, source_version)
    versions = [source_version, *(version for version, source in DERIVED_SOURCE_VERSIONS.items() if source == source_version)]
    approved = ','.join("'" + version.replace("'", "''") + "'" for version in versions)
    for column in set(re.findall(r'CASE WHEN ([a-zA-Z_][a-zA-Z_0-9.]*) IN', query)):
        query = query.replace(f"{source_version_sql(column)} = '{source_version}'", f'{column} IN ({approved})')
    return query


def _fetch_dataframe(cursor, query, params=None, source_version=VISIBLE_SOURCE_VERSION):
    cursor.execute(_dashboard_sql(query, source_version), params)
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


DASHBOARD_SCOPE_CTES = f"""
    {REVIEW_SCOPE}, error_keys AS (
        SELECT DISTINCT run.data_version, SPLIT_PART(v.run_id, '_', 7) AS press, v.doc_id, v.sentence_id
        FROM public.ner_reviews v JOIN public.ner_runs run USING (run_id) CROSS JOIN scope p
        WHERE v.entity_id IS NOT NULL AND v.review_status = 'error'
          AND {visible_version_sql('run.data_version')}
          AND (p.press IS NULL OR SPLIT_PART(v.run_id, '_', 7) = p.press)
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
        SELECT h.data_version, h.press, h.doc_id, h.sentence_id, h.review_method, h.review_status,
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

METHOD_STATS = """
    WITH method_articles AS (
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
METHOD_QUERY = f'WITH {DASHBOARD_SCOPE_CTES} SELECT * FROM ({METHOD_STATS}) AS methods'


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


ASSIGNMENT_STATUS_QUERY = f"""
        WITH assignments_by_store AS (
            SELECT press, doc_id, assignee, review_method,
                   BOOL_OR(review_status IS DISTINCT FROM '완료') AS pending
            FROM public.ner_human_review
            WHERE {visible_version_sql('data_version')}
            GROUP BY 1, 2, 3, 4
            UNION ALL
            SELECT press, doc_id, assignee, '일괄처리',
                   BOOL_OR(review_status IS DISTINCT FROM '완료')
            FROM public.ner_human_review_add
            WHERE {visible_version_sql('data_version')}
            GROUP BY 1, 2, 3
        ), assigned_articles AS (
            SELECT COALESCE(press, '미상') AS press,
                   COALESCE(NULLIF(BTRIM(assignee), ''), '미배정') AS assignee,
                   review_method, doc_id,
                   BOOL_OR(pending) AS pending
            FROM assignments_by_store GROUP BY 1, 2, 3, 4
        )
        SELECT press, assignee, review_method, COUNT(*) AS article_count,
               COUNT(*) FILTER (WHERE pending) AS pending_article_count
        FROM assigned_articles GROUP BY 1, 2, 3
        ORDER BY press, assignee, review_method
    """

PENDING_ASSIGNMENT_QUERY = f"""
    WITH pending_rows AS (
        SELECT press, doc_id, assignee, review_method FROM public.ner_human_review
        WHERE {visible_version_sql('data_version')}
          AND (review_status IS NULL OR review_status < '완료' OR review_status > '완료')
        UNION ALL
        SELECT press, doc_id, assignee, '일괄처리' FROM public.ner_human_review_add
        WHERE {visible_version_sql('data_version')} AND review_status IS DISTINCT FROM '완료'
    )
    SELECT COALESCE(press, '미상') AS press,
           COALESCE(NULLIF(BTRIM(assignee), ''), '미배정') AS assignee,
           review_method, COUNT(DISTINCT doc_id) AS pending_article_count
    FROM pending_rows GROUP BY 1, 2, 3 ORDER BY press, assignee, review_method
"""


@st.cache_data(ttl=30, show_spinner="배정 현황을 조회하는 중입니다...")
def load_assignment_status(include_totals=False):
    with get_postgre_connect() as connection, connection.cursor() as cursor:
        connection.execute('SET TRANSACTION READ ONLY')
        connection.execute("SET LOCAL statement_timeout='20s'")
        query = ASSIGNMENT_STATUS_QUERY if include_totals else PENDING_ASSIGNMENT_QUERY
        return _fetch_dataframe(cursor, query)


def collect_review_data(connection, source_version=VISIBLE_SOURCE_VERSION):
    """호출자가 관리하는 동일 DB 스냅샷에서 기존 현황과 교차 검증 결과를 계산한다."""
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
              AND r.has_active_rule IS DISTINCT FROM FALSE
            UNION ALL
            SELECT h.press, h.doc_id, FALSE, BOOL_AND(h.review_status IS NOT DISTINCT FROM '완료'),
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
    latest_added_query = f"""
        SELECT DISTINCT ON (a.press, a.doc_id, a.sentence_id)
               a.press, a.doc_id, a.sentence_id, a.review_status
        FROM public.ner_human_review_add a
        WHERE {visible_version_sql('a.data_version')}
        ORDER BY a.press, a.doc_id, a.sentence_id, a.updated_at DESC NULLS LAST, a.data_version DESC
    """
    review_scope = f"""{DASHBOARD_SCOPE_CTES}, target_sentences AS (
        SELECT s.press, s.doc_id, s.sentence_id, s.review_method, s.review_status
        FROM review_sentences s LEFT JOIN rule_articles r USING (press, doc_id)
        WHERE s.review_method <> 'LLM검수' OR (r.final_result='error' AND s.human_error)
    ), latest_added_sentences AS ({latest_added_query})"""
    sample_query = """
        WITH original_doc_ids AS (
            SELECT doc_id, COUNT(*) AS original_sentences FROM public.ner_documents
            WHERE data_version='all_pass_ner_tagged_5' GROUP BY doc_id ORDER BY doc_id
        ), publisher_pairs AS MATERIALIZED (
            SELECT DISTINCT publisher, doc_id FROM public.ner_documents ORDER BY publisher, doc_id
        ), publisher_counts AS (
            SELECT doc_id, MIN(publisher) AS publisher, COUNT(*) AS publisher_count
            FROM publisher_pairs GROUP BY doc_id
        ), original_articles AS MATERIALIZED (
            SELECT p.publisher AS press, i.doc_id, i.original_sentences
            FROM original_doc_ids i JOIN publisher_counts p USING (doc_id)
            WHERE p.publisher_count=1
            UNION ALL
            SELECT pair.publisher, i.doc_id, actual.original_sentences FROM original_doc_ids i
            JOIN publisher_counts p USING (doc_id) JOIN publisher_pairs pair USING (doc_id)
            CROSS JOIN LATERAL (
                SELECT COUNT(*) AS original_sentences FROM public.ner_documents d WHERE d.data_version='all_pass_ner_tagged_5'
                  AND d.doc_id=i.doc_id AND d.publisher IS NOT DISTINCT FROM pair.publisher
            ) actual
            WHERE p.publisher_count>1 AND actual.original_sentences>0
        ), original_counts AS (
            SELECT press, COUNT(*) AS original_count, SUM(original_sentences)::bigint AS original_sentences
            FROM original_articles GROUP BY press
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
        ), automatic_sentences AS (
            SELECT press, doc_id, sentence_id, BOOL_AND(review_status IS NOT DISTINCT FROM '완료') AS completed
            FROM (
                SELECT press, doc_id, sentence_id, review_status FROM latest_added_sentences
                UNION ALL
                SELECT press, doc_id, sentence_id, review_status FROM review_sentences WHERE review_method = '일괄처리'
            ) AS automatic_rows GROUP BY press, doc_id, sentence_id
        ), automatic_articles AS (
            SELECT press, doc_id, COUNT(*) AS sentence_count, BOOL_AND(completed) AS completed
            FROM automatic_sentences GROUP BY press, doc_id
        ), dashboard_sentences AS (
            SELECT press, doc_id, sentence_id, BOOL_AND(review_status IS NOT DISTINCT FROM '완료') AS completed
            FROM (
                SELECT press, doc_id, sentence_id, review_status FROM target_sentences WHERE review_method <> '일괄처리'
                UNION ALL
                SELECT press, doc_id, sentence_id, review_status FROM latest_added_sentences
                WHERE review_status IS DISTINCT FROM '완료'
            ) rows GROUP BY press, doc_id, sentence_id
        ), dashboard_article_sentences AS (
            SELECT press, doc_id, COUNT(*) AS target_sentences,
                   COUNT(*) FILTER (WHERE completed) AS completed_sentences
            FROM dashboard_sentences GROUP BY press, doc_id
        ), observed_articles AS (
            SELECT press, doc_id FROM target_articles
            UNION SELECT press, doc_id FROM postprocessed_articles
        ), review_counts AS (
        SELECT o.press,
               COUNT(t.doc_id) AS target_count,
               COUNT(*) FILTER (WHERE t.completed) AS completed_count,
               COUNT(*) FILTER (WHERE t.doc_id IS NULL AND a.completed) AS postprocessed_count,
               COUNT(*) FILTER (WHERE t.doc_id IS NULL AND a.doc_id IS NOT NULL AND NOT a.completed) AS postprocess_incomplete_count,
               COUNT(*) FILTER (WHERE a.completed OR b.doc_id IS NOT NULL) AS automatic_count,
               COUNT(*) FILTER (WHERE a.doc_id IS NOT NULL AND NOT a.completed) AS automatic_pending_count,
               COALESCE(SUM(a.pending_sentences),0)::bigint AS automatic_pending_sentences,
               COUNT(*) FILTER (WHERE auto.completed) AS automatic_completed_count,
               COALESCE(SUM(auto.sentence_count) FILTER (WHERE auto.completed),0)::bigint AS automatic_completed_sentences,
               COUNT(n.doc_id) AS human_target_count,
               COUNT(*) FILTER (WHERE n.doc_id IS NOT NULL OR (a.doc_id IS NOT NULL AND NOT a.completed)) AS display_target_count,
               COUNT(*) FILTER (WHERE n.completed AND (a.doc_id IS NULL OR a.completed)) AS display_completed_count,
               COALESCE(SUM(auto.sentence_count) FILTER (WHERE a.completed OR b.doc_id IS NOT NULL),0)::bigint AS automatic_sentences,
               COALESCE(SUM(ds.target_sentences),0)::bigint AS target_sentences,
               COALESCE(SUM(ds.completed_sentences),0)::bigint AS completed_sentences
        FROM original_articles o JOIN observed_articles USING (press, doc_id)
        LEFT JOIN target_articles t USING (press, doc_id)
        LEFT JOIN postprocessed_articles a USING (press, doc_id)
        LEFT JOIN nonbatch_articles n USING (press, doc_id)
        LEFT JOIN batch_articles b USING (press, doc_id)
        LEFT JOIN automatic_articles auto USING (press, doc_id)
        LEFT JOIN dashboard_article_sentences ds USING (press, doc_id)
        GROUP BY o.press
        )
        SELECT o.press, o.original_count, COALESCE(r.target_count,0) AS target_count,
               COALESCE(r.completed_count,0) AS completed_count,
               o.original_count - COALESCE(r.target_count,0) AS sample_count,
               COALESCE(r.postprocessed_count,0) AS postprocessed_count,
               COALESCE(r.postprocess_incomplete_count,0) AS postprocess_incomplete_count,
               o.original_count - COALESCE(r.target_count,0) - COALESCE(r.postprocessed_count,0)
                   - COALESCE(r.postprocess_incomplete_count,0) AS unregistered_result_count,
               COALESCE(r.automatic_count,0) AS automatic_count,
               COALESCE(r.automatic_pending_count,0) AS automatic_pending_count,
               COALESCE(r.automatic_pending_sentences,0) AS automatic_pending_sentences,
               COALESCE(r.automatic_completed_count,0) AS automatic_completed_count,
               COALESCE(r.automatic_completed_sentences,0) AS automatic_completed_sentences,
               COALESCE(r.human_target_count,0) AS human_target_count,
               COALESCE(r.display_target_count,0) AS display_target_count,
               COALESCE(r.display_completed_count,0) AS display_completed_count,
               o.original_sentences, COALESCE(r.automatic_sentences,0) AS automatic_sentences,
               COALESCE(r.target_sentences,0) AS target_sentences,
               COALESCE(r.completed_sentences,0) AS completed_sentences
        FROM original_counts o LEFT JOIN review_counts r USING (press) ORDER BY o.press
    """
    original_review_query = f"""
        WITH {review_scope}, original_review_sentences AS (
            -- 리뷰데이터는 판정 대기열까지 원본 처리 현황에 포함한다.
            SELECT press, doc_id, sentence_id, BOOL_AND(review_status IS NOT DISTINCT FROM '완료') AS completed
            FROM (
                SELECT press, doc_id, sentence_id, review_status FROM target_sentences
                UNION ALL SELECT press, doc_id, sentence_id, review_status FROM latest_added_sentences
                UNION ALL SELECT press, doc_id, sentence_id, review_status
                FROM review_sentences WHERE %s AND review_method = 'LLM검수'
            ) rows GROUP BY press, doc_id, sentence_id ORDER BY doc_id, sentence_id
        ), original_review_articles AS (
            SELECT r.press, r.doc_id, COUNT(*) FILTER (WHERE r.completed) AS completed_sentences,
                   COUNT(*) FILTER (WHERE NOT r.completed) AS incomplete_sentences
            FROM original_review_sentences r
            JOIN public.ner_documents d ON d.data_version='all_pass_ner_tagged_5'
                AND d.doc_id=r.doc_id AND d.sentence_id=r.sentence_id AND d.publisher=r.press
            GROUP BY r.press, r.doc_id
        )
        SELECT press, COUNT(*) FILTER (WHERE incomplete_sentences=0) AS original_review_completed_count,
               COUNT(*) FILTER (WHERE incomplete_sentences>0) AS original_review_incomplete_count,
               SUM(completed_sentences)::bigint AS original_review_completed_sentences,
               SUM(incomplete_sentences)::bigint AS original_review_incomplete_sentences
        FROM original_review_articles GROUP BY press
    """

    #---------------------------------------------------------------------------------------------------------
    # 데이터 조회 - 동일 시점의 검수 현황 및 배정 결과
    #---------------------------------------------------------------------------------------------------------
    from functools import partial
    fetch = partial(_fetch_dataframe, source_version=source_version)
    with connection.cursor() as cursor:
        # 같은 문장·기사 판정을 두 현황에서 재사용한다.
        combined = fetch(cursor, f"""WITH {review_scope}, target_articles AS (
                SELECT press,doc_id,BOOL_AND(review_status IS NOT DISTINCT FROM '완료') AS completed
                FROM target_sentences GROUP BY press,doc_id
            ), method_stats AS ({METHOD_STATS}), sample_stats AS ({sample_query})
            SELECT 'methods' AS kind,to_jsonb(m) AS value FROM method_stats m
            UNION ALL
            SELECT 'sample',to_jsonb(s) FROM sample_stats s
        """, (None, None, None))
        rows = combined.itertuples(index=False, name=None)
        grouped = {'methods': [], 'sample': []}
        for kind, value in rows:
            grouped[kind].append(value)
        method_details = pd.DataFrame(grouped['methods'], columns=[
            'press','review_method','rule_count','rule_error_count','rule_normal_count',
            'assigned_count','target_count','completed_count','error_sentences',
            'assigned_sentences','target_sentences','completed_sentences','rule_sentences',
        ])
        methods = method_details.iloc[:, :9].copy()
        sample_summary = pd.DataFrame(grouped['sample'], columns=[
            'press','original_count','target_count','completed_count','sample_count',
            'postprocessed_count','postprocess_incomplete_count','unregistered_result_count',
            'automatic_count','automatic_pending_count','automatic_pending_sentences',
            'automatic_completed_count','automatic_completed_sentences',
            'human_target_count','display_target_count','display_completed_count',
            'original_sentences', 'automatic_sentences', 'target_sentences', 'completed_sentences',
        ])
        sentence_columns = ['original_sentences', 'automatic_sentences', 'target_sentences', 'completed_sentences']
        sentence_summary = sample_summary.set_index('press')[sentence_columns]
        sample_summary = sample_summary.drop(columns=sentence_columns)
        original_review = fetch(cursor, original_review_query, (None, None, None, source_version == 'review_ner_tagged_1'))
        sentence_summary = sentence_summary.join(original_review.set_index('press'))[DASHBOARD_SENTENCE_COLUMNS]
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
    for column in ("automatic_count", "automatic_pending_count", "automatic_pending_sentences",
                   "automatic_completed_count", "automatic_completed_sentences", "human_target_count"):
        dashboard_summary[column] = display_counts[column]
    dashboard_summary["target_count"] = display_counts["display_target_count"]
    dashboard_summary["completed_count"] = display_counts["display_completed_count"]
    dashboard_summary = dashboard_summary.join(sentence_summary)
    dashboard_summary = dashboard_summary.fillna(0).astype("int64")
    dashboard_summary["incomplete_count"] = dashboard_summary["target_count"] - dashboard_summary["completed_count"]
    if not (
        (dashboard_summary["completed_count"] <= dashboard_summary["target_count"])
        & (dashboard_summary["target_count"] <= dashboard_summary["original_count"])
        & (dashboard_summary["automatic_pending_count"] <= dashboard_summary["target_count"])
    ).all():
        raise ValueError("표시용 검수대상·완료·자동수정 미완료 기사 수가 올바르지 않습니다.")
    return {
        "summary": summary.sort_index().reset_index(), "methods": methods, "method_details": method_details,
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
