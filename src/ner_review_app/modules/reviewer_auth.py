# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 검수 담당자 공통 인증
# * 작성일: 2026-11-30
# * 설명: 검수 화면의 담당자 로그인과 인증 상태 공유
# ***************************************************
import os
import hmac
import hashlib
from pathlib import Path
import streamlit as st
from dotenv import load_dotenv


load_dotenv(Path(__file__).resolve().parents[3] / '.env')


REVIEWER_CREDENTIAL_ENV_PREFIX = "NER_REVIEWER_"
REVIEWER_QUERY_PARAM = "reviewer"
REVIEWER_TOKEN_QUERY_PARAM = "reviewer_token"
SAMPLE_REVIEWER = "김소희"
ALL_REVIEWERS = '__all_reviewers__'
REVIEW_ADMINS = ("김소희", "김주영", "정유민")


def is_review_admin(reviewer):
    return reviewer in REVIEW_ADMINS


def get_reviewer_credentials():
    credentials = {}
    for index in range(1, 5):
        name = os.getenv(f"{REVIEWER_CREDENTIAL_ENV_PREFIX}{index}_NAME")
        password = os.getenv(f"{REVIEWER_CREDENTIAL_ENV_PREFIX}{index}_PASSWORD")
        if name and password:
            credentials[name] = password
    return credentials


def get_authenticated_reviewer():
    """로그인 화면을 표시하지 않고 기존 세션 또는 서명된 URL의 담당자 확인."""
    credentials = get_reviewer_credentials()
    authenticated_assignee = st.session_state.get("authenticated_assignee")
    if authenticated_assignee in credentials:
        return authenticated_assignee

    query_assignee = st.query_params.get(REVIEWER_QUERY_PARAM)
    query_token = st.query_params.get(REVIEWER_TOKEN_QUERY_PARAM)
    if query_assignee in credentials and query_token:
        expected_token = hmac.new(
            credentials[query_assignee].encode("utf-8"),
            query_assignee.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        if hmac.compare_digest(query_token, expected_token):
            st.session_state.authenticated_assignee = query_assignee
            return query_assignee
    return None


def authenticate_reviewer():
    authenticated_assignee = get_authenticated_reviewer()
    if authenticated_assignee:
        return authenticated_assignee
    credentials = get_reviewer_credentials()

    st.info("NER 검수 담당자 인증")
    if not credentials:
        st.error("검수 담당자 계정이 설정되지 않았습니다.")
        st.stop()

    with st.form("reviewer_login"):
        assignee = st.selectbox("담당자", sorted(credentials))
        password = st.text_input("비밀번호", type="password")
        submitted = st.form_submit_button("검수 화면 입장", type="primary")

    if submitted:
        if credentials.get(assignee) == password:
            st.session_state.authenticated_assignee = assignee
            st.query_params[REVIEWER_QUERY_PARAM] = assignee
            st.query_params[REVIEWER_TOKEN_QUERY_PARAM] = hmac.new(
                password.encode("utf-8"),
                assignee.encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()
            st.rerun()
        st.error("담당자 또는 비밀번호가 올바르지 않습니다.")

    st.stop()

