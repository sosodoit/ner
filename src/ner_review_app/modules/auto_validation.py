# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 자동수정검증 조회 및 저장
# * 작성일: 2026-12-01
# * 설명: 저장 출처를 유지한 일괄처리·추가검수 통합 조회
# ***************************************************
from src.config.source_versions import VISIBLE_SOURCE_VERSION, visible_review_versions
import streamlit as st
from src.ner_review_app.modules.review_lookup import article_list, press_versions, id_bounds
from src.ner_review_app.modules.reviewer_auth import ALL_REVIEWERS
from src.ner_review_app.modules.automatic_review_scope import automatic_status_ctes, automatic_lookup_ctes
from src.ner_review_app.modules.postgredb import get_postgre_connect
from src.ner_review_app.modules.review_rows import invalidate_review_rows
from src.ner_review_app.modules.review_statistics import load_review_data
from src.ner_review_app.modules.review_snapshot import snapshot_expression, save_human_review
from src.ner_review_app.modules.article_reviews import load_article_view


VALIDATION_VERSIONS = [VISIBLE_SOURCE_VERSION, *visible_review_versions()]


def validation_source(reviewer, press=None, doc_id=None, details=True, search=""):
    rows, params = automatic_lookup_ctes(press, doc_id, details, id_bounds(search))
    owner = None if reviewer in (None, ALL_REVIEWERS) else reviewer
    return ('WITH ' + rows + ''', validation AS (
        SELECT * FROM automatic_review_rows WHERE (%s::text IS NULL OR assignee=%s)
    )''', [*params, owner, owner])


@st.cache_data(ttl=60, show_spinner=False)
def load_completed_validation_scopes():
    query, params = validation_source(None)
    with get_postgre_connect() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        conn.execute("SET LOCAL statement_timeout='30s'")
        return conn.execute(query + '''SELECT DISTINCT press,data_version,storage FROM validation
            WHERE review_status='완료' ORDER BY press,data_version DESC''', params,prepare=False).fetchall()


def load_validation_scopes(reviewer):
    if reviewer is None:
        return load_completed_validation_scopes()
    query, params = validation_source(reviewer, details=False)
    with get_postgre_connect() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        conn.execute("SET LOCAL statement_timeout='30s'")
        return conn.execute(query + '''SELECT DISTINCT press,data_version,storage FROM validation
            ORDER BY press,data_version DESC''', params,prepare=False).fetchall()


def load_validation_presses(reviewer):
    """선택 메뉴에는 언론사별 유효 대상의 존재만 확인한다."""
    if reviewer is None:
        return [{'press': press} for press in sorted({r['press'] for r in load_completed_validation_scopes()})]
    owner = None if reviewer == ALL_REVIEWERS else reviewer
    query = '''WITH candidates AS NOT MATERIALIZED (
        SELECT 'batch'::text AS storage,h.data_version,h.press,h.doc_id,h.sentence_id,
               h.assignee,h.updated_at,h.xmin::text AS row_version
        FROM public.ner_human_review h
        WHERE h.data_version=ANY(%s) AND h.review_method='일괄처리'
        UNION ALL
        SELECT 'add'::text,a.data_version,a.press,a.doc_id,a.sentence_id,
               a.assignee,a.updated_at,a.xmin::text
        FROM public.ner_human_review_add a WHERE a.data_version=ANY(%s)
    ), presses AS (
        SELECT unnest(%s::text[]) AS press
    )
    SELECT p.press FROM presses p CROSS JOIN LATERAL (
        SELECT 1 FROM candidates c WHERE c.press=p.press
          AND (%s::text IS NULL OR c.assignee=%s)
          AND EXISTS (SELECT 1 FROM public.ner_documents n
              WHERE n.data_version='all_pass_ner_tagged_5' AND n.publisher=c.press
                AND n.doc_id=c.doc_id AND n.sentence_id=c.sentence_id)
          AND (%s::text IS NULL OR (
              SELECT latest.assignee FROM candidates latest
              WHERE latest.press=c.press AND latest.doc_id=c.doc_id
                AND latest.sentence_id=c.sentence_id AND latest.storage=c.storage
              ORDER BY latest.updated_at DESC NULLS LAST,latest.data_version DESC,latest.row_version DESC
              LIMIT 1
          )=%s)
        LIMIT 1
    ) valid ORDER BY p.press'''
    with get_postgre_connect() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        conn.execute("SET LOCAL statement_timeout='30s'")
        return article_list(conn,query,[VALIDATION_VERSIONS,VALIDATION_VERSIONS,list(press_versions(VALIDATION_VERSIONS,True)),owner,owner,owner,owner])


