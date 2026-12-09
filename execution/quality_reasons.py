"""품질검증 제안을 고정본과 대조해 별도 JSONL로 게시한다. DB 접근 없음."""
import argparse
import hashlib
import json
import re
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.data_processing.prepare.tagged_text import plain, spans

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT/'outputs/ner_review_reasons/quality_records'
KST = timezone(timedelta(hours=9))


def require(ok, message):
    if not ok:
        raise ValueError(message)


def rows(path):
    with path.open(encoding='utf8') as stream:
        for line in stream:
            yield json.loads(line)


def keyed(items):
    result = {}
    for item in items:
        sid = item['sentence_id']
        require(sid not in result, '중복 문장 '+sid)
        result[sid] = item
    return result


def ref_path(ref):
    path = (ROOT/ref['path']).resolve()
    require(path.is_relative_to(ROOT) and path.is_file() and ref['locator'].strip(), '근거 경로 또는 위치 오류')
    return path


def validate_reason(reason, row, rules, run, detail):
    kind = reason['kind']
    require(kind in ('keep','change','hold') and reason['text'].strip(), '사유 누락')
    refs = reason.get('confirmed_rule_refs', [])
    require(reason['rule_refs'] or reason['evidence_refs'] or refs, '근거 누락')
    for ref in reason['evidence_refs']:
        ref_path(ref)
    for ref in reason['rule_refs']:
        path = ref_path(ref)
        require(path.parent == ROOT/'prompts/tags', '프롬프트 원본 경로 오류')
        lines = (run/'snapshot/prompts'/path.name).read_text(encoding='utf-8-sig').splitlines()
        numbers = re.findall(r'L(\d+)', ref['locator'])
        require(numbers and all(0 < int(n) <= len(lines) for n in numbers), '프롬프트 줄 번호 오류')
    for ref in refs:
        rule = rules[ref['rule_id']]
        require(rule['status']=='active' and ref['version']==rule['version']
                and ref['name']==rule['category'], '기준 버전 또는 기준명 불일치')
    pos = reason.get('position')
    if not pos:
        require(not detail and not reason.get('target') and kind=='keep', '개체명 위치 필요')
        return
    start,end = pos['start'],pos['end']
    body = plain(row['before_form'])
    require(type(start)==type(end)==int and 0<=start<end<=len(body)
            and body[start:end]==reason['target'], '표현 위치 불일치')
    if detail:
        require(reason.get('context_reason','').strip(), '문맥 근거 누락')
    for side in ('before','after'):
        form = row[side+'_form']
        offset = 0
        for left,right,a,b,_,_ in spans(form):
            require(not (a<start<b or a<end<b), '변경 전후 태그 전체를 포함하도록 위치 확장 필요')
            if b<=start:
                offset += right-left-(b-a)
        tagged = reason[side+'_tagging']
        require(plain(tagged)==reason['target'] and form.startswith(tagged,start+offset)
                and len(spans(tagged))==sum(start<=a and b<=end for _,_,a,b,_,_ in spans(form)),
                '대상 태깅 불일치')
    if kind=='hold':
        require(reason.get('alternatives'), '보류 대안 누락')
    if kind=='change':
        require(reason.get('error_type') and reason['before_tagging']!=reason['after_tagging'], '수정 유형 또는 차이 누락')


