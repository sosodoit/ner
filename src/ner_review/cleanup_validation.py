# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: NER 정제 인계 및 프롬프트 검증
# * 작성일: 2026-11-29
# * 설명: 기존 노트북의 입력 변환과 제출 직전 요청을 로컬에서 재현
# ***************************************************
import ast
import json
import os
import re
import sqlite3
from collections import Counter
from contextlib import nullcontext
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pandas as pd

from src.data_processing.prepare.transform import entity_data
from src.ner_review import response_batch
from src.ner_review.cleanup import packed, sentences, stream_source
from src.ner_review.cleanup_response import ENTITY_LINE, T8_HASH, blocks, digest
from src.ner_review.cleanup_rules import ROOT, plain, roster, spans
from src.ner_review.decision.batch import _target_from_rows, build_decision_input
from src.ner_review.response_input import _sentence


def cell(path, index):
    return "".join(json.loads(path.read_bytes())["cells"][index]["source"])


def check_sparse_order():
    """저장된 E1,E10,... 희소 입력을 운영 정렬식으로 재정렬하고 번호·인용·근거 보존을 검사."""
    from src.ner_review.decision.batch import ENTITY_ORDER_SQL

    sid = "NZRW2600000003.12617.6.1"
    path = ROOT/"outputs/decision_2/run_20261120_014739/press/뉴시스/results.jsonl"
    with path.open(encoding="utf-8") as source:
        entry = next(json.loads(line) for line in source if sid in line and json.loads(line)["sentence_id"] == sid)
    saved = entry["source"]["existing_entities"]
    # PostgreSQL substring(... from regexp)의 캡처 그룹만 SQLite 함수로 제공한다.
    order = re.sub(r"substring\((r.entity_id) from ('[^']+')\)",r"capture(\1, \2)",ENTITY_ORDER_SQL)
    with sqlite3.connect(":memory:") as db:
        db.create_function("capture",2,lambda value,pattern: re.search(pattern,value)[1])
        db.execute("CREATE TABLE ids(entity_id TEXT PRIMARY KEY, payload TEXT)")
        db.executemany("INSERT INTO ids VALUES (?,?)",[(e["entity_id"],packed(e)) for e in saved])
        ordered = [json.loads(row[0]) for row in db.execute("SELECT payload FROM ids r ORDER BY "+order)]
    suffixes = lambda items: [int(e["entity_id"].rsplit(".E",1)[1]) for e in items]
    if suffixes(ordered)!=[1,2,3,4,6,8,9,10,11,12,14] or sorted(map(packed,saved))!=sorted(map(packed,ordered)):
        raise ValueError("희소 후보의 정렬·ID·인용 근거 불일치 "+sid)
    return dict(sentence_id=sid,previous=suffixes(saved),verified=suffixes(ordered),source=str(path.relative_to(ROOT)))


def response_row(doc, paragraph, sentence, porder, sorder):
    metadata = doc["metadata"]
    # 변환 검증 전용. 전 문장을 대상에 넣어 태그가 빠지는 문장도 탐지
    row = dict(data_version="local-cleanup",press=metadata["publisher"],doc_id=doc["id"],
               document_title=metadata.get("title"),paragraph_id=paragraph["id"],paragraph_order=porder,
               sentence_id=sentence["id"],sentence_order=sorder,form=sentence["form"],
               review_candidate=True,rule_evidence=[],candidate_rule_ids=None,detected_entities=None)
    for k in ("date","author","topic","original_topic"):
        row[k] = metadata.get(k)
    for kind in ("tagging_error","tagging_merge"):
        for k in ("probability","result","confidence"):
            row[f"{kind}_{k}"] = None
    return row


