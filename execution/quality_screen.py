# -*- coding: utf-8 -*-
"""자동검수 품질검증 및 리뷰데이터 참고정보. 운영 앱에서 명시적으로 선택할 때만 조회한다."""
import hashlib
import html
import json
import re
import uuid
from datetime import datetime
from pathlib import Path

import streamlit as st
from psycopg.errors import QueryCanceled

from execution.quality_reasons import KST, OUTPUT, plain, require
from execution.quality_review_db import TABLES, confirm
from src.config import get_postgre_connect
from src.config.source_versions import selected_source_versions, source_version_sql
from src.ner_review_app.modules.review_lookup import doc_condition
from src.ner_review_app.modules.article_reviews import load_article_view
from src.ner_review_app.modules.postgredb import get_review_read_connection
from src.ner_review_app.modules.review_comparison import comparison_forms, highlighted_form, highlight_reference_targets
from src.ner_review_app.modules.review_reasons import render_review_assistant, render_review_reference_styles
from src.ner_review_app.modules.review_snapshot import invalidate_sentence
from src.ner_review_app.modules.reviewer_auth import get_authenticated_reviewer, is_review_admin
from src.ner_review_app.modules.rule_details import collect_rule_detections, render_rule_detections
from src.ner_review_app.modules.source_access import selected_source, selected_review_versions, require_review_write


def regular_panel(row, key, history, focus, response, decisions):
    with st.container(border=False, key='review_references_'+key):
        with st.expander('애니알어시스턴트(수습)', expanded=False, key=key+'_original'), st.chat_message(
                '저는 의심되는 내용을 말씀드려요. 정확하진 않아요.', avatar=':material/smart_toy:'):
            st.caption('저는 의심되는 내용을 말씀드려요. 정확하진 않아요.')
            render_rule_detections(collect_rule_detections(row.get('rule_info') or []))
            decision = next((d for d in decisions if d['sentence_id']==row['sentence_id']), None)
            if decision:
                for field,label in [('tagging_error_type','태그 오류'),('tagging_merge_needed','태깅 병합 오류'),
                                    ('review_candidate','검수 후보'),('review_reason','검수 사유')]:
                    if decision.get(field) is not None:
                        st.caption(label)
                        st.text(str(decision[field]))
            for item in response:
                if item['sentence_id'] != row['sentence_id']:
                    continue
                st.divider()
                corrected = item['corrected_span']
                st.caption('검수대상')
                st.text(item['target_span'] or '대상 표현 없음')
                st.caption('수정 제안')
                st.text('수정 제안 없음' if corrected is None else corrected or '삭제')
                st.caption('수정 사유')
                st.text(item['reason'] or '사유 없음')
        render_review_assistant(row,key,history,st.session_state[key],focus=focus)


def queue(reviewer, status, search, press=None, article=None):
    versions = selected_review_versions()
    require(reviewer and reviewer==get_authenticated_reviewer(), '로그인 확인 필요')
    owner = None if is_review_admin(reviewer) else reviewer
    search = search.strip().upper()
    parts = []
    params = []
    for table in TABLES:
        query = f"""SELECT '{table}' AS storage, data_version, press, doc_id, sentence_id,
            {source_version_sql('data_version')} AS source_version, review_status, quality_review_status,
            assignee, review_method, xmin::text AS row_version, modified_form, change_log->-1 AS event
            FROM public.{table} AS q WHERE data_version=ANY(%s) AND quality_review_status IS NOT NULL
            AND (%s::text IS NULL OR assignee=%s)"""
        params.extend([versions,owner,owner])
        if status != '전체':
            query += ' AND quality_review_status=ANY(%s)'
            params.append(['수정필요','판단보류'] if status=='미완료' else [status])
        if press:
            query += ' AND press=%s'
            params.append(press)
        if article:
            query += ' AND doc_id=%s AND '+source_version_sql('data_version')+'=%s'
            params.extend(article)
        elif search:
            condition,keys = doc_condition("q",search)
            query += condition
            params.extend(keys)
            query += ' AND (strpos(doc_id,%s)>0 OR strpos(sentence_id,%s)>0)'
            params.extend([search,search])
        parts.append(query)
    sql = ' UNION ALL '.join(parts)
    if not article:
        sql = 'SELECT DISTINCT press,doc_id,source_version FROM ('+sql+') q ORDER BY 1,2,3'
    else:
        sql += ' ORDER BY sentence_id,storage'
    with get_review_read_connection() as c:
        c.execute("SET LOCAL statement_timeout='25s'" if article or search else "SET LOCAL statement_timeout='60s'")
        if article:
            return c.execute(sql,params,prepare=False).fetchall()
        snapshot = c.execute('SELECT pg_current_snapshot()::text AS stamp').fetchone()['stamp']
        return _queue_articles(c,sql,params,reviewer,snapshot)


