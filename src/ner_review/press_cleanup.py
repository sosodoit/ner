# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 언론사별 검수대상 재정제
# * 작성일: 2026-11-30
# * 설명: 현재 검수문과 LLM 결과를 대조하고 백업한 변경만 저장
# ***************************************************
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from src.config import get_postgre_connect
from src.data_processing.prepare.tagged_text import plain, spans
from src.ner_review.cleanup_db import review_versions
from src.ner_review.cleanup_rules import BASE, csv_rows, read_history
from src.ner_review.reapply_cleanup import refine_review
from src.ner_review_app.modules.review_targets import HUMAN_REVIEW_METHOD, REVIEW_TARGET_CTES


TABLES = ("ner_human_review", "ner_human_review_add")
KEY_FIELDS = ("data_version", "press", "doc_id", "sentence_id")


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def press_snapshot(pg, press, version, source_version):
    targets = defaultdict(set)
    for method, doc in pg.execute(f"""WITH {REVIEW_TARGET_CTES}
        SELECT DISTINCT review_method,doc_id FROM target_sentences""", (press, [version], None)):
        targets[method].add(doc)
    docs = set().union(*targets.values())
    runs = pg.execute("""SELECT v.run_id,v.review_status,v.llm_review_status,count(*)
        FROM public.ner_runs r JOIN public.ner_reviews v USING(run_id)
        WHERE r.data_version=%s AND split_part(v.run_id,'_',7)=%s
        GROUP BY 1,2,3 ORDER BY 1,2,3""", (version, press)).fetchall()
    if not runs or not docs:
        raise ValueError(f"{press}의 LLM 검수 결과 또는 검수대상 기사가 없습니다.")
    evidence = defaultdict(list)
    for doc, sid, review in pg.execute("""SELECT v.doc_id,v.sentence_id,to_jsonb(v)
        FROM public.ner_reviews v WHERE v.run_id=ANY(%s) AND v.doc_id=ANY(%s)
        ORDER BY v.doc_id,v.sentence_id,v.run_id,v.entity_id,to_jsonb(v)::text""",
        (sorted({r[0] for r in runs}), list(docs))):
        evidence[doc, sid].append(review)
    rows = {}
    for table in TABLES:
        for row, xmin, source, candidate in pg.execute(f"""
            SELECT to_jsonb(h), h.xmin::text, n.form, d.review_candidate
            FROM public.{table} h LEFT JOIN public.ner_documents n
              ON (n.publisher,n.data_version,n.doc_id,n.sentence_id)=(h.press,%s,h.doc_id,h.sentence_id)
            LEFT JOIN public.ner_decision_results d
              ON (d.press,d.data_version,d.doc_id,d.sentence_id)=(h.press,h.data_version,h.doc_id,h.sentence_id)
            WHERE h.press=%s AND ((h.data_version=%s AND h.doc_id=ANY(%s))
               OR h.is_modified IS DISTINCT FROM (coalesce(h.modified_form,h.original_form) IS DISTINCT FROM h.original_form))
            ORDER BY h.data_version,h.doc_id,h.sentence_id
        """, (source_version, press, version, list(docs))):
            key = (table, *(row[k] for k in KEY_FIELDS))
            if key in rows:
                raise ValueError(f"중복 검수 키 {key}")
            rows[key] = (row, xmin, source, candidate)
    return targets, runs, evidence, rows


def snapshot_signature(targets, runs, evidence, rows):
    # 사람의 수정, 원문·LLM 결과·검수대상 변경을 저장 직전 다시 확인한다.
    digest = hashlib.sha256()
    for value in ([sorted((m, sorted(ids)) for m, ids in targets.items()), runs],
                  *evidence.items(), *rows.items()):
        digest.update(json.dumps(value, sort_keys=True, ensure_ascii=False).encode())
        digest.update(b"\n")
    return digest.hexdigest()


