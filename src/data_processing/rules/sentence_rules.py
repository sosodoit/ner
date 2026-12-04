# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 문장 단위 룰
# * 작성일: 2026-12-02
# * 설명: 문장 데이터에 문장 단위 룰을 적용
# ***************************************************

import re

from src.data_processing.prepare.tagged_text import ENTITY_TAG_PATTERN, normalize_review_tags

# 계엄이 포함된 문장
def ext_s001(output_data):
    forms = output_data["form"].fillna("").astype(str)
    output_data["EXT_S001"] = forms.str.contains("계엄", na=False)
    return output_data

# 태깅된 개체명이 없는 문장 추출
def ext_s002(output_data, *, complete_titles=False):
    forms = output_data["form"].fillna("").astype(str)
    forms = forms.map(lambda form: normalize_review_tags(form) if "REVIEW_" in form else form)
    pattern = re.compile(ENTITY_TAG_PATTERN)
    output_data["EXT_S002"] = ~forms.map(lambda form: bool(pattern.search(form)))
    return output_data

# <개체명: DT>이 연속해서 존재하는 문장
def ext_s003(output_data, *, complete_titles=False):
    pattern = re.compile(ENTITY_TAG_PATTERN)
    forms = output_data["form"].fillna("").astype(str)
    forms = forms.map(lambda form: normalize_review_tags(form) if "REVIEW_" in form else form)
    def adjacent_dates(form):
        entities = list(pattern.finditer(form))
        return any(left[2] == right[2] == "DT" and not form[left.end():right.start()].strip()
                   for left, right in zip(entities, entities[1:]))
    output_data["EXT_S003"] = forms.map(adjacent_dates)
    return output_data
