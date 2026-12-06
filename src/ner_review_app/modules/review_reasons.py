# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 문장별 검수 사유 조회 및 표시
# * 작성일: 2026-12-05
# * 설명: 고정 경로의 검수 이력을 캐시하고 애니알어시스턴트로 표시
# ***************************************************
import json
import hashlib
import logging
import os
import re
import tempfile
from collections import defaultdict
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType

import streamlit as st

from src.ner_review.response_input import ENTITY_PATTERN
from src.data_processing.prepare.tagged_text import plain, spans


PROJECT_ROOT = Path(__file__).resolve().parents[3]
REASON_ROOT = PROJECT_ROOT / "outputs/ner_review_reasons/records"
IDENTITY_FIELDS = ("storage_table", "data_version", "press", "doc_id", "sentence_id")
STAGE_LABELS = {"proposed": "미확정 제안", "confirmed": "판정 확정", "applied": "판정 확정"}
RESULT_LABELS = {"이상없음": "이상없음", "수정완료": "수정완료", "미완료": "미완료"}
KIND_LABELS = {"change": "수정 사유", "keep": "유지 사유", "hold": "보류 사유"}
KOREA_TIME = timezone(timedelta(hours=9))
logger = logging.getLogger(__name__)

# 실제 저장 형식이 확인된 안내 문구만 제거. 판단 근거·태그 전후 표기 보존.
REASON_TEXT_RULES = (
    ("보류 정형 안내", "hold",
     r"^검수 작업본에 남은 쟁점은 (‘.+’(?:에 대한 “.+”의 지칭·범위 확인)?)이며 자동검수 당시 미완료로 판정했습니다\. 이 보류 판정에 직접 적용한 원본 프롬프트 조항은 확인되지 않아 규칙 참조를 비웠습니다\.$", r"\1"),
    ("이관 주석", None,
     r" ?\[이관 주석: 당시 인용에 대응하는 원본 프롬프트 세부 조항을 확인하지 못해 rule_refs를 비웠습니다\.\]", ""),
    ("규칙 참조 공란 안내", None,
     r" 이 근거에 직접 대응하는 원본 프롬프트 세부 조항을 확인하지 못해 규칙 참조를 비웠습니다\.$", ""),
    ("저장 문장 반복", None, r" 최종 저장 태깅은 “.+”로 유지되어 있습니다\.$", ""),
    ("기록된 근거 도입", None,
     r"^이 문장의 기록된 검수 근거는 (‘.+’)입니다\.(?= 이번 판정 전 표기는 |$)", r"\1"),
    ("적용 근거 도입", None, r"^이 문장에 적용한 검수 근거는 (‘.+’)입니다\.$", r"\1"),
    ("보류 상태 반복", "hold", r" 판단이 남아 미완료로 저장했습니다\.$", ""),
)
REASON_TEXT_PATTERNS = tuple(
    (kind, re.compile(pattern, re.DOTALL), replacement)
    for _, kind, pattern, replacement in REASON_TEXT_RULES
)


@lru_cache(maxsize=512)
def _reason_form(form):
    """반복 표시되는 동일 문장의 평문·개체 위치만 제한된 메모리에 재사용."""
    return plain(form), tuple(spans(form))


def render_review_reference_styles():
    """검수 참고정보 안의 두 답변 영역만 간격과 안쪽 여백 축소."""
    st.html("""
        <style>
        [class*="st-key-review_references_"] [data-testid="stExpanderDetails"] {
            padding: 0.6rem 0.5rem;
        }
        [class*="st-key-review_references_"] [data-testid="stChatMessage"] {
            padding: 0.5rem 0.4rem;
            gap: 0.5rem;
        }
        [class*="st-key-review_references_"] [data-testid="stChatMessageContent"] [data-testid="stVerticalBlock"] {
            gap: 0.5rem;
        }
        </style>
    """)


def review_reason_key(item):
    """화면의 실제 저장 테이블과 데이터버전으로 사유 식별키 구성."""
    additional = item.get("review_storage", item.get("storage")) == "add"
    version = (item.get("source_data_version") or item["data_version"]) if additional else item["data_version"]
    table = "ner_human_review_add" if additional else "ner_human_review"
    return table, version, item["press"], item["doc_id"], item["sentence_id"]


