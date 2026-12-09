
# -*- coding: utf-8 -*-
"""NER 검수 화면"""
import sys
import streamlit as st
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# 실행 중 코드를 갱신한 경우 Streamlit에 남아 있는 이전 설정을 먼저 교체한다.
# 세션과 검수 입력은 유지하며, 관련 SQL 상수도 같은 설정으로 다시 구성한다.
import importlib
from src.config import source_versions as source_versions_config

if (not hasattr(source_versions_config, 'REVIEW_ALL_VERSION')
        or not hasattr(source_versions_config, 'response_press_sql')
        or source_versions_config.DERIVED_SOURCE_VERSIONS.get('20261208_191642_경기일보') != 'review_ner_tagged_2'
        or source_versions_config.DERIVED_SOURCE_VERSIONS.get('20261208_191312_강원일보') != 'review_ner_tagged_1.1'):
    importlib.reload(source_versions_config)
    for module_name in (
        'source_access', 'review_targets', 'automatic_review_scope',
        'dashboard_snapshot', 'review_statistics', 'entity_catalog',
        'review_source_data', 'article_reviews', '_article_list_state',
    ):
        cached_module = sys.modules.get(f'src.ner_review_app.modules.{module_name}')
        if cached_module is not None:
            importlib.reload(cached_module)


st.set_page_config(
    page_title="NER 검수",
    page_icon="📖",
    layout="wide",
)

from src.ner_review_app.modules.reviewer_auth import (
    REVIEWER_QUERY_PARAM,
    REVIEWER_TOKEN_QUERY_PARAM,
    authenticate_reviewer,
    get_authenticated_reviewer,
)
from src.ner_review_app.modules.source_access import render_source_selector

# 첫 화면
def home():
    with st.container(border=True):
        st.markdown("**NER 검수 시작하기**")
        authenticate_reviewer()
        st.markdown("**화이트 모드** 사용을 권장합니다.")

    st.html("""
        <style>
        .st-key-home_user_guide .stMarkdown h1 { font-size: 1.375rem; }
        .st-key-home_user_guide .stMarkdown h2 { font-size: 1.125rem; }
        .st-key-home_user_guide .stMarkdown h3 { font-size: 1rem; }
        .st-key-home_user_guide .stMarkdown :is(p, li, th, td) {
            font-size: 0.9rem;
            line-height: 1.55;
        }
        </style>
    """)
    with st.expander("사용 안내서", expanded=True, key="home_user_guide"):
        guide_path = Path(__file__).with_name("USER_GUIDE.md")
        st.markdown(guide_path.read_text(encoding="utf-8"), unsafe_allow_html=True)
    # st.divider()
    # st.markdown("")
    # st.markdown("**💡 검수 화면에 대한 설명입니다.**")
    # st.markdown("""
    # | 메뉴 | 검수할 내용 | 작업 방법 |
    # | --- | --- | --- |
    # | 휴먼검수 | LLM이 판정한 결과와 오류 의심 문장 | 원문과 수정 제안을 비교해 문장별로 판단합니다. |
    # | 계엄기사 | 계엄 관련 기사의 검수 대상 문장 | 문맥을 확인하고 개체명과 태그를 직접 검수합니다. |
    # | 일괄처리 | 오태깅이 의심되어 태그 제거 대상으로 모은 문장 | 현재 페이지의 일괄처리 결과를 확인한 뒤 일괄저장합니다. |
    # """)
    # st.markdown("")
    # st.markdown("**💡 조회 조건에 대한 설명입니다.**")
    # st.markdown("""
    # 1. **담당** 언론사 선택
    # 2. **검수결과**는 오류 선택
    # 3. **검수상태**는 미완료 선택
    # 4. 필요한 경우 기사ID 또는 문장ID 검색, 오류유형 선택
    # 5. 개체명 목록 기준 검수를 통해 **출현빈도가 높은 개체명**을 우선적으로 검수
    # 6. **기사목록**에서 기사를 선택하세요. 목록의 건수는 현재 조건에 맞는 고유 기사 수입니다.

    # ※ 휴먼검수는 룰 검출 이력이 있는 기사를 조회합니다. LLM 오류 개체가 있는 기사는 오류, 나머지는 정상으로 분류하며, 같은 조회 조건에서 정상 + 오류 = 전체입니다.

    # ※ 오류 기사는 LLM이 오류로 판정한 검수 문장, 정상 기사는 룰 검출 문장을 보여줍니다.

    # ※ 휴먼검수의 검수 상태(전체·미완료·완료)는 사람이 검수를 마쳤는지를 나타냅니다.
    # """)
    # st.markdown("")
    # st.markdown("**💡 검수가 완료된 문장을 저장하는 방법에 대한 설명입니다.**")
    # st.markdown("""
    # 1. 원문의 **강조 표시**와 오른쪽의 **검수 참고 정보**를 함께 확인하여 검수합니다.
    # 2. 수정이 필요하면 **수정문**을 편집하고 수정완료를 누르세요. 수정할 필요가 없으면 이상없음을 누르세요.
    # 3. 휴먼검수와 계엄기사는 수정완료를 누르면 해당 문장의 결과가 저장됩니다.**이미 완료한 문장**을 다시 고쳤다면 재수정완료를 누르세요.
    # 4. 문맥이 더 필요하면 전체 기사보기를 누르세요. 검수 대상만 보기를 누르면 대상 문장 중심으로 돌아옵니다.

    # ※ 기사의 검수 대상 문장을 모두 저장 완료하면 해당 기사가 완료로 분류됩니다.

    # ※ 일괄처리 검증은 소희가 합니다.
    # """)
    # st.markdown("")
    # st.markdown("**💡 기타 화면에 대한 설명입니다.**")
    # st.markdown("""
    # | 메뉴 | 사용할 때 |
    # | --- | --- |
    # | 검수현황 | 언론사별, 언론사·검수방식별 진행 상황을 확인할 때 사용합니다. 담당자 배정 탭에서는 조건별 배정/재배정이 필요할 때 사용합니다. |
    # | 기사조회 | 원본 기사 중 전체 검수 대상에 포함되지 않은 기사를 표본으로 확인할 때 사용합니다. |
    # | 개체명목록 | 개체명의 출현 빈도를 확인할 때 사용합니다. 수정완료 결과의 재집계가 필요할 때 사용합니다. |
    # """)

