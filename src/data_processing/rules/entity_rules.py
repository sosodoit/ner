# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 개체명 단위 룰
# * 작성일: 2026-11-06
# * 설명: 개체명 데이터에 개체명 단위 룰을 적용
# ***************************************************
import re
import numpy as np
import pandas as pd


def _matching_evidence(forms, unique_forms, targets, pattern, pattern_cache):
    """청크 안에서 정규식에 일치한 문장과 개체 근거를 재사용합니다."""
    if pattern not in pattern_cache:
        regex = re.compile(pattern)
        pattern_cache[pattern] = {
            form: matches
            for form in unique_forms
            if (matches := [match.group(0) for match in regex.finditer(form)])
        }

    matches_by_form = pattern_cache[pattern]
    return [
        ", ".join(match for match in matches_by_form.get(form, ()) if target in match) if target else ""
        for form, target in zip(forms, targets)
    ]


# 과거 오류 이력의 빈도가 높았던 개체명
def ext_e001(output_data, error_data):
    error_pairs = pd.MultiIndex.from_frame(error_data[["entity_name_no_space", "entity_type"]].drop_duplicates())
    output_pairs = pd.MultiIndex.from_frame(output_data[["entity_name_no_space", "entity_type"]])
    output_data["EXT_E001"] = np.where(output_pairs.isin(error_pairs), True, False)
    return output_data

# 다중 태깅, 고빈도 출현 개체명
def ext_e002(output_data):
    output_data["고빈도여부"] = output_data["freq_quartile"].eq("Q4")
    tag_count = output_data.groupby("entity_name_no_space")["entity_type"].transform("nunique")
    output_data["다중태그여부"] = tag_count.ge(2)
    output_data["EXT_E002"] = output_data["고빈도여부"] & output_data["다중태그여부"]
    return output_data

# <개체명: 태그> 중 오태깅 사전에 등록된 개체명
def ext_e003(output_data, mistag_data):
    forms = output_data["form"].fillna("").tolist()
    unique_forms = set(forms)
    entity_names = output_data["entity_name"].fillna("").astype(str).tolist()
    pattern_cache = {}

    for rule in mistag_data.itertuples(index=False):
        result_col = f"{rule.rule_id}_{rule.sub_rule_id}"
        evidence = _matching_evidence(forms, unique_forms, entity_names, str(rule.pattern).strip(), pattern_cache)
        output_data[result_col] = list(map(bool, evidence))
        output_data[f"{result_col}_PATTERN"] = evidence

    return output_data

# <개체명: DT> 중 구조적 오류가 의심되는 개체명
def ext_e004(output_data, tag_data):
    tag_data_ = tag_data[tag_data["rule_id"].eq("EXT_E004")]
    forms = output_data["form"].fillna("").tolist()
    unique_forms = set(forms)
    entity_taggings = output_data["entity_tagging"].fillna("").astype(str).tolist()
    pattern_cache = {}

    for rule in tag_data_.itertuples(index=False):
        result_col = f"{rule.rule_id}_{rule.sub_rule_id}"
        evidence = _matching_evidence(forms, unique_forms, entity_taggings, str(rule.pattern).strip(), pattern_cache)
        output_data[result_col] = list(map(bool, evidence))
        output_data[f"{result_col}_PATTERN"] = evidence

    return output_data

# <개체명: EV> 중 DT 표현이 포함된 개체명
def ext_e005(output_data, tag_data):
    tag_data_ = tag_data[tag_data["rule_id"].eq("EXT_E005")]
    ev_mask = output_data["entity_type"].eq("EV")

    entity_names = output_data.loc[ev_mask, "entity_name"].fillna("").astype(str)

    for rule in tag_data_.itertuples(index=False):
        rule_id = rule.rule_id
        sub_rule_id = rule.sub_rule_id
        result_col = f"{rule_id}_{sub_rule_id}"
        pattern_col = f"{result_col}_PATTERN"

        regex = re.compile(str(rule.pattern).strip())
        pattern_search = entity_names.map(regex.findall)

        output_data[result_col] = False
        output_data[pattern_col] = ""

        if not ev_mask.any():
            continue

        output_data.loc[ev_mask, result_col] = pattern_search.map(bool).to_numpy(dtype=bool)
        output_data.loc[ev_mask, pattern_col] = pattern_search.map(", ".join).to_numpy(dtype=object)

    return output_data

# <개체명: EV> 뒤에 이어지는 EV 표현 탐지
def ext_e006(output_data, tag_data):
    tag_data_ = tag_data[tag_data["rule_id"].eq("EXT_E006")]
    ev_mask = output_data["entity_type"].eq("EV")
    forms = output_data.loc[ev_mask, "form"].fillna("").astype(str).tolist()
    unique_forms = set(forms)
    entity_taggings = output_data.loc[ev_mask, "entity_tagging"].fillna("").astype(str).tolist()
    pattern_cache = {}

    for rule in tag_data_.itertuples(index=False):
        result_col = f"{rule.rule_id}_{rule.sub_rule_id}"
        pattern_col = f"{result_col}_PATTERN"
        evidence = _matching_evidence(forms, unique_forms, entity_taggings, str(rule.pattern).strip(), pattern_cache)
        output_data[result_col] = [False] * len(output_data)
        output_data[pattern_col] = [""] * len(output_data)
        if forms:
            output_data.loc[ev_mask, result_col] = list(map(bool, evidence))
            output_data.loc[ev_mask, pattern_col] = evidence

    return output_data