def prepare(run, batch):
    from execution.quality_scope import check_scope
    require(re.fullmatch(r'batch-\d+',batch), '배치 ID 오류')
    m = json.loads((run/'manifest.json').read_bytes())
    expected = m['batches'][batch]
    wanted = set(expected)
    require(len(wanted)==len(expected)>0,'대상 중복 또는 빈 배치')
    for name,checksum in m['files'].items():
        path = (run/name).resolve()
        require(path.is_relative_to(run),'고정본 경로 오류')
        with path.open('rb') as stream:
            require(hashlib.file_digest(stream,'sha256').hexdigest()==checksum,'고정본 변경 '+name)
    snap = run/'snapshot'
    docs = keyed(r for r in rows(snap/'documents.jsonl') if r['sentence_id'] in wanted)
    check_scope(m['version'], docs.values())
    reviews = {sid:[] for sid in wanted}
    for r in rows(snap/'reviews.jsonl'):
        if r['sentence_id'] in wanted and r['doc_id']==docs[r['sentence_id']]['doc_id']:
            reviews[r['sentence_id']].append(r)
    rules = {r['rule_id']:r for r in rows(snap/'rules.jsonl')}
    first = keyed(rows(run/'independent'/(batch+'.jsonl')))
    results = keyed(rows(run/'batches'/(batch+'.jsonl')))
    require(docs.keys()==first.keys()==results.keys()==wanted,'배치 범위 불일치')
    for sid in expected:
        row,doc = results[sid],docs[sid]
        stored = reviews[sid]
        keys = [[r[k] for k in ('storage_table','data_version','review_status','row_version')] for r in stored]
        require(row['doc_id']==doc['doc_id'] and sorted(keys)==sorted(row['review_refs']),sid+' 저장본 불일치')
        before,after = row['before_form'],row['after_form']
        require(before in [doc['form']]+[r['modified_form'] for r in stored],sid+' 기존 문장 불일치')
        require(plain(doc['form'])==plain(before)==plain(after)==plain(first[sid]['form']),sid+' 원문 변경')
        require(datetime.fromisoformat(row['decided_at']).utcoffset()==timedelta(hours=9),'KST 시각 필요')
        result = row['result']
        require(result in ('이상없음','수정필요','판단보류') and row['reasons'],sid+' 판정 누락')
        kinds = {r['kind'] for r in row['reasons']}
        require(('hold' in kinds)==(result=='판단보류') and (before!=after)==('change' in kinds)
                and (result=='판단보류' or (result=='수정필요')==(before!=after)),sid+' 판정과 사유 불일치')
        detail = bool(row['suspect'] or row['difficult'] or row['rule_ids'] or result!='이상없음')
        require(not detail or row['secondary'],sid+' 집중 재검증 누락')
        for reason in row['reasons']:
            validate_reason(reason,row,rules,run,detail)
        require(set(row['rule_ids'])=={ref['rule_id'] for r in row['reasons'] for ref in r.get('confirmed_rule_refs',[])},
                sid+' 확정 기준 연결 누락')
        def entities(form):
            return {(a,b,t) for _,_,a,b,_,t in spans(form)}
        for a,b,_ in entities(before)^entities(after):
            require(any(r['kind']=='change' and r['position']['start']<=a<b<=r['position']['end']
                        for r in row['reasons']),sid+' 설명 없는 변경')
        record = dict(schema_version=2,review_type='quality',run_id=run.name,batch_id=batch,
                      source_version=m['version'],press=m['press'],doc_id=doc['doc_id'],sentence_id=sid,
                      source_form=doc['form'],before_form=before,proposed_form=after,
                      independent_form=first[sid]['form'],review_refs=keys,quality_result=result,
                      decided_at=row['decided_at'],reasons=row['reasons'],stage='proposed',
                      secondary_required=row['secondary'],suspect=row['suspect'],difficult=row['difficult'],
                      db_action='no_review_row' if not stored else 'pending_approval_required' if any(
                          r['review_status']!='완료' for r in stored) else 'compare_before_approval',
                      human_decision=None,source_ref=str(run.relative_to(ROOT).as_posix())+'/batches/'+batch+'.jsonl')
        if len(stored)==1 and stored[0]['review_status']=='미완료' and result=='이상없음':
            require(row['secondary'] and row.get('recheck_reason','').strip(),sid+' 미완료 이상없음 재검증 필요')
            record['recheck_reason']=row['recheck_reason']
        record['record_id']=hashlib.sha256(json.dumps(record,sort_keys=True).encode()).hexdigest()
        yield record


def publish(run,batch,write=False,output=OUTPUT):
    records=list(prepare(run,batch))
    print(len(records),Counter(r['quality_result'] for r in records))
    if not write:
        return
    directory=output/datetime.strptime(run.name[:8],'%Y%m%d').date().isoformat()/run.parent.name/run.name
    directory.mkdir(exist_ok=True,parents=True)
    dest=directory/(batch+'.jsonl')
    if dest.exists():
        require([r['record_id'] for r in rows(dest)]==[r['record_id'] for r in records],'다른 이력 존재. 새 실행 필요')
        return dest
    stamp=datetime.now(KST).isoformat()
    tmp=directory/(batch+'.'+uuid.uuid4().hex+'.partial')
    with tmp.open('x',encoding='utf8') as out:
        for record in records:
            print(json.dumps(dict(record,recorded_at=stamp),ensure_ascii=False),file=out)
    tmp.rename(dest)
    return dest


if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('run',type=Path)
    cli.add_argument('batch')
    cli.add_argument('--publish',action='store_true')
    args=cli.parse_args()
    run=args.run.resolve()
    require(run.parent.parent==ROOT/'outputs/ner_auto_review/runs','실행 폴더 오류')
    print(publish(run,args.batch,args.publish) or '검증만 완료')
