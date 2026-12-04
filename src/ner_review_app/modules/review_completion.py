# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 검수 기사 완료 및 다음 기사 선택
# * 작성일: 2026-12-02
# * 설명: 표시 필터와 별개인 DB 완료 판정 및 갱신된 목록의 선택 복원
# ***************************************************
import streamlit as st
from src.ner_review_app.modules.postgredb import get_postgre_connect
from src.ner_review_app.modules.review_targets import HUMAN_REVIEW_METHOD, REVIEW_SCOPE_CTES
from src.ner_review_app.modules.auto_validation import VALIDATION_CTE


def review_article_complete(press, doc_id, reviewer, method):
    source = 'human_review_sentences' if method == HUMAN_REVIEW_METHOD else 'review_sentences'
    condition = 'TRUE' if method == HUMAN_REVIEW_METHOD else 'review_method = %s'
    params = [press, None, doc_id, reviewer]
    if method != HUMAN_REVIEW_METHOD:
        params.append(method)
    with get_postgre_connect() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        row = conn.execute(f'''WITH {REVIEW_SCOPE_CTES}
            SELECT COUNT(*) > 0 AND BOOL_AND(review_status IS NOT DISTINCT FROM '완료') AS completed
            FROM {source} WHERE %s IN (assignee, '김소희', '김주영') AND {condition}
        ''', params).fetchone()
    return bool(row['completed'])


def validation_article_complete(press, doc_id, reviewer, storage):
    with get_postgre_connect() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        row = conn.execute(VALIDATION_CTE + '''
            SELECT COUNT(*) > 0 AND BOOL_AND(review_status IS NOT DISTINCT FROM '완료') AS completed
            FROM validation WHERE press=%s AND doc_id=%s AND (%s::text IS NULL OR storage=%s)
        ''', [reviewer, reviewer, press, doc_id, storage, storage]).fetchone()
    return bool(row['completed'])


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
