# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: NER 정제 근거와 문맥 규칙
# * 작성일: 2026-11-29
# * 설명: 저장 이력의 확정판 재현과 원문 위치 기반 후보 판정
# ***************************************************
import csv
import json
import re
from collections import defaultdict
from pathlib import Path
from functools import cache

from src.data_processing.prepare.tagged_text import plain, roster, spans

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "analysis/error_analysis/all_pass_ner_tagged_5"
PERCENT = re.compile(r"[0-9]+(?:\.[0-9]+)?\s*%(?:\s*(?:[pP]|포인트))?")
DAILY = re.compile(r"\s+\d+회(?:\([^()]*\))?\s+(?:신규\s+)?(?:운행|운항)")
US_TITLE = re.compile(r" 미국 대통령(?:[은이가을의과도]|에게|으로)?(?=[\s,.·)’”]|$)")
DATE = re.compile(r"(?:\d{4}년|\d{1,2}월 말|올해 말|이달 말|전날|지난해)")
DEADLINE = re.compile(r"까지\s+(?:신청|접수|모집|제출)(?:을|를|한다|받|해야|이\s|기한|마감)")
FREQ_EXCEPTIONS = {("한국", "PS"), ("중국", "AF"), ("미국", "EV"), ("트럼프", "OG")}

# 직책 어미 뒤의 조사·직위 관련 표현까지 확인해 '장애인' 같은 다른 단어와 구별한다.
TITLE_END = re.compile(r"(?=$|[\s,.;:!?·…'’”\)\]〉》]|은|는|이|가|을|를|의|과|와|도|만|에|께|으로|직|후보|출신|내정|권한|선거|당선)")
GEO_TITLE = re.compile(r"(?:특별시장|광역시장|시장|도지사|군수|구청장|교육감)")
PERSON_LEFT = re.compile(r":\s*PS>\s*(?:(?:전|현|신임|차기|당시)\s+)?$")
PERSON_RIGHT = re.compile(r"\s*(?:(?:전|현|신임)\s+)?<[^<>:]+:\s*PS>")
ELECTION_CONTEXT = re.compile(r"\s*(?:(?:에|으로|을|를|의)\s*)?(?:출마|후보|선거|당선|재선|취임|재임|공천|권한대행|직)")
FREQUENCY = re.compile(r"(?:(?:연|월|주|일|매년|매월|매주|매일)\s*\d+\s*회|\d+\s*(?:년|개월|달|주|일)(?:에|당)\s*\d+\s*회)")
FIRST_DAY = re.compile(r"((?:새해|신년|올해)\s*첫날)인(\s*)(1일)")
HALF_YEAR_EVENT = re.compile(r"(상반기|하반기)(\s+)(.+)", re.DOTALL)
DATE_RELATIVE = re.compile(r"\s*(?:전|후)(?:\s*부터)?(?=$|[\s,.!?·’”)]|은|는|이|가|을|를|의|에|인)")
DATE_DURING = re.compile(r"\s+중(?=$|[\s,.!?·’”)]|에|으로)")
YEAR_NAME = re.compile(r"(갑|을|병|정|무|기|경|신|임|계)(자|축|인|묘|진|사|오|미|신|유|술|해)년")
# 이 항목은 과거 승인문과 같아도 의미 검수가 필요하므로 완료로 확정하지 않는다.
REQUIRED_REVIEW_RULES = ("EXT_E003_EV_001", "EXT_E003_EV_002", "EXT_E003_PS_003")


def date_extension(name, following):
    """날짜의 시작·상대 시점·월중 범위에서 명확한 뒷말만 태그 안에 포함한다."""
    if following.startswith("부터") and not name.endswith("부터"):
        return "부터", "B-DATE-FROM"
    if re.fullmatch(r"\d+\s*(?:년|개월|달|주|일)", name):
        match = DATE_RELATIVE.match(following)
        if match:
            return match[0], "B-DATE-RELATIVE"
    if re.fullmatch(r"(?:\d{4}년\s*)?\d{1,2}월", name):
        match = DATE_DURING.match(following)
        if match:
            return match[0], "B-DATE-DURING"
    return "", ""


