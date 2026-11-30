# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: Response 제출물 대조와 승인 위치 판독
# * 작성일: 2026-11-29
# * 설명: 배치 요청·응답과 저장 행을 기존 ID 공간에서 연결
# ***************************************************
import hashlib
import gzip
import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing

from src.ner_review.cleanup_rules import DAILY, ROOT, plain, roster, spans
from src.ner_review.result import strip_tags

ARTICLE_LINE = re.compile(r"(?m)^\[([\w.-]+)\] ")
ENTITY_LINE = re.compile(r"(?m)^- entity_id: (\S+) \| target_span: (.*?) \| target_type: (\w+) \|")
T8_HASH = "fe1bcbaf4d654b989061c2684d12fa93d798ab09498e325c86ca8b82b73ac171"


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def json_lines(path):
    with path.open("rb") as f:
        for line in f:
            yield json.loads(line)


def blocks(text):
    matches = list(ARTICLE_LINE.finditer(text))
    return [(m[1], text[m.end():matches[i+1].start()-1 if i+1 < len(matches) else None])
            for i, m in enumerate(matches)]


def article_digest(article):
    rows = sorted((sid,plain(text)) for sid,text in article)
    return digest(json.dumps(rows,ensure_ascii=False))


def latest_cases():
    """12개 판독 위치의 키·입력 전체는 승인안 시트에서 취득."""
    from openpyxl import load_workbook

    archive = ROOT / "outputs/t7_response_review_20261129"
    workbook = load_workbook(archive / "t6_t7_실제응답_판정_검토.xlsx",
                             read_only=True, data_only=True)
    # None은 해당 ID 정상 유지, 나머지는 원문의 해당 위치를 대체할 구간
    edits = {
        "NZRW2600000002.52132.10.2.E4": ("<24시간: DT>", "24시간", "tagging_wrong", None),
        "NZRW2600000002.119247.12.1.E2": ("<미국: LC>", "<미국: OG>", "tagging_error", None),
        "NZRW2600000002.26783.5.1.E4": ("<K리그1: EV> 6라운드", "<K리그1 6라운드: EV>", "span_error", "span_expansion"),
        "NPRW2600000005.11460.3.1.E8": ("<EPL: EV> 28라운드", "<EPL 28라운드: EV>", "span_error", "span_expansion"),
        "NZRW2600000002.3141.6.2.E1": ("<연말: DT>", "연말", "tagging_wrong", None),
    }
    cases = {}
    for r in workbook["t8 승인안"].values:
        if r and isinstance(r[0], int):
            cases[r[5]] = (r[7], edits.get(r[5]), r[10])
    workbook.close()
    if len(cases) != 12 or edits.keys() - cases.keys():
        raise ValueError("승인안 시트의 행 구성이 달라짐")
    articles = {}
    wanted = {eid.rsplit(".",1)[0] for eid in cases}
    with gzip.open(archive / "기사문맥_원응답_저장.jsonl.gz","rb") as f:
        for line in f:
            r = json.loads(line)
            if r["version"]=="t7" and r["sentence_id"] in wanted:
                # 보관본은 ARTICLE과 다음 블록 사이의 개행을 하나 포함
                text = r["article"].removesuffix("\n")
                articles[r["sentence_id"]] = article_digest(blocks(text))
    return {eid:(*case,articles[eid.rsplit(".",1)[0]]) for eid,case in cases.items()}


