# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: prompt.py
# * 설명: Decisions API 프롬프트 파일 로딩 및 질문 구성
# ***************************************************

import re
from functools import lru_cache
from pathlib import Path
from typing import Iterable


BASE_DIR = Path(__file__).resolve().parents[3]
PROMPT_DIR = BASE_DIR / "prompts" / "decision"

SYSTEM_PROMPT_FILE = "system_prompt.md"
RULES_GUIDELINE_FILE = "rules_guideline.md"
SUBTAGS_REFERENCE_FILE = "subtags_reference.md"


def _read_prompt(filename: str) -> str:
    return (PROMPT_DIR / filename).read_text(encoding="utf-8-sig").strip()


def _read_rule_guidelines() -> dict[str, str]:
    text = _read_prompt(RULES_GUIDELINE_FILE)
    matches = list(re.finditer(r"(?m)^#\s+(LLM_[ES]\d{3})\b", text))
    guidelines = {}

    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        guidelines[match.group(1)] = text[match.start():end].strip()

    return guidelines


DECISION_SYSTEM_PROMPT = _read_prompt(SYSTEM_PROMPT_FILE)
DECISION_RULE_GUIDELINES = _read_rule_guidelines()
SUBTAG_REFERENCE = _read_prompt(SUBTAGS_REFERENCE_FILE)


DECISION_QUESTIONS = {
    "LLM_E001": (
        "제공된 검수 대상 문장에 포함된 기존 태깅 표현 중, "
        "문맥상 특정 대상을 지칭하지 않거나 태깅 제외 대상에 해당하는 표현이 하나 이상 있는가?"
    ),
    "LLM_E002": (
        "제공된 검수 대상 문장에 포함된 기존 태깅 표현 중, "
        "실제 지칭 대상의 대분류와 기존에 부착된 태그의 대분류가 서로 다른 표현이 하나 이상 있는가?"
    ),
    "LLM_E003": (
        "제공된 검수 대상 문장에 포함된 기존 태깅 중, "
        "태그 범위의 축소·확장 또는 태깅 분리가 필요한 사례가 하나 이상 있는가?"
    ),
    "LLM_S001": (
        "제공된 검수 대상 문장에서 서로 인접한 둘 이상의 태그를 "
        "하나의 개체명으로 병합해야 하는 경우가 있는가?"
    ),
}

VALID_RULES = tuple(DECISION_QUESTIONS)
SUBTAG_RULES = {"LLM_E001", "LLM_E002"}

# 배치 실행용 질문은 기존의 네 개 세부 룰 질문과 분리한다. Decisions API는
# 텍스트를 생성하지 않으며 태그 오류/병합/정밀검수 필요의 choice 질문을 보낸다.
# 세부 대상/수정안/근거는 API 응답에 없는 값을 추정하지 않고 결과에서 null로 둔다.
BATCH_DECISION_QUESTIONS = {
    "tagging_error": (
        "대상 문장의 모든 기존 태그에 대해 제외 대상, 대분류, 시작과 끝 범위를 원본 태그 기준과 대조한다. "
        "일반명 노트북 AF, 일 미만 시간의 DT, 날짜 뒤 부터/까지/동안의 누락, EV 회차 포함을 확인한다. "
        "명확한 대분류 오류면 wrong_major_tag, 미태깅 대상 또는 범위 오류면 other_tagging_error다. "
        "오류가 확정되지 않으면 normal을 선택하되 정밀 확인 필요는 별도 needs_response로 보낸다."
    ),
    "tagging_merge": (
        "검수 대상 문장의 인접한 둘 이상의 기존 태그가 문맥상 하나의 정식 개체명·날짜·시설명 등을 "
        "구성하여 하나로 병합되어야 하는지 판단한다. 단순히 인접하거나 각자 독립적인 개체명이면 FALSE이다. "
        "한 행사의 날짜 범위와 지속 길이, 한 활동의 시작부터 끝까지도 확인한다. "
        "날짜 범위와 3일간/1박 2일이 같은 기간이면 통합 검토하며, 전체 체류 기간과 외출 일수 또는 일별 빈도는 분리한다. "
        "이 판단은 기존 태그 내부의 범위 오류와 독립적이다."
    ),
    "needs_response": (
        "대상 문장에 수정할 구간 또는 서로 다른 수정 결과가 가능한 구간이 있는가? "
        "기존 ID나 허용된 누락 구간을 한 곳 고르고, 적용 조항에 따라 무엇이 바뀔지 내부적으로 확인한다. "
        "구체적인 제거·범주 변경·범위 수정·병합·분리·누락 추가 후보가 있으면 True다. "
        "현재 표기가 지침과 맞고 다른 수정안을 지지하는 문맥 단서가 없으면 False다. "
        "추가 문맥을 요청하려면 그 정보에 따라 해당 구간의 태깅 결과가 실제로 달라질 수 있어야 한다."
    ),
}