# 페이지 등록
pages = [
    st.Page(
        home,
        title="홈",
        icon="💁‍♀️",
        default=True,
    ),
    st.Page(
        "pages/2_dashboard.py",
        title="검수현황",
        icon="✍️",
    ),
    st.Page(
        "pages/5_unassigned_articles.py", 
        title="기사조회", 
        icon="📚"
    ),
    st.Page(
        "pages/6_entity_catalog.py",
        title="개체명목록",
        icon="📚",
    ),
    st.Page(
        "pages/1_ner.py",
        title="휴먼검수",
        icon="1️⃣",
    ),
    st.Page(
        "pages/3_martial_review.py",
        title="계엄기사",
        icon="2️⃣",
    ),
    st.Page(
        "pages/4_batch_review.py",
        title="자동검수",
        icon="3️⃣",
    )
]

#---------------------------------------------------------------------------------------------------------
# 기능 - 담당자 로그아웃 및 인증 정보 해제
#---------------------------------------------------------------------------------------------------------
def logout_reviewer():
    st.session_state.clear()
    for key in (REVIEWER_QUERY_PARAM, REVIEWER_TOKEN_QUERY_PARAM):
        if key in st.query_params:
            del st.query_params[key]
    st.session_state["logout_requested"] = True


# 사이드바 - 모든 화면의 공통 담당자 정보 및 데이터 버전
assignee = get_authenticated_reviewer()
if assignee:
    with st.sidebar:
        name_col, logout_col = st.columns([3, 1], vertical_alignment="center")
        name_col.caption(f"담당자: {assignee}")
        logout_col.button(
            "로그아웃", key="reviewer_logout", type="tertiary",
            help="로그인 정보를 해제하고 홈으로 이동합니다.", on_click=logout_reviewer,
        )


# 왼쪽 사이드바 메뉴 구성
navigation = st.navigation(pages, position="sidebar")
if st.session_state.pop("logout_requested", False):
    st.switch_page(pages[0])

quality_mode = False
if navigation.title == '자동검수':
    reviewer = authenticate_reviewer()
    quality_mode = st.sidebar.radio('자동검수 구분', ['일반검수', '품질검증'],
                                    key='validation_quality_mode', horizontal=True) == '품질검증'
active_source = render_source_selector(assignee)

def pending_review_input():
    # 이전 화면에서 제출에 실패한 입력은 사용자가 처리할 때까지 기존 폼에서 유지한다.
    for key in st.session_state:
        if key.startswith('review_work_') and key.endswith('_expected'):
            field = key.removesuffix('_expected')
            row = st.session_state[key]
            original = row['modified_form'] if row['modified_form'] is not None else row['original_form']
            if st.session_state.get(field+'_error') or st.session_state.get(field,original)!=original:
                return True
    return False


if quality_mode:
    from execution.quality_screen import render_quality
    render_quality(reviewer)
elif active_source != 'all_pass_ner_tagged_5' and navigation.title in ('휴먼검수','계엄기사','자동검수') and pending_review_input():
    import runpy
    runpy.run_path(str(Path(__file__).parent / 'pages/review_data.py'), init_globals={
        'REVIEW_WORK_METHOD': {'휴먼검수':'LLM검수','계엄기사':'휴먼검수','자동검수':'일괄처리'}[navigation.title],
    })
else:
    navigation.run()