def add_reports(db, reports, expected_hash):
    """선택된 기사의 제출/저장 범위를 확인. 모델 중복·미상·null 행은 그대로 보존."""
    for path in reports:
        meta = json.loads((path / "summary.json").read_bytes())
        if meta["prompt_sha256"] != expected_hash or meta["status"] != "completed" or meta["failed"] or meta["pending"]:
            raise ValueError("실행 지문 또는 배치 완료 상태 불일치 " + str(path))
        ids = [r[0] for r in db.execute("SELECT id FROM doc WHERE press=?", (meta["press"],))]
        selected_docs = set(ids)
        manifest = (path/"manifest.sqlite3").resolve().as_uri()+"?mode=ro"
        with closing(sqlite3.connect(manifest,uri=True)) as source_db:
            expected_docs = {doc for doc,status in source_db.execute("SELECT doc_id,status FROM documents")
                             if doc in selected_docs and status=="completed"}
        selected = {digest(json.dumps([meta["data_version"], meta["press"], doc], ensure_ascii=False)):doc for doc in ids}
        found = set()
        for batch in sorted((path / "batches").iterdir()):
            requests = {}
            for row in json_lines(batch/"input.jsonl"):
                cid = row["custom_id"]
                if cid not in selected:
                    continue
                if cid in found or digest(row["body"]["instructions"]) != expected_hash:
                    raise ValueError("요청 중복 또는 제출 지문 불일치 " + cid)
                found.add(cid)
                doc = selected[cid]
                article, target = row["body"]["input"].removeprefix("# ARTICLE\n").split("\n\n# REVIEW_TARGETS\n", 1)
                submitted = blocks(article)
                original = list(db.execute("SELECT sid,original FROM sentence WHERE doc=? ORDER BY seq", (doc,)))
                by_sid = dict(submitted)
                same_order = [sid for sid,_ in submitted] == [sid for sid,_ in original]
                context_ok = (len(by_sid)==len(submitted)==len(original) and
                              all(sid in by_sid and by_sid[sid] in (plain(form),strip_tags(form))
                                  and plain(by_sid[sid]) == plain(form) for sid,form in original))
                db.execute("INSERT INTO request VALUES (?,?,?,?,?,?,?)",
                           (doc, cid, batch.name, context_ok, meta["run_id"], same_order,article_digest(submitted)))
                for sid, block in blocks(target):
                    text, evidence = block.split("\n이 문장은", 1)
                    ids_in_order = ENTITY_LINE.findall(evidence)
                    src = db.execute("SELECT original FROM sentence WHERE doc=? AND sid=?", (doc, sid)).fetchone()
                    full = roster(sid, text)
                    valid = bool(src and src[0] == text and context_ok and
                                 [(e["entity_id"], e["target_span"], e["target_type"]) for e in full] == ids_in_order)
                    db.execute("INSERT INTO target VALUES (?,?,?,?,?)",
                               (doc, sid, text, json.dumps(ids_in_order, ensure_ascii=False), valid))
                requests[cid] = doc
            if not requests:
                continue
            for row in json_lines(batch/"output.jsonl"):
                cid = row["custom_id"]
                if cid not in selected:
                    continue
                if cid not in requests:
                    raise ValueError("배치 내 응답 키 불일치 " + cid)
                doc = requests.pop(cid)
                response = row["response"]
                body = response["body"]
                if row["error"] or response["status_code"] != 200 or body["status"] != "completed" or digest(body["instructions"]) != expected_hash:
                    raise ValueError("모델 원응답 불완전 " + cid)
                output = "".join(part["text"] for item in body["output"] for part in item.get("content", [])
                                 if part["type"] == "output_text")
                for r in json.loads(output)["reviews"]:
                    db.execute("INSERT INTO model VALUES (?,?,?,?)", (doc, r["sentence_id"], r["entity_id"], json.dumps(r, ensure_ascii=False)))
            if requests:
                raise ValueError("응답 누락 " + str(list(requests)[:3]))
        docs = {selected[c] for c in found}
        if docs != expected_docs:
            raise ValueError("manifest 대비 요청 기사 누락·추가 "+str(sorted(docs^expected_docs)[:5]))
        with (path / "reviews.jsonl").open("rb") as data:
            for line in data:
                r = json.loads(line)
                if r["doc_id"] in docs:
                    if r["run_id"] != meta["run_id"]:
                        raise ValueError("다른 실행의 저장 행")
                    db.execute("INSERT INTO saved VALUES (?,?,?,?)", (r["doc_id"],r["sentence_id"],r["entity_id"],json.dumps(r, ensure_ascii=False)))
    # 실제 제출된 기존 ID의 저장 누락/추가/중복은 구조적 실패
    for doc, sid, ids in db.execute("SELECT doc,sid,ids FROM target"):
        saved = [r[0] for r in db.execute("SELECT eid FROM saved WHERE doc=? AND sid=? AND eid IS NOT NULL", (doc,sid))]
        if sorted(saved) != sorted(e[0] for e in json.loads(ids)):
            raise ValueError("제출·저장 ID 집합 불일치 " + sid)
    if not db.execute("SELECT count(*) FROM request").fetchone()[0]:
        raise ValueError("대상 범위에 연결된 배치 요청이 없습니다")
    if db.execute("SELECT count(*) FROM saved s WHERE NOT EXISTS (SELECT 1 FROM sentence t WHERE (s.doc,s.sid)=(t.doc,t.sid)) OR (s.eid IS NOT NULL AND NOT EXISTS (SELECT 1 FROM target t WHERE (s.doc,s.sid)=(t.doc,t.sid)))").fetchone()[0]:
        raise ValueError("원문 또는 제출 목록 밖의 저장 행")