@cache
def mistag_patterns():
    """EXT_E003 룰과 같은 오태깅사전을 읽고 태그별 정규식을 한 번만 컴파일한다."""
    from openpyxl import load_workbook

    book = load_workbook(ROOT / "analysis/xlsx/NER_오태깅사전.xlsx", read_only=True, data_only=True)
    patterns = defaultdict(list)
    try:
        for row in book["오태깅목록"].iter_rows(min_row=2, max_col=7, values_only=True):
            _, _, _, pattern, _, rule_id, sub_rule_id = row
            if rule_id != "EXT_E003" or not pattern or not sub_rule_id:
                continue
            # 룰 후보 후처리(run_rule_pipeline_3)에서 제외하는 두 규칙은 동일하게 제외한다.
            if sub_rule_id in {"AF_006", "LC_006"}:
                continue
            tag = sub_rule_id.split("_", 1)[0]
            patterns[tag].append(f"(?P<{rule_id}_{sub_rule_id}>{str(pattern).strip()})")
    finally:
        book.close()
    return {tag: re.compile("|".join(items)) for tag, items in patterns.items()}


def mistag_actions(form, entities=None):
    """명확한 사전 오태깅은 제거하고, 문맥에 따라 달라지는 경우는 검토 후보로 남긴다."""
    actions = []
    patterns = mistag_patterns()
    entities = spans(form) if entities is None else entities
    for index, (a, b, _, _, name, raw_tag) in enumerate(entities):
        tag = raw_tag.removeprefix("REVIEW_")
        pattern = patterns.get(tag)
        match = pattern.match(form, a) if pattern else None
        rule = match.lastgroup if match and match.end() >= b else None
        status, reason = "apply", ""
        replacement = name
        if rule:
            reason = "오태깅사전 " + rule
            # 이름이 '장'으로 끝난다는 이유와 '인' 한 글자만으로는 의미를 확정할 수 없다.
            if rule in {"EXT_E003_PS_001", "EXT_E003_LC_002"}:
                status = "manual"
            if rule == "EXT_E003_EV_001":
                status = "manual"
                reason += " / 사업·과정의 행사명 해당 여부는 의미 검수 필요"
            if rule == "EXT_E003_EV_002":
                status = "manual"
                reason += " / 혁명·칙령의 역사적 사건 여부는 의미 검수 필요, EV 유지"
            if rule == "EXT_E003_PS_003":
                alias = re.search(r"별명|별칭|애칭|닉네임|[’'”](?:으)?로\s*(?:이름|불리|알려|통하|유명)", form[b:b+120])
                status = "excluded" if alias else "manual"
                reason += " / 별명은 PS 유지" if alias else " / 호칭과 별명 구별 필요"
            if rule == "EXT_E003_OG_001" and not TITLE_END.match(form, match.end()):
                rule = None
        # 지역명+직위. '시장'은 재래시장과 구별할 수 있는 인명·선거 문맥이 있어야 수정한다.
        if not rule and tag == "LC":
            title = GEO_TITLE.match(form, b)
            if title and TITLE_END.match(form, title.end()):
                political = (not title[0].endswith("시장") or PERSON_LEFT.search(form[:a])
                             or PERSON_RIGHT.match(form, title.end()) or ELECTION_CONTEXT.match(form, title.end()))
                rule = "B-GEO-TITLE"
                status = "apply" if political else "manual"
                reason = "지역명 뒤 직위 / 인명·선거 문맥 확인"
        if tag == "AF" and name.strip().upper() == "PPT":
            rule, status, reason = "B-SOFTWARE-ALIAS", "apply", "파워포인트의 약칭 PPT는 AF 제외"
        # 수량·반복 횟수와 달력 날짜를 분리한다.
        if tag == "DT" and FREQUENCY.fullmatch(name.strip()):
            rule, status, reason = "B-FREQUENCY", "apply", "연·월·주·일 단위 반복 횟수는 DT 제외"
        day = FIRST_DAY.fullmatch(name) if tag == "DT" else None
        if day:
            rule, status, reason = "B-FIRST-DAY", "apply", "새해 첫날과 1일을 분리하고 연결어 '인'은 태그 밖에 둠"
            suffix, _ = date_extension(day[3],form[b:])
            b += len(suffix)
            replacement = f"<{day[1]}: DT>인{day[2]}<{day[3]}{suffix}: DT>"
        # 연도와 간지년은 실제 같은 해를 뜻할 때만 합친다.
        year_name = YEAR_NAME.fullmatch(name) if tag == "DT" else None
        if year_name and index and not rule:
            pa,pb,_,_,year,previous_tag = entities[index-1]
            gap = form[pb:a]
            year_match = re.fullmatch(r"(\d{4})년",year)
            if previous_tag.removeprefix("REVIEW_") == "DT" and year_match and gap.isspace():
                value = int(year_match[1])-4
                stem = ("갑","을","병","정","무","기","경","신","임","계")[value % 10]
                branch = ("자","축","인","묘","진","사","오","미","신","유","술","해")[value % 12]
                if name == stem+branch+"년":
                    merged = year+gap+name
                    suffix, _ = date_extension(merged,form[b:])
                    actions.append(dict(rule="B-YEAR-ALIAS",status="apply",a=pa,b=b+len(suffix),
                                        before=form[pa:b+len(suffix)],after=f"<{merged}{suffix}: DT>",
                                        reason="같은 해인 연도와 간지년을 병합"))
                    continue
        if tag == "DT" and not rule:
            suffix, boundary_rule = date_extension(name,form[b:])
            if suffix:
                actions.append(dict(rule=boundary_rule,status="apply",a=a,b=b+len(suffix),
                                    before=form[a:b+len(suffix)],after=f"<{name}{suffix}: DT>",
                                    reason="날짜의 시작·상대 시점·월중 범위 포함"))
                continue
        # 연도 DT 뒤 EV 안의 상·하반기는 날짜 범위로 옮긴다. 사업 EV의 의미 판단은 남긴다.
        period = HALF_YEAR_EVENT.fullmatch(name) if tag == "EV" else None
        if period and index:
            previous = entities[index-1]
            pa, pb, _, _, year, previous_tag = previous
            gap = form[pb:a]
            if previous_tag.removeprefix("REVIEW_") == "DT" and re.fullmatch(r"\d{4}년?",year) and gap.isspace():
                actions.append(dict(rule="B-EVENT-PERIOD",status="apply",a=pa,b=b,before=form[pa:b],
                                    after=f"<{year}{gap}{period[1]}: DT>{period[2]}<{period[3]}: EV>",
                                    reason="행사명 앞 상·하반기를 연도 DT와 결합"))
        if rule:
            actions.append(dict(rule=rule,status=status,a=a,b=b,before=form[a:b],
                                after=replacement if status == "apply" else form[a:b],reason=reason))
    return actions


