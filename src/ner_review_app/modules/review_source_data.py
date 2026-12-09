# -*- coding: utf-8 -*-
"""리뷰 원본 검색도 버전별 공통 집계 테이블을 참조한다."""
import streamlit as st
from src.ner_review_app.modules.source_access import require_source_access
from src.ner_review_app.modules.postgredb import get_postgre_connect
from src.ner_review_app.modules.entity_catalog import entity_search_pattern
from src.config.source_versions import selected_source_versions


def review_entity_condition(source, entity_type, selected_entity):
    require_source_access(source)
    filters = ['l.data_version=ANY(%s)', 'l.data_version=c.data_version', 'l.doc_id=c.doc_id']
    params = [list(selected_source_versions(source))]
    if entity_type:
        filters.append('l.entity_type=%s')
        params.append(entity_type)
    if selected_entity:
        filters.extend(['l.entity_name=%s', 'l.entity_type=%s'])
        params.extend(selected_entity)
    return f"EXISTS (SELECT 1 FROM public.ner_entity_location l WHERE {' AND '.join(filters)})", params


def load_review_entities(source, press, entity_type, search, frequent_first, after, article_search):
    require_source_access(source)
    return _load_review_entities(source, press, entity_type, search, frequent_first, after, article_search)


@st.cache_data(ttl=900, max_entries=64, show_spinner=False)
def _load_review_entities(source, press, entity_type, search, frequent_first, after, article_search):
    filters = ['f.data_version=ANY(%s)']
    params = [list(selected_source_versions(source))]
    locations = ['l.data_version=f.data_version', 'l.press_id=%s',
                 'l.entity_name=f.entity_name', 'l.entity_type=f.entity_type']
    params.append(press)
    if article_search.strip():
        locations.append('''EXISTS (SELECT 1 FROM public.ner_documents d
            WHERE d.data_version=l.data_version AND d.doc_id=l.doc_id AND d.publisher=l.press_id
              AND (d.doc_id ILIKE %s OR d.sentence_id ILIKE %s))''')
        params.extend([entity_search_pattern(article_search)] * 2)
    filters.append(f"EXISTS (SELECT 1 FROM public.ner_entity_location l WHERE {' AND '.join(locations)})")
    if entity_type:
        filters.append('f.entity_type=%s')
        params.append(entity_type)
    if search.strip():
        filters.append('(f.entity_name ILIKE %s OR f.entity_type ILIKE %s)')
        params.extend([entity_search_pattern(search)] * 2)
    direction = 'DESC' if frequent_first else 'ASC'
    page_condition = 'TRUE'
    if after is not None:
        page_condition = f"(mention_count,entity_name,entity_type) {'<' if frequent_first else '>'} (%s,%s,%s)"
        params.extend(after)
    with get_postgre_connect() as connection:
        connection.execute('SET TRANSACTION READ ONLY')
        connection.execute("SET LOCAL statement_timeout='15s'")
        return connection.execute(f"""WITH entities AS (
            SELECT f.entity_name,f.entity_type,SUM(f.mention_count)::bigint AS mention_count
            FROM public.ner_entity_frequency f WHERE {' AND '.join(filters)}
            GROUP BY f.entity_name,f.entity_type)
            SELECT * FROM entities WHERE {page_condition}
            ORDER BY mention_count {direction},entity_name {direction},entity_type {direction}
            LIMIT 31""", params).fetchall()


def load_review_article_page(source, press, after, entity_type, selected_entity, search, limit):
    """원본 버전과 기사 ID를 함께 유지해 같은 ID의 다른 원본을 섞지 않는다."""
    require_source_access(source)
    after_key = tuple(after) if isinstance(after, (tuple, list)) else (after or '', '')
    filters = ['d.data_version=ANY(%s)', 'd.publisher=%s', '(d.doc_id,d.data_version)>(%s,%s)']
    params = [list(selected_source_versions(source)), press, *after_key]
    if search.strip():
        filters.append('(d.doc_id ILIKE %s OR d.sentence_id ILIKE %s)')
        params.extend([entity_search_pattern(search)] * 2)
    if entity_type or selected_entity:
        locations = ['l.data_version=d.data_version', 'l.doc_id=d.doc_id', 'l.press_id=d.publisher']
        if entity_type:
            locations.append('l.entity_type=%s')
            params.append(entity_type)
        if selected_entity:
            locations.extend(['l.entity_name=%s', 'l.entity_type=%s'])
            params.extend(selected_entity)
        filters.append(f"EXISTS (SELECT 1 FROM public.ner_entity_location l WHERE {' AND '.join(locations)})")
    params.append(limit + 1)
    with get_postgre_connect() as connection:
        connection.execute('SET TRANSACTION READ ONLY')
        connection.execute("SET LOCAL statement_timeout='15s'")
        rows = connection.execute(f'''SELECT DISTINCT d.doc_id,d.data_version
            FROM public.ner_documents d WHERE {' AND '.join(filters)}
            ORDER BY d.doc_id,d.data_version LIMIT %s''', params).fetchall()
    return rows[:limit], len(rows) > limit
