# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 전체 룰 검출 조회
# * 작성일: 2026-12-04
# * 설명: 기사 단위 읽기 전용 조회 및 개체별 검출 표시
# ***************************************************
import streamlit as st

from .postgredb import get_postgre_connect


def collect_rule_detections(rows):
    """서로 다른 개체의 같은 룰도 각각 보존."""
    result = []
    seen = set()
    for row in rows:
        for rule, value in row.items():
            if not rule.startswith("EXT_") or rule.endswith("_PATTERN") or value is not True:
                continue
            key = (row.get("entity_id"), rule, row.get(rule + "_PATTERN"))
            if key in seen:
                continue
            seen.add(key)
            result.append(dict(entity_id=row.get("entity_id"),
                               target=row.get("entity_tagging") or "문장 전체",
                               rule_id=rule, pattern=row.get(rule + "_PATTERN")))
    return result


@st.cache_data(ttl=60, max_entries=64, show_spinner=False)
def load_article_rule_details(data_version, doc_id):
    with get_postgre_connect() as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        rows = connection.execute("""
            SELECT sentence_id, to_jsonb(r) AS details FROM public.ner_rule_results_3 r
            WHERE data_version = %s AND doc_id = %s
            ORDER BY sentence_id, entity_id
        """, (data_version, doc_id)).fetchall()
    grouped = {}
    for row in rows:
        grouped.setdefault(row["sentence_id"], []).append(row["details"])
    return {sid: collect_rule_detections(items) for sid, items in grouped.items()}


def render_rule_detections(detections):
    if not detections:
        st.caption("유효한 룰 검출 결과 없음")
    for item in detections:
        st.caption(f"{item['target']} · {item['rule_id']}")
        if item["pattern"]:
            st.text(item["pattern"])
