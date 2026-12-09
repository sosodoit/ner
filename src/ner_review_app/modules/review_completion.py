# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 검수 기사 완료 및 다음 기사 선택
# * 작성일: 2026-12-02
# * 설명: 표시 필터와 별개인 DB 완료 판정 및 갱신된 목록의 선택 복원
# ***************************************************
import streamlit as st
from src.ner_review_app.modules.postgredb import get_postgre_connect
from src.ner_review_app.modules.review_targets import HUMAN_REVIEW_METHOD, REVIEW_SCOPE_CTES
from src.ner_review_app.modules.review_targets import METHOD_SCOPE_CTES, METHOD_TARGET_ROWS_CTE
from src.ner_review_app.modules.auto_validation import validation_source
from src.ner_review_app.modules.automatic_review_scope import automatic_status_ctes
from src.ner_review_app.modules.reviewer_auth import ALL_REVIEWERS
from src.ner_review_app.modules.source_access import scope_selected_review_sql, selected_review_versions
from src.config.source_versions import source_version


def review_article_complete(press, doc_id, reviewer, method, version=None):
    owner = None if reviewer == '김소희' else reviewer
    versions = None
    if version:
        versions = [v for v in selected_review_versions(press) if source_version(v)==source_version(version)]
    scope = scope_selected_review_sql(METHOD_SCOPE_CTES) if version else METHOD_SCOPE_CTES
    targets = scope_selected_review_sql(METHOD_TARGET_ROWS_CTE) if version else METHOD_TARGET_ROWS_CTE
    params = [press, versions, doc_id, owner, owner, method]
    with get_postgre_connect() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        row = conn.execute(f'''WITH {scope}, {targets}
            SELECT COUNT(*) > 0 AND BOOL_AND(review_status IS NOT DISTINCT FROM '완료') AS completed
            FROM method_target_rows WHERE (%s::text IS NULL OR assignee=%s) AND review_method = %s
        ''', params).fetchone()
    return bool(row['completed'])


def validation_article_complete(press, doc_id, reviewer, storage):
    query, params = validation_source(ALL_REVIEWERS if reviewer == '김소희' else reviewer)
    with get_postgre_connect() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        row = conn.execute(query + f''', selected_validation AS (
            SELECT * FROM validation WHERE press=%s AND doc_id=%s AND (%s::text IS NULL OR storage=%s)
        ), {automatic_status_ctes('selected_validation')}
            SELECT completed FROM automatic_articles
        ''', [*params, press, doc_id, storage, storage]).fetchone()
    return bool(row and row['completed'])


def select_after_completion(article_ids, position, page, key):
    """사라진 완료 기사의 다음 자리를 새 목록에서 선택한다. 빈 페이지에서는 다음 조회까지 보류."""
    completed = position.get('completed_doc_id')
    if not completed or not article_ids:
        return
    selected = position.get('selections', {}).get(page, {})
    index = min(selected.get('index', 0), len(article_ids) - 1)
    next_id = article_ids[index]
    st.session_state[key] = next_id
    position.update(active_doc_id=next_id, active_page=page)
    position.setdefault('selections', {})[page] = {'doc_id': next_id, 'index': index}
    position.pop('completed_doc_id', None)
    position.pop('retained_doc_id', None)
