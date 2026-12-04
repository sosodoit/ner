# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 화면 원본 선택 및 관리자 조회 권한
# * 작성일: 2026-12-04
# * 설명: 선택 원본 확인, 리뷰 조회 전용 및 메뉴 접근 제한
# ***************************************************
import streamlit as st
from src.config.source_versions import SOURCE_LABELS, VISIBLE_SOURCE_VERSION
from src.ner_review_app.modules.reviewer_auth import get_authenticated_reviewer, is_review_admin

def require_source_access(source):
    if source not in SOURCE_LABELS:
        raise ValueError('지원하지 않는 원본 버전입니다.')
    if source != VISIBLE_SOURCE_VERSION and not is_review_admin(get_authenticated_reviewer()):
        raise PermissionError('리뷰데이터1차는 관리자만 조회할 수 있습니다.')
    return source

def selected_source():
    return require_source_access(st.session_state.get('active_source_version', VISIBLE_SOURCE_VERSION))

def source_changed():
    for key in list(st.session_state):
        if key.startswith(('unassigned_', 'article_edit_', 'dashboard_')):
            del st.session_state[key]

def render_source_selector():
    admin=is_review_admin(get_authenticated_reviewer())
    options=list(SOURCE_LABELS) if admin else [VISIBLE_SOURCE_VERSION]
    if st.session_state.get('active_source_version') not in options:
        st.session_state['active_source_version']=VISIBLE_SOURCE_VERSION
    return st.sidebar.selectbox('데이터 버전',options,format_func=SOURCE_LABELS.get,
                               key='active_source_version',disabled=not admin,on_change=source_changed)