def check_notebooks(doc, expected=T8_HASH, *, complete_titles=False):
    from src.ner_review import response_batch as batch
    from src.ner_review.response import BASE_DIR
    from src.ner_review.result import strip_tags

    rows = [response_row(doc,p,s,i,j) for i,p in enumerate(doc["paragraph"]) for j,s in enumerate(p["sentence"])]
    summary = {}
    for name in ("run_response_2.ipynb",):
        path = ROOT/"execution"/name
        # 실제 셀 4의 마지막 ORDER BY 절을 역순으로 넣은 로컬 행에 적용한다.
        sql = next(node.value.value for node in ast.parse(cell(path,4)).body if isinstance(node,ast.Assign)
                   and getattr(node.targets[0],"id","")=="query")
        order = sql.rsplit("ORDER BY",1)[1].strip()
        keys = ["doc_id","paragraph_order","paragraph_id","sentence_order","sentence_id","press","data_version"]
        keys_frame = pd.DataFrame(rows)[keys].reset_index().rename(columns={"index":"idx"}).iloc[::-1]
        with sqlite3.connect(":memory:") as conn:
            keys_frame.to_sql("sentences",conn,index=False)
            selected = conn.execute("SELECT n.idx FROM sentences n JOIN sentences t ON t.idx=n.idx ORDER BY "+order)
            ordered_rows = [rows[i] for i, in selected]
        versions = {"local-cleanup"} if complete_titles else set()
        env = dict(pd=pd, response_documents=pd.DataFrame(ordered_rows), display=lambda *args: None, COMPLETE_TITLE_VERSIONS=versions)
        exec(cell(path,6),env)
        with patch.dict(os.environ,MODEL_NAME="gpt-5.1", API_PROVIDER="OPENAI", RESPONSE_MODE="batch"):
            exec(cell(path,9),env)
            exec(cell(path,10),env)
        env["verify_response_processor"]()
        env["verify_response_processor"] = lambda: None
        requests = []
        # 여기서만 전송 함수를 가로챈다. 요청 생성과 직렬화는 실제 batch 코드 사용
        class Captured(Exception):
            pass
        def capture(client,state,group,poll_seconds):
            requests.extend(json.loads(line) for _,line in group)
            raise Captured()
        with TemporaryDirectory() as tmp, patch.object(batch,"create_client",return_value=nullcontext(object())), patch.object(batch,"_remote",capture):
            env["output_root"] = lambda version: Path(tmp)/"local"
            try:
                env["execute"]([doc["id"]],"local-cleanup",doc["metadata"]["publisher"],1)
            except Captured:
                pass
        if len(requests) != 1:
            raise ValueError("제출 직전 요청 없음")
        sha = digest(json.loads(packed(requests[0]))["body"]["instructions"])
        if sha != expected:
            raise ValueError(f"{name} 지문 변경 {sha} (기대 {expected})")
        article,targets = requests[0]["body"]["input"].removeprefix("# ARTICLE\n").split("\n\n# REVIEW_TARGETS\n",1)
        text_only = plain if complete_titles else strip_tags
        if blocks(article) != [(row["sentence_id"],text_only(row["form"])) for row in rows]:
            raise ValueError(name+" 제출 기사 순서 또는 원문 불일치")
        for (sid, block), row in zip(blocks(targets),rows,strict=True):
            es = _sentence(row,complete_titles=complete_titles)["entities"]
            if sid!=row["sentence_id"] or ENTITY_LINE.findall(block)!=[(e["entity_id"],e["target_span"],e["target_type"]) for e in es]:
                raise ValueError(name+" 제출 대상 순서 또는 개체 불일치 "+sid)
        summary[name] = dict(label=env["RUN_LABEL"],instructions_sha256=sha, custom_id=requests[0]["custom_id"],
                             source_order_verified=len(rows),complete_titles=complete_titles)
    fixture = json.loads((BASE_DIR/"src/ner_review/fixtures/gangwon_t2_expansions.json").read_bytes())
    cases = fixture["cases"]+fixture["confirmed_cases"]
    summary.update(fixture_cases=len(cases),fixture_entities=sum(len(r["sentence"]["entities"]) for r in cases))
    return summary


