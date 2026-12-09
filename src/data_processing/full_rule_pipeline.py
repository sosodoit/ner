# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 전체 문장 룰 검출
# * 작성일: 2026-12-04
# * 설명: 원결과와 후처리 결과에 모든 문장을 보존하고 검수 대상만 구분
# ***************************************************
import hashlib
import json
import re
from contextlib import closing
from itertools import islice
from pathlib import Path
from src.postgresql.article_status import article_stage

import pandas as pd

from .prepare.source_json import sentences, stream_source
from .prepare.tagged_text import normalize_review_tags, plain, roster
from .prepare.transform import entity_data
from .rules.entity_rules import ext_e001, ext_e002, ext_e003, ext_e004, ext_e005, ext_e006
from .rules.sentence_rules import ext_s001, ext_s002, ext_s003


# 분류용 룰과 포괄적인 룰은 오류 판정에서 제외. 원결과에는 그대로 보존.
EXCLUDED_RULES = {
    "EXT_E001", "EXT_E002", "EXT_S001", "EXT_S002",
    "EXT_E003_AF_006", "EXT_E003_LC_006",
}
BASE_COLUMNS = ["id", "doc_id", "sentence_id", "entity_id", "form",
                "entity_tagging", "entity_name", "entity_type"]
DATE_CONTENT_RE = r"^\s*(?:\d{4}(?:년도|년)?(?:\s*\d{1,2}월(?:\s*\d{1,2}일)?)?|\d{1,2}월\s*\d{1,2}일)\s+\S+"


def detect_rules(source_id, documents, references):
    """기사 청크의 모든 문장과 개체를 검출. 개체 없는 문장도 한 행 보존."""
    rows = [dict(id=source_id, doc_id=doc["id"], sentence_id=sentence["id"],
                 form=normalize_review_tags(sentence["form"]))
            for doc in documents for paragraph in doc["paragraph"]
            for sentence in paragraph["sentence"]]
    data = pd.DataFrame(rows)
    if data.empty:
        raise ValueError("문장이 없는 기사 청크입니다.")
    if data.duplicated(["doc_id", "sentence_id"]).any():
        raise ValueError("기사 청크에 중복 문장 ID가 있습니다.")
    for rule in (ext_s001, ext_s002, ext_s003):
        data = rule(data)
    data = entity_data(data)
    for rule, reference in (
        (ext_e001, references["error_data"]), (ext_e002, None),
        (ext_e003, references["mistag_data"]), (ext_e004, references["tag_data"]),
        (ext_e005, references["tag_data"]), (ext_e006, references["tag_data"]),
    ):
        data = rule(data, reference) if reference is not None else rule(data)
    # 사전의 룰 ID에 들어간 공백을 DB 컬럼명과 통일
    data.columns = [re.sub(r"\s+", "", name) if name.startswith("EXT_") else name
                    for name in data.columns]
    if data.columns.duplicated().any():
        raise ValueError("공백 정리 후 중복 룰 컬럼이 있습니다.")
    rule_columns = [name for name in data if name.startswith("EXT_")]
    return data[[*BASE_COLUMNS, *rule_columns]].copy()


def postprocess_rules(raw, martial_doc_ids, publisher, source_version):
    """오탐 조건만 무효화하고, 행 삭제 없이 문장별 검수 분류를 계산."""
    data = raw.drop(columns=[name for name in raw
                            if name.removesuffix("_PATTERN") in EXCLUDED_RULES])
    entities = data["entity_name"].fillna("").astype(str)
    # 같은 개체명이 반복되어도 E번호에 대응하는 실제 위치 사용
    sentence_forms = data[["sentence_id", "form"]].drop_duplicates()
    positions = {sid: {item["entity_id"]: item["start"] for item in roster(sid, form)}
                 for sid, form in sentence_forms.itertuples(index=False, name=None)}
    plain_forms = {sid: plain(form) for sid, form in sentence_forms.itertuples(index=False, name=None)}
    forms = data["sentence_id"].map(plain_forms)
    starts = [positions[sid].get(eid, -1) for sid, eid in zip(data["sentence_id"], data["entity_id"])]
    previous = pd.Series([text[start - 1] if start > 0 else "" for text, start in zip(forms, starts)], index=data.index)
    following = pd.Series([text[start + len(entity)] if start >= 0 and start + len(entity) < len(text) else ""
                           for text, entity, start in zip(forms, entities, starts)], index=data.index)
    found = pd.Series(starts, index=data.index).ge(0)
    invalid = {
        "EXT_E004_DT_001": entities.str.startswith("한") | (entities.str.startswith("오는") & pd.Series(starts, index=data.index).gt(0) & ~previous.str.isspace()),
        "EXT_E004_DT_003": entities.str.endswith(("경", "간", "초")),
        "EXT_E004_DT_007": entities.str.endswith("날") & found & following.ne("") & ~following.str.isspace(),
        "EXT_E005_EV_001": ~entities.str.match(DATE_CONTENT_RE, na=False),
        "EXT_E005_EV_004": entities.str.match(r"^\d+\s*대", na=False) & pd.Series(starts, index=data.index).gt(0) & ~previous.str.isspace(),
    }
    for rule, mask in invalid.items():
        if rule in data:
            data.loc[mask, rule] = False
            if f"{rule}_PATTERN" in data:
                data.loc[mask, f"{rule}_PATTERN"] = ""

    active_rules = [name for name in data if name.startswith("EXT_") and not name.endswith("_PATTERN")]
    if not active_rules:
        raise ValueError("유효한 판정 룰이 없습니다.")
    data["has_active_rule"] = data[active_rules].eq(True).any(axis=1)
    keys = [data["doc_id"], data["sentence_id"]]
    sentence_hit = data["has_active_rule"].groupby(keys).transform("any")
    other_rules = [name for name in active_rules if not name.startswith("EXT_E003_")]
    other_hit = data[other_rules].eq(True).any(axis=1).groupby(keys).transform("any")
    data["publisher"] = publisher
    data["source_data_version"] = source_version
    data["is_martial_article"] = data["doc_id"].isin(martial_doc_ids)
    data["review_candidate"] = sentence_hit | data["is_martial_article"]
    data["review_method"] = None
    data.loc[sentence_hit & ~other_hit, "review_method"] = "일괄처리"
    data.loc[sentence_hit & other_hit, "review_method"] = "LLM검수"
    data.loc[data["is_martial_article"], "review_method"] = "휴먼검수"
    return data


