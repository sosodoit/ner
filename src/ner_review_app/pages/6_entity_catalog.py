# -*- coding: utf-8 -*-
"""대용량 개체명 목록 조회 및 완료된 기사 단위 재집계"""
#---------------------------------------------------------------------------------------------------------
# 기본 설정 - 라이브러리 불러오기
#---------------------------------------------------------------------------------------------------------
import sys
import pandas as pd
import streamlit as st
from pathlib import Path

#---------------------------------------------------------------------------------------------------------
# 기본 설정 - 프로젝트 경로 및 모듈 불러오기
#---------------------------------------------------------------------------------------------------------
PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.ner_review_app.modules.entity_catalog import (
    catalog_ready,
    catalog_build_status,
    catalog_available,
    check_admin_password,
    load_catalog_page,
    load_catalog_presses,
    load_locations,
    prepare_catalog,
)
from src.config.source_versions import SOURCE_LABELS, source_version_sql, selected_source_versions, VISIBLE_SOURCE_VERSION
from src.ner_review_app.modules.source_access import selected_source
from src.ner_review_app.modules.postgredb import get_postgre_connect
from src.ner_review_app.modules.entity_refresh_jobs import load_pending_summary, refresh_press

source_version = selected_source()


def run_catalog_refresh(press, password, *, limit=None, doc_id=None):
    progress = st.progress(0.0, text='재집계 대상을 확인하고 있습니다.')
    def update(processed, total, completed, failed):
        progress.progress(processed / total if total else 1.0,
            text=f'{processed:,} / {total:,}기사 · 완료 {completed:,} · 실패 {failed:,} · DB 응답에 따라 속도 조절 중')
    try:
        versions = list(selected_source_versions(source_version))
        if doc_id:
            with get_postgre_connect() as connection:
                connection.execute('SET TRANSACTION READ ONLY')
                versions = [row['data_version'] for row in connection.execute(
                    'SELECT DISTINCT data_version FROM public.ner_documents WHERE data_version=ANY(%s) AND publisher=%s AND doc_id=%s',
                    (versions,press,doc_id)).fetchall()]
            if not versions:
                raise ValueError('선택한 데이터에 없는 기사입니다.')
        result = dict(completed=0,failures=[],total=0,mentions=0)
        remaining = limit
        for version in versions:
            part = refresh_press(press,password,limit=remaining,doc_id=doc_id,on_progress=update,source_version=version)
            for field in ('completed','total','mentions'):
                result[field] += part[field]
            result['failures'].extend(part['failures'])
            if remaining is not None:
                remaining -= part['total']
                if remaining <= 0:
                    break
    except Exception as exc:
        st.error(f'재집계 실행 실패: {exc}')
        return
    finally:
        progress.empty()
    result['press'] = press
    st.session_state['catalog_batch_result'] = result
    load_catalog_press_options.clear()
    st.rerun()


#---------------------------------------------------------------------------------------------------------
# 기능 - 수정완료 기사의 언론사 조회
#---------------------------------------------------------------------------------------------------------
@st.cache_data(ttl=3600, show_spinner=False)
def load_review_presses(source_version):
    with get_postgre_connect() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            rows = cursor.execute(
                f"""
                SELECT DISTINCT press FROM public.ner_human_review
                WHERE {source_version_sql('data_version')} = ANY(%s)
                  AND review_status = '완료' AND is_modified
                UNION
                SELECT DISTINCT press FROM public.ner_human_review_add
                WHERE {source_version_sql('data_version')} = ANY(%s)
                  AND review_status = '완료' AND is_modified
                ORDER BY press
                """,
                (list(selected_source_versions(source_version)), list(selected_source_versions(source_version))),
            ).fetchall()
    return [row["press"] for row in rows]


@st.cache_data(ttl=300, show_spinner=False)
def load_catalog_press_options(source_version):
    return load_catalog_presses(source_version)


#---------------------------------------------------------------------------------------------------------
# 상단 - 개체명 목록 안내 및 준비 결과 표시
#---------------------------------------------------------------------------------------------------------
with st.container(border=True):
    st.markdown("**개체명 목록**")
    st.caption(SOURCE_LABELS[source_version])
    # st.caption("개체명 빈도와 출현 위치를 페이지 단위로 조회합니다.")