def verify_handoff(db, folder, output, *, complete_titles=True):
    # 실제 전체 처리 노트북의 문장 추출 함수만 로드. 참조 사전·DB·API 초기화 셀 제외
    tree = ast.parse(cell(ROOT/"execution/run_rule_pipeline_2.ipynb",20))
    function = next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=="sentence_data_from_documents")
    env = dict(pd=pd,tqdm=lambda docs,**kw: docs)
    exec(compile(ast.Module(body=[function],type_ignores=[]),"<rule cell 20>","exec"),env)
    stats = Counter()
    special = []
    prompt = response_batch.build_system_prompt(response_batch.PROMPT_DIR)
    for filename,meta in db.execute("SELECT file,meta FROM source ORDER BY file"):
        path = folder/filename
        env["DATA_PATH"] = path
        metadata = json.loads(meta)
        observed_meta = {}
        def docs():
            for article,key,value in stream_source(path):
                if article:
                    yield value
                else:
                    observed_meta[key] = value
        originals = iter(db.execute("SELECT body FROM doc WHERE file=? ORDER BY rowid",(filename,)))
        stream = docs()
        while chunk := list(islice(stream,100)):
            frame = env["sentence_data_from_documents"](metadata,chunk)
            entities = entity_data(frame,complete_titles=complete_titles)
            groups = iter(entities.groupby(["doc_id","sentence_id"],sort=False))
            for doc in chunk:
                old = json.loads(next(originals)[0])
                if {k:v for k,v in doc.items() if k!="paragraph"} != {k:v for k,v in old.items() if k!="paragraph"}:
                    raise ValueError("기사 메타데이터 불일치 "+doc["id"])
                para = []
                titles = []
                for porder,(p,previous) in enumerate(zip(doc["paragraph"],old["paragraph"],strict=True)):
                    if {k:v for k,v in p.items() if k!="sentence"} != {k:v for k,v in previous.items() if k!="sentence"}:
                        raise ValueError("문단 불일치 "+doc["id"])
                    converted = []
                    for sorder,(s,src) in enumerate(zip(p["sentence"],previous["sentence"],strict=True)):
                        sid,form = s["id"],s["form"]
                        if {k:v for k,v in s.items() if k not in ("form","entities")} != {k:v for k,v in src.items() if k not in ("form","entities")}:
                            raise ValueError("문장 키/메타데이터 불일치 "+sid)
                        if plain(src["form"]) != plain(form):
                            raise ValueError("출력 원문 불일치 "+sid)
                        expected = [(e["entity_id"],e["target_span"],e["target_type"]) for e in roster(sid,form)]
                        for index,(_,_,_,_,name,_) in enumerate(spans(form)):
                            if any(c in name for c in "<>:"):
                                titles.append(dict(sentence_id=sid,entity_id=expected[index][0],name=name,target_span=expected[index][1]))
                        key,group = next(groups)
                        if key != (doc["id"],sid) or not group["form"].eq(form).all():
                            raise ValueError("룰 입력 키/문장 불일치 "+sid)
                        actual = list(group.dropna(subset=["entity_id"])[["entity_id","entity_tagging","entity_type"]].itertuples(index=False,name=None))
                        if expected != actual:
                            raise ValueError("기존 룰 파서가 누락·재번호화한 개체 "+sid+" "+str((expected,actual)))
                        rule_rows = [dict(review_data_version="local-cleanup",review_press=doc["metadata"]["publisher"],review_doc_id=doc["id"],
                                          review_sentence_id=sid,review_original_form=form,rule_entity_id=r.entity_id,
                                          entity_tagging=r.entity_tagging,entity_type=r.entity_type) for r in group.itertuples()]
                        payload = json.loads(build_decision_input(_target_from_rows(rule_rows,complete_titles=complete_titles)).split("\n",1)[1])
                        if payload["doc_id"] != doc["id"] or payload["sentence_id"]!=sid or payload["sentence"]!=form:
                            raise ValueError("Decision 키·문장 불일치 "+sid)
                        response = _sentence(response_row(doc,p,s,porder,sorder),complete_titles=complete_titles)
                        for elist in [payload["existing_entities"],response["entities"]]:
                            if expected != [(e["entity_id"],e["target_span"],e["target_type"]) for e in elist]:
                                raise ValueError("LLM 입력 개체 불일치 "+sid)
                        stats["entities"] += len(expected)
                        stats["sentences"] += 1
                        converted.append(response)
                    para.append(dict(id=p["id"],sentence=converted))
                task,err = next(response_batch._prepare([doc["id"]],[dict(doc,paragraph=para,complete_titles=complete_titles)],"local-cleanup",
                                                        doc["metadata"]["publisher"],"gpt-5.1",prompt))
                if err:
                    raise ValueError(str(err))
                article,target = task["request"]["body"]["input"].removeprefix("# ARTICLE\n").split("\n\n# REVIEW_TARGETS\n",1)
                ss = list(sentences(doc))
                if blocks(article) != [(s["id"],plain(s["form"])) for s in ss]:
                    raise ValueError("ARTICLE 원문·순서 불일치 "+doc["id"])
                for (sid,block),s in zip(blocks(target),ss,strict=True):
                    expected = [(e["entity_id"],e["target_span"],e["target_type"]) for e in roster(s["id"],s["form"])]
                    if sid!=s["id"] or block.split("\n이 문장은",1)[0]!=s["form"] or ENTITY_LINE.findall(block)!=expected:
                        raise ValueError("REVIEW_TARGETS 문장·ID 불일치 "+sid)
                stats["articles"] += 1
                if titles:
                    # 전량은 위 요청 검증으로 확인한다. 별도로 첫 두 특수 명칭 기사의 실제 노트북 JSONL도 남긴다.
                    probe = check_notebooks(doc,complete_titles=complete_titles) if len(special)<2 else None
                    special.append(dict(doc_id=doc["id"],titles=titles,notebooks=probe))
            if next(groups,None) is not None:
                raise ValueError("룰 입력에 추가 문장")
        if next(originals,None) is not None or observed_meta!=metadata:
            raise ValueError("기사 누락 또는 최상위 메타데이터 불일치 "+filename)
    if stats["sentences"] != db.execute("SELECT count(*) FROM sentence").fetchone()[0]:
        raise ValueError("최종 인계 문장 수 불일치")
    stats["instructions_sha256"] = digest(prompt)
    (output/"title_validation.json").write_text(packed(special),encoding="utf-8")
    (output/"handoff_validation.json").write_text(packed(stats),encoding="utf-8")
    return dict(stats)