def _inspect_source(path):
    """기사 식별자와 언론사를 검증하고 기사 청크 처리에 필요한 정보만 유지."""
    digest = hashlib.sha256()
    source_id = path.stem
    doc_ids, martial = set(), set()
    sentence_count = 0
    for is_article, key, value in stream_source(path, digest=digest, require_document=True):
        if not is_article:
            if key == "id":
                source_id = value
            continue

        doc_id = value["id"]
        if doc_id in doc_ids:
            raise ValueError(f"중복 식별자: {path.name}")
        if value.get("metadata", {}).get("publisher") != path.stem:
            raise ValueError(f"언론사 불일치: {path.name}")
        doc_ids.add(doc_id)
        sentence_ids = set()
        for sentence in sentences(value):
            sentence_id = sentence["id"]
            if sentence_id in sentence_ids:
                raise ValueError(f"중복 식별자: {path.name}")
            sentence_ids.add(sentence_id)
            if "계엄" in sentence["form"]:
                martial.add(doc_id)
        sentence_count += len(sentence_ids)
    return source_id, len(doc_ids), sentence_count, martial, digest.hexdigest()


def run_full_rules(input_dir, output_dir, references, *, chunk_size=1000, track_status=False):
    """이번 실행의 전용 폴더에 원결과/후처리 CSV와 완료 목록 저장. DB 쓰기 없음."""
    input_dir, output_dir = Path(input_dir), Path(output_dir)
    if chunk_size < 1:
        raise ValueError("chunk_size는 1 이상이어야 합니다.")
    paths = sorted(input_dir.glob("*.json"))
    if not paths:
        raise FileNotFoundError(input_dir)
    output_dir.mkdir(parents=True, exist_ok=False)
    manifest = {"source_data_version": input_dir.name, "complete": False, "presses": []}
    for path in paths:
        source_id, article_count, sentence_count, martial, source_sha256 = _inspect_source(path)
        digest = hashlib.sha256()
        folder = output_dir / path.stem
        folder.mkdir()
        raw_path, processed_path = folder / "all_rule_results.csv", folder / "all_rule_results_3.csv"
        processed_articles = processed_sentences = row_count = 0
        with (article_stage(input_dir.name, 'rule', publisher=path.stem, enabled=track_status),
              closing(stream_source(path, digest=digest, require_document=True)) as source,
              raw_path.open("w", encoding="utf-8-sig", newline="") as raw_file,
              processed_path.open("w", encoding="utf-8-sig", newline="") as processed_file):
            articles = (doc for is_article, _, doc in source if is_article)
            while documents := list(islice(articles, chunk_size)):
                raw = detect_rules(source_id, documents, references)
                processed = postprocess_rules(raw, martial, path.stem, input_dir.name)
                if raw.duplicated(["doc_id", "sentence_id", "entity_id"]).any():
                    raise ValueError(f"중복 개체: {path.name}")
                expected = {(doc["id"], sentence["id"]) for doc in documents for sentence in sentences(doc)}
                observed = set(raw[["doc_id", "sentence_id"]].itertuples(index=False, name=None))
                if observed != expected:
                    raise ValueError(f"문장 누락/추가: {path.name}")
                assert len(raw) == len(processed)
                raw.to_csv(raw_file, index=False, header=processed_articles == 0)
                processed.to_csv(processed_file, index=False, header=processed_articles == 0)
                processed_articles += len(documents)
                processed_sentences += len(observed)
                row_count += len(raw)
                print(f"{path.stem}: 기사 {processed_articles:,}/{article_count:,}, 문장 {processed_sentences:,}", flush=True)
            if digest.hexdigest() != source_sha256:
                raise ValueError(f"룰 검출 중 원본 변경: {path.name}")
        entry = dict(publisher=path.stem, data_version=f"{output_dir.name}_{path.stem}",
                     articles=article_count, sentences=sentence_count, rows=row_count,
                     martial_articles=len(martial), source_sha256=source_sha256,
                     raw_csv=str(raw_path.resolve()), processed_csv=str(processed_path.resolve()))
        manifest["presses"].append(entry)
        (output_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest["complete"] = True
    (output_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest
