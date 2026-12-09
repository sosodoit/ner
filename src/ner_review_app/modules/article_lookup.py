# -*- coding: utf-8 -*-
"""기사조회 전용 원본 버전별 언론사 및 ID 검색. DB 변경 없이 기존 기본키를 사용한다."""
import re
import streamlit as st

from src.config.source_versions import selected_source_versions, SOURCE_LABELS
from src.ner_review_app.modules.postgredb import get_postgre_connect


# 원본 기사 ID는 언론사 코드.기사번호 형식이다. 다음 코드로 이동하면서 실제 발행사를 읽는다.
@st.cache_data(ttl=3600,show_spinner=False)
def publisher_ranges(source):
    if source not in SOURCE_LABELS:
        raise ValueError('지원하지 않는 원본 버전입니다.')
    sql = """WITH RECURSIVE publishers AS (
        SELECT v.version, d.doc_id, d.publisher
        FROM unnest(%s::text[]) AS v(version)
        CROSS JOIN LATERAL (
            SELECT doc_id,publisher FROM public.ner_documents
            WHERE data_version=v.version ORDER BY doc_id,sentence_id LIMIT 1
        ) d
        UNION ALL
        SELECT p.version,d.doc_id,d.publisher FROM publishers p
        CROSS JOIN LATERAL (
            SELECT doc_id,publisher FROM public.ner_documents
            WHERE data_version=p.version AND doc_id>=split_part(p.doc_id,'.',1)||'/'
              AND doc_id>p.doc_id
            ORDER BY doc_id,sentence_id LIMIT 1
        ) d
    ) SELECT version,doc_id,publisher FROM publishers ORDER BY publisher,version,doc_id"""
    with get_postgre_connect() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        conn.execute("SET LOCAL statement_timeout='15s'")
        rows = conn.execute(sql,(list(selected_source_versions(source)),)).fetchall()
    result = {}
    for row in rows:
        prefix,sep,number = row['doc_id'].partition('.')
        if not sep or not number.isdigit() or not row['publisher']:
            raise ValueError('원본 기사 ID와 언론사 연결을 확인해주세요.')
        result.setdefault(row['publisher'],[]).append((row['version'],prefix))
    return result


def search_range(prefix,search):
    """완전한 문장 ID는 기사 한 건, 기사 ID 앞부분은 기존 부분 일치 범위를 유지한다."""
    text = search.strip().upper()
    start,end = prefix+'.',prefix+'/'
    if text.startswith(start):
        article = text.split('.')
        if len(article)>=3 and article[1].isdigit():
            doc = start+article[1]
            return doc,doc+'/',text
        if len(article)==2 and article[1].isdigit():
            return text,text+'A',''
    return start,end,'' if text in start else text


def article_page(press,after,entity_type,selected_entity,search,source,limit):
    ranges = publisher_ranges(source).get(press,[])
    # 다른 차수의 전체 ID를 붙여넣은 경우 현재 언론사의 모든 문장을 검사하지 않는다.
    code = re.match(r'^([A-Z]{4}\d{10})(?:\.|$)',search.strip().upper())
    if code:
        ranges = [(v,p) for v,p in ranges if p==code[1]]
    if not ranges:
        return [],False
    last,version = tuple(after) if isinstance(after,(list,tuple)) else (after or '',None)
    filters = ['l.data_version=d.data_version','l.press_id=%(press)s','l.doc_id=d.doc_id']
    args = dict(press=press,limit=limit+1,last=last)
    if entity_type:
        filters.append('l.entity_type=%(type)s')
        args['type'] = entity_type
    if selected_entity:
        args['name'],args['tag'] = selected_entity
    entity = ''
    if entity_type:
        entity = "AND EXISTS (SELECT 1 FROM public.ner_entity_location l WHERE "+' AND '.join(filters)+" OFFSET 0)"
    rows = []
    with get_postgre_connect() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        conn.execute("SET LOCAL statement_timeout='15s'")
        for current,prefix in ranges:
            lo,hi,term = search_range(prefix,search)
            args.update(version=current,lo=lo,hi=hi,term=term)
            comparison = '>=' if version and current>version else '>'
            match = ''
            if term:
                match = 'AND (strpos(d.sentence_id,%(term)s)>0 OR strpos(d.doc_id,%(term)s)>0)'
                if term.isupper():
                    match = 'AND (strpos(upper(d.sentence_id),%(term)s)>0 OR strpos(upper(d.doc_id),%(term)s)>0)'
            if selected_entity:
                # 희소 개체는 출현 위치에서 기사 후보를 먼저 찾는다.
                sql = f"""SELECT DISTINCT l.doc_id,l.data_version FROM public.ner_entity_location l
                    WHERE l.data_version=%(version)s AND l.press_id=%(press)s
                      AND l.entity_name=%(name)s AND l.entity_type=%(tag)s
                      AND l.doc_id>=%(lo)s AND l.doc_id<%(hi)s AND l.doc_id {comparison} %(last)s
                      AND EXISTS (SELECT 1 FROM public.ner_documents d
                          WHERE d.data_version=l.data_version AND d.doc_id=l.doc_id
                          AND d.publisher=l.press_id {match} OFFSET 0)
                    ORDER BY l.doc_id,l.data_version LIMIT %(limit)s"""
                if not entity_type or entity_type==selected_entity[1]:
                    rows.extend(conn.execute(sql,args,prepare=False).fetchall())
                continue
            # 매 단계에서 이전 기사 전체를 건너뛰어 한 기사당 한 행만 읽는다.
            seek = f"""SELECT d.doc_id FROM public.ner_documents d
                WHERE d.data_version=%(version)s AND d.doc_id>=%(lo)s AND d.doc_id<%(hi)s
                AND d.doc_id {comparison} %(last)s {match} {entity}"""
            sql = f"""WITH RECURSIVE page AS (
                (SELECT first_doc.doc_id,1 AS n FROM LATERAL (
                    {seek} ORDER BY d.doc_id,d.sentence_id LIMIT 1
                ) first_doc)
                UNION ALL
                SELECT next_doc.doc_id,p.n+1 FROM page p
                CROSS JOIN LATERAL (
                    {seek} AND d.doc_id>p.doc_id ORDER BY d.doc_id,d.sentence_id LIMIT 1
                ) next_doc WHERE p.n<%(limit)s
            ) SELECT doc_id,%(version)s::text AS data_version FROM page p
              WHERE EXISTS (SELECT 1 FROM public.ner_documents d WHERE d.data_version=%(version)s
                  AND d.doc_id=p.doc_id AND d.publisher=%(press)s OFFSET 0)
              ORDER BY doc_id"""
            rows.extend(conn.execute(sql,args,prepare=False).fetchall())
    rows.sort(key=lambda r:(r['doc_id'],r['data_version']))
    return rows[:limit],len(rows)>limit
