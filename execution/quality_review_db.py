"""품질검증 전용. 자동 실행이나 운영 연결 기본값 없음. connect는 새 psycopg 연결을 반환한다."""
import hashlib
import json
from datetime import datetime

import psycopg

from execution.quality_reasons import KST, OUTPUT, plain, prepare, require, rows
from execution.quality_scope import check_scope, excluded_ids
from src.config.source_versions import original_source_versions, source_version_sql

TABLES = ('ner_human_review', 'ner_human_review_add')
WHERE = 'press=%s AND doc_id=%s AND sentence_id=%s AND '
FIELDS = 'data_version,review_status,xmin::text,modified_form,original_form,assignee,review_method,is_modified,quality_review_status,updated_at::text,change_log'


def action(refs, result):
    if len(refs) > 1:
        return '복수 저장본 재확인'
    if refs and refs[0][2] == '미완료':
        return '일괄완료' if result == '이상없음' else '품질검증 등록'
    if result == '이상없음':
        return '완료 유지' if refs else '미검수 정상 기록'
    return '재개방' if refs else '신규'


def approval_bytes(run, assignments):
    manifest = json.loads((run/'manifest.json').read_bytes())
    require(manifest['version'] in original_source_versions(), '원본 버전 오류')
    date = datetime.strptime(run.name[:8], '%Y%m%d').date().isoformat()
    directory = OUTPUT/date/run.parent.name/run.name
    seen = set()
    lines = []
    for batch in manifest['batches']:
        published = rows(directory/(batch+'.jsonl'))
        for r, saved in zip(prepare(run, batch), published, strict=True):
            saved.pop('recorded_at')
            require(saved == r, '게시 근거 불일치')
            sid = r['sentence_id']
            require(sid not in seen, '문장 중복')
            seen.add(sid)
            op = action(r['review_refs'], r['quality_result'])
            r['operation'] = op
            if op == '신규':
                r['assignee'] = assignments.get(sid, '').strip()
                require(r['assignee'], '신규 담당자 누락 '+sid)
                r['review_method'] = 'LLM검수'
            if op == '일괄완료':
                require(r.get('recheck_reason','').strip() and r['before_form']==r['proposed_form'],
                        '미완료 이상없음 개별 재검증 누락 '+sid)
                r.update(next_status='완료',next_quality_status=None)
            if op in ('신규', '재개방', '품질검증 등록'):
                r.update(next_status='미완료', next_quality_status=r['quality_result'])
            lines.append(json.dumps(r, ensure_ascii=False, sort_keys=True)+'\n')
    documents = list(rows(run/'snapshot/documents.jsonl'))
    check_scope(manifest['version'], documents)
    ids = [x['sentence_id'] for x in documents]
    require(seen and len(ids) == len(seen) and set(ids) == seen, '전수 범위 불일치')
    return ''.join(lines).encode()


def preview(run, assignments):
    data = approval_bytes(run, assignments)
    path = run/'final/approval.jsonl'
    path.parent.mkdir(exist_ok=True)
    with path.open('xb') as f:
        f.write(data)
    return hashlib.sha256(data).hexdigest()


def snapshot(c, r, lock=False):
    key = (r['press'], r['doc_id'], r['sentence_id'], r['source_version'])
    if lock:
        c.execute("SET LOCAL lock_timeout='200ms'")
        c.execute("SET LOCAL statement_timeout='3s'")
        require(c.execute('SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))',
                          (json.dumps(key, ensure_ascii=False),)).fetchone()[0], '검수 중')
    docs = c.execute('SELECT form FROM public.ner_documents WHERE publisher=%s AND doc_id=%s '
                     'AND sentence_id=%s AND data_version=%s'+(' FOR SHARE NOWAIT' if lock else ''), key).fetchall()
    require(docs == [(r['source_form'],)], '원문 변경 또는 중복')
    found = []
    for table in TABLES:
        query = f'SELECT {FIELDS} FROM public.{table} WHERE '+WHERE+source_version_sql('data_version')+'=%s ORDER BY data_version'
        for row in c.execute(query+(' FOR UPDATE NOWAIT' if lock else ''), key):
            found.append((table, *row))
    return found


