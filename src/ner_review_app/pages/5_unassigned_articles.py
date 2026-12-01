# -*- coding: utf-8 -*-
"""원본 기사 조회와 추가검수 문장 편집·완료 화면."""
#---------------------------------------------------------------------------------------------------------
# 기본 설정 - 라이브러리 불러오기
#---------------------------------------------------------------------------------------------------------
import re
import sys
import html
import hashlib
from difflib import SequenceMatcher
import streamlit as st
from pathlib import Path

#---------------------------------------------------------------------------------------------------------
# 기본 설정 - 프로젝트 경로 및 모듈 불러오기
#---------------------------------------------------------------------------------------------------------
PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.ner_review_app.modules.postgredb import get_postgre_connect
from src.ner_review_app.modules.entity_filter import ENTITY_PAGE_SIZE, render_entity_filter
from src.ner_review_app.modules.entity_catalog import entity_search_pattern
from src.ner_review_app.modules.entity_tags import ENTITY_TAG_PATTERN
from src.ner_review_app.modules._article_list_state import get_article_list_state, remember_article_filters, render_article_selector
from src.ner_review_app.modules.reviewer_auth import authenticate_reviewer, SAMPLE_REVIEWER
from src.ner_review_app.modules.additional_reviews import (
    load_added_review_scopes, load_added_review_articles, load_added_review_sentences, save_added_review,
)


#---------------------------------------------------------------------------------------------------------
# 기본 설정 - 페이지 크기 및 개체 태그 패턴
#---------------------------------------------------------------------------------------------------------
PAGE_SIZE = 10
TAG_PATTERN = re.compile(ENTITY_TAG_PATTERN)


#---------------------------------------------------------------------------------------------------------
# 기능 - 원본 기사 언론사 조회
#---------------------------------------------------------------------------------------------------------
@st.cache_data(ttl=3600, show_spinner=False)
def load_presses():
    with get_postgre_connect() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            rows = cursor.execute(
                "SELECT DISTINCT publisher FROM public.ner_documents "
                "WHERE publisher IS NOT NULL ORDER BY publisher"
            ).fetchall()
    return [row["publisher"] for row in rows]


#---------------------------------------------------------------------------------------------------------
# 기능 - 원본 기사의 개체 목록 조회
#---------------------------------------------------------------------------------------------------------
def sample_search_conditions(search_text):
    """넓은 ID 검색은 기사 색인, 구체적인 부분 검색은 GIN 색인으로 조회한다."""
    text = search_text.strip()
    if not text:
        return "TRUE", "TRUE", []
    pattern = f"%{text}%"
    sentence_id = re.fullmatch(r"([A-Za-z]+\d+\.\d+)(?:\.\d+)+", text)
    if sentence_id:
        # 문장 ID의 앞 두 구간은 기사 ID이므로, 해당 기사 안에서만 부분 검색한다.
        return """(d.doc_id ILIKE %s AND
            (d.doc_id ILIKE %s OR d.sentence_id ILIKE %s))""", "TRUE", [sentence_id[1], pattern, pattern]
    article_id = re.fullmatch(r"[A-Za-z]+\d+\.(\d+)(?:\.\d+)*", text)
    broad_search = (
        len(text) < 4
        or (article_id is not None and len(article_id[1]) < 4)
        or re.fullmatch(r"[A-Za-z]+\d*", text) is not None
    )
    if broad_search:
        # 기사 ID 비교로 먼저 찾고, 필요한 기사만 기본키 색인으로 문장 ID를 확인한다.
        # OFFSET 0은 전체 문장 테이블을 읽는 해시 서브쿼리로의 변환을 막는다.
        condition = """(c.doc_id ILIKE %s OR EXISTS (
            SELECT 1 FROM public.ner_documents search_sentence
            WHERE search_sentence.doc_id = c.doc_id AND search_sentence.sentence_id ILIKE %s
            OFFSET 0
        ))"""
        return "TRUE", condition, [pattern, pattern]
    return "(d.doc_id ILIKE %s OR d.sentence_id ILIKE %s)", "TRUE", [pattern, pattern]