@st.cache_data(ttl=15, max_entries=32, show_spinner=False)
def _queue_articles(_connection,sql,params,reviewer,snapshot):
    # 사용자·조회 범위·DB 스냅샷이 동일할 때만 목록을 재사용한다.
    return _connection.execute(sql,params,prepare=False).fetchall()


@st.cache_data(show_spinner=False, max_entries=128)
def batch_index(path, size, modified):
    offsets = {}
    with Path(path).open('rb') as stream:
        while True:
            offset = stream.tell()
            line = stream.readline()
            if not line:
                return offsets
            rid = json.loads(line)['record_id']
            require(rid not in offsets, '중복 근거')
            offsets[rid] = offset


def evidence(row):
    event = row['event'] or {}
    rid = event.get('근거')
    require(rid and Path(row['press']).name==row['press'] and row['press'] not in ('.','..'), '연결 근거 없음')
    found = []
    run, batch = event.get('실행'), event.get('배치')
    if run and batch:
        require(Path(run).name==run and run not in ('.','..') and re.fullmatch(r'batch-\d+',batch), '근거 경로 오류')
        paths = (date/row['press']/run/(batch+'.jsonl') for date in OUTPUT.iterdir())
    else:
        paths = (path for date in OUTPUT.iterdir() for path in (date/row['press']).glob('*/batch-*.jsonl'))
    for path in paths:
        if path.is_file() and path.resolve().is_relative_to(OUTPUT.resolve()):
            stat = path.stat()
            offset = batch_index(str(path),stat.st_size,stat.st_mtime_ns).get(rid)
            if offset is None:
                continue
            with path.open('rb') as stream:
                stream.seek(offset)
                record = json.loads(stream.readline())
            raw = {k:v for k,v in record.items() if k not in ('record_id','recorded_at')}
            require(hashlib.sha256(json.dumps(raw,sort_keys=True).encode()).hexdigest()==rid, '근거 파일 변경')
            found.append((record,path))
    require(len(found)==1, '근거 누락 또는 중복')
    r, path = found[0]
    require(r['stage']=='proposed' and r['review_type']=='quality' and r['schema_version']==2
            and all(r[k]==row[k] for k in ('press','doc_id','sentence_id','source_version'))
            and r['quality_result']==event['판정'], '다른 문장 또는 판정의 근거')
    if row['quality_review_status']!='확인완료':
        require(row['quality_review_status']==r['quality_result'] and row['review_status']=='미완료'
                and row['modified_form']==r['before_form'], '검수 상태 변경')
    else:
        require(row['review_status']=='완료' and event['작업']=='사람 확인', '최종 확인 이력 불일치')
    return dict(r,record_directory=str(path.parent),review_refs=[[row['storage'],row['data_version'],row['review_status'],row['row_version']]])


def marked(form, reasons):
    targets = [(p['start'],p['end']) for reason in reasons if (p:=reason.get('position'))]
    return highlight_reference_targets(form,highlighted_form(form),targets)


