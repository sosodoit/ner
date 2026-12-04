# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 뉴스 개체명 위치 복원
# * 작성일: 2026-11-29
# * 설명: 꺾쇠 짝과 태그 종결부를 대조해 원문과 개체 위치 복원
# ***************************************************
import re

END = re.compile(r":\s*((?:REVIEW_)?(?:PS|LC|OG|AF|DT|EV))\s*>")
REVIEW = re.compile(r":\s*REVIEW_([A-Za-z_0-9]+)\s*>")
TAGS = {"PS", "LC", "OG", "AF", "DT", "EV"}

# Python 룰 변환과 PostgreSQL 개체명 출현 목록의 공통 추출 기준.
ENTITY_TAG_PATTERN = r"<\s*([^<>]+?)\s*:\s*(PS|LC|OG|AF|DT|EV)\s*>"


def spans(form):
    """(표기 시작, 끝, 평문 시작, 끝, 원래 이름, 태그) 순서의 위치 목록."""
    if "REVIEW_" in form:
        for match in REVIEW.finditer(form):
            if match[1] not in TAGS:
                raise ValueError("미지원 REVIEW 태그 " + match[0])
    # 원분석 angles.balanced_entities와 같은 꺾쇠 짝. 이름의 양끝 공백도 보존한다.
    endings = {match.end(): match for match in END.finditer(form)}
    starts = []
    result = []
    previous = position = 0
    for index, char in enumerate(form):
        if char == "<":
            starts.append(index)
        elif char == ">" and starts:
            start = starts.pop()
            end = index + 1
            suffix = endings.get(end)
            if suffix is None:
                continue
            if start < previous or suffix.start() <= start:
                raise ValueError("겹치는 태그: " + form)
            name = form[start + 1:suffix.start()]
            position += start - previous
            result.append((start, end, position, position + len(name), name, suffix[1]))
            previous, position = end, position + len(name)
    if len(result) != len(endings):
        raise ValueError("대응하는 시작 태그가 없는 종결 표식: " + form)
    return result


def plain(form):
    pieces = []
    end = 0
    for left, right, _, _, name, _ in spans(form):
        pieces.extend((form[end:left], name))
        end = right
    return "".join(pieces) + form[end:]


def normalize_review_tags(form):
    """개체 경계·일반 태그·본문을 유지하고 REVIEW_ 접두어만 제거한다."""
    for left, right, *_, raw in reversed(spans(form)):
        if raw.startswith("REVIEW_"):
            index = form.rindex(raw, left, right)
            form = form[:index] + form[index + len("REVIEW_"):]
    return form


def roster(sid, form):
    return [{"entity_id": f"{sid}.E{i}", "target_span": form[a:b],
             "target_type": t.removeprefix("REVIEW_"), "start": lo, "end": hi}
            for i, (a, b, lo, hi, _, t) in enumerate(spans(form), 1)]


def review_entities(sid, form):
    return [{"entity_id": e["entity_id"], "target_span": e["target_span"],
             "target_type": e["target_type"], "rule_evidence": []} for e in roster(sid, form)]