@st.cache_data(ttl=900, max_entries=64, show_spinner=False)
def load_entity_page(press, entity_type, entity_search="", frequent_first=True, after=None, article_search=""):
    """빈도표에서 현재 언론사의 기사에 있는 개체 쌍만 찾는다."""
    location_conditions = []
    conditions = []
    document_search, article_condition, search_params = sample_search_conditions(article_search)
    params = [press, *search_params]
    if entity_type:
        location_conditions.append("l.entity_type = %s")
        params.append(entity_type)
    if entity_search.strip():
        location_conditions.append("(l.entity_name ILIKE %s OR l.entity_type ILIKE %s)")
        params.extend([entity_search_pattern(entity_search)] * 2)
    direction = "DESC" if frequent_first else "ASC"
    if after is not None:
        comparison = "<" if frequent_first else ">"
        conditions.append(f"(f.mention_count, f.entity_name, f.entity_type) {comparison} (%s, %s, %s)")
        params.extend(after)
    params.append(ENTITY_PAGE_SIZE + 1)
    article_ctes = f"""
        candidate_docs AS NOT MATERIALIZED (
            SELECT DISTINCT d.doc_id FROM public.ner_documents d
            WHERE d.publisher = %s AND {document_search}
        ), sample_docs AS MATERIALIZED (
            SELECT c.doc_id FROM candidate_docs c
            WHERE {article_condition}
        )
    """
    if document_search == "TRUE":
        # 후보 기사가 많으면 모든 출현 위치를 합쳐 정렬하지 않고, 빈도순으로
        # 개체를 읽으며 대상 기사에 출현하는지 확인해 한 페이지에서 멈춘다.
        query = f"""
            WITH {article_ctes}
            SELECT f.entity_name, f.entity_type, f.mention_count
            FROM public.ner_entity_frequency f
            WHERE {" AND ".join(location_conditions).replace('l.', 'f.') or "TRUE"}
              AND {" AND ".join(conditions) or "TRUE"}
              AND EXISTS (SELECT 1 FROM sample_docs)
              AND EXISTS (
                  SELECT 1 FROM public.ner_entity_location l
                  WHERE l.entity_name = f.entity_name AND l.entity_type = f.entity_type
                    AND l.doc_id IN (SELECT doc_id FROM sample_docs)
                  OFFSET 0
              )
            ORDER BY f.mention_count {direction}, f.entity_name {direction}, f.entity_type {direction}
            LIMIT %s
        """
    else:
        query = f"""
            WITH {article_ctes}, scoped_entities AS MATERIALIZED (
                SELECT DISTINCT l.entity_name, l.entity_type
                FROM sample_docs c
                JOIN public.ner_entity_location l ON l.doc_id = c.doc_id
                WHERE {" AND ".join(location_conditions) or "TRUE"}
            )
            SELECT f.entity_name, f.entity_type, f.mention_count
            FROM scoped_entities e
            JOIN public.ner_entity_frequency f USING (entity_name, entity_type)
            WHERE {" AND ".join(conditions) or "TRUE"}
            ORDER BY f.mention_count {direction}, f.entity_name {direction}, f.entity_type {direction}
            LIMIT %s
        """
    with get_postgre_connect() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            cursor.execute("SET LOCAL statement_timeout = '15s'")
            return cursor.execute(query, params).fetchall()