def quality_panel(r,row,key):
    with st.container(border=False,key='review_references_'+key), st.expander(
            '애니알어시스턴트(품질검증)',expanded=True,key=key+'_assistant'):
        st.caption(r['quality_result']+' · 검증 당시 태깅')
        st.markdown(marked(r['before_form'],r['reasons']),unsafe_allow_html=True)
        st.caption('제안 태깅')
        st.markdown(marked(r['proposed_form'],r['reasons']),unsafe_allow_html=True)
        for reason in r['reasons']:
            st.divider()
            pos = reason.get('position')
            label = {'keep':'유지','change':'수정','hold':'보류'}[reason['kind']]
            st.caption(' · '.join(filter(None,[label,reason.get('error_type'),reason.get('target'),
                       f"{pos['start']}~{pos['end']}자 (끝 제외)" if pos else None])))
            if reason.get('before_tagging') is not None:
                st.text(f"{reason['before_tagging']} → {reason['after_tagging']}")
            st.text(reason['text'])
            if reason.get('context_reason'):
                st.text(reason['context_reason'])
            if reason.get('alternatives'):
                st.caption('보류 대안')
                options = reason['alternatives']
                for option in options if isinstance(options,list) else [options]:
                    st.text(' · '.join(map(str,option.values())) if isinstance(option,dict) else option)
            for ref in reason.get('confirmed_rule_refs',[]):
                st.caption(f"확정 기준 · {ref['rule_id']} · {ref['version']} · {ref['name']}")
            for field,title in [('rule_refs','프롬프트'),('evidence_refs','문맥')]:
                for ref in reason[field]:
                    st.caption(f"{title} · {ref['path']} · {ref['locator']}")
        if row['quality_review_status']=='확인완료':
            event = row['event']
            st.caption(f"사람 확인 · {event['작업자']} · {event['시각']}")
            st.text(event.get('결정','')+' · '+event.get('사유',''))
            st.text(row['modified_form'])


def submit(r,row,reviewer,key,no_issue):
    require(reviewer==get_authenticated_reviewer()==row['assignee'], '담당자 확인 필요')
    require(r['source_version'] in selected_source_versions(selected_source()), '선택 버전 변경')
    require_review_write(row['data_version'],reviewer)
    form = st.session_state[key]
    require((form==r['source_form'])==no_issue, '원문과 같으면 이상없음, 태깅을 수정했다면 수정완료를 눌러주세요.')
    reason = st.session_state[key+'_reason'].strip()
    choice = st.session_state[key+'_choice']
    require(reason and choice, '결정과 사유를 입력해주세요.')
    require(plain(form)==plain(r['source_form']), '본문과 공백은 유지해주세요.')
    if choice=='채택':
        require(form==r['proposed_form'], '제안 태깅과 입력문이 다릅니다.')
    elif choice=='기각':
        require(form==r['before_form'], '기각 시 기존 태깅을 유지해주세요.')
    else:
        require(form not in (r['before_form'],r['proposed_form']), '직접 수정한 태깅을 입력해주세요.')
    saved = confirm(get_postgre_connect,dict(r,human_decision={'결정':choice,'사유':reason}),reviewer,form)
    invalidate_sentence(row,reviewer)
    try:
        event = saved[11][-1]
        record = {k:v for k,v in r.items() if k not in ('record_directory','record_id')}
        record.update(stage='confirmed',supersedes=r['record_id'],recorded_at=datetime.now(KST).isoformat(),
                      human_decision=event,final_form=saved[4],quality_review_status=saved[9],
                      saved_refs=[list(saved[:4])],db_action='human_confirmed')
        record['record_id'] = hashlib.sha256(json.dumps(record,sort_keys=True).encode()).hexdigest()
        dest = Path(r['record_directory'])/'confirmed'
        dest.mkdir(exist_ok=True)
        temp = dest/(uuid.uuid4().hex+'.partial')
        temp.write_text(json.dumps(record,ensure_ascii=False)+'\n',encoding='utf8')
        temp.rename(dest/(record['record_id']+'.jsonl'))
    except Exception as exc:
        raise RuntimeError('DB 확인완료 저장됨. 재저장하지 마세요. 별도 결정 이력 복구 필요') from exc


