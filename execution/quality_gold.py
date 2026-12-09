"""승인된 기준 버전에 맞춘 표현 단위 회귀검증. 입력과 정답은 분리한다."""
from pathlib import Path
import json, re, hashlib
from collections import Counter

base=Path(__file__).resolve().parents[1]/'outputs/ner_auto_review'
p=base/'gold_set'
pattern=re.compile(r'<((?:[^<>]|<#>)+?): (PS|OG|LC|AF|DT|EV)>')

def parse(form):
    spans=[]
    def replace(m):
        start=m.start()-sum(6 for _ in spans)
        spans.append([start,start+len(m[1]),m[2]])
        return m[1]
    body=pattern.sub(replace,form)
    if re.search(r'[<>]',body.replace('<#>','')):
        raise ValueError(form)
    return body,spans

def score(case,form):
    text,spans=parse(form)
    if text!=case['input']:
        return False
    for check in case['checks']:
        lo,hi=check['start'],check['end']
        if 'exclude' in check:
            if any(a<hi and b>lo and t in check['exclude'] for a,b,t in spans):
                return False
            continue
        expected=[[a+lo,b+lo,t] for a,b,t in parse(check['expected'])[1]]
        if [s for s in spans if s[0]<hi and s[1]>lo]!=expected:
            return False
    return True

def read(path):
    return list(map(json.loads,path.read_bytes().splitlines()))

def build():
    rules={r['rule_id']:r for r in read(base/'rules/confirmed_rules.jsonl')}
    assert all(r['original']['최종 확인']=='확인' for k,r in rules.items() if k.startswith('R'))
    cases=read(p/'results/initial_draft.jsonl')
    docs={sid:f for _,sid,f in json.loads((p/'results/source_check.json').read_bytes())}
    def add(key,answer,kind='constructed',body=None,source=None,exclude=None):
        part=parse(answer)[0]
        body=body or part
        assert body.count(part)==1,(key,part)
        start=body.index(part)
        check=dict(start=start,end=start+len(part),expected=answer)
        if exclude:
            check['exclude']=exclude
        cases.append(dict(id=key,source=source or key.split('.')[0],kind=kind,input=body,checks=[check]))
    for line in (p/'supplement.txt').read_text(encoding='utf8').splitlines():
        key,answer=line.split(' ',1)
        add(key,answer,exclude={'C045':['OG'],'C046':['EV']}.get(key))
    for key in ['R018','R019']:
        raw=rules[key]['original']
        sid=raw['문장 출처'].split('/')[-1]
        body=parse(raw['실제 태깅 문장'])[0]
        if key=='R018':
            assert body==parse(json.loads((p/'results/R018.json').read_bytes())[5])[0]
            add(key,'이번 21대 <대선: EV>','archive',body,raw['문장 출처'])
        else:
            assert body==parse(docs[sid])[0]
            add(key,raw['최종 결정'].split('‘')[1].split('’')[0],'article',body,raw['문장 출처'])
    contexts={'R026':'기사 제목에 내란특검이 먼저 등장한다.','R026-2':'앞 문장에 강원특별자치도보건환경연구원이 등장한다.','R016':'다음 문장에서 이 사건 계엄 선포라고 다시 언급한다.'}
    covered=set()
    tests=0
    wrong_tags=0
    wrong_bounds=0
    for c in cases:
        k=c['id'].split('.')[0]
        if k in rules:
            covered.add(k)
            c['rule_id']=k
            c['version']=rules[k]['version']
            c['hash']=rules[k]['content_hash']
            if c['kind']=='article':
                assert parse(docs[c['source'].split('/')[-1]])[0]==c['input']
        c['context']=contexts.get(k,'')
        form=c['input']
        end=len(form)
        for check in sorted(c['checks'], key=lambda x:-x['start']):
            a,b=check['start'],check['end']
            assert 0<=a<b<=end and form[a:b]==parse(check['expected'])[0],c['id']
            form=form[:a]+check['expected']+form[b:]
            end=a
        assert score(c,form),c['id']
        assert not score(c,form+' '),c['id']
        for a,b,t in parse(form)[1]:
            def variant(lo,hi,label):
                return c['input'][:lo]+'<'+c['input'][lo:hi]+': '+label+'>'+c['input'][hi:]
            if len(parse(form)[1])==1:
                assert not score(c,variant(a,b,'LC' if t!='LC' else 'PS'))
                wrong_tags+=1
                if b-a>1 and '<' not in c['input'][a:b]:
                    assert not score(c,variant(a,b-1,t))
                    wrong_bounds+=1
        for check in c['checks']:
            a,b=check['start'],check['end']
            tag=check.get('exclude',['PS'])[0]
            bad=c['input'][a:b]
            if not parse(check['expected'])[1]:
                bad='<'+bad+': '+tag+'>'
            corrupted=form.replace(check['expected'],bad,1)
            assert not score(c,corrupted),c['id']
            tests+=1
    assert covered==set(rules),set(rules)-covered
    assert len(set(c['id'] for c in cases))==len(cases)
    cases.sort(key=lambda c:hashlib.sha256(c['id'].encode()).hexdigest())
    blind=[]
    for i,c in enumerate(cases,1):
        c['test_id']=i
        blind.append(dict(id=i,text=c['input'],context=c['context']))
    summary=dict(cases=len(cases),rules=len(covered),checks=tests,wrong_tags_rejected=wrong_tags,wrong_bounds_rejected=wrong_bounds,kinds=Counter(c['kind'] for c in cases),model_evaluated=False)
    for name,rows in [('cases',cases),('blind_inputs',blind)]:
        (p/(name+'.jsonl')).write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in rows),encoding='utf8')
    (p/'results/validation.json').write_text(json.dumps(summary,indent=2),encoding='utf8')
    print(summary)

if __name__=='__main__':
    build()