def check(r, found):
    require(sorted([list(x[:4]) for x in found]) == sorted(r['review_refs']), '저장본 변경')
    if len(found) == 1 and found[0][2] == '완료':
        require(found[0][4] == r['before_form'], '현재 태깅 불일치')


def save(c, r, *, human=None, approved_pending=False):
    check_scope(r['source_version'], [r])
    current = snapshot(c, r, True)
    check(r, current)
    result = r['quality_result']
    op = action(r['review_refs'], result)
    key = (r['press'], r['doc_id'], r['sentence_id'])
    bulk = op == '일괄완료' and human is None
    require(result in ('수정필요','판단보류') or bulk, '품질 대상 오류')
    if human is None and op in ('일괄완료','품질검증 등록'):
        old = current[0]
        require(approved_pending and old[9] is None and old[4]==r['before_form']
                and old[5]==r['source_form'], '미완료 승인 또는 기존 저장문 재확인 필요')
        if bulk:
            require(r.get('recheck_reason','').strip() and r['before_form']==r['proposed_form'],
                    '일괄완료 재검증 누락')
        else:
            require(old[6] and old[6].strip(), '품질검증 담당자 확인 필요')
    actor = '품질검증'
    if human is not None:
        actor, form = human
        require(len(current) == 1 and current[0][2] == '미완료' and current[0][9] == result
                and actor and current[0][6] == actor, '담당자 또는 품질 상태 불일치')
        require(current[0][11] and current[0][11][-1].get('근거') == r['record_id'], '품질검증 근거 변경')
        require(plain(form) == plain(r['source_form']), '원문 변경')
        op = '사람 확인'
    require(op in ('신규','재개방','사람 확인','일괄완료','품질검증 등록'), '변경 금지')
    decision = {}
    if human and r.get('human_decision'):
        detail = r['human_decision']
        require(detail['결정'] in ('채택','수정','기각') and detail['사유'].strip(), '결정 사유 누락')
        decision = {'결정':detail['결정'],'사유':detail['사유']}
    event = json.dumps({**decision,'실행':r.get('run_id'),'배치':r.get('batch_id'),
                        '작업':op, '작업자':actor, '근거':r['record_id'], '시각':datetime.now(KST).isoformat(),
                        '판정':result, '검수문':form if human else r['before_form']}, ensure_ascii=False)
    if op == '신규':
        require(r['assignee'].strip(), '담당자 누락')
        c.execute("""INSERT INTO public.ner_human_review_add
            (press,doc_id,sentence_id,data_version,original_form,modified_form,review_method,assignee,
             review_status,is_modified,quality_review_status,change_log)
            VALUES (%s,%s,%s,%s,%s,%s,'LLM검수',%s,'미완료',false,%s,jsonb_build_array(%s::jsonb))
            ON CONFLICT DO NOTHING""", (*key,r['source_version'],r['source_form'],r['source_form'],r['assignee'],result,event))
    else:
        old = current[0]
        fields = "review_status='미완료',updated_at=NULL,quality_review_status=%s"
        params = (result,)
        if op == '품질검증 등록':
            fields = 'quality_review_status=%s'
        if bulk:
            fields = "review_status='완료',updated_at=now()"
            params = ()
        if human:
            fields = """review_status='완료',updated_at=now(),quality_review_status='확인완료',
                        modified_form=%s,is_modified=(%s IS DISTINCT FROM original_form),change_source='휴먼검수'"""
            params = (form,form)
        c.execute(f"""UPDATE public.{old[0]} h SET {fields},
            change_log=COALESCE(change_log,'[]'::jsonb) ||
                jsonb_build_array(%s::jsonb || jsonb_build_object('이전값',to_jsonb(h)-'change_log'))
            WHERE {WHERE} data_version=%s AND xmin::text=%s""", (*params,event,*key,old[1],old[3]))
    after = snapshot(c,r)
    require(len(after)==1, '저장 충돌')
    x = after[0]
    expected_quality = '확인완료' if human else None if bulk else result
    time_ok = x[10]==old[10] if op=='품질검증 등록' else bool(x[10])==bool(human or bulk)
    require(x[2] == ('완료' if human or bulk else '미완료') and x[9] == expected_quality
            and x[11][-1]['근거'] == r['record_id'] and time_ok, '저장 검증 실패')
    if current:
        require(x[:2]==old[:2] and x[5:8]==old[5:8] and x[11][:-1]==(old[11] or [])
                and x[4]==(form if human else old[4]) and x[8]==((form!=old[5]) if human else old[8]), '기존 값 불일치')
    else:
        require(x[4:9]==(r['source_form'],r['source_form'],r['assignee'],'LLM검수',False), '신규 값 불일치')
    return after


