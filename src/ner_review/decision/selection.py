# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: Decision Response 대상 선별
# * 작성일: 2026-12-04
# * 설명: 모델 판정, 선택 확률, 명시적인 범위 신호를 함께 사용
# ***************************************************
import re

from src.data_processing.prepare.tagged_text import ENTITY_TAG_PATTERN


POLICY_VERSION = "response-gate-v3"
NORMAL_PROBABILITY = 0.80
MERGE_PROBABILITY = 0.10


def probability(values, choice):
    for item in values or []:
        if not isinstance(item, dict) or item.get("value") != choice:
            continue
        value = item.get("probability")
        if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1:
            return float(value)
    return None


def boundary_signals(form):
    """오류 확정이 아닌 정밀 검수 신호. 넓은 사전 룰 전체를 강제 통과시키지 않음."""
    tags = list(re.finditer(ENTITY_TAG_PATTERN, form or ""))
    signals = set()
    generic_af = {"노트북", "스마트폰", "태블릿", "컴퓨터", "디지털카메라", "에어컨"}
    suffix = re.compile(r"^\s*(?:부터|까지만|까지|이전|이후|이내|동안|내내|가량|정도|쯤|안팎|초|말|간|경|중|내)(?=$|[\s,.!?…’'\"”)]|[은는이가을를에도의만])")
    for tag in tags:
        name, kind = tag[1].strip(), tag[2]
        if kind == "AF" and name in generic_af:
            signals.add("generic_af_exclusion")
        if kind == "EV" and re.match(r"^(?:제\s*)?\d+\s*(?:대|회)\s*\S", name):
            signals.add("event_sequence_boundary")
        if kind == "DT":
            if re.search(r"\d+\s*(?:시|분|초)(?:간|동안|가량|정도)?$", name):
                signals.add("subday_dt_exclusion")
            if suffix.search(form[tag.end():]):
                signals.add("dt_suffix_boundary")
            before = form[:tag.start()]
            if re.search(r"(?:^|[\s(‘'\"“])(?:약|총|한)\s*$", before) and re.match(r"(?:\d|수십|수백|몇|두|세)", name):
                signals.add("dt_prefix_boundary")
    for left, right in zip(tags, tags[1:]):
        between = form[left.end():right.start()]
        if left[2] == right[2] == "DT" and (not between.strip() or between.strip() in {"부터", "에서"}):
            signals.add("adjacent_dt_review")
    return sorted(signals)


def select_response_candidate(result):
    error, merge = result.get("tagging_error") or {}, result.get("tagging_merge") or {}
    check = result.get("response_check") or {}
    reasons = []
    if check.get("parse_error"):
        reasons.append("invalid_response_check")
    if error.get("is_error") is True:
        reasons.append("tagging_error")
    if merge.get("needed") is True:
        reasons.append("tagging_merge")
    if check.get("needed") is True:
        reasons.append("model_needs_response")
    signals = boundary_signals(result.get("original_form", ""))
    # 직위 룰이 실제 원문에서 기관 태그 바로 뒤의 '장'에 적중한 경우
    form = result.get("original_form") or ""
    for hit in (result.get("source") or {}).get("active_rule_evidence", []):
        pattern = hit.get("pattern") or ""
        if (hit.get("rule_id") == "EXT_E003_OG_001"
                and re.fullmatch(r"<[^<>]+:\s*OG>장", pattern)
                and re.search(re.escape(pattern) + r"(?:[은는이가을를의도]|에게|으로|에)?(?=$|[\s.,·…’”])", form)):
            signals.append("og_title_suffix_review")
            break
    reasons.extend(signals)
    p_normal = probability(error.get("probabilities"), "normal")
    p_merge = probability(merge.get("probabilities"), True)
    p_skip = probability(check.get("probabilities"), False)
    if p_normal is None or p_normal < NORMAL_PROBABILITY:
        reasons.append("uncertain_tag_probability")
    if p_merge is None or p_merge >= MERGE_PROBABILITY:
        reasons.append("uncertain_merge_probability")
    p_selected = probability(check.get("probabilities"), check.get("needed"))
    if check and (p_skip is None or p_selected is None or p_selected < NORMAL_PROBABILITY):
        reasons.append("uncertain_response_probability")
    if str(result.get("prompt_version", "")).startswith("decision-v3") and not check:
        reasons.append("missing_response_check")
    confidences = [item.get("confidence") for item in [error, merge, check]
                   if isinstance(item.get("confidence"), (int, float))]
    return dict(policy_version=POLICY_VERSION, review_candidate=bool(reasons), reasons=reasons,
                boundary_signals=signals, normal_probability=p_normal, merge_probability=p_merge,
                response_skip_probability=p_skip,
                low_confidence=any(reason.startswith(("uncertain_", "missing_", "invalid_")) for reason in reasons),
                min_confidence=min(confidences) if confidences else None)


def make_cleaned_row(result):
    """룰 후보 여부와 구분하여 Response 대상 플래그를 확정."""
    if result.get("status") != "completed":
        raise ValueError("실패한 Decision 결과는 재시도하고 정상 결과 정제에 섞지 않습니다.")
    error, merge = result.get("tagging_error") or {}, result.get("tagging_merge") or {}
    source, api = result.get("source") or {}, result.get("api") or {}
    gate = result.get("response_gate") or select_response_candidate(result)
    fields = ["run_id", "schema_version", "data_version", "press", "doc_id", "sentence_id",
              "executed_at", "model", "prompt_version", "status", "original_form", "review_method"]
    cleaned = {field: result.get(field) for field in fields}
    cleaned.update(
        decision_type="tagging_error" if error.get("is_error") else "tagging_merge" if merge.get("needed") else "normal",
        review_candidate=gate["review_candidate"], low_confidence=gate["low_confidence"],
        min_confidence=gate["min_confidence"], review_reason=gate["reasons"], response_gate=gate,
        tagging_error_is_error=bool(error.get("is_error")), tagging_error_type=error.get("error_type"),
        tagging_error_confidence=error.get("confidence"), tagging_error_probabilities=error.get("probabilities"),
        tagging_merge_needed=bool(merge.get("needed")), tagging_merge_confidence=merge.get("confidence"),
        tagging_merge_probabilities=merge.get("probabilities"),
        candidate_rule_ids=sorted(set((error.get("candidate_rule_ids") or []) + (merge.get("candidate_rule_ids") or []))),
        existing_entities=source.get("existing_entities", []), active_rule_evidence=source.get("active_rule_evidence", []),
        api_usage=api.get("usage") or {}, api_answers=api.get("answers") or [],
    )
    return cleaned
