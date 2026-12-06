# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 전체 룰 검출 조회
# * 작성일: 2026-12-04
# * 설명: 개체별 룰 검출 집계와 표시
# ***************************************************
import streamlit as st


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


def render_rule_detections(detections):
    if not detections:
        st.caption("유효한 룰 검출 결과 없음")
    for item in detections:
        st.caption(f"{item['target']} · {item['rule_id']}")
        if item["pattern"]:
            st.text(item["pattern"])