def expected_edit(cases, eid, submitted, entity, article_sha):
    if eid in cases and cases[eid][0] == submitted and cases[eid][3]==article_sha:
        return True, cases[eid][1], cases[eid][2]
    # 일 단위 운행 횟수의 보존만 좁은 문형으로 재사용
    if entity["target_span"] == "<하루: DT>" and DAILY.match(plain(submitted)[entity["end"]:]):
        return True, None, "일별 운행 횟수의 하루 DT 유지"
    return False, None, ""


def post_candidates(db, key, form, cases):
    _, doc, sid = key
    target = db.execute("SELECT text,valid FROM target WHERE doc=? AND sid=?", (doc,sid)).fetchone()
    if not target or not target["valid"] or target["text"] != form:
        return []
    result = []
    article_sha = db.execute("SELECT article_sha FROM request WHERE doc=?",(doc,)).fetchone()[0]
    for e in roster(sid, form):
        known, edit, reason = expected_edit(cases, e["entity_id"], form, e, article_sha)
        if known and edit:
            before, after, _, _ = edit
            start = next(a for a, _, lo, *_ in spans(form) if lo == e["start"])
            if not form.startswith(before, start):
                raise ValueError("승인한 ID의 실제 인용 위치 불일치 " + e["entity_id"])
            result.append(dict(rule="P-APPROVED",status="apply",a=start,b=start+len(before),
                               before=before,after=after,reason=e["entity_id"]+" / "+reason))
    return result


def post_review_queue(db, key, form, cases):
    """원응답과 저장 제안을 분리해 후보에 남긴다. null 기본행은 후보에서 제외."""
    _, doc, sid = key
    target = db.execute("SELECT text,valid FROM target WHERE doc=? AND sid=?",(doc,sid)).fetchone()
    raw = defaultdict(list)
    saved = defaultdict(list)
    for table,group in [("model",raw),("saved",saved)]:
        for eid,value in db.execute(f"SELECT eid,value FROM {table} WHERE doc=? AND sid=?",(doc,sid)):
            group[eid].append(json.loads(value))
    result = []
    original = {e["entity_id"]:e for e in roster(sid,target["text"])} if target and target["valid"] else {}
    req = db.execute("SELECT article_sha FROM request WHERE doc=?",(doc,)).fetchone()
    for eid in dict.fromkeys([*saved,*raw]):
        has_edit = any(r["corrected_span"] or r["review_needed"] for r in saved[eid]) or bool(raw[eid])
        e = original.get(eid)
        known,edit,why = expected_edit(cases,eid,target["text"],e,req[0]) if e else (False,None,"")
        if known and edit and len(raw[eid])<=1:
            continue
        if not has_edit and not known and (eid is None or e):
            continue
        rule = "P-NULL" if eid is None else "P-REVIEW"
        status = "excluded" if known and not edit and len(raw[eid])<=1 else "manual"
        detail = dict(entity_id=eid,reason=why or "승인 근거/입력 정합성 확인",raw=raw[eid],saved=saved[eid])
        result.append(dict(rule=rule,status=status,a=0,b=len(form),before=form,after=form,reason=json.dumps(detail,ensure_ascii=False)))
    return result