setup_message = st.session_state.pop("catalog_setup_message", None)
if setup_message:
    st.success(setup_message)

#---------------------------------------------------------------------------------------------------------
# 기본 설정 - 개체명 목록 준비 상태 확인
#---------------------------------------------------------------------------------------------------------
try:
    ready = catalog_ready()
except Exception as exc:
    st.error(f"개체명 목록 상태 조회 실패: {exc}")
    st.stop()

#---------------------------------------------------------------------------------------------------------
# 기본 설정 - 개체명 목록 인덱스 준비
#---------------------------------------------------------------------------------------------------------
if not ready:
    st.info("언론사별 빈도 집계와 목록 조회에 필요한 테이블·인덱스 준비가 필요합니다.")
    setup_password = st.text_input("관리 비밀번호", type="password", key="catalog_setup_password")
    if st.button("개체명 목록 테이블·인덱스 준비"):
        try:
            with st.spinner("언론사별 빈도와 인덱스를 준비하고 있습니다. 데이터 규모에 따라 시간이 걸릴 수 있습니다."):
                prepare_catalog(setup_password)
            load_catalog_press_options.clear()
            st.session_state["catalog_setup_message"] = "언론사별 빈도 테이블과 인덱스 준비가 끝났습니다."
            st.rerun()
        except Exception as exc:
            st.error(f"인덱스 준비 실패: {exc}")
    st.stop()

#---------------------------------------------------------------------------------------------------------
# 본문 - 탭 구성
#---------------------------------------------------------------------------------------------------------
if not catalog_available(source_version):
    st.info('선택한 데이터의 개체명 목록이 아직 생성되지 않았습니다.')
    st.stop()

catalog_tab, refresh_tab = st.tabs(["개체명 조회", "수정완료 기사 재집계"], key='entity_catalog_tab', on_change='rerun')

if catalog_tab.open:
    with catalog_tab:
        #---------------------------------------------------------------------------------------------------------
        # 개체명 조회 - 검색 조건 및 페이지 초기화
        #---------------------------------------------------------------------------------------------------------
        try:
            catalog_press = st.selectbox(
                "언론사", [None, *load_catalog_press_options(source_version)],
                format_func=lambda value: "전체 언론사" if value is None else value,
                key="catalog_press",
            )
        except Exception as exc:
            st.error(f"언론사 목록 조회 실패: {exc}")
            st.stop()
        entity_search = st.text_input("개체명 · 분류 검색", placeholder="개체명 또는 분류의 일부 입력").strip()
        entity_type = st.selectbox("분류", ["전체", "PS", "LC", "OG", "AF", "DT", "EV"])
        if (
            st.session_state.get("catalog_source_version") != source_version
            or st.session_state.get("catalog_search") != entity_search
            or st.session_state.get("catalog_entity_type") != entity_type
            or st.session_state.get("catalog_selected_press") != catalog_press
        ):
            st.session_state["catalog_source_version"] = source_version
            st.session_state["catalog_search"] = entity_search
            st.session_state["catalog_entity_type"] = entity_type
            st.session_state["catalog_selected_press"] = catalog_press
            st.session_state["catalog_page_starts"] = [None]
            st.session_state["catalog_location_starts"] = [None]
        starts = st.session_state["catalog_page_starts"]
        #---------------------------------------------------------------------------------------------------------
        # 개체명 조회 - 출현빈도 목록 표시
        #---------------------------------------------------------------------------------------------------------
        try:
            rows = load_catalog_page(
                starts[-1], entity_search, 51,
                entity_type=None if entity_type == "전체" else entity_type,
                press_id=catalog_press, source_version=source_version,
            )
            visible = rows[:50]
            st.dataframe(
                pd.DataFrame(visible).rename(columns={
                    "entity_name": "개체명", "entity_type": "분류", "mention_count": "출현빈도",
                }),
                hide_index=True,
                width="stretch",
            )
            #---------------------------------------------------------------------------------------------------------
            # 개체명 조회 - 목록 페이지 이동
            #---------------------------------------------------------------------------------------------------------
            previous, following = st.columns(2)
            if previous.button("이전", key="catalog_previous", disabled=len(starts) == 1):
                starts.pop()
                st.rerun()
            with following.container(horizontal=True, horizontal_alignment="right"):
                if st.button("다음", key="catalog_next", disabled=len(rows) <= 50):
                    last = visible[-1]
                    starts.append((last["mention_count"], last["entity_name"], last["entity_type"]))
                    st.rerun()

            #---------------------------------------------------------------------------------------------------------
            # 개체명 조회 - 출현 위치 대상 선택
            #---------------------------------------------------------------------------------------------------------
            if visible:
                selected = st.selectbox(
                    "출현 위치를 볼 개체명",
                    range(len(visible)),
                    format_func=lambda i: f"{visible[i]['entity_name']} · {visible[i]['entity_type']} ({visible[i]['mention_count']:,})",
                )
                entity = visible[selected]
                entity_key = (entity["entity_name"], entity["entity_type"])
                location_key = (source_version, catalog_press, *entity_key)
                if st.session_state.get("catalog_location_entity") != location_key:
                    st.session_state["catalog_location_entity"] = location_key
                    st.session_state["catalog_location_starts"] = [None]
                location_starts = st.session_state["catalog_location_starts"]
                #---------------------------------------------------------------------------------------------------------
                # 개체명 조회 - 출현 위치 목록 표시
                #---------------------------------------------------------------------------------------------------------
                locations = load_locations(*entity_key, location_starts[-1], 51, press_id=catalog_press, source_version=source_version)
                # st.caption(f"출현 위치 {len(location_starts)}페이지")
                st.dataframe(
                    pd.DataFrame(locations[:50]).rename(columns={
                        "press_id": "언론사", "file_id": "파일ID", "doc_id": "기사ID",
                        "data_version": "데이터버전",
                        "paragraph_id": "문단ID", "sentence_id": "문장ID", "mention_count": "출현빈도",
                    }),
                    hide_index=True,
                    width="stretch",
                )
                #---------------------------------------------------------------------------------------------------------
                # 개체명 조회 - 출현 위치 페이지 이동
                #---------------------------------------------------------------------------------------------------------
                location_previous, location_next = st.columns(2)
                if location_previous.button("이전", disabled=len(location_starts) == 1):
                    location_starts.pop()
                    st.rerun()
                with location_next.container(horizontal=True, horizontal_alignment="right"):
                    if st.button("다음", disabled=len(locations) <= 50):
                        last = locations[49]
                        location_starts.append((last["doc_id"], last["sentence_id"], last['data_version']))
                        st.rerun()
        except Exception as exc:
            st.error(f"개체명 조회 실패: {exc}")

