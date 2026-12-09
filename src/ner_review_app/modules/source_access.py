# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 화면 원본 선택 및 리뷰 공개 권한
# * 작성일: 2026-12-09
# * 설명: 선택 원본 확인, 리뷰 조회 전용 및 메뉴 접근 제한
# ***************************************************
import streamlit as st
from src.config.source_versions import (SOURCE_LABELS, VISIBLE_SOURCE_VERSION, original_source_versions,
    selected_source_versions, DERIVED_SOURCE_VERSIONS, visible_version_sql as configured_version_sql)
from src.ner_review_app.modules.reviewer_auth import get_authenticated_reviewer

# 전체 공개 전 리뷰데이터 조회 허용 계정
REVIEW_DATA_REVIEWERS = ('김소희',)

def require_source_access(source):
    if source not in SOURCE_LABELS and source not in original_source_versions():
        raise ValueError('지원하지 않는 원본 버전입니다.')
    if source != VISIBLE_SOURCE_VERSION and get_authenticated_reviewer() not in REVIEW_DATA_REVIEWERS:
        raise PermissionError('리뷰데이터는 전체 공개 전까지 김소희만 조회할 수 있습니다.')
    return source

def selected_source():
    return require_source_access(st.session_state.get('active_source_version', VISIBLE_SOURCE_VERSION))


def selected_review_versions(press=None):
    sources = selected_source_versions(selected_source())
    return [*sources, *(version for version, source in DERIVED_SOURCE_VERSIONS.items()
                       if source in sources and (press is None or version.rsplit('_', 1)[-1] == press))]


def selected_version_sql(column):
    values = ','.join("'" + version.replace("'", "''") + "'" for version in selected_review_versions())
    return f'{column} IN ({values})'


def selected_original_sql(column):
    values = ','.join("'" + version.replace("'", "''") + "'" for version in selected_source_versions(selected_source()))
    return f'{column} IN ({values})'


def scope_selected_review_sql(query):
    """공통 읽기 쿼리의 기본 범위를 현재 선택한 원본·실행 버전으로 전환."""
    import re
    for column in set(re.findall(r'CASE WHEN ([a-zA-Z_][a-zA-Z_0-9.]*) IN', query)):
        query = query.replace(configured_version_sql(column), selected_version_sql(column))
    return re.sub(r"([a-zA-Z_][a-zA-Z_0-9.]*data_version)\s*=\s*'all_pass_ner_tagged_5'",
                  lambda match: selected_original_sql(match[1]), query)


def require_review_write(version, reviewer):
    from src.config.source_versions import source_version
    source = source_version(version)
    if source != VISIBLE_SOURCE_VERSION:
        require_source_access(source)
        if reviewer != get_authenticated_reviewer() or reviewer not in REVIEW_DATA_REVIEWERS:
            raise PermissionError('리뷰데이터 수정 권한이 없습니다.')

def source_changed():
    for key in list(st.session_state):
        if key == 'validation_quality_mode':
            continue
        if key.startswith(('unassigned_', 'article_edit_', 'dashboard_', 'catalog_', 'entity_catalog_',
                           'validation_', 'review_', 'martial_', 'rule_')) or key == 'article_list_states':
            del st.session_state[key]

def render_source_selector(reviewer):
    review_access = reviewer in REVIEW_DATA_REVIEWERS
    options=list(SOURCE_LABELS) if review_access else [VISIBLE_SOURCE_VERSION]
    if review_access and not st.session_state.get('source_selector_had_review_access', False):
        st.session_state['active_source_version'] = VISIBLE_SOURCE_VERSION
        source_changed()
    st.session_state['source_selector_had_review_access'] = review_access
    if st.session_state.get('active_source_version') not in options:
        st.session_state['active_source_version']= VISIBLE_SOURCE_VERSION
        source_changed()
    return st.sidebar.selectbox('데이터 버전',options,format_func=SOURCE_LABELS.get, key='active_source_version',disabled=not review_access,on_change=source_changed)
