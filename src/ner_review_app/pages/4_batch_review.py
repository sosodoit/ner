# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 자동검수
# * 작성일: 2026-12-02
# * 설명: 일괄처리 화면 구성으로 추가검수 결과를 함께 검증
# ***************************************************
import hashlib
import html
import streamlit as st
from src.ner_review_app.modules.rule_details import collect_rule_detections, render_rule_detections

from src.ner_review_app.modules.reviewer_auth import authenticate_reviewer, ALL_REVIEWERS
from src.ner_review_app.modules.auto_validation import (
    load_validation_presses, load_validation_articles, load_validation_sentences,
    load_validation_context, save_batch_validation,
)
from src.ner_review_app.modules.additional_reviews import save_added_review
from src.ner_review_app.modules.article_reviews import press_from_id
from src.ner_review_app.modules.review_completion import validation_article_complete, select_after_completion
from src.ner_review_app.modules.review_comparison import highlighted_form, comparison_forms
from src.ner_review_app.modules.review_reasons import load_review_reasons, review_reason_key, render_review_assistant, render_review_reference_styles
from src.ner_review_app.modules.review_reasons import prepare_review_focus, apply_review_focus
from src.ner_review_app.modules._article_list_state import get_article_list_state, render_article_selector


from src.config.source_versions import VISIBLE_SOURCE_VERSION, selected_source_versions
from src.ner_review_app.modules.source_access import selected_source

review_data = selected_source() != VISIBLE_SOURCE_VERSION
if review_data:
    from src.ner_review_app.modules import versioned_auto
    from src.ner_review_app.modules.versioned_auto import (
        load_validation_presses, load_validation_articles, load_validation_sentences,
    )


def article_label(value):
    if isinstance(value,str):
        return value
    doc,original = value
    return f"{doc} · {original.removeprefix('review_ner_tagged_')}차" if doc in duplicate_ids else doc


def save_sentence(row, key, reviewer, no_issue, position, storage, completion_status, context_key):
    if st.session_state.get(key + '_conflict'):
        return
    form = st.session_state[key]
    changed = form != (row['original_form'] or '')
    if changed == no_issue:
        st.session_state[key + '_error'] = '수정한 문장은 수정완료를, 수정하지 않은 문장은 이상없음을 눌러주세요.'
        return
    status = '완료'
    try:
        expected = dict(row, row_version=st.session_state.get(key + '_version', row['row_version']))
        form = st.session_state[key]
        if row['storage'] == 'add':
            version = save_added_review(expected, form, status, reviewer, assigned_only=not review_data)
        elif review_data:
            from src.ner_review_app.modules.review_snapshot import save_human_review
            version = save_human_review(expected,form,status,reviewer,operation='리뷰데이터 문장 검수',required_method='일괄처리')
        else:
            version = save_batch_validation(expected, form, status, reviewer)
        st.session_state[key + '_version'] = version
        st.session_state[key + '_snapshot'] = version
        st.session_state[key + '_row'] = dict(
            expected, row_version=version, modified_form=form,
            review_status=status, is_modified=form != (row['original_form'] or ''),
        )
        st.session_state[key + '_saved'] = True
        st.session_state.pop(key + '_error', None)
        position.pop('completion_check_failed_doc_id', None)
        if st.session_state.get(context_key):
            position['refresh_context'] = True
    except Exception as exc:
        st.session_state[key + '_conflict'] = str(exc)
        return
    if completion_status == '미완료':
        try:
            if review_data:
                done = versioned_auto.complete(ALL_REVIEWERS if reviewer=='김소희' else reviewer,
                    row['press'],row['doc_id'],row['source_data_version'],storage)
            else:
                done = validation_article_complete(row['press'], row['doc_id'], reviewer, storage)
            if done:
                position['completed_doc_id'] = (row['doc_id'],row['source_data_version']) if review_data else row['doc_id']
        except Exception:
            position['completion_check_failed_doc_id'] = (row['doc_id'],row['source_data_version']) if review_data else row['doc_id']
            st.session_state[key + '_error'] = '문장은 저장되었습니다. 기사 완료 여부를 확인하지 못해 현재 기사에 머무릅니다.'


def reload_sentence(row, key, reviewer):
    try:
        latest = load_validation_sentences(
            ALL_REVIEWERS if review_data and reviewer=='김소희' else reviewer,
            row['press'], row['doc_id'], row['data_version'], row['storage'], row['sentence_id'],
            **({'original':row['source_data_version']} if review_data else {}),
        )
        if not latest:
            raise ValueError('문장이 삭제되었거나 담당자가 변경되었습니다. 기사 목록을 다시 조회하세요.')
        row = latest[0]
        st.session_state[key] = row['modified_form'] if row['modified_form'] is not None else row['original_form'] or ''
        st.session_state[key + '_row'] = dict(row)
        st.session_state[key + '_snapshot'] = row['row_version']
        st.session_state[key + '_version'] = row['row_version']
        st.session_state[key + '_saved'] = True
        st.session_state.pop(key + '_conflict', None)
    except Exception as exc:
        st.session_state[key + '_conflict'] = str(exc)