def export_reviews(db, path, cases):
    """원본 ID에 판독 저장. 재번호화된 개체는 평문 위치·종류·표면이 모두 같아야 연결."""
    counts = defaultdict(int)
    raw_count = saved_count = 0
    with path.open("x", encoding="utf-8") as out:
        for req in db.execute("SELECT * FROM request ORDER BY doc"):
            doc = req["doc"]
            for s in db.execute("SELECT sid,original,form FROM sentence WHERE doc=? ORDER BY seq", (doc,)):
                sid = s["sid"]
                target = db.execute("SELECT * FROM target WHERE doc=? AND sid=?", (doc,sid)).fetchone()
                raw, saved = defaultdict(list), defaultdict(list)
                for table, group in [("model",raw),("saved",saved)]:
                    for eid, value in db.execute(f"SELECT eid,value FROM {table} WHERE doc=? AND sid=?", (doc,sid)):
                        group[eid].append(json.loads(value))
                if not saved:
                    raise ValueError("문장의 저장 행 누락 " + sid)
                original = {e["entity_id"]:e for e in roster(sid,target["text"])} if target and target["valid"] else {}
                final = {(e["start"],e["end"],e["target_span"]):e["entity_id"] for e in roster(sid,s["form"])}
                for eid in dict.fromkeys([*saved,*raw]):
                    e = original.get(eid)
                    link = final.get((e["start"],e["end"],e["target_span"])) if e else None
                    known, edit, why = expected_edit(cases,eid,target["text"],e,req["article_sha"]) if e else (False,None,"")
                    if eid is None:
                        status = "null_manual" if raw[eid] or any(r["corrected_span"] or r["error_lv1"] for r in saved[eid]) else "context"
                    elif not e or len(raw[eid]) > 1:
                        status = "input_manual"
                    elif known:
                        status = "approved_edit" if edit else "approved_keep"
                        if edit:
                            before,after,*_ = edit
                            start = e["start"]
                            end = start+len(plain(before))
                            expected = [(start+x["start"],start+x["end"],x["target_span"]) for x in roster(sid,after)]
                            current = [item for item in final if item[0]<end and item[1]>start]
                            if current != expected:
                                status = "manual"
                        elif link is None:
                            status = "manual"
                    elif raw[eid] or any(r["corrected_span"] or r["review_needed"] for r in saved[eid]):
                        status = "manual"
                    else:
                        status = "no_proposal"
                    # 정상 생략과 잘못된 ID·인용·유형을 따로 측정
                    def agrees(rows, stored=False):
                        if not known:
                            return None
                        if not edit:
                            return (len(rows)==1 and rows[0]["corrected_span"] is None and not rows[0]["review_needed"]) if stored else not rows
                        return len(rows)==1 and not rows[0]["review_needed"] and tuple(rows[0][k] for k in ("target_span","corrected_span","error_lv1","error_lv2")) == edit
                    adjudicated = None
                    if status in {"approved_keep","approved_edit"}:
                        values = edit or (e["target_span"],None,None,None)
                        adjudicated = dict(zip(("target_span","corrected_span","error_lv1","error_lv2"),values))
                        adjudicated.update(entity_id=eid,sentence_id=sid,review_needed=False)
                    row = dict(doc_id=doc,sentence_id=sid,entity_id=eid,custom_id=req["cid"],batch=req["batch"],
                               article_matches=bool(req["context_ok"]),article_order_matches=bool(req["same_order"]),
                               submitted_roster_matches=bool(target["valid"]) if target else None,
                               submitted_form=target["text"] if target else None,cleaned_form=s["form"],
                               same_occurrence_final_id=link,disposition=status,adjudicated=adjudicated,expected_edit=edit,reason=why,
                               raw_agrees=agrees(raw[eid]),stored_agrees=agrees(saved[eid],True),
                               raw=raw[eid],saved=saved[eid])
                    out.write(json.dumps(row,ensure_ascii=False)+"\n")
                    counts[status] += 1
                    raw_count += len(raw[eid])
                    saved_count += len(saved[eid])
            # 모델이 요청에 없는 문장 ID를 적은 경우도 누락 없이 보존
            for sid,eid,value in db.execute("SELECT sid,eid,value FROM model m WHERE doc=? AND NOT EXISTS (SELECT 1 FROM sentence s WHERE (s.doc,s.sid)=(m.doc,m.sid))",(doc,)):
                out.write(json.dumps(dict(doc_id=doc,sentence_id=sid,entity_id=eid,custom_id=req["cid"],batch=req["batch"],disposition="input_manual",raw=[json.loads(value)],saved=[],same_occurrence_final_id=None),ensure_ascii=False)+"\n")
                counts["input_manual"] += 1
                raw_count += 1
    if (raw_count,saved_count) != (db.execute("SELECT count(*) FROM model").fetchone()[0],
                                   db.execute("SELECT count(*) FROM saved").fetchone()[0]):
        raise ValueError("판독 내보내기에서 원응답/저장 행 수가 달라짐")
    return dict(counts)
