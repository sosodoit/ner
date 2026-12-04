# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 리뷰 원본 조회 보조
# * 작성일: 2026-12-04
# * 설명: 원본별 개체 검색과 명시적 파생 버전의 룰 조회
# ***************************************************
import streamlit as st
from src.config.source_versions import DERIVED_SOURCE_VERSIONS
from src.ner_review_app.modules.source_access import require_source_access
from src.ner_review_app.modules.postgredb import get_postgre_connect
from src.ner_review_app.modules.entity_tags import ENTITY_TAG_PATTERN
from src.ner_review_app.modules.entity_catalog import entity_search_pattern
from src.ner_review_app.modules.rule_details import load_article_rule_details


def review_entity_condition(source, entity_type, selected_entity):
    filters=['d.data_version=%s','d.doc_id=c.doc_id']
    params=[source,ENTITY_TAG_PATTERN]
    if entity_type:
        filters.append('m[2]=%s');params.append(entity_type)
    if selected_entity:
        filters.extend(['btrim(m[1])=%s','m[2]=%s']);params.extend(selected_entity)
    return f'''EXISTS(SELECT 1 FROM public.ner_documents d
        CROSS JOIN LATERAL regexp_matches(d.form,%s,'g') m
        WHERE {' AND '.join(filters)})''', [params[1],params[0],*params[2:]]


def load_review_entities(source, press, entity_type, search, frequent_first, after, article_search):
    require_source_access(source)
    return _load_review_entities(source,press,entity_type,search,frequent_first,after,article_search)


@st.cache_data(ttl=900,max_entries=64,show_spinner=False)
def _load_review_entities(source, press, entity_type, search, frequent_first, after, article_search):
    params=[ENTITY_TAG_PATTERN,source,press]
    article_condition=''
    if article_search.strip():
        article_condition='''AND d.doc_id IN (SELECT doc_id FROM public.ner_documents
            WHERE data_version=%s AND publisher=%s AND (doc_id ILIKE %s OR sentence_id ILIKE %s))'''
        params.extend([source,press,entity_search_pattern(article_search),entity_search_pattern(article_search)])
    filters=[]
    if entity_type:
        filters.append('entity_type=%s');params.append(entity_type)
    if search.strip():
        filters.append('(entity_name ILIKE %s OR entity_type ILIKE %s)')
        params.extend([entity_search_pattern(search)]*2)
    direction='DESC' if frequent_first else 'ASC'
    if after is not None:
        filters.append(f"(mention_count,entity_name,entity_type) {'<' if frequent_first else '>'} (%s,%s,%s)")
        params.extend(after)
    with get_postgre_connect() as connection:
        connection.execute('SET TRANSACTION READ ONLY')
        connection.execute("SET LOCAL statement_timeout='60s'")
        return connection.execute(f'''WITH frequencies AS (
            SELECT btrim(m[1]) AS entity_name,m[2] AS entity_type,count(*) AS mention_count
            FROM public.ner_documents d
            CROSS JOIN LATERAL regexp_matches(d.form,%s,'g') m
            WHERE d.data_version=%s AND d.publisher=%s {article_condition} GROUP BY 1,2
        ) SELECT * FROM frequencies WHERE {' AND '.join(filters) or 'TRUE'}
        ORDER BY mention_count {direction},entity_name {direction},entity_type {direction} LIMIT 31''',params).fetchall()


def article_rule_detections(source, press, doc_id):
    require_source_access(source)
    versions=[v for v,s in DERIVED_SOURCE_VERSIONS.items() if s==source and v.rsplit('_',1)[-1]==press]
    if len(versions)!=1:
        raise ValueError('해당 원본·언론사의 룰 버전 연결을 확인하세요.')
    return load_article_rule_details(versions[0],doc_id)
