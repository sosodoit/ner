# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 샘플 추가검수 조회 및 저장
# * 작성일: 2026-11-30
# * 설명: 추가 검수의 버전별 작업 목록과 문장별 검수 결과 저장
# ***************************************************
import streamlit as st

from src.ner_review_app.modules.postgredb import get_postgre_connect
from src.ner_review_app.modules.review_rows import invalidate_review_rows
from src.ner_review_app.modules.review_statistics import load_review_data


@st.cache_data(ttl=30, show_spinner=False)
def load_added_review_scopes():
    """수정 여부·담당자·원본 기사 존재 여부와 무관하게 모든 추가검수 범위 조회."""
    with get_postgre_connect() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        return conn.execute("""
            SELECT press, data_version, COUNT(*) AS sentence_count,
                   COUNT(*) FILTER (WHERE review_status IS DISTINCT FROM '완료') AS pending_count
            FROM public.ner_human_review_add
            GROUP BY press, data_version ORDER BY press, data_version DESC
        """).fetchall()


def load_added_review_articles(press, version, status, search, after="", retained_doc_id=None):
    conditions = ["press = %s"]
    params = [press]
    if version is not None:
        conditions.append("data_version = %s")
        params.append(version)
    having = []
    if search:
        having.append("BOOL_OR(doc_id ILIKE %s OR sentence_id ILIKE %s)")
        params.extend([f"%{search}%"] * 2)
    if status != "전체":
        status_condition = "review_status = '완료'" if status == "완료" else "review_status IS DISTINCT FROM '완료'"
        having.append(f"(BOOL_OR({status_condition}) OR doc_id = %s)")
        params.append(retained_doc_id)
    params.extend([after, 11])
    with get_postgre_connect() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        rows = conn.execute(f"""
            SELECT doc_id, COUNT(*) AS sentence_count,
                   COUNT(*) FILTER (WHERE review_status IS DISTINCT FROM '완료') AS pending_count
            FROM public.ner_human_review_add
            WHERE {' AND '.join(conditions)}
            GROUP BY doc_id HAVING ({' AND '.join(having) or 'TRUE'}) AND doc_id > %s
            ORDER BY doc_id LIMIT %s
        """, params).fetchall()
    return rows[:10], len(rows) > 10


def load_added_review_sentences(press, doc_id, version=None):
    params = [press, doc_id]
    version_condition = ""
    if version is not None:
        version_condition = "AND data_version = %s"
        params.append(version)
    with get_postgre_connect() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        return conn.execute(f"""
            SELECT *, xmin::text AS row_version, change_log -> -1 AS last_change
            FROM public.ner_human_review_add
            WHERE press = %s AND doc_id = %s {version_condition}
            ORDER BY data_version DESC, sentence_id
        """, params).fetchall()


def save_added_review(row, modified_form, status, reviewer):
    """조회 시점의 행만 갱신하여 다른 담당자·자동처리의 변경 덮어쓰기 방지."""
    if status not in ("완료", "미완료"):
        raise ValueError("검수 상태를 확인하세요.")
    if not reviewer or not isinstance(modified_form, str):
        raise ValueError("담당자와 수정문을 확인하세요.")
    with get_postgre_connect() as conn:
        saved = conn.execute("""
            UPDATE public.ner_human_review_add
            SET modified_form = %s, review_status = %s,
                is_modified = (%s IS DISTINCT FROM COALESCE(original_form, '')),
                assignee = %s,
                updated_at = CASE WHEN %s = '완료' THEN CURRENT_TIMESTAMP ELSE NULL END
            WHERE data_version = %s AND press = %s AND doc_id = %s AND sentence_id = %s
              AND xmin::text = %s
            RETURNING xmin::text AS row_version
        """, (modified_form, status, modified_form, reviewer, status, row["data_version"],
              row["press"], row["doc_id"], row["sentence_id"], row["row_version"])).fetchone()
        if saved is None:
            raise ValueError("다른 작업에서 이 문장이 변경되었습니다. 기사를 다시 불러온 뒤 확인하세요.")
    load_added_review_scopes.clear()
    load_review_data.clear()
    for assignee in {row.get("assignee"), reviewer}:
        invalidate_review_rows(row["press"], assignee, [row["doc_id"]])
    return saved["row_version"]