def restore_review_tags(original, current):
    """앞선 자동 삭제로 없어진 사업 EV·인명 호칭 PS를 원래 위치에서 복원해 재판정한다."""
    original = normalize(original)
    if plain(original) != plain(current):
        return current
    current_entities = spans(current)
    candidates = []
    # 원래 범위를 우선 사용하고, 날짜가 이미 이동한 경우에는 보정된 사업명 범위를 사용한다.
    for reference in dict.fromkeys((original, remove_mistags(original))):
        entities = spans(reference)
        protected = {(a["a"],a["b"]) for a in mistag_actions(reference, entities)
                     if a["rule"] in REQUIRED_REVIEW_RULES and a["status"] in {"manual", "excluded"}}
        candidates.extend(entity for entity in entities if entity[:2] in protected)
    edits, planned = [], []
    for a, b, lo, hi, name, tag in candidates:
        if any(lo < end and start < hi for _,_,start,end,_,_ in current_entities):
            continue
        if any(lo < end and start < hi for start,end in planned):
            continue
        start = lo + sum((right-left)-(end-begin) for left,right,begin,end,_,_ in current_entities if end <= lo)
        end = hi + sum((right-left)-(stop-begin) for left,right,begin,stop,_,_ in current_entities if stop <= hi)
        edits.append((start,end,f"<{name}: {tag.removeprefix('REVIEW_')}>"))
        planned.append((lo,hi))
    for start, end, replacement in sorted(edits, reverse=True):
        current = current[:start] + replacement + current[end:]
    return current


def remove_mistags(form):
    """승인 이력에도 최신 사전 기준을 적용해 잘못된 태그가 다시 생기지 않게 한다."""
    result = form
    for action in sorted(mistag_actions(form), key=lambda row: row["a"], reverse=True):
        if action["status"] == "apply":
            result = result[:action["a"]] + action["after"] + result[action["b"]:]
    return result


