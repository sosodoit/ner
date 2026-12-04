# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 문장별 검수 사유 조회 및 표시
# * 작성일: 2026-12-04
# * 설명: 고정 경로의 검수 이력을 캐시하고 애니알어시스턴트로 표시
# ***************************************************
import json
import logging
import re
from collections import defaultdict
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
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


@st.cache_resource(max_entries=32, show_spinner=False)
def _read_reason_file(signature):
    records = []
    try:
        with Path(signature[0]).open(encoding="utf-8") as source:
            for number, line in enumerate(source, 1):
                try:
                    records.append(_read_only(_validate_record(json.loads(line))))
                except (ValueError, TypeError, KeyError) as exc:
                    logger.warning("검수 사유 제외 %s:%s · %s", signature[0], number, exc)
    except (OSError, UnicodeError):
        logger.warning("검수 사유 파일 읽기 실패: %s", signature[0], exc_info=True)
    return tuple(records)


@st.cache_resource(max_entries=1, show_spinner=False)
def _reason_index(files):
    # 읽기 전용 색인 공유로 문장·세션마다 전체 이력을 복사하지 않음.
    records_by_id = {}
    duplicate_ids = set()
    for signature in files:
        for record in _read_reason_file(signature):
            record_id = record["record_id"]
            if record_id in records_by_id and records_by_id[record_id] != record:
                duplicate_ids.add(record_id)
                logger.warning("서로 다른 검수 사유의 ID 중복: %s", record_id)
            records_by_id[record_id] = record
    articles = defaultdict(lambda: defaultdict(list))
    for record_id, record in records_by_id.items():
        if record_id not in duplicate_ids:
            key = tuple(record[field] for field in IDENTITY_FIELDS)
            articles[key[2:4]][key].append(record)
    return MappingProxyType({
        article: MappingProxyType({key: tuple(history) for key, history in rows.items()})
        for article, rows in articles.items()
    })


def load_review_reasons(press, doc_id):
    """새 배치를 감지하고 해당 기사의 저장본별 이력을 반환. 반환값은 읽기 전용."""
    return _reason_index(_reason_files()).get((press, doc_id), {})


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
        name for _, _, _, _, name, tag in spans(record["after_form"])
        if tag in tags
    ))
    if len(entities) == 1:
        return entities[0]
    return "개체명 문장 확인"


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
    sentence = plain(record["source_form"])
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
    return [
        reason for index, reason in enumerate(record["reasons"])
        if keys[index] is None or selected[keys[index]] == index
    ]


def _render_reason_record(record, item, current_form):
    with st.chat_message("분석지침기반으로 확인한 정보를 알려드릴게요.", avatar=":material/smart_toy:"):
        st.caption("분석지침기반으로 확인한 정보를 알려드릴게요.")
        when = record["_decided_at"].astimezone(KOREA_TIME).strftime("%Y-%m-%d %H:%M:%S")
        st.caption(f"{when} · {RESULT_LABELS[record['result']]}")
        references = dict.fromkeys(
            ref["locator"]
            for reason in record["reasons"] for ref in reason["rule_refs"]
        )
        for reason in _display_reasons(record):
            label = f"{KIND_LABELS[reason['kind']]} · {_reason_target_label(reason, record)}"
            sentence = plain(record["source_form"])
            position = _reason_position(reason, sentence)
            if position is not None:
                start, end = position
                occurrence = sentence[:start].count(reason["target"]) + 1
                label += f" · {occurrence}번째 출현 · 원문 {start + 1}~{end}번째 문자"
            st.caption(label)
            st.text(reason["text"])
        if references:
            st.caption("검수 근거")
            st.text(", ".join(references))


def render_review_assistant(item, key, history, current_form=None):
    """사유 부족 안내를 제외한 실제 사유와 이전 이력 표시."""
    visible_history = []
    for record in history:
        reasons = [
            reason for reason in record["reasons"]
            if not (
                reason["text"].startswith("작업본의 사유가 비어 있습니다.")
                or (
                    reason["text"].startswith("작업본에는 ‘")
                    and "라는 포괄적인 대조 설명만 있습니다." in reason["text"]
                )
            )
        ]
        if reasons:
            visible_history.append(dict(record, reasons=reasons))
    history = visible_history
    if not history:
        return
    with st.expander("애니알어시스턴트(정규)", expanded=True, key=key + "_assistant"):
        latest = latest_review_reasons(history)
        if len(latest) == 1:
            _render_reason_record(latest[0], item, current_form)
        else:
            st.warning("같은 시각의 판정이 충돌합니다. 이력을 선택해 확인하세요.")
        previous = [record for record in history if len(latest) != 1 or record["record_id"] != latest[0]["record_id"]]
        if previous:
            area = st.expander(f"다른 검수 이력 ({len(previous)}건)", key=key + "_history", on_change="rerun")
            if area.open:
                with area:
                    records = {record["record_id"]: record for record in sorted(previous, key=lambda record: (record["_decided_at"], record["_recorded_at"]), reverse=True)}
                    selected = st.selectbox(
                        "검수 이력", list(records), index=None, placeholder="확인할 판정을 선택하세요",
                        format_func=lambda record_id: (
                            f"{records[record_id]['_decided_at'].astimezone(KOREA_TIME):%Y-%m-%d %H:%M:%S} · "
                            f"{RESULT_LABELS[records[record_id]['result']]} · {records[record_id]['batch_id']}"
                        ),
                        key=key + "_history_selection",
                    )
                    if selected is not None:
                        _render_reason_record(records[selected], item, current_form)