def _parse_time(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("시각에 타임존이 없습니다.")
    return parsed


def _validate_record(record):
    """표시에 필요한 v1 데이터 및 완료·보류의 일관성 확인."""
    if not isinstance(record, dict) or record.get("schema_version") != 1:
        raise ValueError("지원하지 않는 기록 형식입니다.")
    for field in (*IDENTITY_FIELDS, "record_id", "run_id", "batch_id", "summary", "reviewer", "review_method"):
        if not isinstance(record.get(field), str) or not record[field].strip():
            raise ValueError(f"필수 문자열 누락: {field}")
    if record["storage_table"] not in ("ner_human_review", "ner_human_review_add"):
        raise ValueError("저장 테이블이 올바르지 않습니다.")
    if record.get("stage") not in STAGE_LABELS or record.get("result") not in ("미완료", "수정완료", "이상없음"):
        raise ValueError("판정 단계 또는 결과가 올바르지 않습니다.")
    for field in ("source_form", "before_form", "after_form"):
        if not isinstance(record.get(field), str):
            raise ValueError(f"문장 누락: {field}")
    if len({ENTITY_PATTERN.sub(r"\1", record[field]) for field in ("source_form", "before_form", "after_form")}) != 1:
        raise ValueError("태그를 제외한 문장 본문이 다릅니다.")
    reasons = record.get("reasons")
    if not isinstance(reasons, list) or not reasons:
        raise ValueError("사유가 없습니다.")
    for reason in reasons:
        if not isinstance(reason, dict) or reason.get("kind") not in KIND_LABELS or not isinstance(reason.get("text"), str) or not reason["text"].strip():
            raise ValueError("사유 형식이 올바르지 않습니다.")
        if reason.get("target") is not None and not isinstance(reason["target"], str):
            raise ValueError("대상 표현이 올바르지 않습니다.")
        for field in ("rule_refs", "evidence_refs"):
            _validate_refs(reason.get(field))
        if not reason["rule_refs"] and not reason["evidence_refs"]:
            raise ValueError("사유의 근거가 없습니다.")
    _validate_refs(record.get("source_refs"))
    if not record["source_refs"]:
        raise ValueError("판정 원본의 근거가 없습니다.")
    has_hold = any(reason["kind"] == "hold" for reason in reasons)
    if has_hold != (record["result"] == "미완료"):
        raise ValueError("보류 사유와 판정 결과가 다릅니다.")
    if record["result"] != "미완료" and (record["after_form"] == record["source_form"]) != (record["result"] == "이상없음"):
        raise ValueError("최종 문장과 수정 여부가 다릅니다.")
    if record["stage"] != "proposed":
        confirmation = record.get("confirmation")
        if not isinstance(confirmation, dict) or any(
            not isinstance(confirmation.get(field), str) or not confirmation[field].strip()
            for field in ("basis", "ref")
        ):
            raise ValueError("확정 근거가 없습니다.")
    if record.get("supersedes") is not None and not isinstance(record["supersedes"], str):
        raise ValueError("이전 기록 ID가 올바르지 않습니다.")
    if record["stage"] == "applied":
        _parse_time(record["applied_at"])
        _parse_time(record["verified_at"])
    return dict(record, _decided_at=_parse_time(record["decided_at"]), _recorded_at=_parse_time(record["recorded_at"]))


def _validate_refs(refs):
    if not isinstance(refs, list) or any(
        not isinstance(ref, dict) or any(not isinstance(ref.get(field), str) for field in ("path", "locator"))
        for ref in refs
    ):
        raise ValueError("근거 경로 형식이 올바르지 않습니다.")


@st.cache_data(ttl=5, max_entries=1, show_spinner=False)
def _reason_files():
    files = []
    try:
        for path in REASON_ROOT.rglob("*.jsonl"):
            try:
                stat = path.stat()
                files.append((str(path), stat.st_size, stat.st_mtime_ns))
            except OSError:
                logger.warning("검수 사유 파일 정보 조회 실패: %s", path, exc_info=True)
    except OSError:
        logger.warning("검수 사유 경로 조회 실패: %s", REASON_ROOT, exc_info=True)
    return tuple(sorted(files))


def _read_only(value):
    if isinstance(value, dict):
        return MappingProxyType({key: _read_only(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_read_only(item) for item in value)
    return value


def _reason_index_path(signature):
    return REASON_ROOT / '.indexes' / (hashlib.sha256(signature[0].encode('utf-8')).hexdigest() + '.json')


@st.cache_resource(max_entries=32, show_spinner=False)
def _read_reason_file_index(signature):
    """배치별 검증 결과와 바이트 위치를 재사용하고 변경된 배치만 다시 색인."""
    index_path = _reason_index_path(signature)
    index_dir = index_path.parent
    try:
        saved = json.loads(index_path.read_text(encoding='utf-8'))
        if saved['schema_version'] == 1 and saved['signature'] == list(signature):
            entries = saved['entries']
            if isinstance(entries, list) and all(isinstance(entry, list) and len(entry) == 5
                   and isinstance(entry[0], str) and isinstance(entry[1], str)
                   and isinstance(entry[2], list) and len(entry[2]) == len(IDENTITY_FIELDS)
                   and all(isinstance(value, str) for value in entry[2])
                   and isinstance(entry[3], int) and 0 <= entry[3] < signature[1]
                   and isinstance(entry[4], int) and entry[4] > 0 for entry in entries):
                return tuple((record_id, digest, tuple(key), offset, number)
                             for record_id, digest, key, offset, number in entries)
    except (OSError, UnicodeError, ValueError, KeyError, TypeError):
        pass

    entries = []
    try:
        with Path(signature[0]).open('rb') as source:
            number = 0
            while True:
                offset = source.tell()
                line = source.readline()
                if not line:
                    break
                number += 1
                try:
                    record = _validate_record(json.loads(line.decode('utf-8')))
                    digest = hashlib.sha256(json.dumps(record, sort_keys=True, ensure_ascii=False,
                                                       default=str).encode('utf-8')).hexdigest()
                    key = tuple(record[field] for field in IDENTITY_FIELDS)
                    entries.append((record['record_id'], digest, key, offset, number))
                except (ValueError, TypeError, KeyError, UnicodeError) as exc:
                    logger.warning("검수 사유 제외 %s:%s · %s", signature[0], number, exc)
    except OSError:
        logger.warning("검수 사유 파일 읽기 실패: %s", signature[0], exc_info=True)
        return ()
    stat = Path(signature[0]).stat()
    if (stat.st_size, stat.st_mtime_ns) != signature[1:]:
        raise OSError('색인 생성 중 검수 사유 파일이 변경되었습니다.')
    temporary_path = None
    try:
        index_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=index_dir,
                                         suffix='.tmp', delete=False) as target:
            temporary_path = Path(target.name)
            json.dump(dict(schema_version=1, signature=signature, entries=entries), target, ensure_ascii=False)
        os.replace(temporary_path, index_path)
    except OSError:
        logger.warning('검수 사유 색인 저장 실패: %s', index_path, exc_info=True)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return tuple(entries)


def _read_indexed_reason(signature, entry):
    stat = Path(signature[0]).stat()
    if (stat.st_size, stat.st_mtime_ns) != signature[1:]:
        raise OSError('검수 사유 파일이 변경되었습니다.')
    try:
        with Path(signature[0]).open('rb') as source:
            source.seek(entry[3])
            record = _read_only(_validate_record(json.loads(source.readline().decode('utf-8'))))
        if record['record_id'] != entry[0] or tuple(record[field] for field in IDENTITY_FIELDS) != entry[2]:
            raise ValueError('검수 사유 색인과 원본의 식별정보가 다릅니다.')
    except (ValueError, KeyError, TypeError, UnicodeError):
        _reason_index_path(signature).unlink(missing_ok=True)
        raise
    return record


@st.cache_resource(max_entries=1, show_spinner=False)
def _reason_index(files):
    # 본문 대신 작은 위치 색인만 합치고, 충돌 후보의 원문만 대조.
    records_by_id = {}
    duplicate_ids = set()
    for signature in files:
        for entry in _read_reason_file_index(signature):
            record_id = entry[0]
            previous = records_by_id.get(record_id)
            if previous and previous[1][1] != entry[1]:
                if _read_indexed_reason(*previous) != _read_indexed_reason(signature, entry):
                    duplicate_ids.add(record_id)
                    logger.warning("서로 다른 검수 사유의 ID 중복: %s", record_id)
            records_by_id[record_id] = signature, entry
    articles = defaultdict(lambda: defaultdict(list))
    for record_id, location in records_by_id.items():
        if record_id not in duplicate_ids:
            key = location[1][2]
            articles[key[2:4]][key].append(location)
    return MappingProxyType({
        article: MappingProxyType({key: tuple(history) for key, history in rows.items()})
        for article, rows in articles.items()
    })


@st.cache_resource(max_entries=256, show_spinner=False)
def _read_article_reasons(locations):
    return MappingProxyType({key: tuple(_read_indexed_reason(*location) for location in entries)
                             for key, entries in locations})


def load_review_reasons(press, doc_id):
    """새 배치를 감지하고 해당 기사의 저장본별 이력을 반환. 반환값은 읽기 전용."""
    try:
        locations = _reason_index(_reason_files()).get((press, doc_id), {})
        return _read_article_reasons(tuple(locations.items()))
    except (OSError, ValueError, KeyError, TypeError):
        # 조회 도중 교체된 배치나 손상된 색인은 새 파일 목록으로 재확인.
        _reason_files.clear()
        _read_reason_file_index.clear()
        _reason_index.clear()
        _read_article_reasons.clear()
        locations = _reason_index(_reason_files()).get((press, doc_id), {})
        return _read_article_reasons(tuple(locations.items()))


def latest_review_reasons(history):
    """최신 확정 판정 우선. 확정 이력이 없으면 최신 제안 반환."""
    candidates = [record for record in history if record["stage"] != "proposed"] or list(history)
    if not candidates:
        return []
    latest_time = max(record["_decided_at"] for record in candidates)
    latest = [record for record in candidates if record["_decided_at"] == latest_time]
    by_id = {record["record_id"]: record for record in candidates}
    superseded = set()
    for record in latest:
        seen = {record["record_id"]}
        previous = record.get("supersedes")
        while previous in by_id and previous not in seen:
            seen.add(previous)
            superseded.add(previous)
            previous = by_id[previous].get("supersedes")
    remaining = [record for record in latest if record["record_id"] not in superseded]
    return remaining or latest


def _reason_target_label(reason, record):
    """대상명 우선 사용, 기록에서 단일 대상을 특정할 수 있는 경우만 보완."""
    if reason.get("target"):
        return reason["target"]
    tags = {
        Path(ref["path"]).stem.upper()
        for ref in reason["rule_refs"]
        if ref["path"].startswith("prompts/tags/")
    }
    if not tags and re.search("날짜|기간|시점|월중", reason["text"]):
        tags.add("DT")
    entities = list(dict.fromkeys(
        name for _, _, _, _, name, tag in _reason_form(record["after_form"])[1]
        if tag in tags
    ))
    if len(entities) == 1:
        return entities[0]
    return "문장확인필요"


def _reason_position(reason, sentence):
    """본문과 일치하는 선택적 위치만 반환. 과거·잘못된 위치는 미지정 처리."""
    position = reason.get("position")
    target = reason.get("target")
    if not isinstance(position, Mapping) or not target:
        return None
    start, end = position.get("start"), position.get("end")
    if (type(start) is int and type(end) is int
            and 0 <= start < end <= len(sentence) and sentence[start:end] == target):
        return start, end
    return None


def _display_reasons(record):
    """위치가 같거나 단일 출현인 대상만 수정·보류·유지 순으로 선택."""
    sentence = _reason_form(record["source_form"])[0]
    priority = {"change": 0, "hold": 1, "keep": 2}
    selected = {}
    keys = []
    for index, reason in enumerate(record["reasons"]):
        target = reason.get("target")
        position = _reason_position(reason, sentence)
        if position is None and target and sentence.count(target) == 1:
            start = sentence.index(target)
            position = start, start + len(target)
        key = (target, *position) if position is not None else None
        keys.append(key)
        if key is None:
            continue
        previous = selected.get(key)
        if previous is None or priority[reason["kind"]] < priority[record["reasons"][previous]["kind"]]:
            selected[key] = index
    result = []
    for index, reason in enumerate(record["reasons"]):
        key = keys[index]
        if key is not None:
            chosen = record["reasons"][selected[key]]
            if priority[reason["kind"]] != priority[chosen["kind"]]:
                continue
            if any(reason == previous for previous in result):
                continue
        result.append(reason)
    return result


def _reason_display_text(reason):
    """확인된 운영 안내만 제외하고 사유·태그 변경 내용 보존."""
    text = reason["text"]
    for kind, pattern, replacement in REASON_TEXT_PATTERNS:
        if kind is None or kind == reason["kind"]:
            text = pattern.sub(replacement, text)
    return text or reason["text"]


def _reason_entity(reason, record, sentence, forms):
    """명시 위치 또는 유일한 출현을 실제 태그 범위에 연결. 불명확하면 미연결."""
    label = _reason_target_label(reason, record)
    position = _reason_position(reason, sentence)
    if reason.get("position") is not None and position is None:
        return label, None
    if position is None:
        if label == "문장확인필요":
            return label, None
        matches = list(re.finditer(r"(?=" + re.escape(label) + r")", sentence))
        if len(matches) == 1:
            start = matches[0].start()
            position = start, start + len(label)
        elif matches:
            context = re.match(r"^“(.+?)”(?:에서|의|에 대해)", reason["text"], re.DOTALL)
            if context is None or sentence.count(context[1]) != 1:
                return label, None
            left = sentence.index(context[1])
            right = left + len(context[1])
            candidates = [(m.start(), m.start() + len(label)) for m in matches
                          if left <= m.start() and m.start() + len(label) <= right]
            if len(candidates) != 1:
                tagged = {(a, b) for form in forms for _, _, a, b, name, _ in form if name == label}
                candidates = [candidate for candidate in candidates if candidate in tagged]
            if len(candidates) != 1:
                return label, None
            position = candidates[0]
        else:
            # 정확한 표기가 없을 때만 공백 차이 보완. 반복 출현은 추정하지 않음.
            offsets = [index for index, char in enumerate(sentence) if not char.isspace()]
            compact = "".join(sentence[index] for index in offsets)
            target = "".join(label.split())
            if not target:
                return label, None
            matches = list(re.finditer(r"(?=" + re.escape(target) + r")", compact))
            if len(matches) != 1:
                return label, None
            start = matches[0].start()
            position = offsets[start], offsets[start + len(target) - 1] + 1
    start, end = position
    old_ranges = {(a, b) for form in forms[1:] for _, _, a, b, _, _ in form}
    for entities in forms:
        overlaps = [(a, b, name) for _, _, a, b, name, _ in entities if a < end and start < b]
        if overlaps:
            if len(overlaps) == 1:
                a, b, name = overlaps[0]
                if (a <= start and end <= b
                        or ((start, end) in old_ranges and start <= a and b <= end)):
                    return name, (a, b)
            return label, None
    return label, position


def _compact_reason_texts(texts):
    """동일 개체 안의 반복 문구·이미 제시한 최종 태그만 축약."""
    declared = set()
    for text in texts:
        for match in re.finditer(
            r"(〈[^〉]+〉|<[^<>]+>)(?:으로|로) 변경했습니다\.|최종 표기는 (〈[^〉]+〉|<[^<>]+>|미태깅)입니다\.", text,
        ):
            declared.add(match[1] or match[2])
        if "표기를 해제했습니다." in text:
            declared.add("미태깅")
    result = []
    seen = set()
    for text in texts:
        match = re.fullmatch(
            r"“.+”의 검토 근거는 (‘.+’)이며, 최종 저장 표기는 (〈[^〉]+〉|<[^<>]+>|미태깅)입니다\.",
            text, re.DOTALL,
        )
        if match:
            if match[2] in declared:
                text = match[1]
            declared.add(match[2])
        key = re.sub(r"\s+", " ", text).strip()
        if key not in seen:
            result.append(text)
            seen.add(key)
    return result


def _reason_context_position(reason, sentence):
    """개체를 특정하지 못한 보류의 저장 문맥이 유일하게 일치할 때만 연결."""
    position = _reason_position(reason, sentence)
    if position is not None:
        return position
    candidates = [reason.get("target")]
    for pattern in (r"^“(.+?)”(?:에서|의|에 대해)", r"에 대한 “(.+)”의 지칭·범위 확인"):
        match = re.search(pattern, reason["text"], re.DOTALL)
        if match:
            candidates.append(match[1])
    for context in candidates:
        if context and sentence.count(context) == 1:
            start = sentence.index(context)
            return start, start + len(context)
    return None


def _group_display_reasons(record):
    """문장 안의 같은 개체명은 수정·보류·유지 순으로 대표 사유 하나만 선택."""
    sentence = _reason_form(record["source_form"])[0]
    forms = [_reason_form(record[field])[1] for field in ("after_form", "before_form", "source_form")]
    priority = {"change": 0, "hold": 1, "keep": 2}
    groups = {}
    for index, reason in enumerate(record["reasons"]):
        label, position = _reason_entity(reason, record, sentence, forms)
        if (reason["kind"] == "hold" and _reason_position(reason, sentence) is None
                and not any((a, b) == position for form in forms for _, _, a, b, _, _ in form)):
            context = _reason_context_position(reason, sentence)
            # 사건 지칭 보류 문맥에 실제 사건 개체가 하나일 때만 같은 이름에 연결.
            candidates = {(a, b, name) for form in forms for _, _, a, b, name, tag in form
                          if context and context[0] <= a and b <= context[1]
                          and tag == "EV" and re.search("사건|행사", reason["text"])}
            if len(candidates) == 1:
                a, b, label = next(iter(candidates))
                position = a, b
            else:
                label, position = "문장확인필요", None
        key = "".join(label.split())
        rank = (priority[reason["kind"]], position is None, not bool(reason.get("target")), index)
        if key in groups and groups[key]["rank"] <= rank:
            continue
        text = _reason_display_text(reason)
        text = re.sub(r"^“.+?”(?:에서 |의 )", "", text, count=1, flags=re.DOTALL)
        text = re.sub(r"^검토에서 ", "", text)
        groups[key] = dict(kind=reason["kind"], label=label, position=position,
                           sort_position=position or _reason_context_position(reason, sentence),
                           texts=[text], rule_refs=reason["rule_refs"], rank=rank)
    return sorted(groups.values(), key=lambda group: group["sort_position"] or (float("inf"), float("inf")))


def _visible_reason_history(history):
    visible = []
    for record in history:
        reasons = [reason for reason in record["reasons"] if not (
            reason["text"].startswith("작업본의 사유가 비어 있습니다.")
            or reason["text"].startswith("작업본에는 ‘")
            and "라는 포괄적인 대조 설명만 있습니다." in reason["text"])]
        if reasons:
            visible.append(record if len(reasons) == len(record["reasons"]) else dict(record, reasons=reasons))
    return visible


def prepare_review_focus(history, key):
    """최신 판정의 사유 그룹·개체 위치를 본문과 참고정보가 공유."""
    latest = latest_review_reasons(_visible_reason_history(history))
    if len(latest) != 1:
        return None
    record = latest[0]
    groups = _group_display_reasons(record)
    return dict(record=record, groups=groups)


def apply_review_focus(form, markup, focus):
    """같은 본문의 확인된 개체명에만 정적인 회색 밑줄 표시."""
    if not focus:
        return markup
    try:
        if _reason_form(form)[0] != _reason_form(focus["record"]["source_form"])[0]:
            return markup
    except ValueError:
        return markup
    from .review_comparison import highlight_reference_targets
    targets = sorted({group["position"] for group in focus["groups"] if group["position"] is not None})
    return highlight_reference_targets(form, markup, targets) if targets else markup


def _render_reason_groups(groups):
    for group in groups:
        target = re.sub(r"([\\`*_{}\[\]()<>#+.!|~:$])", r"\\\1", group["label"])
        label = f"{KIND_LABELS[group['kind']]} · **{target}**"
        if group["position"] is not None:
            start, end = group["position"]
            label += f" · 문장 {start + 1}~{end}번째 글자"
        st.caption(label)
        st.text(group["texts"][0])
        references = dict.fromkeys(ref["locator"] for ref in group["rule_refs"])
        if references:
            st.caption("검수 근거")
            st.text(", ".join(references))


def _render_reason_record(record, item, current_form, focus=None):
    groups = focus["groups"] if focus else _group_display_reasons(record)
    groups = [group for group in groups if group["position"] is not None]
    if not groups:
        return
    with st.chat_message("분석지침기반으로 확인한 정보를 알려드릴게요.", avatar=":material/smart_toy:"):
        st.caption("분석지침기반으로 확인한 정보를 알려드릴게요.")
        when = record["_decided_at"].astimezone(KOREA_TIME).strftime("%Y-%m-%d %H:%M:%S")
        st.caption(f"{when} · {RESULT_LABELS[record['result']]}")
        _render_reason_groups(groups)


def render_review_assistant(item, key, history, current_form=None, focus=None):
    """최신 판정에서 위치가 확인된 개체명별 대표 사유 하나만 표시."""
    history = _visible_reason_history(history)
    if not history:
        return
    latest = latest_review_reasons(history)
    if len(latest) == 1:
        focus = focus or dict(record=latest[0], groups=_group_display_reasons(latest[0]))
        if not any(group["position"] is not None for group in focus["groups"]):
            return
    with st.expander("애니알어시스턴트(정규)", expanded=True, key=key + "_assistant"):
        if len(latest) == 1:
            _render_reason_record(latest[0], item, current_form, focus=focus)
        else:
            st.warning("같은 시각의 판정이 충돌하여 대표 판정을 표시할 수 없습니다.")