def confirm(connect, displayed, reviewer, final_form):
    """인증된 품질검증 화면에서 조회한 최신 review_refs와 담당자 본인의 최종문을 전달한다."""
    with connect() as c:
        expected = save(c, displayed, human=(reviewer, final_form))
    with connect() as c:
        require(snapshot(c, displayed)==expected, '확인 저장 후 변경 발생')
    return expected[0]


def apply_approved(connect, run, assignments, *, approved_sha256, press, version, approved_pending=False):
    data = (run/'final/approval.jsonl').read_bytes()
    require(hashlib.sha256(data).hexdigest()==approved_sha256 and data==approval_bytes(run, assignments), '승인안 변경')
    items = [json.loads(line) for line in data.splitlines()]
    check_scope(version, items)
    require(approved_pending is True or not any(r['operation'] in ('일괄완료','품질검증 등록') for r in items),
            '기존 미완료 대상 사용자 승인 필요')
    require(all((r['press'],r['source_version'])==(press,version) for r in items), '승인 범위 오류')
    path = run/'final/db_result.json'
    report = dict(sha256=approved_sha256, started=datetime.now(KST).isoformat(), complete=False, errors={}, applied=[])
    with path.open('x',encoding='utf8') as f:
        json.dump(report,f)
    expected = {}
    try:
        with connect() as c:
            c.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            docs = c.execute('SELECT doc_id,sentence_id,form FROM public.ner_documents '
                             'WHERE publisher=%s AND data_version=%s',(press,version)).fetchall()
            excluded = excluded_ids(version)
            require(sorted(d for d in docs if d[0] not in excluded)==sorted((r['doc_id'],r['sentence_id'],r['source_form']) for r in items),
                    '전수 대상 변경. 새 검증 필요')
        with connect() as c:
            c.autocommit = True
            for r in items:
                sid = r['sentence_id']
                try:
                    with c.transaction():
                        c.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                        before = snapshot(c,r)
                        check(r,before)
                    expected[sid] = before
                    if r['operation']=='복수 저장본 재확인':
                        report['errors'][sid] = r['operation']
                    if r['operation'] in ('신규','재개방','일괄완료','품질검증 등록'):
                        with c.transaction():
                            changed = save(c,r,approved_pending=approved_pending)
                        expected[sid] = changed
                        report['applied'].append(sid)
                except (ValueError, psycopg.Error) as exc:
                    report['errors'][sid] = str(exc)
        with connect() as c:
            c.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            for r in items:
                sid = r['sentence_id']
                try:
                    require(snapshot(c,r)==expected.get(sid), '재조회 불일치')
                except ValueError as exc:
                    report['errors'].setdefault(sid,str(exc))
        report.update(checked=len(items),complete=not report['errors'])
    except Exception as exc:
        report['failure'] = str(exc)
        raise
    finally:
        report['finished'] = datetime.now(KST).isoformat()
        path.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    return report