def _select_rules(rule_ids: Iterable[str]) -> list[str]:
    selected_rules = list(dict.fromkeys(rule_ids))
    invalid_rules = set(selected_rules) - set(VALID_RULES)

    if invalid_rules:
        raise ValueError(f"지원하지 않는 검수 룰: {sorted(invalid_rules)}")

    return selected_rules


def build_decision_system_prompt(rule_ids: Iterable[str]) -> str:
    """선택한 검수 룰에 필요한 시스템 프롬프트를 조립한다."""
    selected_rules = _select_rules(rule_ids)
    if not selected_rules:
        raise ValueError("최소 하나 이상의 검수 룰이 필요하다.")

    parts = [DECISION_SYSTEM_PROMPT]
    parts.extend(DECISION_RULE_GUIDELINES[rule_id] for rule_id in selected_rules)

    if SUBTAG_RULES.intersection(selected_rules):
        parts.append(SUBTAG_REFERENCE)

    return "\n\n".join(parts)


def build_decision_questions(sentence_id: str, rule_ids: Iterable[str]) -> list[dict]:
    """문장 ID와 검수 룰에 맞는 Decisions API Choice 질문을 생성한다."""
    selected_rules = _select_rules(rule_ids)
    if not sentence_id:
        raise ValueError("sentence_id가 비어 있다.")

    return [
        {
            "type": "choice",
            "name": f"{sentence_id}__{rule_id}",
            "instructions": DECISION_QUESTIONS[rule_id],
            "choices": [
                {"value": True, "description": "해당 오류가 하나 이상 존재함"},
                {"value": False, "description": "해당 오류가 존재하지 않음"},
            ],
        }
        for rule_id in selected_rules
    ]


def build_batch_decision_questions(sentence_id: str) -> list[dict]:
    """태그 오류, 병합, Response 정밀검수 필요를 독립적으로 질문."""
    if not sentence_id:
        raise ValueError("sentence_id가 비어 있다.")
    questions = []
    for question_id, instructions in BATCH_DECISION_QUESTIONS.items():
        if question_id == "tagging_error":
            choices = [
                {"value": "wrong_major_tag", "description": "문맥상 기존 대분류 태그가 잘못됨. 특히 LC·OG·AF 경합 오류."},
                {"value": "other_tagging_error", "description": "대분류 오류는 아니지만 명확한 오태깅 또는 범위 오류가 있음."},
                {"value": "normal", "description": "확정된 태그 오류 없음. 정밀 확인 필요는 needs_response로 별도 판단."},
            ]
        elif question_id == "tagging_merge":
            choices = [
                {"value": True, "description": "명확한 병합 필요가 있는 경우에만 TRUE"},
                {"value": False, "description": "병합 불필요 또는 근거 부족인 경우 FALSE"},
            ]
        else:
            choices = [
                {"value": True, "description": "특정 구간의 수정 근거가 있거나, 문맥상 성립하는 두 해석에서 그 구간의 태깅 결과가 달라짐"},
                {"value": False, "description": "해당 문장의 기존 태그와 경계가 문맥에 맞고, 허용된 누락 후보나 수정 방향을 뒷받침하는 단서가 없음"},
            ]
        questions.append({
            "type": "choice",
            "name": f"{sentence_id}__{question_id}",
            "instructions": instructions,
            "choices": choices,
        })
    return questions


__all__ = [
    "DECISION_SYSTEM_PROMPT",
    "DECISION_RULE_GUIDELINES",
    "SUBTAG_REFERENCE",
    "DECISION_QUESTIONS",
    "VALID_RULES",
    "SUBTAG_RULES",
    "BATCH_DECISION_QUESTIONS",
    "build_decision_system_prompt",
    "build_decision_questions",
    "build_batch_decision_questions",
    "build_batch_decision_system_prompt",
]


@lru_cache(maxsize=64)
def build_batch_decision_system_prompt(entity_types=()) -> str:
    """실제 적용 태그의 원본 조항을 선별 단계에 직접 제공. 과거 요약 지침과 혼합하지 않음."""
    sections = {"DT": {1, 3, 5}, "AF": {1, 2, 4}, "EV": {1, 3, 4},
                "OG": {1, 5}, "LC": {1, 4, 5}, "PS": {1, 3}}
    parts = [_read_prompt("response_gate.md")]
    sections["ALL"] = {4, 5, 7}
    for tag in ["ALL", *sorted(set(entity_types))]:
        if tag not in sections:
            continue
        text = (BASE_DIR / "prompts/tags" / f"{tag.lower()}.txt").read_text(encoding="utf-8-sig")
        matches = list(re.finditer(r"(?m)^##\s+(\d+)\.", text))
        selected = []
        for index, match in enumerate(matches):
            if int(match[1]) in sections[tag]:
                end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
                selected.append(text[match.start():end].strip())
        parts.append(f"# 원본 기준: prompts/tags/{tag.lower()}.txt\n" + "\n\n".join(selected))
    return "\n\n".join(parts)