#---------------------------------------------------------------------------------------------------------
# 기능 - 검색 및 개체 조건별 기사 목록 조회
#---------------------------------------------------------------------------------------------------------
@st.cache_data(ttl=600, max_entries=64, show_spinner=False)
def load_article_page(press, after_doc_id, entity_type=None, selected_entity=None, search_text=""):
    """기사·문장 ID 부분 검색과 개체 조건을 함께 적용해 기사 ID 순서로 조회한다."""
    # 부분 검색에는 ner_document_search_indexes.sql의 GIN 인덱스를 사용한다.
    # 후보를 강제 구체화하지 않아 첫 페이지의 LIMIT까지 인덱스 조회를 유지한다.
    document_conditions = ["d.publisher = %s", "d.doc_id > %s"]
    conditions = []
    document_search, article_condition, search_params = sample_search_conditions(search_text)
    document_conditions.append(document_search)
    conditions.append(article_condition)
    params = [press, after_doc_id, *search_params]
    if entity_type or selected_entity:
        location_conditions = ["l.doc_id = c.doc_id"]
        if entity_type:
            location_conditions.append("l.entity_type = %s")
            params.append(entity_type)
        if selected_entity:
            location_conditions.extend(["l.entity_name = %s", "l.entity_type = %s"])
            params.extend(selected_entity)
        conditions.append(f"EXISTS (SELECT 1 FROM public.ner_entity_location l WHERE {' AND '.join(location_conditions)})")
    params.append(PAGE_SIZE + 1)
    with get_postgre_connect() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            cursor.execute("SET LOCAL statement_timeout = '15s'")
            rows = cursor.execute(
                f"""
                WITH candidates AS NOT MATERIALIZED (
                    SELECT DISTINCT d.doc_id FROM public.ner_documents d
                    WHERE {" AND ".join(document_conditions)}
                )
                SELECT c.doc_id FROM candidates c
                WHERE {" AND ".join(conditions)}
                ORDER BY c.doc_id LIMIT %s
                """,
                params,
            ).fetchall()
    return rows[:PAGE_SIZE], len(rows) > PAGE_SIZE


#---------------------------------------------------------------------------------------------------------
# 기능 - 원문 및 최신 수정완료 문장 조회
#---------------------------------------------------------------------------------------------------------
def load_article(press, doc_id):
    # 본문은 캐시하지 않고 표시 시점에 조회한다.
    with get_postgre_connect() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            rows = cursor.execute(
                """
                WITH completed_modifications AS (
                    SELECT sentence_id, modified_form, updated_at, data_version, 0 AS source_order
                    FROM public.ner_human_review
                    WHERE press = %s AND doc_id = %s
                      AND review_status = '완료' AND is_modified
                      AND modified_form IS NOT NULL
                    UNION ALL
                    SELECT sentence_id, modified_form, updated_at, data_version, 1 AS source_order
                    FROM public.ner_human_review_add
                    WHERE press = %s AND doc_id = %s
                      AND review_status = '완료' AND is_modified
                      AND modified_form IS NOT NULL
                )
                SELECT d.paragraph_id, d.sentence_id, d.form,
                       (
                           SELECT m.modified_form FROM completed_modifications m
                           WHERE m.sentence_id = d.sentence_id
                           ORDER BY m.updated_at DESC NULLS LAST, m.data_version DESC, m.source_order
                           LIMIT 1
                       ) AS modified_form
                FROM public.ner_documents d
                WHERE d.publisher = %s AND d.doc_id = %s
                ORDER BY d.sentence_id
                """,
                (press, doc_id, press, doc_id, press, doc_id),
            ).fetchall()
    return rows


#---------------------------------------------------------------------------------------------------------
# 기능 - 개체 선택 필터 표시
#---------------------------------------------------------------------------------------------------------
def select_entity(press, entity_type, search_text):
    return render_entity_filter(
        (press, entity_type, search_text),
        lambda term, frequent_first, after: load_entity_page(press, entity_type, term, frequent_first, after, search_text),
        "unassigned_entity",
        inline_results=True,
    )


#---------------------------------------------------------------------------------------------------------
# 기능 - 본문 개체 태그 및 선택 개체 강조
#---------------------------------------------------------------------------------------------------------
def highlighted_form(form, entity_type=None, selected_entity=None, inline=False):
    """원문을 HTML 이스케이프한 뒤 태그와 선택한 개체만 강조한다."""
    parts = []
    previous = 0
    for tag in TAG_PATTERN.finditer(form):
        parts.append(html.escape(form[previous:tag.start()]))
        pair = (tag[1].strip(), tag[2].strip())
        selected = pair == selected_entity if selected_entity else entity_type == pair[1]
        style = "background:#fef08a;color:#713f12;font-weight:600" if selected else "background:#f1f5f9;color:#334155"
        parts.append(f'<span style="{style};padding:2px 4px;border-radius:4px">{html.escape(tag[0])}</span>')
        previous = tag.end()
    parts.append(html.escape(form[previous:]))
    text = "".join(parts)
    return text if inline else '<div style="white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.95;font-size:16px">' + text + '</div>'