def sentence(row,reviewer,index=1):
    try:
        r = evidence(row)
    except (OSError,ValueError,KeyError,TypeError) as exc:
        st.warning(f"{row['sentence_id']} · {exc} · 근거 확인 전 저장할 수 없습니다.")
        return
    key = 'validation_quality_'+r['record_id']
    editable = row['assignee']==reviewer and row['quality_review_status']!='확인완료'
    if editable and key not in st.session_state:
        st.session_state[key] = row['modified_form']
        st.session_state[key+'_version'] = row['row_version']
    form = st.session_state[key] if editable else row['modified_form']
    before,after = comparison_forms(r['source_form'],form)
    targets = [(p['start'],p['end']) for reason in r['reasons'] if (p:=reason.get('position'))]
    edit, reference = st.columns([3,1])
    with edit, st.container(border=True):
        label = '미완료 · 검수 필요' if row['quality_review_status']!='확인완료' else ('이상없음' if form==r['source_form'] else '수정완료')
        st.markdown(f"`문장 {index:02d} · {row['sentence_id']}` `{label}`")
        st.markdown('<div style="margin-bottom:0.35rem; font-weight:600;">원문</div>',unsafe_allow_html=True)
        st.markdown(highlight_reference_targets(r['source_form'],before,targets),unsafe_allow_html=True)
        st.markdown('<div style="margin-top:0.9rem; margin-bottom:0.35rem; font-weight:600;">수정문</div>',unsafe_allow_html=True)
        try:
            if plain(form)==plain(r['source_form']):
                after = highlight_reference_targets(form,after,targets)
        except ValueError:
            st.warning('입력 중인 태그 형식을 확인해주세요.')
        st.markdown(after,unsafe_allow_html=True)
        st.markdown('')
        if editable:
            stale = st.session_state[key+'_version']!=row['row_version']
            if stale:
                st.warning('저장본이 변경되어 입력을 보존했습니다.')
                if st.button('최신 내용 불러오기',key=key+'_reload'):
                    for suffix in ('','_version','_choice','_reason'):
                        st.session_state.pop(key+suffix,None)
                    st.rerun()
            st.text_area('수정문 입력',key=key,height=100,label_visibility='collapsed',persist_state='session')
            st.button('제안을 입력창에 복사',key=key+'_copy',disabled=stale,
                      on_click=st.session_state.__setitem__,args=(key,r['proposed_form']))
            st.radio('최종 결정',['채택','수정','기각'],index=None,key=key+'_choice',horizontal=True,persist_state='session')
            st.text_area('결정 사유',key=key+'_reason',persist_state='session')
            left,right=st.columns(2)
            edited = left.button('수정완료',key=key+'_confirm',disabled=stale,width='stretch')
            normal = right.button('이상없음',key=key+'_normal',disabled=stale,width='stretch')
            if edited or normal:
                try:
                    submit(r,row,reviewer,key,normal)
                except Exception as exc:
                    st.error(f'{exc} · 저장 상태를 재확인해주세요.')
                else:
                    st.session_state['validation_quality_saved'] = row['sentence_id']
                    st.rerun()
        else:
            st.caption('조회 전용 문장입니다.')
            st.text_area('수정문 입력',value=form,key=key+'_view',height=100,label_visibility='collapsed',disabled=True)
            left,right=st.columns(2)
            left.button('수정완료',key=key+'_view_complete',disabled=True,width='stretch')
            right.button('이상없음',key=key+'_view_normal',disabled=True,width='stretch')
    with reference:
        quality_panel(r,row,key)