def normalize(form):
    for left, right, *_, raw in reversed(spans(form)):
        if raw.startswith("REVIEW_"):
            i = form.rindex(raw, left, right)
            form = form[:i] + form[i + len("REVIEW_"):]
    return form


def csv_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        yield from csv.DictReader(file)


@cache
def length_reference():
    return {r["tag"]:r for r in csv_rows(BASE/"tables/length_quantiles.csv")}


def read_history():
    """확인된 입력 문자열에서만 다음 저장문으로 진행. 철회된 중간 상태는 출력하지 않음."""
    post, follow = BASE / "postprocess", BASE / "followup_review"
    chain = defaultdict(dict)
    normal = {}
    inserted = {(r["doc_id"], r["sentence_id"]) for r in csv_rows(post / "pending_inserted.csv")}
    verified_ids = {(r["doc"], r["sid"]) for r in csv_rows(follow / "prior_decisions_check.csv")
                    if r["historical_matches_latest"] == "True" and r["current_source"] == "후처리"}
    pending = {r["sentence_id"]: r for r in csv_rows(post / "pending_decisions.csv")}
    for r in csv_rows(post / "pending_final_approved.csv"):
        pending[r["sentence_id"]] = r
        if (r["doc_id"], r["sentence_id"]) in verified_ids:
            inserted.add((r["doc_id"], r["sentence_id"]))
    def record(key, before, after, step, rule, source):
        before, after = normalize(before), normalize(after)
        if before != after:
            chain[key][before] = (after, step, rule, source)
    for filename in ("auto_applied.csv", "auto_applied2.csv"):
        for r in csv_rows(post / filename):
            if r["review_status"] != "완료" or r["is_modified"] != "True":
                raise ValueError(filename + r["sentence_id"])
            key = (r["press"], r["doc_id"], r["sentence_id"])
            record(key, r["original_form"], r["modified_form"], 2, "B-HISTORY", filename)
    for sid, r in pending.items():
        key = (r["press"], r["doc_id"], sid)
        if (r["doc_id"], sid) in inserted:
            record(key, r["form"], r["modified_form"], 2, "B-HISTORY", "pending_inserted.csv / " + r["reason"])
        elif r["reason"].startswith("정상"):
            normal[key] = normalize(r["form"])
        else:
            raise ValueError("승인·저장 이력 누락 " + sid)
    payload = json.loads((follow / "apply_prepared.json").read_bytes())
    verified = json.loads((follow / "apply_verified.jsonl").read_text(encoding="utf-8").splitlines()[0])
    if len({r["sid"] for r in payload}) != len(payload) or len(payload) != verified["exact_text"]:
        raise ValueError("후속 저장 검증 건수 불일치")
    for r in payload:
        key = (r["press"], r["doc"], r["sid"])
        pattern = r["patterns"]
        if pattern in ("long_PS", "marker_name"):
            step, rule = 4, "L-HISTORY"
        elif pattern and any(p in pattern for p in ("US_", "Trump_", "word_", "adjacent_", "post_additive")):
            step, rule = 3, "F-HISTORY"
        else:
            step, rule = 2, "B-HISTORY"
        record(key, r["latest"], r["final"], step, rule, "apply_prepared.json / " + pattern)
        # 표기만 정규화했거나 후속 판단이 이전 확장을 되돌린 경우도 최종값 고정
        normal[key] = normalize(r["final"])
    final = {r["sid"]: r for r in json.loads((follow / "approved_followup_result.json").read_bytes())["changed"]}
    verified_final = [json.loads(line) for line in (follow / "approved_followup_verified.jsonl").read_text(encoding="utf-8").splitlines()]
    verified_forms = {(row.get("sid"), row.get("modified")) for row in verified_final}
    for r in json.loads((follow / "approved_followup_before.json").read_bytes()):
        if r["sid"] not in final:
            continue
        before = next((v["modified_form"] for v in r["reviews"] or [] if v["review_status"] == "완료" and v["is_modified"]), r["original"])
        after = final[r["sid"]]["final"]
        if (r["sid"], after) not in verified_forms:
            raise ValueError(r["sid"])
        key = (r["press"], r["doc"], r["sid"])
        until = r["sid"] == "NWRW2600000004.26465.3.1"
        record(key, before, after, 2 if until else 3, "B-HISTORY" if until else "F-HISTORY", "approved_followup_verified.jsonl")
        normal[key] = after
    r = json.loads((follow / "approved_hat_verified.json").read_bytes())
    key = (r["press"], r["doc_id"], r["sentence_id"])
    record(key, r["original_form"], r["modified_form"], 3, "F-HISTORY", "approved_hat_verified.json")
    normal[key] = r["modified_form"]
    # 최신 승인으로 되돌아간 순환 및 한 문장의 연속 편집 정리
    history = {}
    for key, edges in chain.items():
        for start in edges:
            current = start
            trail = []
            while current in edges and current != normal.get(key):
                after, step, rule, source = edges[current]
                if current in trail:
                    raise ValueError("승인 이력 순환 " + str(key))
                trail.append(current)
                current = after
            if trail and (key not in normal or current == normal[key]):
                history[key, start] = (step, rule, current, " → ".join(edges[x][3] for x in trail))
            normal.setdefault(key, current)
    # 과거 승인문이 새로 확인된 오태깅을 포함해도 최신 기준으로 정리한다.
    # 정제 2가 입력의 태그를 먼저 제거한 경우에도 후속 승인 이력을 찾을 수 있게 연결한다.
    corrected_history = {}
    for (key, before), (step, rule, after, source) in history.items():
        after = remove_mistags(restore_review_tags(before, after))
        if key in normal:
            normal[key] = restore_review_tags(before, normal[key])
        for start in (before, remove_mistags(before)):
            if start != after:
                corrected_history[key, start] = (step, rule, after, source)
    return corrected_history, {key:remove_mistags(form) for key,form in normal.items()}