def comparison_forms(original, modified, entity_type=None, selected_entity=None):
    """개체 태그를 쪼개지 않고 변경 전·후 구간을 같은 위치의 두 열에서 강조."""
    tokens = r"<[^<>]*>|\s+|[^\s<>]+|[<>]"
    before = re.findall(tokens, original)
    after = re.findall(tokens, modified)
    left, right = [], []
    for operation, i1, i2, j1, j2 in SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        for parts, text, color in (
            (left, ''.join(before[i1:i2]), '#fee2e2'),
            (right, ''.join(after[j1:j2]), '#dcfce7'),
        ):
            markup = highlighted_form(text, entity_type, selected_entity, inline=True)
            if operation != 'equal' and text:
                markup = f'<span style="background:{color};border-bottom:2px solid {color};">{html.escape(text)}</span>'
            parts.append(markup)
    wrapper = '<div style="white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.95;font-size:16px">'
    return wrapper + ''.join(left) + '</div>', wrapper + ''.join(right) + '</div>'


def save_additional_sentence(row, widget_key, reviewer, status, position):
    """편집은 미완료로 저장하고, 확인 버튼을 누른 문장만 완료 처리."""
    if widget_key in st.session_state.get('added_review_conflicts', {}):
        return
    try:
        expected_row = dict(row, row_version=st.session_state.get(widget_key + '_row_version', row['row_version']))
        row_version = save_added_review(expected_row, st.session_state[widget_key], status, reviewer)
        st.session_state[widget_key + '_row_version'] = row_version
    except Exception as exc:
        st.session_state['added_review_message'] = ('error', str(exc))
        st.session_state.setdefault('added_review_conflicts', {})[widget_key] = str(exc)
        return
    position['retained_doc_id'] = row['doc_id']
    st.session_state['added_review_message'] = (
        'success', '검수 완료로 저장했습니다.' if status == '완료' else '수정문을 미완료로 저장했습니다.',
    )


def reload_additional_sentence(row, widget_key):
    st.session_state[widget_key] = row['modified_form'] if row['modified_form'] is not None else row['original_form'] or ''
    st.session_state.get('added_review_conflicts', {}).pop(widget_key, None)


#---------------------------------------------------------------------------------------------------------
# 상단 - 조회 안내 및 기사 목록 상태 초기화
#---------------------------------------------------------------------------------------------------------
reviewer = authenticate_reviewer()
if reviewer != SAMPLE_REVIEWER:
    st.error("샘플검수는 김소희 작업자만 이용할 수 있습니다.")
    st.stop()

original_tab, additional_tab = st.tabs(["원본 조회", "추가검수"], key="sample_tab", on_change="rerun")