def verify_rule_candidates(db, folder, output):
    """실제 룰과 후보 후처리가 남긴 희소 목록을 Decision 입력으로 재구성."""
    import io
    from contextlib import redirect_stdout, redirect_stderr

    rule_nb = ROOT/"execution/run_rule_pipeline_2.ipynb"
    env = dict(pd=pd,Path=Path,summary_df=pd.DataFrame())
    exec(cell(rule_nb,12),env)
    exec(cell(rule_nb,20),env)
    exec(cell(ROOT/"execution/run_rule_pipeline_3.ipynb",3),env)
    env.update(CLEANED_INPUT_DIR=folder,COMPLETE_TITLES=True)
    stats = Counter()
    with TemporaryDirectory() as tmp,(output/"decision_candidates.jsonl").open("x",encoding="utf-8") as out:
        for filename,meta in db.execute("SELECT * FROM source ORDER BY file"):
            path = folder/filename
            publisher = path.stem
            env["DATA_PATH"] = path
            rows = (v for article,_,v in stream_source(path) if article)
            while docs := list(islice(rows,1000)):
                with redirect_stdout(io.StringIO()),redirect_stderr(io.StringIO()):
                    data = env["run_required_rules"](json.loads(meta),docs)
                rules = [k for k in data if k.startswith(("EXT_S","EXT_E")) and not k.endswith("_PATTERN")]
                hits = data[rules].eq(True).any(axis=1) & data["EXT_E001"].eq(True) & ~data["EXT_S001"].eq(True)
                candidates = data[hits]
                stats["rule_candidate_rows"] += len(candidates)
                if candidates.empty:
                    continue
                target = Path(tmp)/publisher/"candidate_rule_results.csv"
                target.parent.mkdir(exist_ok=True)
                candidates.to_csv(target,index=False,encoding="utf-8-sig")
                _,selected = env["postprocess_press"](files=[target],output_dir=Path(tmp)/"processed")
                for (doc,sid),group in selected.groupby(["doc_id","sentence_id"],sort=False):
                    form = group.iloc[0]["form"]
                    source = {e["entity_id"]:e for e in roster(sid,form)}
                    group = group.rename(columns={"entity_id":"rule_entity_id"})
                    local = group.assign(review_data_version="local-cleanup",review_press=publisher,review_doc_id=doc,
                                         review_sentence_id=sid,review_original_form=form)
                    result = _target_from_rows(local.to_dict("records"),complete_titles=True)
                    payload = json.loads(build_decision_input(result).split("\n",1)[1])
                    existing = payload["existing_entities"]
                    if len(existing)!=len(set(group["rule_entity_id"].dropna())) or any(
                        (e["target_span"],e["target_type"])!=(source[e["entity_id"]]["target_span"],source[e["entity_id"]]["target_type"])
                        for e in existing
                    ) or payload["sentence"]!=db.execute("SELECT form FROM sentence WHERE doc=? AND sid=?",(doc,sid)).fetchone()[0]:
                        raise ValueError("실제 룰 후보 ID 또는 문장 불일치 "+sid)
                    stats["decision_sentences"] += 1
                    stats["decision_entities"] += len(existing)
                    out.write(packed(payload)+"\n")
    (output/"rule_validation.json").write_text(packed(stats),encoding="utf-8")
    return dict(stats)