def proposals(step, key, form, history, approved_final, frequencies, original):
    """입력 순서의 후보. 한 문장 안에서는 겹치지 않는 편집만 선택."""
    press, doc, sid = key
    found = []
    def event(rule, status, a, b, replacement, why):
        found.append(dict(rule=rule, status=status, a=a, b=b, before=form[a:b], after=replacement, reason=why))

    # 정제 1 — 유효 태그의 REVIEW_ 표기를 정리하고 의미 확인은 검토 후보에 남긴다.
    if step == 1:
        for a, b, *_, raw in spans(form):
            if raw.startswith("REVIEW_"):
                event("R-MARK", "apply", a, b, normalize(form[a:b]), raw)
                event("R-MEANING", "manual", a, b, form[a:b], "표식만으로 의미 승인 불가. 후속 단계 승인 이력 확인")
        return found
    # 승인된 문장 수정은 해당 입력이 일치할 때만 재현한다.
    entry = history.get((key, form))
    locked = entry is not None or key in approved_final
    if entry and step == entry[0]:
        event(entry[1], "apply", 0, len(form), entry[2], entry[3])
        # 승인문 전체를 적용할 때도 필수 의미 검수 표시는 함께 남긴다.
        for action in mistag_actions(entry[2]):
            if action["rule"] in REQUIRED_REVIEW_RULES and action["status"] == "manual":
                event(action["rule"],"manual",0,len(form),form,action["reason"])
        return found
    if locked and not entry and approved_final.get(key) != form and step == 2:
        event("B-DRIFT", "manual", 0, len(form), form, "기사 키만 일치. 승인 입력과 다른 문장")

    entities = spans(form)
    # 과거 승인 여부와 REVIEW_ 유무에 관계없이 현재 문장에 사전 규칙을 적용한다.
    dictionary_actions = mistag_actions(form, entities) if step == 2 else []
    dictionary_spans = {(action["a"], action["b"]) for action in dictionary_actions}
    found.extend(dictionary_actions)
    # 현재 문장이 원문과 같으면 이미 구한 개체 위치를 재사용한다.
    original_entities = entities if original == form else spans(original)
    marked = {(lo, hi) for _, _, lo, hi, _, raw in original_entities if raw.startswith("REVIEW_")}
    for a, b, lo, hi, name, tag in entities:
        left, right = form[:a], form[b:]
        target = form[a:b]
        if step == 2:
            # 정제 2 — 백분율·기한·조사·직업명·직위에서 제한된 조건만 자동 수정한다.
            if locked or (a, b) in dictionary_spans:
                continue
            if tag == "DT" and PERCENT.fullmatch(name):
                rate = re.search(r"(?:금리|비율|성장률|지지율|수익률|증가율|점유율|감소율|응답률)(?:은|는|이|가|을|를)?\s*(?:약\s*)?$",left)
                status = "apply" if rate else "manual"
                event("B-PERCENT", status, a, b, name if rate else target, "지표 바로 뒤의 독립 백분율 DT만 제거")
            elif tag == "DT" and right.startswith("까지"):
                if DATE.fullmatch(name) and DEADLINE.match(right) and not re.search(r"부터|에서", left):
                    event("B-UNTIL", "apply", a, b+2, "<"+name+"까지: DT>", "명시 날짜 + 신청·접수 종료 기한")
                else:
                    event("B-UNTIL", "manual", a, b+2, form[a:b+2], "기한·가산·한 기간 병합 구별")
            elif (tag, name) == ("OG", "정권이") and (lo, hi) in marked and re.search(r"<(?:윤석열|트럼프|문재인|이재명): PS>\s+$", left) and right[:1].isspace():
                event("B-PARTICLE", "apply", a, b, "<정권: OG>이", "식별된 실명 뒤 정권에 붙은 주격 조사")
            elif (lo,hi) in marked and tag=="AF" and (
                (name in {"바이올","피아니","첼"} and right.startswith({"바이올":"리니스트","피아니":"스트","첼":"리스트"}[name]))
                or (name=="차" and re.search(r"(?:의|해당|주차된|주차한|압수한|훔친) $",left)
                    and re.match(r"량(?:[은이가을의과도]|에서|으로|에)?(?=\s|[,.·)’”]|$)",right))
            ):
                event("B-FRAGMENT","apply",a,b,name,"차량 또는 연주자 직업명에 붙은 REVIEW_AF 조각")
            elif (lo,hi) in marked and tag=="OG" and name in {"금융위원","공정거래위원","방송통신위원","국가교육위원","중앙선거관리위원"} and re.search(r": PS> $",left) and re.match(r"장(?:[은이가을도과의]|으로|에게)?(?=\s|[,.·)’”]|$)",right):
                event("B-JOB","apply",a,b,name,"실명 직후 위원장 직위 내부의 REVIEW_OG 조각")
        if step == 3:
            # 정제 3 — 명확한 미국 문맥만 수정하고 다중 태그·인접 기관은 검토한다.
            if not locked and (name, tag) in {("트럼프", "PS"), ("도널드 트럼프", "PS")} and US_TITLE.match(right):
                event("F-PRESIDENT", "apply", b+1, b+3, "<미국: LC>", "트럼프 실명 직후 미국 대통령 직함")
            if not locked and name == "미국" and tag in {"PS", "OG"}:
                president = tag == "PS" and re.search(r"<(?:도널드 트럼프|트럼프): PS>\s+$", left) and US_TITLE.match(" 미국" + right)
                government = tag == "OG" and re.match(r"\s+<정부: OG>(?:의|가|는|에서|\s)", right)
                if president or government:
                    event("F-COUNTRY", "apply", a, b, "<미국: LC>", "대통령 직함 또는 정부 기관 앞 국가 수식")
            if frequencies.get(name.strip()) or (name, tag) in FREQ_EXCEPTIONS:
                status = "excluded" if locked else "manual"
                event("F-MULTI", status, a, b, target, str(frequencies.get(name.strip(), {})) + " / 문맥 판정")
            if tag == "OG" and left.endswith(": LC>"):
                event("F-ADJ", "manual", a, b, target, "무공백 LC·OG. 관할 기관·독립 기업·소재지 구별")
        if step == 4 and (len(name.strip()) >= 40 or (name, tag) == ("김", "PS")):
            # 정제 4 — EDA의 40자 표본 기준을 사용한다. 길이 자체로 태그를 바꾸지 않는다.
            if not locked and (name, tag) == ("김", "PS") and (lo, hi) in marked and re.match(r"정관\s+장관(?:[은이가을의도]|\s|$)", right):
                event("L-NAME", "apply", a, b+2, "<김정관: PS>", "잘린 실명 뒤 장관 직함")
            else:
                ref = length_reference()[tag]
                event("L-SCREEN", "excluded" if locked else "manual", a, b, target,
                      f"{tag} {len(name.strip())}자. 과거 Q1/중앙값/Q3 {ref['q1']}/{ref['median']}/{ref['q3']}. 정식 명칭·실명 성씨 확인")
    return found
