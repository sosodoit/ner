"""동일 시점에 수집한 개인 시트 사본을 검증한다. --apply 지정 시에만 게시한다."""
import json
import hashlib
import re
import sys
from pathlib import Path
from datetime import datetime, timezone, timedelta

root = Path(__file__).resolve().parents[1] / 'outputs/ner_auto_review/rules'


def digest(row):
    text = json.dumps({k: v for k, v in row.items() if v not in ('', None)}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def sync(folder, snapshot, apply=False):
    cfg = json.loads((folder / 'sheet_config.json').read_text(encoding='utf8'))
    if snapshot['id'] != cfg['spreadsheet_id']:
        raise ValueError('개인 시트 ID 불일치')
    now = datetime.now(timezone(timedelta(hours=9))).isoformat()
    history = [json.loads(line) for line in (folder / 'rule_history.jsonl').read_text(encoding='utf8').splitlines()]
    old = {r['rule_id']: r for r in history}
    latest = {}
    events = []
    states = {'확정':'active', '검토 필요':'pending', '참고':'reference', '폐기':'retired', '변경':'pending'}
    for prefix, title in {**cfg['source_tabs'], 'A':cfg['new_tab']}.items():
        tab = snapshot['rows'][title]
        if tab['gid'] != cfg['tab_ids'][title]:
            raise ValueError(title)
        headers, *rows = tab['values']
        if prefix == 'R' and (len(headers)<12 or headers[11].replace(' ','')!='최종확인'):
            raise ValueError('확인사항 L열 최종 확인 누락')
        seen = set()
        for number, values in enumerate(rows, 2):
            if not any(values):
                continue
            raw = dict(zip(headers, values + [''] * (len(headers) - len(values))))
            key = raw['기준 ID'].strip()
            if not key.startswith(prefix) or not key[1:] or key in seen and prefix != 'A':
                raise ValueError((title, number, key))
            seen.add(key)
            state = states[raw[{'C':'결정 상태','R':'상태','A':'상태'}[prefix]]]
            if prefix == 'R' and state == 'active' and raw[headers[11]] != '확인':
                state = 'pending'
            decision = raw[{'C':'확정 기준','R':'최종 결정','A':'최종 확정 기준'}[prefix]]
            if state == 'active' and not decision.strip():
                raise ValueError(key)
            version = int(str(raw['버전']).lstrip('v')) if prefix == 'A' else 1
            if key in latest:
                if latest[key]['version'] == version:
                    raise ValueError(key)
                if latest[key]['version'] > version:
                    continue
            source = dict(spreadsheet_id=snapshot['id'], sheet=title, sheet_id=tab['gid'],
                          row=number, modified_at=snapshot['modified'])
            latest[key] = dict(rule_id=key, version=version, status=state, decision=decision,
                               category=raw[{'C':'적용 대상','R':'검토 항목','A':'검토 유형'}[prefix]],
                               source=source, original=raw, content_hash=digest(raw),
                               source_rounds=re.findall(r'(?:리뷰(?:데이터)?\s*\d+(?:\.\d+)?차?|올패스)', str(raw.get('문장 출처',''))),
                               synced_at=now)
    missing = sorted(old.keys() - latest.keys())
    if missing:
        raise ValueError(('삭제 또는 누락 확인 필요', missing))
    for key, row in latest.items():
        prev = old.get(key)
        changed = not prev or prev['status'] != row['status'] or digest(prev['original']) != row['content_hash']
        if prev:
            if key.startswith('A') and row['version'] < prev['version'] + int(changed):
                raise ValueError(('A 기준 버전 확인', key))
            row['version'] = prev['version'] + int(changed) if not key.startswith('A') else row['version']
        row['registered_at'] = prev.get('registered_at') if prev else now
        if changed:
            events.append(dict(row, event='changed' if prev else 'added'))
    extra = sorted(set(snapshot['tabs']) - set(cfg['tab_ids']) - {'통합목록','검수기준표','근거문장'})
    print('changes', [e['rule_id'] for e in events], 'inspect_tabs', extra)
    if apply:
        files = {'rule_history':history + events}
        for status, name in [('active','confirmed'),('pending','pending'),('reference','reference'),('retired','retired')]:
            files[name+'_rules'] = [r for r in latest.values() if r['status']==status]
        for name, records in files.items():
            path = folder / (name+'.jsonl')
            tmp = path.with_suffix('.partial')
            tmp.write_text(''.join(json.dumps(r, ensure_ascii=False)+'\n' for r in records), encoding='utf8')
            tmp.replace(path)
    return latest, events


if __name__ == '__main__':
    sync(root, json.loads((root/'source_snapshot.json').read_text(encoding='utf8')), '--apply' in sys.argv)