@st.fragment
def render_validation_sentence(index, key, reviewer, position, multiple_versions, storage, completion_status,
                               context_key, reason_history=()):
    if position.get('completed_doc_id') or position.pop('refresh_context', False):
        st.rerun()
    row = st.session_state[key + '_row']
    conflict = st.session_state.get(key + '_conflict')
    original = row['original_form'] or ''
    current = st.session_state.get(key, original)
    before, after = comparison_forms(original, current)
    reason_focus = prepare_review_focus(reason_history, key)
    before = apply_review_focus(original, before, reason_focus)
    after = apply_review_focus(current, after, reason_focus)
    editable = (row['assignee'] == reviewer or (review_data and reviewer=='김소희')) and (row['storage'] == 'batch' or row['is_source_version'])
    edit, reference = st.columns([3, 1])
    with edit, st.container(border=True):
        saved = st.session_state.get(key + '_saved', True)
        if conflict:
            status_label = '저장 실패 · 입력 보존'
        elif not saved:
            status_label = '미완료 · 검수 필요'
        elif row['review_status'] == '완료':
            status_label = '수정완료' if row['is_modified'] else '이상없음'
        else:
            status_label = '미완료 · 검수 필요'
        st.markdown(f"`문장 {index:02d} · {row['sentence_id']}` `{status_label}`")
        if multiple_versions:
            st.caption(f"데이터버전: {row['data_version']}")
        if not editable and row['assignee'] != reviewer:
            st.caption(f"담당자: {row['assignee']} · 조회 전용")
        elif not editable:
            st.warning('원본 버전 통합 승인 전에는 조회만 가능합니다.')
        st.markdown('<div style="margin-bottom:0.35rem; font-weight:600;">원문</div>', unsafe_allow_html=True)
        st.markdown(before, unsafe_allow_html=True)
        st.markdown('<div style="margin-top:0.9rem; margin-bottom:0.35rem; font-weight:600;">수정문</div>', unsafe_allow_html=True)
        st.markdown(after, unsafe_allow_html=True)
        st.markdown("")
        with st.form(key + '_form', border=False, enter_to_submit=False):
            st.text_area('수정문 입력', key=key, height=100, label_visibility='collapsed',
                         persist_state='session', disabled=not editable)
            complete, normal = st.columns(2)
            complete.form_submit_button('재수정완료' if row['review_status'] == '완료' else '수정완료',
                key=key + '_complete', width='stretch', disabled=not editable or bool(conflict),
                on_click=save_sentence, args=(row, key, reviewer, False, position, storage, completion_status, context_key))
            normal.form_submit_button('이상없음', key=key + '_normal', width='stretch',
                disabled=not editable or bool(conflict), on_click=save_sentence,
                args=(row, key, reviewer, True, position, storage, completion_status, context_key))
        if conflict:
            st.warning(conflict + ' 입력 중인 수정문은 보존되어 있습니다.')
            st.button('최신 내용 불러오기', key=key + '_reload', on_click=reload_sentence, args=(row, key, reviewer))
        error = st.session_state.get(key + '_error')
        if error:
            st.error(error)
    with reference, st.container(border=False, key='review_references_' + key):
        with (
            st.expander('애니알어시스턴트(수습)', expanded=False, key=key + '_original'),
            st.chat_message('저는 의심되는 내용을 말씀드려요. 완전히 정확하진 않아요.', avatar=':material/smart_toy:'),
        ):
            st.caption('저는 의심되는 내용을 말씀드려요. 완전히 정확하진 않아요.')
            change = row.get('last_change') or {}
            if not review_data and change.get('보류사유'):
                st.caption('미완료 사유')
                st.text(' / '.join(change['보류사유']))
            rules = row.get('rule_info') or []
            if isinstance(rules, dict):
                rules = [rules]
            errors = row.get('responses') or []
            if not review_data and not errors:
                render_rule_detections(collect_rule_detections(rules))
            for error in errors:
                st.caption('검수대상')
                st.text(error['target_span'] or '대상 표현 없음')
                st.caption('수정 제안')
                corrected = error['corrected_span']
                st.text('수정 제안 없음' if corrected is None else corrected or '삭제')
                st.caption('수정 사유')
                st.text(error['reason'] or '사유 없음')
            st.caption('수정완료 또는 이상없음을 눌러 저장하세요.')
        render_review_assistant(row, key, reason_history, current, focus=reason_focus)


