# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 리뷰데이터 문장 검수
# * 작성일: 2026-12-09
# * 설명: 1차·1.1차 합산 검수 및 원본 버전을 보존한 수정·저장
# ***************************************************
import hashlib
from execution.quality_screen import regular_panel
from src.ner_review_app.modules.review_reasons import (
    load_review_reasons, review_reason_key, render_review_reference_styles,
    prepare_review_focus, apply_review_focus,
)
import streamlit as st

from src.config.source_versions import SOURCE_LABELS
from src.ner_review_app.modules.source_access import selected_source
from src.ner_review_app.modules.reviewer_auth import authenticate_reviewer
from src.ner_review_app.modules.review_work import load_work_presses, load_work_articles, load_work_sentences, load_work_evidence
from src.ner_review_app.modules.review_snapshot import save_human_review
from src.ner_review_app.modules.additional_reviews import save_added_review
from src.ner_review_app.modules.article_reviews import load_article_view, press_from_id
from src.ner_review_app.modules.review_comparison import highlighted_form


def save_work(key, reviewer, no_issue):
    row = st.session_state[key + '_expected']
    form = st.session_state[key]
    if (form != row['original_form']) == no_issue:
        st.session_state[key + '_error'] = '수정한 문장은 수정완료를, 원문을 유지한 문장은 이상없음을 눌러주세요.'
        return
    try:
        if row['storage'] == 'human':
            save_human_review(row,form,'완료',reviewer,operation='리뷰데이터 문장 검수')
        else:
            save_added_review(row,form,'완료',reviewer,operation='리뷰데이터 추가검수')
    except Exception as exc:
        st.session_state[key + '_error'] = str(exc) + ' 입력 내용은 보존했습니다.'
    else:
        st.session_state.pop(key, None)
        st.session_state.pop(key + '_expected', None)
        st.session_state.pop(key + '_error', None)
        st.session_state['review_work_message'] = '문장 검수 결과를 저장했습니다.'


reviewer = authenticate_reviewer()
source = selected_source()
method = REVIEW_WORK_METHOD
title = {'LLM검수':'휴먼검수','휴먼검수':'계엄기사','일괄처리':'자동검수'}[method]
prefix = 'review_work_' + hashlib.sha256((source+method).encode()).hexdigest()[:10]
st.markdown(f'**{title}**')
st.caption(SOURCE_LABELS[source])
presses = load_work_presses()
if not presses:
    st.info('등록된 검수 대상이 없습니다.')
    st.stop()
search = st.sidebar.text_input('기사ID 또는 문장ID 검색', key=prefix+'_search').strip()
inferred = press_from_id(search)
if inferred in presses and st.session_state.get(prefix+'_last_search') != search:
    st.session_state[prefix+'_press'] = inferred
st.session_state[prefix+'_last_search'] = search
press = st.sidebar.selectbox('언론사',presses,key=prefix+'_press')
status = st.sidebar.radio('검수상태',['전체','미완료','완료'],index=1,key=prefix+'_status')
filter_key = (source,method,press,status,search)
if st.session_state.get(prefix+'_filters') != filter_key:
    st.session_state[prefix+'_starts'] = [('', '')]
st.session_state[prefix+'_filters'] = filter_key
starts = st.session_state.setdefault(prefix+'_starts',[('', '')])
articles = load_work_articles(press,method,status,search,starts[-1])
if not articles:
    st.info('조건에 맞는 검수 대상 기사가 없습니다.')
    if len(starts)>1 and st.sidebar.button('이전',key=prefix+'_empty_previous'):
        starts.pop()
        st.rerun()
    st.stop()
st.sidebar.caption(f"검수 대상 {articles[0]['article_count']:,}기사")
keys = [(row['doc_id'],row['source_data_version']) for row in articles[:10]]
if st.session_state.get(prefix+'_article') not in keys:
    st.session_state[prefix+'_article'] = keys[0]
doc_id, original = st.sidebar.radio('기사 목록',keys,format_func=lambda value:value[0],key=prefix+'_article')
previous, following = st.sidebar.columns(2)
if previous.button('이전',disabled=len(starts)==1,key=prefix+'_previous'):
    starts.pop()
    st.rerun()
if following.button('다음',disabled=len(articles)<=10,key=prefix+'_next'):
    starts.append(keys[-1])
    st.rerun()
st.caption(f'{doc_id} · {original}')
message = st.session_state.pop('review_work_message',None)
if message:
    st.success(message)
if st.toggle('전체 기사보기',key=prefix+'_context'):
    with st.container(border=True,height=350):
        for sentence in load_article_view(press,doc_id,selected_source=original):
            st.caption(sentence['sentence_id'])
            st.markdown(highlighted_form(sentence['final_form']),unsafe_allow_html=True)
render_review_reference_styles()
histories = load_review_reasons(press,doc_id)
response, decision = load_work_evidence(press,doc_id,original)
for index,row in enumerate(load_work_sentences(press,method,doc_id,original),1):
    key = prefix + '_' + hashlib.sha256(f"{row['storage']}|{row['data_version']}|{row['sentence_id']}".encode()).hexdigest()[:18]
    if key not in st.session_state:
        st.session_state[key] = row['modified_form'] if row['modified_form'] is not None else row['original_form']
        st.session_state[key+'_expected'] = dict(row)
    history = histories.get(review_reason_key(row), ())
    focus = prepare_review_focus(history,key)
    edit, reference = st.columns([3,1])
    with edit, st.container(border=True):
        label = ('수정완료' if row['is_modified'] else '이상없음') if row['review_status']=='완료' else '미완료'
        st.markdown(f"`문장 {index:02d} · {row['sentence_id']}` `{label}`")
        for title, form in [('원문',row['original_form']),('수정문',st.session_state[key])]:
            st.markdown('**'+title+'**')
            st.markdown(apply_review_focus(form,highlighted_form(form),focus),unsafe_allow_html=True)
        with st.form(key+'_form',border=False):
            st.text_area('수정문 입력',key=key,height=110)
            edited, unchanged = st.columns(2)
            edited.form_submit_button('재수정완료' if row['review_status']=='완료' else '수정완료',on_click=save_work,args=(key,reviewer,False))
            unchanged.form_submit_button('이상없음',on_click=save_work,args=(key,reviewer,True))
        if st.session_state.get(key+'_error'):
            st.warning(st.session_state[key+'_error'])
            if st.button('최신 내용 불러오기',key=key+'_reload'):
                for suffix in ('','_expected','_error'):
                    st.session_state.pop(key+suffix,None)
                st.rerun()
    with reference:
        regular_panel(row,key,history,focus,response,decision)