if original_tab.open:
    with original_tab:
        with st.container(border=True):
            st.markdown("**원본 기사 조회**")
            st.caption("배정 여부와 관계없이 모든 원본 기사를 조회합니다.")
            st.caption("검수 완료된 수정문을 원문과 나란히 표시합니다. 미완료 수정문은 추가검수 탭에서 확인하세요.")
        article_state = get_article_list_state(("sample",))

        #---------------------------------------------------------------------------------------------------------
        # 사이드바 - 언론사 및 기사 검색 조건
        #---------------------------------------------------------------------------------------------------------
        try:
            presses = load_presses()
            if not presses:
                st.info("원본 기사가 없습니다.")
                st.stop()
            search_text = st.sidebar.text_input(
                "기사ID 또는 문장ID 검색", placeholder="기사ID 또는 문장ID 검색",
                key="unassigned_search_text", label_visibility="collapsed",
            ).strip()
            if st.session_state.get("unassigned_press") not in presses:
                st.session_state["unassigned_press"] = presses[0]
            with st.sidebar.popover(f"언론사 ({st.session_state.unassigned_press})", width="stretch"):
                press = st.radio("언론사 선택", presses, key="unassigned_press", label_visibility="collapsed")
            #---------------------------------------------------------------------------------------------------------
            # 사이드바 - 우선 조회 개체 선택
            #---------------------------------------------------------------------------------------------------------
            entity_type = None
            priority_entity = None
            try:
                priority_entity = select_entity(press, entity_type, search_text)
            except Exception:
                st.sidebar.warning("개체명 목록 상태를 확인하지 못했습니다. 언론사와 기사 ID로 조회할 수 있습니다.")
            selected_entity = (priority_entity["entity_name"], priority_entity["entity_type"]) if priority_entity else None
            #---------------------------------------------------------------------------------------------------------
            # 사이드바 - 조회 조건 및 페이지 위치 유지
            #---------------------------------------------------------------------------------------------------------
            remember_article_filters(article_state, [
                "unassigned_search_text", "unassigned_press",
                "unassigned_entity_enabled", "unassigned_entity_name", "unassigned_entity_order",
            ])
            filter_key = (press, entity_type, selected_entity, search_text)
            position = article_state["positions"].setdefault(filter_key, {"starts": [""]})
            starts = position["starts"]
            #---------------------------------------------------------------------------------------------------------
            # 화면 설정 - 사이드바 필터 및 기사 목록 서식
            #---------------------------------------------------------------------------------------------------------
            st.html("""
                <style>
                [data-testid="stSidebar"] [data-testid="stPopover"] > button {
                    background-color:white; border:1px solid #e0e0e0; border-radius:8px;
                    min-height:44px; padding:0 12px; color:#31333f; font-size:14px; font-weight:400;
                }
                .st-key-unassigned_articles [role="radiogroup"] {gap:1px;}
                .st-key-unassigned_articles [role="radiogroup"] label {
                    padding-top:2px; padding-bottom:2px; min-height:26px;
                }
                .st-key-unassigned_articles [data-testid="stButton"] button {
                    min-height:30px; padding:0 4px; border-radius:6px; color:#334155;
                }
                </style>
            """)
            #---------------------------------------------------------------------------------------------------------
            # 사이드바 - 기사 목록 조회
            #---------------------------------------------------------------------------------------------------------
            with st.sidebar.container(key="unassigned_articles"):
                st.markdown("**기사 목록**")
                page_rows, has_next = load_article_page(press, starts[-1], entity_type, selected_entity, search_text)
                article_ids = [row["doc_id"] for row in page_rows]
                #---------------------------------------------------------------------------------------------------------
                # 사이드바 - 조회할 기사 선택
                #---------------------------------------------------------------------------------------------------------
                selected_doc_id = None
                if article_ids:
                    selection_key = "unassigned_article_" + hashlib.md5(repr((filter_key, starts[-1])).encode("utf-8")).hexdigest()
                    selected_doc_id = render_article_selector(article_ids, position, starts[-1], selection_key)
                elif len(starts) > 1:
                    starts.pop()
                    st.rerun()
                #---------------------------------------------------------------------------------------------------------
                # 사이드바 - 기사 목록 페이지 이동
                #---------------------------------------------------------------------------------------------------------
                previous, page_col, following = st.columns([0.5, 2, 0.5])
                if previous.button("‹", key="unassigned_article_previous", help="이전 페이지", disabled=len(starts) == 1, width="stretch"):
                    starts.pop()
                    st.rerun()
                first = (len(starts) - 1) * PAGE_SIZE + 1
                last = first + len(article_ids) - 1
                page_col.markdown(
                    f'<div style="text-align:center;font-size:12px;color:#64748b;padding-top:7px;white-space:nowrap">'
                    f'{len(starts)} 페이지 <span style="color:#94a3b8">({f"{first:,}–{last:,}" if article_ids else "0"})</span></div>',
                    unsafe_allow_html=True,
                )
                if following.button("›", key="unassigned_article_next", help="다음 페이지", disabled=not has_next, width="stretch"):
                    starts.append(article_ids[-1])
                    st.rerun()
            #---------------------------------------------------------------------------------------------------------
            # 본문 - 선택 기사 조회
            #---------------------------------------------------------------------------------------------------------
            if selected_doc_id is None:
                st.info("조건에 맞는 기사가 없습니다.")
                st.stop()
            sentences = load_article(press, selected_doc_id)
            if not sentences:
                load_article_page.clear()
                load_entity_page.clear()
                st.rerun()
            #---------------------------------------------------------------------------------------------------------
            # 본문 - 문장 순서 정렬 및 기사 정보 표시
            #---------------------------------------------------------------------------------------------------------
            sentences.sort(key=lambda row: tuple(
                (0, int(part)) if part.isdigit() else (1, part)
                for part in row["sentence_id"].split(".")
            ))
            st.info(f"{selected_doc_id} ({len(sentences):,}문장)")
            if selected_entity:
                st.info(f"강조: {selected_entity[0]} · {selected_entity[1]} · 전체 출현 {priority_entity['mention_count']:,}회")
            elif entity_type:
                st.info(f"강조: {entity_type} 분류의 개체")
            #---------------------------------------------------------------------------------------------------------
            # 본문 - 원문 및 수정완료 문장의 개체 강조 표시
            #---------------------------------------------------------------------------------------------------------
            st.caption("붉은 부분은 원문에서 바뀐 구간, 초록 부분은 수정된 결과입니다.")
            for index, row in enumerate(sentences, start=1):
                with st.container(border=True):
                    st.caption(f"문장 {index:02d} · {row['sentence_id']}")
                    if row["modified_form"] is None:
                        st.markdown(highlighted_form(row["form"], entity_type, selected_entity), unsafe_allow_html=True)
                        continue
                    before, after = comparison_forms(row["form"], row["modified_form"], entity_type, selected_entity)
                    left, right = st.columns(2, gap="medium")
                    with left:
                        st.markdown("**원문**")
                        st.markdown(before, unsafe_allow_html=True)
                    with right:
                        st.markdown("**수정문 · 검수 완료**")
                        st.markdown(after, unsafe_allow_html=True)

        except Exception as exc:
            st.error(f"기사 조회 실패: {exc}")


