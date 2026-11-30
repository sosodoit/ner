# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 단계별 NER 정제 사본과 검증
# * 작성일: 2026-11-29
# * 설명: 기사 JSON을 순차 판독하고 검증을 통과한 단계만 커밋
# ***************************************************
import csv
import hashlib
import json
import sqlite3
from collections import Counter, defaultdict
from itertools import groupby
from pathlib import Path

import ijson

from src.ner_review.cleanup_response import add_reports, export_reviews, latest_cases, post_candidates, post_review_queue
from src.ner_review.cleanup_rules import BASE, csv_rows, normalize, plain, proposals, read_history, roster, spans
from src.ner_review.cleanup_rules import ROOT


def packed(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


# 원본 읽기 — JSON 전체를 메모리에 올리지 않고 기사 단위로 읽는다.
def stream_source(path):
    """document 배열은 기사 단위로 순회하고 다른 최상위 필드는 원형 보존."""
    with path.open("rb") as file:
        if file.read(3) != b"\xef\xbb\xbf":
            file.seek(0)
        events = iter(ijson.parse(file, use_float=True))
        if next(events) != ("", "start_map", None):
            raise ValueError(str(path))
        for prefix, event, key in events:
            if event == "end_map":
                break
            if prefix or event != "map_key":
                raise ValueError(str(path))
            if key == "document":
                if next(events)[:2] != ("document", "start_array"):
                    raise ValueError("document 배열 필요")
                for _, kind, value in events:
                    if kind == "end_array":
                        break
                    if kind != "start_map":
                        raise ValueError("기사 객체 필요")
                    yield True, key, read_value(events, kind, value)
            else:
                _, kind, value = next(events)
                yield False, key, read_value(events, kind, value)


def read_value(events, kind, value):
    builder = ijson.common.ObjectBuilder()
    builder.event(kind, value)
    depth = int(kind in {"start_map", "start_array"})
    while depth:
        _, kind, value = next(events)
        builder.event(kind, value)
        depth += int(kind in {"start_array", "start_map"}) - int(kind in {"end_array", "end_map"})
    return builder.value


def sentences(doc):
    for paragraph in doc["paragraph"]:
        yield from paragraph["sentence"]


# 승인 이력 — 기사 문맥이 같은 경우에만 과거 수정안을 연결한다.
def scoped_history(db, inputs, output):
    """다른 회차에 같은 키가 쓰여도 과거 기사 문맥을 확인한 위치만 재현."""
    from src.ner_review.cleanup_response import digest

    history, final = read_history()
    refs = {r["press"]:r["sha256"] for r in csv_rows(BASE/"followup_review/json_check.csv")}
    known = {key[1] for key in final}
    safe = set()
    skipped = []
    def signature(doc):
        return digest(packed([doc["metadata"],[(p["id"],[(s["id"],plain(s["form"])) for s in p["sentence"]])
                                              for p in doc["paragraph"]]]))
    for file, in db.execute("SELECT file FROM source"):
        path = inputs/file if inputs.is_dir() else inputs
        with path.open("rb") as f:
            source_sha = hashlib.file_digest(f,"sha256").hexdigest()
        for press, in db.execute("SELECT DISTINCT press FROM doc WHERE file=?",(file,)):
            ids = {r[0] for r in db.execute("SELECT id FROM doc WHERE file=? AND press=?",(file,press))} & known
            if refs.get(press)==source_sha:
                safe.update(ids)
                continue
            ref_path = ROOT/"data/org/all_pass_ner_tagged_5"/f"{press}.json"
            if ids and ref_path.is_file() and press in refs:
                with ref_path.open("rb") as f:
                    trusted = hashlib.file_digest(f,"sha256").hexdigest()==refs[press]
                if trusted:
                    for article,_,doc in stream_source(ref_path):
                        if article and doc["id"] in ids:
                            local = db.execute("SELECT body FROM doc WHERE id=?",(doc["id"],)).fetchone()[0]
                            if signature(doc)==signature(json.loads(local)):
                                safe.add(doc["id"])
            skipped.extend(sorted(ids-safe))
    # DB 원문과 JSON 문장이 다른 기사는 이전 승인안을 연결하지 않는다.
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='history_drift'").fetchone():
        safe.difference_update(row[0] for row in db.execute("SELECT doc FROM history_drift"))
    (output/"history_context.json").write_text(packed(dict(verified_articles=len(safe),unverified_articles=skipped)),encoding="utf-8")
    return ({k:v for k,v in history.items() if k[0][1] in safe},
            {k:v for k,v in final.items() if k[1] in safe})


# 작업 사본 — 파일 모드와 DB 모드가 같은 단계별 정제 함수를 사용한다.
def start_run(mode, inputs, press, doc_ids, output, reports=(), expected_hash=None, *, review_rows=None):
    if mode not in {"pre", "post"} or mode == "pre" and reports or mode == "post" and not reports:
        raise ValueError("pre는 원본 JSON, post는 원본 JSON과 reports/<언론사> 폴더 필요")
    inputs, output = Path(inputs), Path(output)
    paths = sorted(inputs.glob("*.json")) if inputs.is_dir() else [inputs]
    if press and inputs.is_dir():
        paths = [p for p in paths if p.stem in press]
    if not paths:
        raise ValueError("입력 파일 없음")
    output.mkdir(parents=True, exist_ok=False)
    db = sqlite3.connect(output / "audit.sqlite3")
    try:
        initialize_run(db, mode, inputs, paths, press, doc_ids, output, reports, expected_hash,
                       review_rows=review_rows)
    except Exception as exc:
        db.rollback()
        db.close()
        (output/"input_failure.json").write_text(packed(dict(error=str(exc))),encoding="utf-8")
        raise
    return db


def initialize_run(db, mode, inputs, paths, press, doc_ids, output, reports, expected_hash, *, review_rows=None):
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE source(file TEXT PRIMARY KEY, meta TEXT);
        CREATE TABLE doc(id TEXT PRIMARY KEY,file TEXT,press TEXT,body TEXT);
        CREATE INDEX doc_file ON doc(file);
        CREATE TABLE sentence(seq INTEGER PRIMARY KEY,doc TEXT,sid TEXT UNIQUE,original TEXT,form TEXT);
        CREATE INDEX sent_doc ON sentence(doc,seq);
        CREATE TABLE event(step,doc,sid,original_form,rule,status,a,b,before,after,reason);
        CREATE INDEX events ON event(step,sid);
        -- 대량 후보 기록을 단계·입력 순서로 내보낼 때 본문 전체 정렬을 줄인다.
        CREATE INDEX event_step ON event(step);
        -- 유형별 표본·상태 집계는 작은 인덱스에서 찾는다.
        CREATE INDEX event_rule_status ON event(step,rule,status);
        CREATE INDEX event_manual_sid ON event(sid) WHERE status='manual';
        CREATE TABLE stage(step INTEGER PRIMARY KEY,stats TEXT);
        CREATE TABLE request(doc PRIMARY KEY,cid UNIQUE,batch,context_ok,run,same_order,article_sha);
        CREATE TABLE preview(step PRIMARY KEY);
        CREATE TABLE history_drift(doc TEXT PRIMARY KEY);
        CREATE TABLE target(doc,sid,text,ids,valid,PRIMARY KEY(doc,sid));
        CREATE TABLE model(doc,sid,eid,value);
        CREATE INDEX raw_key ON model(doc,sid,eid);
        CREATE TABLE saved(doc,sid,eid,value);
        CREATE INDEX saved_key ON saved(doc,sid,eid);
        CREATE UNIQUE INDEX saved_existing ON saved(doc,sid,eid) WHERE eid IS NOT NULL;
    """)
    # DB 모드는 대상을 먼저 적재한다. 원본 JSON은 해당 기사의 문맥만 보관한다.
    reviewing = review_rows is not None
    if reviewing:
        db.executescript("""
            CREATE TABLE review_input (
                sid TEXT PRIMARY KEY, version TEXT, press TEXT, doc TEXT, source TEXT,
                original TEXT, starting TEXT, row_version TEXT
            );
            CREATE INDEX review_input_doc ON review_input(doc);
        """)
        db.executemany("INSERT INTO review_input VALUES (?,?,?,?,?,?,?,?)", review_rows)
    wanted = set(doc_ids or ())
    selected_docs = ({row[0] for row in db.execute("SELECT DISTINCT doc FROM review_input")}
                     if reviewing else set())
    seen = set()
    for path in paths:
        if reviewing and not selected_docs:
            break
        metadata, count = {}, 0
        for article, key, value in stream_source(path):
            if not article:
                metadata[key] = value
                continue
            doc = value
            publisher = doc["metadata"]["publisher"]
            if press and publisher not in press or wanted and doc["id"] not in wanted:
                continue
            selected = None
            if reviewing:
                if doc["id"] not in selected_docs:
                    continue
                selected = {row["sid"]: row for row in db.execute(
                    "SELECT * FROM review_input WHERE doc=? AND press=?", (doc["id"], publisher))}
                if not selected:
                    continue
            db.execute("INSERT INTO doc VALUES (?,?,?,?)", (doc["id"],path.name,publisher,packed(doc)))
            seen.add(doc["id"])
            count += 1
            for s in sentences(doc):
                form, sid = s["form"], s["id"]
                if reviewing and sid not in selected:
                    continue
                if "entities" in s:
                    expected = [(e["entity_id"],e["target_span"],e["target_type"]) for e in roster(sid,form)]
                    if [(e["entity_id"],e["target_span"],e["target_type"]) for e in s["entities"]] != expected:
                        raise ValueError(f"원본 개체 목록 불일치 {sid}. 원본/리뷰 버전 확인 필요")
                    if any(e.get("rule_evidence") for e in s["entities"]) or s.get("decision"):
                        raise ValueError(f"이미 평가된 입력 {sid}. 평가 전 원본과 별도 reports 필요")
                original, current = form, form
                if reviewing:
                    current = selected[sid]["starting"]
                    # 이 original은 룰의 REVIEW_ 위치를 확인할 JSON 표기다.
                    # DB original_form은 별도의 review_input.source에서만 가져온다.
                    if selected[sid]["source"] != form and selected[sid]["source"] != normalize(form):
                        original = selected[sid]["original"]
                        db.execute("INSERT OR IGNORE INTO history_drift VALUES (?)", (doc["id"],))
                db.execute("INSERT INTO sentence(doc,sid,original,form) VALUES (?,?,?,?)",
                           (doc["id"],sid,original,current))
        if count:
            db.execute("INSERT INTO source VALUES (?,?)",(path.name,packed(metadata)))
    if wanted - seen or (not seen and not reviewing):
        raise ValueError("입력에서 찾지 못한 기사 " + str(sorted(wanted-seen)[:10]))
    if reviewing:
        missing = db.execute("""SELECT r.sid FROM review_input r
            LEFT JOIN sentence s ON s.sid=r.sid AND s.doc=r.doc
            WHERE s.sid IS NULL LIMIT 1""").fetchone()
        if missing:
            raise ValueError("원본 JSON에서 찾지 못한 DB 문장 " + missing["sid"])
    if mode == "post":
        add_reports(db, [Path(p) for p in reports], expected_hash)
    db.commit()
    manifest = dict(mode=mode,input=str(inputs.resolve()),files=[p.name for p in paths],publishers=press,
                    doc_ids=sorted(wanted), reports=[str(p) for p in reports],submitted_sha256=expected_hash,
                    articles=len(seen),sentences=db.execute("SELECT count(*) FROM sentence").fetchone()[0])
    if mode == "post":
        submitted = {r[0] for r in db.execute("SELECT doc FROM request")}
        manifest.update(submitted_articles=len(submitted),source_only_articles=len(seen-submitted),
                        source_only_examples=sorted(seen-submitted)[:5],
                        reordered_articles=db.execute("SELECT count(*) FROM request WHERE NOT same_order").fetchone()[0],
                        different_article_content=db.execute("SELECT count(*) FROM request WHERE NOT context_ok").fetchone()[0],
                        input_mismatch_targets=db.execute("SELECT count(*) FROM target WHERE NOT valid").fetchone()[0])
    (output/"run.json").write_text(packed(manifest),encoding="utf-8")

# 빈도 집계 — 일정 문장 수마다 SQLite에 합산해 메모리 사용량을 제한한다.
def frequency_index(db, output):
    """2단계 통과 범위의 출현 수. 대용량에서 전체 고유 표현을 메모리에 적재하지 않음."""
    if db.execute("SELECT coalesce(max(step),0) FROM stage").fetchone()[0] != 2:
        raise ValueError("빈도 집계는 2단계 적용 후 실행하세요.")
    db.execute("CREATE TABLE IF NOT EXISTS frequency(name,tag,n,PRIMARY KEY(name,tag))")
    db.execute("DELETE FROM frequency")
    counts = Counter()
    for i,(form,) in enumerate(db.execute("SELECT form FROM sentence"),1):
        counts.update((name.strip(),tag) for *_,name,tag in spans(form))
        if i % 10000 == 0:
            flush_counts(db,counts)
    flush_counts(db,counts)
    # 과거 전체와 이번 범위의 분모를 별도 보관
    multi = defaultdict(dict)
    for r in csv_rows(BASE/"tables/multitag.csv"):
        multi[r["name"]].setdefault("과거",{})[r["tag"]] = int(r["n"])
    query = "SELECT name,tag,n FROM frequency WHERE name IN (SELECT name FROM frequency GROUP BY name HAVING count(*)>1)"
    for name,tag,n in db.execute(query):
        multi[name].setdefault("현재",{})[tag] = n
    with (output/"frequency.csv").open("w",encoding="utf-8-sig",newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["표면형","태그","현재 범위 출현"])
        writer.writerows(db.execute("SELECT name,tag,n FROM frequency ORDER BY name,tag"))
    return multi


def flush_counts(db, counts):
    db.executemany("INSERT INTO frequency VALUES (?,?,?) ON CONFLICT(name,tag) DO UPDATE SET n=n+excluded.n",
                   ((name,tag,n) for (name,tag),n in counts.items()))
    counts.clear()


# 단계별 정제 — 후보를 기록한 다음 자동 수정 항목만 작업 사본에 적용한다.
def preview_stage(db, step, mode, history, final, multi, cases):
    if db.execute("SELECT coalesce(max(step),0) FROM stage").fetchone()[0] != step-1:
        raise ValueError("직전 단계 검증 결과 필요")
    db.execute("DELETE FROM event WHERE step=?", (step,))
    for doc,press,sid,original,form in db.execute("SELECT d.id,d.press,s.sid,s.original,s.form FROM sentence s JOIN doc d ON d.id=s.doc ORDER BY s.seq"):
        key = (press,doc,sid)
        actions = proposals(step,key,form,history,final,multi,original)
        if mode == "post" and step == 2:
            extra = post_candidates(db,key,form,cases)
            if extra and any(e["status"]=="apply" for e in actions):
                for e in extra:
                    e.update(status="manual", reason="이전 승인 문장 편집과 중복 / "+e["reason"])
            actions.extend(extra)
            actions.extend(post_review_queue(db,key,form,cases))
        for e in actions:
            db.execute("INSERT INTO event VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (step,doc,sid,form,*(e[k] for k in ("rule","status","a","b","before","after","reason"))))
    db.execute("INSERT OR REPLACE INTO preview VALUES (?)",(step,))
    db.commit()
    return [dict(r) for r in db.execute("SELECT rule,status,sid,before,after FROM event WHERE step=? ORDER BY status, rowid LIMIT 8",(step,))]


def apply_events(form, events):
    end = len(form)
    result = form
    for e in sorted(events,key=lambda x:x["a"],reverse=True):
        a,b = e["a"],e["b"]
        if not 0 <= a < b <= end or form[a:b] != e["before"]:
            raise ValueError("승인 구간 겹침 또는 이전값 불일치")
        result = result[:a]+e["after"]+result[b:]
        end = a
    return result


def validate_edit(step, sid, old, new):
    old_text, new_text = plain(old), plain(new)
    if old_text != new_text:
        raise ValueError("평문 문자 불일치 " + sid)
    left,right = roster(sid,old),roster(sid,new)
    if step == 1 and (new != normalize(old) or
                      [(e["start"],e["end"],e["target_type"]) for e in left] !=
                      [(e["start"],e["end"],e["target_type"]) for e in right]):
        raise ValueError("표식 정규화로 경계·태그·순서 변경 " + sid)
    for e in right:
        if plain(e["target_span"]) != new_text[e["start"]:e["end"]]:
            raise ValueError("개체 위치 불일치 " + e["entity_id"])
    return left,right


def commit_stage(db, step, mode, output, history, final, multi, cases):
    # stage의 확인과 UPDATE를 같은 트랜잭션에서 처리
    output = Path(output)
    stats = dict(candidate=0,apply=0,excluded=0,manual=0,failed=0,changed_sentences=0,entity_delta=0)
    sample = defaultdict(list)
    error_path = output/f"stage{step}_failures.jsonl"
    try:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT coalesce(max(step),0) FROM stage").fetchone()[0] != step-1:
            raise ValueError("단계 순서 불일치")
        if not db.execute("SELECT 1 FROM preview WHERE step=?",(step,)).fetchone():
            raise ValueError("미리보기 실행 필요")
        for status,n in db.execute("SELECT status,count(*) FROM event WHERE step=? GROUP BY status",(step,)):
            stats["candidate"] += n
            stats[status] = n
            sample[status] = [r[0] for r in db.execute("SELECT DISTINCT sid FROM event WHERE step=? AND status=? LIMIT 3",(step,status))]
        nrows = db.execute("SELECT count(*) FROM sentence").fetchone()[0]
        with (output/f"stage{step}_changes.jsonl").open("w",encoding="utf-8") as changes:
            # 문장마다 후보를 재조회하지 않고 한 번의 정렬된 JOIN으로 순서대로 읽는다.
            rows = db.execute("""
                SELECT s.seq,s.doc,s.sid,d.press,s.original,s.form,
                       e.original_form,e.rule,e.a,e.b,e.before,e.after
                FROM sentence s JOIN doc d ON s.doc=d.id
                LEFT JOIN event e ON e.step=? AND e.sid=s.sid AND e.status='apply'
                ORDER BY s.seq,e.a DESC
            """, (step,))
            for _, sentence_rows in groupby(rows, key=lambda row: row["seq"]):
                sentence_rows = list(sentence_rows)
                row = sentence_rows[0]
                doc,sid,press,original,old = (row[name] for name in ("doc","sid","press","original","form"))
                key = (press,doc,sid)
                edits = [row for row in sentence_rows if row["rule"] is not None]
                new = apply_events(old,edits)
                if any(e["original_form"] != old for e in edits):
                    raise ValueError("미리보기 이후 입력 변경 " + sid)
                if edits:
                    left,right = validate_edit(step,sid,old,new)
                    if old == new:
                        raise ValueError("무효 편집 " + sid)
                    stats["entity_delta"] += len(right)-len(left)
                    stats["changed_sentences"] += 1
                    db.execute("UPDATE sentence SET form=? WHERE doc=? AND sid=?",(new,doc,sid))
                    changes.write(packed(dict(doc_id=doc,sentence_id=sid,rules=[e["rule"] for e in edits],
                                              before=old,after=new,old_entities=left,new_entities=right))+"\n")
                if step==1 and normalize(new)!=new:
                    raise ValueError("표식 잔존 " + sid)
                # 변경이 없는 문장은 미리보기에서 이미 판정했다. 수정된 문장만 재적용을 확인한다.
                if edits:
                    replay = proposals(step,key,new,history,final,multi,original)
                    if mode=="post" and step==2:
                        replay += post_candidates(db,key,new,cases)
                    if any(e["status"]=="apply" for e in replay):
                        raise ValueError("재적용 시 추가 변경 " + sid)
        if db.execute("SELECT count(*) FROM sentence").fetchone()[0] != nrows:
            raise ValueError("문장 수 불일치")
        stats.update(rows=nrows,samples=dict(sample))
        db.execute("INSERT INTO stage VALUES (?,?)",(step,packed(stats)))
        db.commit()
    except Exception as exc:
        db.rollback()
        error_path.write_text(packed(dict(step=step,failed=1,sentence_id=locals().get("sid"),error=str(exc))),encoding="utf-8")
        raise
    (output/f"stage{step}_validation.json").write_text(packed(stats),encoding="utf-8")
    if not stats["candidate"]:
        return stats
    with (output/f"stage{step}_candidates.jsonl").open("w",encoding="utf-8") as f:
        for r in db.execute("SELECT * FROM event WHERE step=? ORDER BY rowid",(step,)):
            f.write(packed(dict(r))+"\n")
    return stats


# 노트북 실행 — 단계마다 후보 생성·적용·전후 예시 한 건을 같은 순서로 제공한다.
def run_stage(db, step, mode, output, history, final, multi, cases):
    preview_stage(db, step, mode, history, final, multi, cases)
    stats = commit_stage(db, step, mode, output, history, final, multi, cases)
    with (Path(output) / f"stage{step}_changes.jsonl").open(encoding="utf-8") as changes:
        first = next(changes, None)
    example = json.loads(first) if first else None
    print(packed(stats))
    if example:
        print("문장", example["sentence_id"])
        print("처리 전", example["before"])
        print("처리 후", example["after"])
    else:
        print("이 단계에서 자동으로 수정된 문장이 없습니다.")
    return stats


# 파일 출력 — 정제한 태그와 개체 ID를 새 JSON에 반영한다.
def export_clean(db, directory):
    if db.execute("SELECT count(*) FROM stage").fetchone()[0] != 4:
        raise ValueError("네 단계가 모두 검증되어야 출력 가능")
    directory.mkdir()
    for filename,meta in db.execute("SELECT * FROM source ORDER BY file"):
        with (directory/filename).open("x",encoding="utf-8") as out:
            head = packed(json.loads(meta))[:-1]
            out.write(head + ("," if head != "{" else "") + '"document":[')
            for i,(body,) in enumerate(db.execute("SELECT body FROM doc WHERE file=? ORDER BY rowid",(filename,))):
                doc = json.loads(body)
                # 기사별 한 번의 조회로 모든 문장 결과를 가져온다.
                cleaned = {row["sid"]: row for row in db.execute(
                    "SELECT sid,original,form FROM sentence WHERE doc=?", (doc["id"],))}
                for s in sentences(doc):
                    row = cleaned[s["id"]]
                    if row["original"] != s["form"] or plain(s["form"]) != plain(row["form"]):
                        raise ValueError("내보내기 원문 불일치 " + s["id"])
                    s["form"] = row["form"]
                    if "entities" in s:
                        s["entities"] = [{"entity_id":e["entity_id"],"target_span":e["target_span"],"target_type":e["target_type"],"rule_evidence":[]}
                                         for e in roster(s["id"],s["form"])]
                out.write(("," if i else "")+packed(doc))
            out.write("]}")


def verify_final_replay(db, mode, history, final, multi, cases, output):
    """네 단계를 마친 값에 ①부터 다시 적용해 단계 간 되돌림도 검출."""
    count = 0
    for press,doc,sid,form in db.execute("SELECT d.press,s.doc,s.sid,s.form FROM sentence s JOIN doc d ON s.doc=d.id"):
        for step in (1,2,3,4):
            edits = proposals(step,(press,doc,sid),form,history,final,multi,form)
            if mode=="post" and step==2:
                edits.extend(post_candidates(db,(press,doc,sid),form,cases))
            if any(e["status"]=="apply" for e in edits):
                raise ValueError(f"최종 사본을 다시 정제하면 변경됨 {step} / {sid}")
        count += 1
    result = dict(sentences=count,stages=[1,2,3,4],additional_changes=0)
    (output/"final_replay.json").write_text(packed(result),encoding="utf-8")
    return result

