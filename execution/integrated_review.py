"""통합검수. 기본 동작은 로컬 판정 분류이며 운영 연결이나 자동 실행이 없다."""
import hashlib
import json
from datetime import datetime
from pathlib import Path

from execution import quality_review_db as db
from execution.quality_reasons import KST, plain, require, rows
from src.data_processing.prepare.tagged_text import spans

RULES = Path('outputs/ner_auto_review/rules/confirmed_rules.jsonl')
# 문맥 검토와 재검증이 끝난 단독 태그만 허용한다. 복합 경계는 예외 검토로 보낸다.
CLEAR = {
    'C024': ('DT', {'당시'}), 'C036': ('DT', {'같은 날', '같은날'}),
    'C056': ('DT', {'그날', '그 날'}), 'C066': ('LC', {'국내', '국내외'}),
    'C051': ('LC OG', {'우리나라'}), 'C054': ('DT EV', {'선거일'}),
    'C009': ('OG', {'정권'}), 'C007': ('OG', {'여당', '야당', '여야'}),
    'C004': ('EV', {'국정감사'}), 'C008': ('EV', {'전당대회'}),
    'C013': ('EV', {'청문회'}), 'C003': ('OG', {'선관위원장'}),
    'R010': ('DT', {'매주', '매월', '매년', '매일', '매달'}),
}


def clear_change(item, rules):
    before = item['before_form']
    if not (item.get('context_checked') is True and item.get('reverified') is True
            and item.get('recheck_reason','').strip() and item.get('conflict') is False
            and item.get('changes')):
        return False
    tags = {(l,h):(a,b,n,t) for a,b,l,h,n,t in spans(before)}
    form = before
    bound = len(before)
    for edit in sorted(item['changes'],key=lambda e:e['start'],reverse=True):
        code = edit['rule']
        pos = edit['start'],edit['end']
        if code not in CLEAR or code not in rules or pos not in tags:
            return False
        rule = rules[code]
        a,b,name,tag = tags[pos]
        types,names = CLEAR[code]
        if (rule['status']!='active' or edit['version']!=rule['version']
                or tag not in types.split() or name not in names or b>bound
                or edit['original']!=before[a:b] or edit['replacement']!=name
                or not edit['reason'].strip()):
            return False
        form = form[:a]+name+form[b:]
        bound = a
    return form==item['proposed_form'] and form!=before


def route(item, rules):
    refs = item['review_refs']
    result = item['quality_result']
    require(result in ('이상없음','수정필요','판단보류'),'판정 오류')
    require(plain(item['before_form'])==plain(item['proposed_form'])==plain(item['source_form']),'원문 변경')
    if len(refs)>1:
        return '복수 저장본 재확인'
    if refs and refs[0][2]=='미완료':
        if result=='수정필요' and clear_change(item,rules):
            return '미완료 별도 수정승인'
        return '별도 승인 필요'
    if refs:
        require(refs[0][2]=='완료','기존 상태 확인 필요')
    if result=='수정필요' and clear_change(item,rules):
        return '수정완료 제안'
    return db.action(refs,result)


def approval(items, press, version, *, pending=False):
    require(version in db.original_source_versions() and items,'원본 버전 또는 범위 오류')
    rules = {x['rule_id']:x for x in rows(RULES)}
    seen = set()
    db.check_scope(version,items)
    for x in items:
        require((x['press'],x['source_version'])==(press,version),'승인 범위 오류')
        require(x['sentence_id'] not in seen and x['record_id'] and x['doc_id'],'중복 또는 근거 누락')
        seen.add(x['sentence_id'])
        expected = '미완료 별도 수정승인' if pending else '수정완료 제안'
        require(route(x,rules)==expected,'통합 수정완료 대상 아님')
        if not x['review_refs']:
            require(x['source_form']==x['before_form'] and x['assignee'].strip(),'신규 원문 또는 담당자 확인')
    return json.dumps(items,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()


def apply_approved(connect, items, *, press, version, approved_sha256, approved_pending=False):
    """검증된 명확한 수정 건 전용. 별도 승인된 목록의 해시가 필요하다."""
    require(type(approved_pending) is bool,'별도 승인 여부 오류')
    data = approval(items,press,version,pending=approved_pending)
    require(hashlib.sha256(data).hexdigest()==approved_sha256,'승인 목록 불일치')
    items = json.loads(data)
    expected = []
    with connect() as c:
        c.execute('SET TRANSACTION ISOLATION LEVEL SERIALIZABLE')
        for x in items:
            current = db.snapshot(c,x,True)
            db.check(x,current)
            form = x['proposed_form']
            key = x['press'],x['doc_id'],x['sentence_id']
            event = json.dumps({'작업':'통합검수 수정완료','근거':x['record_id'],'이후상태':'완료',
                                '시각':datetime.now(KST).isoformat(),'승인':approved_sha256,
                                '이전문':x['before_form'],'검수문':form},ensure_ascii=False)
            if current:
                old = current[0]
                require(old[0] in db.TABLES and old[9] is None and old[4]==x['before_form']
                        and old[5]==x['source_form'],'검수 중 또는 기존 태깅 변경')
                if approved_pending:
                    require(old[2]=='미완료' and old[10] is None,'기존 미완료 작업 중')
                else:
                    require(old[2]=='완료','기존 상태 오류')
                c.execute(f"""UPDATE public.{old[0]} SET modified_form=%s,
                    is_modified=(original_form IS DISTINCT FROM %s), review_status='완료',
                    updated_at=now(),change_log=coalesce(change_log,'[]'::jsonb) ||
                    jsonb_build_array(%s::jsonb || jsonb_build_object('이전값',to_jsonb({old[0]})-'change_log'))
                    WHERE {db.WHERE} data_version=%s AND xmin::text=%s""",
                    (form,form,event,*key,old[1],old[3]))
            else:
                c.execute("""INSERT INTO public.ner_human_review_add
                    (press,doc_id,sentence_id,data_version,original_form,modified_form,review_method,
                     assignee,review_status,is_modified,updated_at,change_log)
                    VALUES (%s,%s,%s,%s,%s,%s,'일괄처리',%s,'완료',TRUE,now(),jsonb_build_array(%s::jsonb))""",
                    (*key,version,x['source_form'],form,x['assignee'],event))
            found = db.snapshot(c,x)
            require(len(found)==1,'저장 충돌')
            row = found[0]
            require(row[2]=='완료' and row[4]==form and row[8]==(form!=row[5])
                    and row[11][-1]['근거']==x['record_id'],'저장 검증 실패')
            if current:
                require(row[:2]==old[:2] and row[5:8]==old[5:8] and row[11][:-1]==(old[11] or []),'기존 검수방식·담당·이력 변경')
            expected.append(found)
    with connect() as c:
        for x,found in zip(items,expected,strict=True):
            require(db.snapshot(c,x)==found,'저장 후 재조회 불일치')
    return len(expected)