def preview_press_cleanup(presses, version_dir, source_version, output, *, include_news1=False):
    if len(presses) != 1:
        raise ValueError("언론사 한 곳을 선택하세요.")
    if presses[0] == "뉴스1" and not include_news1:
        raise ValueError("뉴스1을 지정한 실행에서는 include_news1=True로 설정하세요.")
    press = presses[0]
    version = review_versions(version_dir, presses)[press]
    with get_postgre_connect() as pg:
        pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        targets, runs, evidence, rows = press_snapshot(pg, press, version, source_version)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    docs = set().union(*targets.values())
    changes, pending, backup = [], [], []
    methods = defaultdict(Counter)
    flag_fixes = Counter()
    _, approved = read_history()
    reference_matches = 0
    tag_types = defaultdict(set)
    for row in csv_rows(BASE / "tables/multitag.csv"):
        tag_types[row["name"]].add(row["tag"])
    for key, (row, _, _, _) in rows.items():
        if key[1] == version and key[3] in docs:
            try:
                for *_, name, tag in spans(row["modified_form"] if row["modified_form"] is not None else row["original_form"]):
                    tag_types[name.strip()].add(tag)
            except (ValueError, TypeError):
                continue
    frequencies = {name: sorted(tags) for name,tags in tag_types.items() if len(tags) > 1}
    for key, (row, xmin, source, candidate) in rows.items():
        table, row_version, _, doc, sid = key
        original = row["original_form"]
        current = row["modified_form"] if row["modified_form"] is not None else original
        form, status = current, row["review_status"]
        method = row["review_method"]
        in_scope = row_version == version and doc in docs
        reasons = []
        if in_scope:
            try:
                if source is None or original != source:
                    raise ValueError("검수 원문과 해당 버전 DB 원문 불일치")
                reviews = evidence.get((doc, sid), [])
                result = refine_review((press,doc,sid), original, current, reviews,
                    assess_completion=method == HUMAN_REVIEW_METHOD, frequencies=frequencies)
                form = result["form"]
                reasons = list(dict.fromkeys(note["reason"] for note in result["pending"]))
                if method == HUMAN_REVIEW_METHOD and not candidate and not any(r["entity_id"] for r in reviews):
                    reasons.append("문맥 제공용 문장으로 LLM의 직접 판정이 없음")
                if form != current and plain(form) != plain(original):
                    raise ValueError("수정안의 본문 문자 불일치")
            except ValueError as exc:
                form, reasons = current, [str(exc)]
            if method == HUMAN_REVIEW_METHOD:
                status = "미완료" if reasons else "완료"
            reference = approved.get((press, doc, sid))
            reference_matches += reference is not None and reference == form
            if reasons:
                pending.append(dict(key=key, method=method, status=status, reasons=reasons,
                                    approved_reference=reference))
        flag = form != original
        old_flag_wrong = row["is_modified"] != (current != original)
        if old_flag_wrong:
            flag_fixes[table] += 1
        if in_scope:
            count = methods[method]
            count["수정문 변경"] += form != current
            count["상태 변경"] += status != row["review_status"]
            count["미완료" if status != "완료" else "수정완료" if flag else "이상없음"] += 1
        last_log = (row.get("change_log") or [{}])[-1]
        note = reasons if in_scope and method == HUMAN_REVIEW_METHOD else []
        if (form == current and status == row["review_status"] and flag == row["is_modified"]
                and (not note or last_log.get("보류사유") == note)):
            continue
        # 플래그나 상태만 바꾸는 경우 NULL 수정문도 원래 저장 형태를 유지한다.
        stored = row["modified_form"] if form == current else form
        changes.append(dict(key=key, xmin=xmin, form=stored, status=status, flag=flag, reasons=note))
        backup.append(dict(key=key, xmin=xmin, row=row))
    summary = dict(press=press, version=version, source_version=source_version, runs=runs,
        target_articles=len(docs), target_articles_by_method={m:len(ids) for m,ids in targets.items()},
        methods=methods, wrong_flags=flag_fixes, changed_rows=len(changes), reference_matches=reference_matches,
        signature=snapshot_signature(targets, runs, evidence, rows))
    write_json(output / "before.json", backup)
    write_json(output / "changes.json", changes)
    write_json(output / "pending.json", pending)
    write_json(output / "preview.json", summary)
    return summary