@st.fragment
def render_validation_context(press, doc_id, key, reviewer, original=None):
    if not st.toggle('전체 기사보기', key=key):
        return
    with st.container(border=True, height=300):
        try:
            context = versioned_auto.context(press,doc_id,original) if review_data else load_validation_context(press, doc_id, reviewer)
        except Exception as exc:
            st.error(f'원본 기사 조회 실패: {exc}')
            return
        if not context:
            st.caption('원본 기사 문맥이 없습니다.')
        for sentence in context:
            st.caption(sentence['sentence_id'])
            st.markdown(highlighted_form(sentence['final_form']), unsafe_allow_html=True)


render_review_reference_styles()
reviewer = authenticate_reviewer()
header = st.empty()

try:
    search = st.sidebar.text_input('기사ID 또는 문장ID 검색', key='validation_search',
                                   placeholder='기사ID 또는 문장ID 검색',label_visibility='collapsed').strip()
    press_filter = st.sidebar.container()
    status = st.sidebar.radio('검수상태', ['전체', '미완료', '완료'], index=1, key='validation_status')
    list_reviewer = ALL_REVIEWERS if reviewer == '김소희' else reviewer
    # st.sidebar.caption('담당자 범위: 전체 담당자' if list_reviewer == ALL_REVIEWERS else f'담당자 범위: {reviewer}')
    state = get_article_list_state(('validation', reviewer, list_reviewer, selected_source()) if review_data else ('validation', reviewer, list_reviewer))
    scopes = load_validation_presses(list_reviewer)
    if not scopes:
        press_filter.popover('언론사 (대상 없음)',width='stretch',disabled=True)
        st.sidebar.radio('조회대상',['전체','일괄처리','추가검수'],disabled=True,key='validation_source_empty')
        st.sidebar.markdown('**기사 목록** · 0')
        st.info('조회 가능한 자동검수 대상이 없습니다.')
        st.stop()
    presses = sorted({r['press'] for r in scopes})
    if st.session_state.get('validation_press') not in presses:
        st.session_state['validation_press'] = presses[0]
    if state.get('last_id_search') != search:
        state['last_id_search'] = search
        inferred_press = press_from_id(search)
        if inferred_press in presses:
            st.session_state['validation_press'] = inferred_press
    with press_filter.popover(f"언론사 ({st.session_state['validation_press']})", width='stretch'):
        press = st.radio('언론사 선택', presses, key='validation_press')
    # 버전은 선택하지 않고 전체 조회한다. 저장은 각 행의 원래 버전을 유지한다.
    version = None
    sources = {'전체': None, '일괄처리': 'batch', '추가검수': 'add'}
    if st.session_state.get('validation_source') not in sources:
        st.session_state['validation_source'] = next(iter(sources))
    source = st.sidebar.radio('조회대상', list(sources), key='validation_source')
    storage = sources[source]
    with header.container(border=False):
        st.markdown(f'''
            <style>
            .ner-info {{
                border:1px solid #E2E8F0; border-radius:6px; padding:10px 14px;
                margin-bottom:8px; font-size:14px;
            }}
            .ner-info strong {{color:#222222; font-weight:600;}}
            .ner-info span {{font-weight:500;}}
            </style>
            <div class="ner-info"><strong>언론사</strong> : <span>{html.escape(press)}</span></div>
            <div class="ner-info"><strong>조회대상</strong> : <span>{html.escape(source)}</span></div>
        ''', unsafe_allow_html=True)
    position = state['positions'].setdefault((press, version, storage, status, search), {'starts': ['']})
    starts = position['starts']
    failed_doc = position.get('completion_check_failed_doc_id')
    retained = failed_doc if status == '미완료' and failed_doc == position.get('active_doc_id') else None
    articles, has_next = load_validation_articles(list_reviewer, press, version, storage, status, search, starts[-1], retained)
    duplicate_ids = {r["doc_id"] for r in articles if r.get("copies",1)>1}
    article_ids = [(r['doc_id'],r['source_data_version']) if review_data else r['doc_id'] for r in articles]
    st.sidebar.markdown('''
        <style>
        .st-key-validation_articles div[role="radiogroup"] {gap:1px; padding-bottom:0 !important; margin-bottom:-20px !important;}
        .st-key-validation_articles div[role="radiogroup"] label {padding-top:2px; padding-bottom:2px; min-height:26px;}
        .st-key-validation_articles [data-testid="stButton"] button {min-height:30px; padding:0 4px; border-radius:6px; color:#334155;}
        .st-key-validation_articles [data-testid="stButton"] button:hover {background-color:#e8edf5; color:#1d4ed8;}
        .st-key-validation_articles [data-testid="stButton"] button:disabled {color:#c4cbd5;}
        </style>
    ''', unsafe_allow_html=True)
    with st.sidebar.container(border=False, key='validation_articles'):
        article_count = articles[0].get('article_count', len(article_ids)) if articles else 0
        list_label = ('완료 기사 목록' if list_reviewer is None else
                      '전체 담당자 기사 목록' if list_reviewer == ALL_REVIEWERS else
                      '내 검수 기사 목록' if list_reviewer == reviewer else f'{list_reviewer} 담당 기사 목록')
        st.markdown(f'**{list_label} <code style="color:#475569;">{article_count:,}</code>**', unsafe_allow_html=True)
        if not article_ids:
            if len(starts) > 1:
                starts.pop()
                st.rerun()
            if position.pop('completed_doc_id', None):
                st.info('현재 조회 조건의 미완료 기사를 모두 검수했습니다.')
            else:
                st.info('조건에 맞는 기사가 없습니다.')
            st.stop()
        selection_key = 'validation_article_' + hashlib.md5(repr((reviewer, list_reviewer, press, version, storage, status, search, starts[-1])).encode()).hexdigest()
        select_after_completion(article_ids, position, starts[-1], selection_key)
        chosen = render_article_selector(article_ids, position, starts[-1], selection_key,format_func=article_label)
        doc_id,original = chosen if review_data else (chosen,VISIBLE_SOURCE_VERSION)
        previous, page, following = st.columns([0.5, 2, 0.5])
        previous.button('‹', disabled=len(starts) == 1, help='이전 페이지', width='stretch', on_click=starts.pop)
        first = (len(starts) - 1) * 10 + 1
        last = first + len(article_ids) - 1
        page.markdown(
            f'<div style="text-align:center;font-size:12px;color:#64748b;padding-top:7px;white-space:nowrap;">'
            f'{len(starts)} 페이지 <span style="color:#94a3b8;">({first:,}–{last:,})</span></div>',
            unsafe_allow_html=True,
        )
        following.button('›', disabled=not has_next, help='다음 페이지', width='stretch',
                         on_click=starts.append, args=(article_ids[-1],))

    rows = load_validation_sentences(list_reviewer, press, doc_id, version, storage,
                                     **({'original':original} if review_data else {}))
    if not rows:
        st.info('대상이 변경되었습니다. 조회 조건을 다시 선택하세요.')
        st.stop()
    article_versions = sorted({r['data_version'] for r in rows}, reverse=True)
    rows.sort(key=lambda r: (tuple((0, int(p)) if p.isdigit() else (1, p) for p in r['sentence_id'].split('.')),
                             r['data_version'], r['storage']))
    context_key = selection_key + '_context'
    position.pop('refresh_context', None)
    if list_reviewer is not None or any(row['assignee'] == reviewer for row in rows):
        render_validation_context(press, doc_id, context_key, list_reviewer or reviewer,original)

    # 일괄처리·일괄저장은 잠시 숨김. 기존 구현은 1_ner.py에 주석으로 보존.
    # st.button('일괄처리', on_click=apply_batch_processing, ...)
    # st.button('일괄저장', ...)

    reason_histories = load_review_reasons(press, doc_id)
    if review_data:
        errors = versioned_auto.responses(press,doc_id,original)
        for row in rows:
            row['responses'] = errors.get(row['sentence_id'],[])
    for index, row in enumerate(rows, 1):
        identity = (reviewer, row['storage'], row['data_version'], press, doc_id, row['sentence_id'])
        key = 'validation_edit_' + hashlib.md5(repr(identity).encode()).hexdigest()
        # 기사·필터 변경으로 전체 조회할 때만 DB 상태를 동기화한다.
        if not st.session_state.get(key + '_conflict'):
            st.session_state[key + '_row'] = dict(row)
        if not st.session_state.get(key + '_conflict') and st.session_state.get(key + '_snapshot') != row['row_version']:
            st.session_state[key] = row['modified_form'] if row['modified_form'] is not None else row['original_form'] or ''
            st.session_state[key + '_snapshot'] = row['row_version']
            st.session_state[key + '_version'] = row['row_version']
            st.session_state[key + '_saved'] = True
        render_validation_sentence(
            index, key, reviewer, position, len(article_versions) > 1, storage, status,
            context_key, reason_histories.get(review_reason_key(row), ()),
        )

except Exception as exc:
    st.error(f'자동검수 조회 실패: {exc}')