def load_validation_articles(reviewer, press, version, storage, status, search, after='', retained=None):
    if reviewer is None:
        status, retained = '완료', None
    query, params = validation_source(reviewer, press, details=False,search=search)
    params.extend([press, version, version, storage, storage, search, f'%{search}%', f'%{search}%',
                   press, f'%{search}%', status, status, after])
    with get_postgre_connect() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        conn.execute("SET LOCAL statement_timeout='30s'")
        rows = article_list(conn,query + f''', selected_validation AS (
            SELECT press,doc_id,sentence_id,review_status
            FROM validation
            WHERE press = %s AND (%s::text IS NULL OR data_version = %s)
              AND (%s::text IS NULL OR storage = %s)
        ), {automatic_status_ctes('selected_validation')}, matching_articles AS (
            SELECT * FROM automatic_articles a
            WHERE (%s = '' OR a.doc_id ILIKE %s
                    OR a.doc_id IN (SELECT v.doc_id FROM selected_validation v WHERE v.sentence_id ILIKE %s)
                    OR EXISTS (SELECT 1 FROM (SELECT * FROM public.ner_documents WHERE data_version='all_pass_ner_tagged_5') n
                        WHERE n.publisher=%s AND n.doc_id=a.doc_id AND n.sentence_id ILIKE %s OFFSET 0))
               AND (%s = '전체' OR a.completed = (%s = '완료'))
        ), counted_articles AS (
            SELECT *, COUNT(*) OVER () AS article_count FROM matching_articles
        )
            SELECT * FROM counted_articles WHERE doc_id > %s
            ORDER BY doc_id LIMIT 11
        ''', params)
    return rows[:10], len(rows) > 10


def load_validation_sentences(reviewer, press, doc_id, version, storage, sentence_id=None):
    query, params = validation_source(reviewer, press, doc_id)
    params.extend([press, doc_id, version, version, storage, storage, sentence_id, sentence_id])
    completed_article = ''
    if reviewer is None:
        completed_article = '''AND NOT EXISTS (
            SELECT 1 FROM validation pending WHERE pending.press=v.press AND pending.doc_id=v.doc_id
              AND (%s::text IS NULL OR pending.data_version=%s) AND (%s::text IS NULL OR pending.storage=%s)
              AND pending.review_status IS DISTINCT FROM '완료')'''
        params.extend([version, version, storage, storage])
    with get_postgre_connect() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        conn.execute("SET LOCAL statement_timeout='30s'")
        snapshot_sql = snapshot_expression('v.press','v.doc_id','v.sentence_id')
        return conn.execute(query + f'''
            SELECT v.*, {snapshot_sql} AS review_snapshot, v.change_log -> -1 AS last_change,
                   EXISTS (SELECT 1 FROM (SELECT * FROM public.ner_documents WHERE data_version='all_pass_ner_tagged_5') n
                       WHERE n.publisher=v.press AND n.doc_id=v.doc_id AND n.sentence_id=v.sentence_id
                         AND n.data_version=v.data_version AND n.form=v.original_form) AS is_source_version,
                   (SELECT jsonb_agg(to_jsonb(r) ORDER BY to_jsonb(r)->>'entity_id') FROM public.ner_rule_results_3 r
                    WHERE r.data_version=v.data_version AND r.doc_id=v.doc_id
                      AND r.sentence_id=v.sentence_id) AS rule_info
            FROM validation v
            WHERE press=%s AND doc_id=%s AND (%s::text IS NULL OR data_version=%s)
              AND (%s::text IS NULL OR storage=%s)
              AND (%s::text IS NULL OR sentence_id=%s) {completed_article}
            ORDER BY data_version DESC, sentence_id, storage
        ''', params,prepare=False).fetchall()


def load_validation_context(press, doc_id, reviewer=None):
    if reviewer not in (None, ALL_REVIEWERS):
        query, params = validation_source(reviewer, press, doc_id, details=False)
        with get_postgre_connect() as conn:
            conn.execute('SET TRANSACTION READ ONLY')
            conn.execute("SET LOCAL statement_timeout='30s'")
            owned = conn.execute(query + '''SELECT 1 FROM validation
                WHERE press=%s AND doc_id=%s AND data_version=ANY(%s) LIMIT 1''',
                [*params, press, doc_id, VALIDATION_VERSIONS]).fetchone()
        if not owned:
            return []
    return load_article_view(press, doc_id)


def save_batch_validation(row, form, status, reviewer):
    return save_human_review(row,form,status,reviewer,operation='자동검수 수정',required_method='일괄처리',assigned_only=True)