#---------------------------------------------------------------------------------------------------------
# 추가검수 - 담당자 인증 및 작업 범위 선택
#---------------------------------------------------------------------------------------------------------
if additional_tab.open:
    with additional_tab:
        added_state = get_article_list_state(("additional", reviewer))
        with st.container(border=True):
            st.markdown("**추가검수**")
            st.caption("자동정제 후 미완료 문장을 포함한 추가검수 결과를 확인하고 저장합니다.")
            st.caption("수정문 편집 시 미완료로 저장됩니다. 확인 후 수정완료 또는 이상없음을 누르세요.")
        message = st.session_state.pop('added_review_message', None)
        if message:
            getattr(st, message[0])(message[1])
        try:
            scopes = load_added_review_scopes()
            if not scopes:
                st.info("등록된 추가검수 문장이 없습니다.")
                st.stop()
            press_options = sorted({row['press'] for row in scopes})
            if st.session_state.get('added_press') not in press_options:
                st.session_state['added_press'] = press_options[0]
            search = st.sidebar.text_input(
                "기사ID 또는 문장ID 검색", key="added_search", label_visibility="collapsed",
                placeholder="기사ID 또는 문장ID 검색",
            ).strip()
            with st.sidebar.popover(f"언론사 ({st.session_state['added_press']})", width="stretch"):
                press = st.radio("언론사 선택", press_options, key="added_press", label_visibility="collapsed")
            versions = sorted({row['data_version'] for row in scopes if row['press'] == press}, reverse=True)
            version_options = [None, *versions]
            if st.session_state.get('added_version') not in version_options:
                st.session_state['added_version'] = None
            version = st.sidebar.selectbox(
                "데이터 버전", version_options, format_func=lambda value: value or '전체', key="added_version",
            )
            st.session_state.setdefault('added_status', '미완료')
            with st.sidebar.popover(f"검수상태 ({st.session_state['added_status']})", width="stretch"):
                status = st.radio("검수 상태 선택", ['전체', '미완료', '완료'], key="added_status", label_visibility="collapsed")
            remember_article_filters(added_state, ['added_press', 'added_version', 'added_status', 'added_search'])
            scope_rows = [row for row in scopes if row['press'] == press and (version is None or row['data_version'] == version)]
            total = sum(row['sentence_count'] for row in scope_rows)
            pending = sum(row['pending_count'] for row in scope_rows)
            total_col, done_col, pending_col = st.columns(3)
            total_col.metric("추가검수 문장", f"{total:,}")
            done_col.metric("완료 문장", f"{total - pending:,}")
            pending_col.metric("미완료 문장", f"{pending:,}")
            st.caption("선택한 언론사·데이터 버전의 전체 문장 기준입니다. 기사·문장 검색 조건은 합계에 적용하지 않습니다.")
            if pending == 0:
                st.success("선택 범위의 모든 추가검수 문장이 완료되었습니다.")

            #---------------------------------------------------------------------------------------------------------
            # 추가검수 - 기사 목록과 페이지 위치 유지
            #---------------------------------------------------------------------------------------------------------
            filter_key = (press, version, status, search)
            position = added_state['positions'].setdefault(filter_key, {'starts': ['']})
            starts = position['starts']
            articles, has_next = load_added_review_articles(
                press, version, status, search, starts[-1], position.get('retained_doc_id'),
            )
            article_ids = [row['doc_id'] for row in articles]
            with st.sidebar.container(border=True):
                st.markdown("**기사 목록**")
                if not article_ids:
                    if len(starts) > 1:
                        starts.pop()
                        st.rerun()
                    st.info("조건에 맞는 기사가 없습니다.")
                    st.stop()
                selection_key = 'added_article_' + hashlib.md5(repr((reviewer, filter_key, starts[-1])).encode()).hexdigest()
                doc_id = render_article_selector(article_ids, position, starts[-1], selection_key)
                if position.get('retained_doc_id') != doc_id:
                    position.pop('retained_doc_id', None)
                previous, page_col, following = st.columns([0.5, 2, 0.5])
                if previous.button('‹', key='added_previous', help='이전 페이지', disabled=len(starts) == 1, width='stretch'):
                    starts.pop()
                    st.rerun()
                page_col.caption(f"{len(starts)} 페이지 · {len(article_ids)}기사")
                if following.button('›', key='added_next', help='다음 페이지', disabled=not has_next, width='stretch'):
                    starts.append(article_ids[-1])
                    st.rerun()
            sentences = load_added_review_sentences(press, doc_id, version)
            if not sentences:
                st.info("추가검수 문장이 변경되었습니다. 조회 조건을 다시 선택하세요.")
                st.stop()
            article_versions = sorted({row['data_version'] for row in sentences}, reverse=True)
            selected_version = version
            if version is None and len(article_versions) > 1:
                version_key = 'added_article_version_' + hashlib.md5(repr((press, doc_id)).encode()).hexdigest()
                selected_version = st.selectbox('기사 데이터 버전', article_versions, key=version_key)
            sentences = [row for row in sentences if selected_version is None or row['data_version'] == selected_version]
            sentences.sort(key=lambda row: tuple((0, int(part)) if part.isdigit() else (1, part)
                                                for part in row['sentence_id'].split('.')))
            st.info(f"{doc_id} · 추가검수 {len(sentences):,}문장 · {sentences[0]['data_version']}")
            context_key = 'added_context_' + hashlib.md5(repr((press, doc_id)).encode()).hexdigest()
            if st.toggle('전체 기사 문맥 보기', key=context_key):
                context_rows = load_article(press, doc_id)
                if not context_rows:
                    st.info('원본 기사 문맥이 없습니다. 저장된 추가검수 원문은 아래에서 확인할 수 있습니다.')
                else:
                    context_rows.sort(key=lambda item: tuple((0, int(part)) if part.isdigit() else (1, part)
                                                            for part in item['sentence_id'].split('.')))
                    with st.container(border=True, height=300):
                        for context_row in context_rows:
                            st.caption(context_row['sentence_id'])
                            st.markdown(highlighted_form(context_row['form']), unsafe_allow_html=True)
            st.caption("기사의 추가검수 문장을 모두 표시합니다. 붉은 부분은 원문의 변경 구간, 초록 부분은 수정 결과입니다.")

            #---------------------------------------------------------------------------------------------------------
            # 추가검수 - 원문 비교·문장 편집 및 검수 완료
            #---------------------------------------------------------------------------------------------------------
            for index, row in enumerate(sentences, start=1):
                identity = (reviewer, row['data_version'], row['press'], row['doc_id'], row['sentence_id'])
                source_version_matches = row.get('is_source_version', True)
                widget_key = 'added_modified_' + hashlib.md5(repr(identity).encode()).hexdigest()
                snapshot_key = widget_key + '_snapshot'
                conflict = st.session_state.get('added_review_conflicts', {}).get(widget_key)
                if not conflict and st.session_state.get(snapshot_key) != row['row_version']:
                    st.session_state[widget_key] = row['modified_form'] if row['modified_form'] is not None else row['original_form'] or ''
                    st.session_state[snapshot_key] = row['row_version']
                st.session_state[widget_key + '_row_version'] = row['row_version']
                original = row['original_form'] or ''
                current = st.session_state.get(widget_key, original)
                before, after = comparison_forms(original, current)
                with st.container(border=True):
                    if row['review_status'] == '완료':
                        st.success(f"문장 {index:02d} · {row['sentence_id']} · {'수정완료' if row['is_modified'] else '이상없음'}")
                    else:
                        st.markdown(f"`문장 {index:02d} · {row['sentence_id']}` `검수상태: 미완료`")
                    if not source_version_matches:
                        st.warning('기존 검수 실행 버전의 행입니다. 원본 버전 통합 승인 전에는 조회만 가능합니다.')
                    change = row.get('last_change') or {}
                    if change.get('보류사유') and (change.get('검수문') == row['modified_form']
                            or change.get('검수문') is None and row['modified_form'] == original):
                        st.caption('미완료 사유 · ' + ' / '.join(change['보류사유']))
                    left, right = st.columns(2, gap='medium')
                    with left:
                        st.markdown('**원문**')
                        st.markdown(before, unsafe_allow_html=True)
                    with right:
                        st.markdown('**수정문**')
                        st.markdown(after, unsafe_allow_html=True)
                    st.text_area(
                        '수정문 입력', key=widget_key, height=110, persist_state='session',
                        disabled=not source_version_matches,
                        on_change=save_additional_sentence, args=(row, widget_key, reviewer, '미완료', position),
                    )
                    if conflict:
                        st.warning(conflict + ' 입력 중인 수정문은 보존되어 있습니다.')
                        st.button('최신 내용 불러오기', key=widget_key + '_reload',
                                  on_click=reload_additional_sentence, args=(row, widget_key))
                    action_col, no_issue_col = st.columns(2)
                    action_col.button(
                        '재수정완료' if row['review_status'] == '완료' else '수정완료',
                        key=widget_key + '_complete', width='stretch', type='primary',
                        disabled=not source_version_matches or bool(conflict) or current == original,
                        on_click=save_additional_sentence, args=(row, widget_key, reviewer, '완료', position),
                    )
                    no_issue_col.button(
                        '이상없음', key=widget_key + '_normal', width='stretch',
                        disabled=not source_version_matches or bool(conflict) or current != original,
                        on_click=save_additional_sentence, args=(row, widget_key, reviewer, '완료', position),
                    )
                    st.caption(f"저장 담당자: {row.get('assignee') or '미배정'} · 현재 검수자: {reviewer}")
        except Exception as exc:
            st.error(f"추가검수 조회 실패: {exc}")
