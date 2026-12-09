"""검수 화면 공통 조회. 원본·실행 버전과 언론사 키로 읽을 범위를 먼저 제한한다."""
import re
import streamlit as st
from src.ner_review_app.modules.postgredb import get_review_read_connection


@st.cache_data(ttl=60, max_entries=16, show_spinner=False)
def press_versions(versions, include_add=False):
    # 버전별 인덱스에서 다음 언론사 첫 행으로 이동한다.
    result = {}
    with get_review_read_connection() as conn:
        conn.execute("SET LOCAL statement_timeout='10s'")
        for table in (['ner_human_review','ner_human_review_add'] if include_add else ['ner_human_review']):
            rows = conn.execute(f"""WITH RECURSIVE presses(ver,press) AS (
                SELECT ver,(SELECT press FROM public.{table}
                            WHERE data_version=ver AND press IS NOT NULL ORDER BY press LIMIT 1)
                FROM unnest(%s::text[]) ver
                UNION ALL
                SELECT p.ver,(SELECT h.press FROM public.{table} h
                              WHERE h.data_version=p.ver AND h.press>p.press ORDER BY h.press LIMIT 1)
                FROM presses p WHERE p.press IS NOT NULL
            ) SELECT press,ver FROM presses WHERE press IS NOT NULL ORDER BY press,ver""",
            (list(versions),),prepare=False)
            for row in rows:
                result.setdefault(row['press'],set()).add(row['ver'])
    return {p:sorted(result[p]) for p in sorted(result)}


def id_bounds(search):
    """기사번호 부분 일치와 문장 ID 검색을 구분한다. 짧은 부분 검색은 범위를 제한하지 않는다."""
    match = re.fullmatch(r'([A-Z]{4}\d{10}\.\d+)(\.\d+(?:\.\d+)*\.?)?', search.strip().upper())
    if not match:
        return None
    doc = match[1]
    return doc,doc+('/' if match[2] else 'A')


def doc_condition(alias, search, doc_id=None):
    if doc_id is not None:
        return f' AND {alias}.doc_id=%s',[doc_id]
    bounds = id_bounds(search)
    if bounds:
        return f' AND {alias}.doc_id>=%s AND {alias}.doc_id<%s',list(bounds)
    return '',[]


def article_list(connection, query, params):
    """외부 저장까지 반영하도록 동일한 DB 스냅샷에서만 목록을 재사용한다."""
    stamp = connection.execute("SELECT pg_current_snapshot()::text AS stamp").fetchone()['stamp']
    return _cached_list(connection, query, params, stamp)


@st.cache_data(ttl=30, max_entries=128, show_spinner=False)
def _cached_list(_connection, query, params, stamp):
    return _connection.execute(query, params, prepare=False).fetchall()