def render_quality(reviewer):
    render_review_reference_styles()
    from src.ner_review_app.modules.article_reviews import press_from_id
    from src.ner_review_app.modules._article_list_state import render_article_selector
    header = st.empty()
    saved = st.session_state.pop('validation_quality_saved',None)
    if saved:
        st.success(saved+' 확인완료')
    search = st.sidebar.text_input('기사ID 또는 문장ID 검색',key='validation_quality_search',
                                   placeholder='기사ID 또는 문장ID 검색',label_visibility='collapsed').strip()
    press_filter = st.sidebar.container()
    status = st.sidebar.radio('품질 상태',['미완료','수정필요','판단보류','확인완료','전체'],key='validation_quality_status')
    try:
        articles = queue(reviewer,status,search)
    except QueryCanceled:
        press_filter.popover('언론사 (조회 지연)',width='stretch',disabled=True)
        st.warning('품질검증 목록 조회가 지연되고 있습니다. 기사 ID로 검색하거나 다시 조회해주세요.')
        if st.button('목록 다시 조회',key='validation_quality_retry'):
            st.rerun()
        return
    presses = sorted({x['press'] for x in articles})
    press_key = 'validation_quality_press'
    inferred = press_from_id(search)
    if presses and (st.session_state.get(press_key) not in presses or
                    (inferred in presses and st.session_state.get('validation_quality_last')!=search)):
        st.session_state[press_key] = inferred if inferred in presses else presses[0]
    st.session_state['validation_quality_last']=search
    name = st.session_state.get(press_key) if presses else '대상 없음'
    with press_filter.popover(f'언론사 ({name})',width='stretch',disabled=not presses):
        press = st.radio('언론사 선택',presses,key=press_key) if presses else None
    with header.container(border=False):
        st.markdown(f'''<style>.ner-info {{border:1px solid #E2E8F0;border-radius:6px;padding:10px 14px;margin-bottom:8px;font-size:14px;}}
            .ner-info strong {{color:#222222;font-weight:600;}} .ner-info span {{font-weight:500;}}</style>
            <div class="ner-info"><strong>언론사</strong> : <span>{html.escape(press or '대상 없음')}</span></div>
            <div class="ner-info"><strong>조회대상</strong> : <span>품질검증</span></div>''',unsafe_allow_html=True)
    if not articles:
        st.info('조건에 맞는 품질검증 대상이 없습니다.')
        return
    keys = [(x['doc_id'],x['source_version']) for x in articles if x['press']==press]
    from collections import Counter
    copies = Counter(doc for doc,version in keys)
    scope = hashlib.sha256(repr((reviewer,selected_source(),press,status,search)).encode()).hexdigest()[:16]
    prefix = 'validation_quality_list_'+scope
    state = st.session_state.setdefault(prefix,{'offset':0})
    offset = min(state['offset'],(len(keys)-1)//10*10)
    with st.sidebar.container(key='validation_articles'):
        st.markdown(f'**기사 목록** · {len(keys):,}')
        article = render_article_selector(keys[offset:offset+10],state,offset,prefix+str(offset),
                    format_func=lambda x:x[0] if copies[x[0]]==1
                    else x[0]+' · '+x[1].removeprefix('review_ner_tagged_')+'차')
        prev,page,nxt = st.columns([0.5,2,0.5])
        prev.button('‹',key=prefix+'_prev',disabled=offset==0,on_click=state.update,args=({'offset':offset-10},))
        page.caption(f'{offset//10+1} 페이지 ({offset+1}–{min(offset+10,len(keys))})')
        nxt.button('›',key=prefix+'_next',disabled=offset+10>=len(keys),on_click=state.update,args=({'offset':offset+10},))
    if st.toggle('전체 기사보기',key=prefix+'_context'):
        with st.container(border=True,height=300):
            for item in load_article_view(press,article[0],selected_source=article[1]):
                st.caption(item['sentence_id'])
                st.markdown(highlighted_form(item['final_form']),unsafe_allow_html=True)
    for index,row in enumerate(queue(reviewer,status,search,press,article),1):
        sentence(row,reviewer,index)