def save_press_cleanup(output):
    output = Path(output)
    summary = json.loads((output / "preview.json").read_bytes())
    changes = json.loads((output / "changes.json").read_bytes())
    backup = {tuple(item["key"]):item["row"] for item in json.loads((output / "before.json").read_bytes())}
    args = (summary["press"], summary["version"], summary["source_version"])
    with get_postgre_connect() as pg:
        pg.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        pg.execute("SET LOCAL lock_timeout='5s'")
        snapshot = press_snapshot(pg, *args)
        if snapshot_signature(*snapshot) != summary["signature"]:
            raise ValueError("검수 데이터가 변경되었습니다. 첫 셀부터 다시 대조하세요.")
        for change in changes:
            key = tuple(change["key"])
            table, version, press, doc, sid = key
            old, xmin, _, _ = snapshot[3][key]
            if (old != backup[key] or xmin != change["xmin"] or press != args[0]
                    or table not in TABLES):
                raise ValueError(f"백업과 저장 대상 불일치 {key}")
            form, status, flag = change["form"], change["status"], change["flag"]
            if status != old["review_status"] and old["review_method"] != HUMAN_REVIEW_METHOD:
                raise ValueError(f"검수방식 상태 보존 실패 {key}")
            if form == old["modified_form"] and status == old["review_status"] and not change["reasons"]:
                result = pg.execute(f"""UPDATE public.{table} SET is_modified=
                    (coalesce(modified_form,original_form) IS DISTINCT FROM original_form)
                    WHERE (data_version,press,doc_id,sentence_id)=(%s,%s,%s,%s) AND xmin::text=%s
                    RETURNING is_modified""", (version,press,doc,sid,xmin)).fetchone()
                if result != (flag,):
                    raise ValueError(f"플래그 보정 실패 {key}")
                continue
            log = json.dumps({"작업":"언론사 자동정제", "작업자":"자동정제", "보류사유":change["reasons"],
                "검수문":form, "이전상태":old["review_status"], "이후상태":status}, ensure_ascii=False)
            result = pg.execute(f"""UPDATE public.{table} SET modified_form=%s, review_status=%s,
                is_modified=(coalesce(%s,original_form) IS DISTINCT FROM original_form),
                updated_at=CASE WHEN review_status IS NOT DISTINCT FROM %s THEN updated_at
                                WHEN %s='완료' THEN now() ELSE NULL END,
                change_log=coalesce(change_log,'[]'::jsonb) || jsonb_build_array(%s::jsonb || jsonb_build_object('시각',now()))
                WHERE (data_version,press,doc_id,sentence_id)=(%s,%s,%s,%s) AND xmin::text=%s
                RETURNING modified_form,review_status,is_modified""",
                (form,status,form,status,status,log,version,press,doc,sid,xmin)).fetchone()
            if result != (form,status,flag):
                raise ValueError(f"저장 결과 불일치 {key}")
    # 새 연결에서 실제 커밋값, 원문, 방식, 담당자를 대조한다.
    with get_postgre_connect() as pg:
        pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        actual_counts = defaultdict(Counter)
        docs = set().union(*snapshot[0].values())
        for table in TABLES:
            saved = {tuple(row[:4]):row[4:] for row in pg.execute(f"""SELECT data_version,press,doc_id,sentence_id,
                modified_form,review_status,is_modified,original_form,review_method,assignee
                FROM public.{table} WHERE press=%s""", (args[0],))}
            for (version, _, doc, _), (form,status,flag,original,method,_) in saved.items():
                if flag != ((form if form is not None else original) != original):
                    raise ValueError(f"커밋 후 수정 플래그 불일치 {table} {doc}")
                if version == args[1] and doc in docs:
                    label = "미완료" if status != "완료" else "수정완료" if flag else "이상없음"
                    actual_counts[method][label] += 1
            for change in changes:
                key = tuple(change["key"])
                if key[0] == table:
                    old = backup[key]
                    expected = (change["form"], change["status"], change["flag"],
                                old["original_form"], old["review_method"], old["assignee"])
                    if saved.get(key[1:]) != expected:
                        raise ValueError(f"커밋 후 검증 실패 {key}")
        for method, counts in summary["methods"].items():
            for label in ("수정완료", "이상없음", "미완료"):
                if actual_counts[method][label] != counts.get(label, 0):
                    raise ValueError(f"커밋 후 집계 불일치 {method} {label}")
    summary["database_counts"] = actual_counts
    summary["verified_after_commit"] = len(changes)
    write_json(output / "saved.json", summary)
    return summary