if refresh_tab.open:
    with refresh_tab:
        if catalog_build_status(source_version) not in (None, "completed"):
            st.info("선택한 데이터의 전체 개체명 목록 생성을 완료한 후 재집계할 수 있습니다.")
            st.stop()
        #---------------------------------------------------------------------------------------------------------
        # 기사 재집계 - 처리 기준 안내 및 이전 결과 표시
        #---------------------------------------------------------------------------------------------------------
        st.caption("수정 완료 문장을 반영하여 기사 전체의 출현 목록·위치와 전체·언론사별 빈도를 한 트랜잭션에서 갱신합니다.")
        refresh_message = st.session_state.pop("catalog_refresh_message", None)
        if refresh_message:
            st.success(refresh_message)
        batch_result = st.session_state.get("catalog_batch_result")
        if batch_result:
            st.caption(f"최근 실행 결과 · {batch_result.get('press', '')}")
            if batch_result["completed"]:
                st.success(f"{batch_result['completed']:,}기사 재집계를 마쳤습니다.")
            if batch_result["failures"]:
                st.warning(f"{len(batch_result['failures']):,}기사는 재집계하지 못했습니다. 성공한 기사는 반영되었으며, 실패한 기사는 대기 대상으로 남습니다.")
                st.dataframe(pd.DataFrame(batch_result["failures"]), hide_index=True, width="stretch")
        #---------------------------------------------------------------------------------------------------------
        # 기사 재집계 - 언론사 및 처리 건수 선택
        #---------------------------------------------------------------------------------------------------------
        try:
            summary = None
            try:
                summary = load_pending_summary(source_version=source_version)
            except Exception as exc:
                st.warning(f'전체 대기 현황 조회 실패: {exc} · 선택 언론사의 현황은 별도로 조회합니다.')
            summary_by_press = {r['press']:r for r in summary or []}
            presses = sorted(set(load_review_presses(source_version)) | {p for p in summary_by_press if p})
            if not presses:
                st.info("수정완료된 검수 문장이 없습니다.")
            else:
                title_col, reload_col = st.columns([5,1])
                title_col.markdown('**언론사별 재집계 대기 현황**')
                reload_col.button('새로고침', key='catalog_pending_reload', on_click=load_pending_summary.clear)
                if summary is not None:
                    st.dataframe(pd.DataFrame([
                        {'언론사':p,'대기 기사':int(summary_by_press.get(p,{}).get('article_count',0)),
                         '대기 문장':int(summary_by_press.get(p,{}).get('sentence_count',0))} for p in presses
                    ]), hide_index=True, width='stretch')
                st.caption('기사·문장은 중복을 제외한 건수입니다. 대기 현황은 최대 30초 간격으로 갱신됩니다.')
                press = st.selectbox("언론사", presses, key="catalog_review_press")
                selected_summary = summary_by_press.get(press,{}) if summary is not None else None
                if selected_summary is None:
                    try:
                        selected_summary = next(iter(load_pending_summary(press, source_version)), {})
                    except Exception as exc:
                        st.warning(f'선택 언론사 대기 현황 조회 실패: {exc}')
                article_count = int(selected_summary.get('article_count',0)) if selected_summary is not None else None
                article_metric, sentence_metric = st.columns(2)
                article_metric.metric('선택 언론사 대기 기사',f'{article_count:,}' if article_count is not None else '조회 불가')
                sentence_metric.metric('선택 언론사 대기 문장',f"{int(selected_summary.get('sentence_count',0)):,}" if selected_summary is not None else '조회 불가')
                batch_size = st.selectbox(
                    "한 번에 처리할 기사 수", [50, 100, 250, 500], index=1,
                    key="catalog_refresh_batch_size", format_func=lambda value: f"{value:,}건",
                )
                #---------------------------------------------------------------------------------------------------------
                # 기사 재집계 - 처리 범위 안내
                #---------------------------------------------------------------------------------------------------------
                target_count = min(article_count,batch_size) if article_count is not None else 0
                st.caption(f'일괄 재집계는 최근 수정된 기사부터 최대 {batch_size:,}건을 처리합니다.')
                st.caption('전체 반영은 한 번 실행하면 시작 시점의 대상을 모두 처리합니다. 기사별로 저장하며, 중단 시 완료분은 유지됩니다.')
                #---------------------------------------------------------------------------------------------------------
                # 기사 재집계 - 관리자 확인 및 일괄 재집계
                #---------------------------------------------------------------------------------------------------------
                password_col, batch_button_col, full_button_col = st.columns([3, 2, 2], vertical_alignment="bottom")
                with password_col:
                    password = st.text_input("관리 비밀번호", type="password", key="catalog_refresh_password")
                with batch_button_col:
                    batch_refresh_clicked = st.button(
                        f"대기 기사 {target_count:,}건 일괄 재집계",
                        disabled=not article_count, type="primary", width="stretch",
                    )
                with full_button_col:
                    full_refresh_clicked = st.button('선택 언론사 전체 반영',disabled=not article_count,type='primary',width='stretch')
                if batch_refresh_clicked or full_refresh_clicked:
                    if not check_admin_password(password):
                        st.error("관리 비밀번호가 올바르지 않습니다.")
                    else:
                        run_catalog_refresh(press,password,limit=None if full_refresh_clicked else batch_size)
                #---------------------------------------------------------------------------------------------------------
                # 기사 재집계 - 기사 ID 지정 재처리
                #---------------------------------------------------------------------------------------------------------
                st.divider()
                st.markdown("**특정 기사 재처리**")
                article_col, article_button_col = st.columns([4, 2], vertical_alignment="bottom")
                with article_col:
                    doc_id = st.text_input("기사 ID 직접 지정", placeholder="기사 ID 직접 지정", label_visibility="collapsed")
                with article_button_col:
                    article_refresh_clicked = st.button(
                        "지정 기사 재집계", disabled=not doc_id.strip(),
                        type="primary", width="stretch",
                    )
                if article_refresh_clicked:
                    run_catalog_refresh(press,password,doc_id=doc_id.strip())
        except Exception as exc:
            st.error(f"재집계 화면 조회 실패: {exc}")
