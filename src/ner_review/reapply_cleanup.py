# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 저장된 검수문 후처리 보완
# * 작성일: 2026-11-30
# * 설명: 원본 개체 위치로 미반영 LLM 수정안을 복원하고 기존 정제 규칙 적용
# ***************************************************
import re

from src.data_processing.prepare.tagged_text import normalize_review_tags, plain, spans
from src.ner_review.cleanup import apply_events, validate_edit
from src.ner_review.cleanup_rules import REQUIRED_REVIEW_RULES, mistag_actions, proposals


def plain_window(form, start, end):
    """평문 구간을 태그를 자르지 않는 저장문 구간으로 변환한다."""
    entities = spans(form)
    if not 0 <= start < end <= len(plain(form)):
        raise ValueError("평문 구간 불일치")
    if any(lo < start < hi or lo < end < hi for _, _, lo, hi, _, _ in entities):
        raise ValueError("현재 수정문의 개체 경계와 충돌")
    left = start + sum((b-a)-(hi-lo) for a,b,lo,hi,_,_ in entities if hi <= start)
    right = end + sum((b-a)-(hi-lo) for a,b,lo,hi,_,_ in entities if hi <= end)
    return left, right


def locate_review(original, sid, review):
    """반복 표면형도 원본 entity_id 위치와 함께 대조한다."""
    target = normalize_review_tags(review.get("target_span") or "")
    corrected = normalize_review_tags(review.get("corrected_span") or "")
    if not target or not corrected or plain(target) != plain(corrected):
        raise ValueError("수정안이 없거나 본문 문자를 변경함")
    entities = spans(original)
    entity_id = review.get("entity_id")
    index = re.fullmatch(re.escape(sid) + r"\.E(\d+)", entity_id or "")
    anchor = None
    if entity_id is not None:
        if not index or not 0 < int(index[1]) <= len(entities):
            raise ValueError("원본 개체 ID 불일치")
        anchor = entities[int(index[1])-1]
    elif review.get("error_lv1") != "tagging_miss":
        raise ValueError("개체 ID 없는 수정 유형")
    matches = []
    position = original.find(target)
    while position >= 0:
        stop = position + len(target)
        if (anchor is None or position <= anchor[0] and anchor[1] <= stop) and not any(
            a < position < b or a < stop < b for a,b,*_ in entities
        ):
            matches.append((position,stop))
        position = original.find(target,position+1)
    if len(matches) != 1:
        raise ValueError("원본 수정 위치를 하나로 특정할 수 없음")
    left,right = matches[0]
    start,end = len(plain(original[:left])),len(plain(original[:right]))
    return dict(start=start,end=end,before=target,after=corrected,a=left,b=right)


def select_edits(edits):
    """동일 병합안은 한 번만 적용하고 서로 다른 겹침은 보류한다."""
    unique = {}
    for edit in edits:
        unique.setdefault((edit["a"],edit["b"],edit["after"]),edit)
    values = list(unique.values())
    conflicts = {i for i,a in enumerate(values) for j,b in enumerate(values)
                 if i != j and a["a"] < b["b"] and b["a"] < a["b"]}
    return ([e for i,e in enumerate(values) if i not in conflicts],
            [dict(e,reason="서로 다른 수정 구간이 겹침") for i,e in enumerate(values) if i in conflicts])


def date_boundary_reason(form, before=None):
    """날짜 뒤의 별도 활동·사업 또는 서술어가 DT에 들어간 사례를 보류한다."""
    for match in re.finditer(r"<([^<>]+):\s*DT>", form):
        name = match[1]
        if re.search(r"연말\s+(?:경매시장|공연|기준금리|행사)|새해 전야 행사|"
                     r"(?:상|하)반기\s+(?:최대|사업|추진 계획|경기 살리기)|전년도 평가 결과", name):
            return f"날짜 범위에 포함된 행사·지표·사업 확인: {name}"
        if re.fullmatch(r"\d+경기\s*만에|공직선거법|덕분에|\d{4}\s*NDC", name):
            return f"날짜와 경기 횟수·법률·문구·목표 명칭 구분: {name}"
        if re.search(r"(?:분기|상반기|하반기)\s+(?:실적|매출|경기회복|경영전략회의)", name):
            return f"날짜 범위에 포함된 실적·회의명 확인: {name}"
        if re.search(r"\s연속(?:으로)?$", name):
            return f"기간 뒤의 ‘연속’은 날짜 태그 밖에 표시: {name}"
        if re.search(r"\d분기\s+GDP\s+증가율|\d년의\s+소멸시효|\d+개\s*년\s+계획|새해 첫 경기|\(현지\s*시간\)", name):
            return f"날짜 범위에 지표·제도·경기 또는 시간대가 포함됨: {name}"
        if "비전" in name and re.search(r"\d{4}", name):
            return f"연도를 담은 계획명과 날짜 구분: {name}"
        if name.endswith(" 대비") or re.fullmatch(r"\d+회째", name):
            return f"날짜와 비교 기준·횟수의 범위 구분: {name}"
        if name.endswith("경기둔화") or name in {"대통령선거", "대통령 선거"}:
            return f"날짜와 경제 상황·선거 사건 구분: {name}"
        if re.search(r"\d[\d,.]*\s*(?:[조억만천]?\s*(?:원|달러)|여?\s*명(?!절)|%)", name):
            return f"날짜 태그 안의 금액·인원·비율 확인: {name}"
        if name in {"대선", "총선", "코로나19", "한국전쟁"} or name.endswith(("경제정책방향", "모집인원")):
            return f"날짜와 사건·정책·수량 명칭 구분: {name}"
        if re.search(r"^(?:\d{4}(?:[~-]\d{2,4})?\s+.*(?:월드컵|리그)|\d+경기\s*만)$", name):
            return f"날짜 범위에 대회명 또는 경기 횟수가 포함됨: {name}"
        # 단순 날짜를 더 긴 DT로 바꿀 때, 뒤에 붙는 말도 시점·기간을 나타내야 한다.
        expansion = re.match(r"^(?:(?:지난|오는)\s*)?(?:올해|지난해|작년|내년|오늘|이날|전날|하루|"
                             r"지난달|이달|이번 달|\d+\s*(?:년|월|일|주|개월)(?:간)?)\s+(.+)$", name)
        if before is not None and match[0] not in before and expansion:
            tail = expansion[1]
            temporal = (
                r"(?:[\d\s.~∼·〜～()/,\-]|학년도|학기|년|월|일|주|개월|분기|상반기|하반기|전반기|후반기|연초|연말|월말|"
                r"초순|중순|하순|초반|중반|후반|초|중|말|첫날|마지막 날|시즌|봄|여름|가을|겨울|하계|동계|"
                r"철|방학|설날|추석|설|연휴|명절|새해|올해|지난해|작년|내년|동안|기간|같은|한\s*해|"
                r"이후|이전|이래|이달|부터|까지만|까지|사이|이틀|사흘|나흘|닷새|엿새|열흘|한가위|일주일|한\s*달|"
                r"한 주|주말|주중|무렵|가까이|남은|달|첫째|둘째|셋째|넷째|째|하루|가량|여|께|경|간|"
                r"만|전|후|내내|이내|내|뒤|쯤|정도|안팎|씩|[갑을병정무기경신임계][자축인묘진사오미신유술해]년)"
            )
            if (not re.fullmatch(temporal + "+", tail)
                    and not re.fullmatch(temporal + r"+에서\s*" + temporal + "+사이", tail)
                    and not re.fullmatch(r"[가-힣\s]+(?:의 날|의 달|절)|한식", tail)):
                return f"날짜 확장안의 뒷부분이 같은 시점·기간을 가리키는지 확인: {name}"
        date_tail = re.match(r"^(?:(?:지난|오는)\s*)?(?:올해|지난해|내년|오늘|이날|하루|\d+[년월일])\s+(.+)$", name)
        if date_tail:
            tail = date_tail[1]
            if re.search(r"(?:^|\s)(?:오전|오후|새벽|저녁|밤)\s*\d", tail) or re.search(
                r"간담회|경기(?!간)|경주|경쟁|경제성장|성장률|공모|목표|수행|연말정산|유치한|진행한|"
                r"컬러|프로야구|회차|제\d+회|경로잔치|기부된|논의|발대식|발언|보고회|봉사활동|성명|"
                r"수료식|초청|캠페인|토론회|연설회|\d+명|경험|전망치|전 세계|점유율|수출|매출", tail
            ):
                return f"날짜와 뒤따르는 시각·활동·실적의 범위 확인: {name}"
        if re.search(r"(?:올해|이날|지난해|하루|오늘|내년|\d+\s*(?:년|월|일|주|개월)(?:간)?)\s", name) and re.search(
            r"휴관|사업|행사|회의|발표|교육|정책|금액|예산|총회|평가|추진|설립|개원|개관|준공|입주|"
            r"생산|경영|협약|지원|매출|모집|드래프트|생활임금|참여자|홍보단|의료비|생계비|입학|"
            r"문화교실|기념우표|마을책|생활문화운동|아이디어|지수|중재|기록한|공동 투자|지정 결과|"
            r"경력의|추가 연장|이 자리|회째를 맞은", name
        ):
            return f"날짜 범위에 포함된 활동·대상 또는 서술어 확인: {name}"
    return None


def check_project_rules(original, edit):
    """과거 응답이 현재 DT·EV·LC의 명시적 기준을 위반하는지 확인한다."""
    if re.search(r"\s전:\s*DT>\s*$", edit["after"]) and re.match(r"\s*(?:구청장|시장|의원|대통령|장관)", plain(original[edit["b"]:])):
        raise ValueError("날짜의 ‘전’과 직함 앞 ‘전’의 경계 확인")
    if re.search(r"\s전:\s*DT>\s*$", edit["after"]) and re.match(r"\s*(?:세계|구간)", plain(original[edit["b"]:])):
        raise ValueError("전체를 뜻하는 ‘전’과 날짜의 선후 표현 구분")
    reason = date_boundary_reason(edit["after"], edit["before"])
    if reason:
        raise ValueError(reason)
    for a,b,lo,hi,name,tag in spans(original):
        if not a < edit["b"] or not edit["a"] < b:
            continue
        after_entities = spans(edit["after"])
        offset = lo-edit["start"]
        preserved = any(start==offset and end==offset+len(name) and kind==tag
                        for _,_,start,end,_,kind in after_entities)
        if preserved:
            continue
        replacements = {kind for _,_,start,end,_,kind in after_entities
                        if start == offset and end == offset + len(name)}
        following = plain(original[b:])
        preceding = plain(original[:a])
        if tag == "LC" and "DT" in replacements and re.match(r"에서 열리|\s*(?:문인들|양국의)", following):
            raise ValueError("개최지·국가 수식과 날짜 구분")
        if tag == "EV" and "OG" in replacements and re.match(r"\s*\d+강 진출|\(당 대회\)가 열리", following):
            raise ValueError("진출·개최 문맥의 대회와 주최 기관 구분")
        if tag == "AF" and "EV" in replacements and (
            name.endswith(("합의", "결의안", "법")) and re.match(r"의.{0,6}복원|[은는].{0,12}채택|\s*도입", following)
            or name.endswith("의사당") and following.lstrip().startswith("총사업비")
            or name in {"게릴라 인터뷰", "돌싱포맨", "살림하는 남자들", "신상출시 편스토랑"}
        ):
            raise ValueError("합의·법령·시설·프로그램 명칭과 개별 사건 구분")
        if tag == "AF" and "OG" in replacements and (
            re.match(r"\s*(?:창간호|안전성평가)", following) or name == "빌보드 글로벌 200"
        ):
            raise ValueError("간행물·설비·차트 명칭과 운영 기관 구분")
        if tag == "DT" and (
            "AF" in replacements and name in {"여름철", "겨울철"} or "EV" in replacements and name == "핼러윈 데이"
        ):
            raise ValueError("계절·기념일과 물품·행사 구분")
        if tag == "PS" and (
            "OG" in replacements and following.lstrip().startswith("행정부")
            or "LC" in replacements and following.lstrip().startswith("카츠 국방")
        ):
            raise ValueError("정치인 이름과 행정부·국가명 구분")
        if tag == "LC" and (
            "OG" in replacements and re.match(r"\s*(?:내외에서|배우들과|제품의 우수성|유일의)|로의\s|인[,”]", following)
            or "PS" in replacements and name.endswith("인") and re.match(r"의 방한 결정|들은", following)
        ):
            raise ValueError("국가·지역 수식 또는 국적 표현과 기관·개인 구분")
        if tag == "EV" and "OG" in replacements and re.match(r"[은는].{0,64}에서 개최될 예정", following):
            raise ValueError("개최 예정인 행사와 주최 조직 구분")
        if tag == "PS" and "OG" in replacements and "밴드" in preceding[-12:] and "정규" in following[:40]:
            raise ValueError("정규 음반을 내는 음악 그룹과 소속사 구분")
        if tag == "AF" and replacements & {"EV", "OG"} and (
            name.endswith("도시기본계획") or "비전" in name and re.search(r"\d{4}", name)
        ):
            raise ValueError("행정·사업 계획명과 행사·조직 구분")
        if tag == "AF" and "OG" in replacements and re.match(r"[은는]\s*연면적\s*\d", following):
            raise ValueError("연면적을 설명하는 건물과 운영 기관 구분")
        if tag == "DT" and "EV" in replacements and name in {"밸런타인데이", "화이트데이", "전승절"}:
            raise ValueError("기념일과 당일의 개별 행사 구분")
        if tag == "LC" and "OG" in replacements and re.match(
            r"\s*(?:곳곳에서|주식 매매|법체계에서|제\d+여객터미널|수출 가스 가격|이민 당국)"
            r"|(?:으)?로 돌아가고|에 중개사무소를", following
        ):
            raise ValueError("장소·시장·국가 수식과 행위 주체 구분")
        if tag == "OG" and "LC" in replacements and (
            re.match(r"에서만 뛴", following) or re.match(r"[은는].{0,36}\d+강에서 격돌", following)
        ):
            raise ValueError("선수 소속팀·대회 참가팀과 지명 구분")
        if tag == "AF" and "EV" in replacements and name.endswith("산업활동동향") and "따르면" in following[:12]:
            raise ValueError("통계 보고서 제목과 발표 행사 구분")
        if tag == "AF" and "OG" in replacements and (
            name.endswith("멤버십") and "구독 서비스" in following[:65]
            or name.endswith("페이") and following.lstrip().startswith("가맹점")
        ):
            raise ValueError("구독·결제 서비스명과 운영 기관 구분")
        if tag == "LC" and "DT" in replacements and name == "대미" and following.lstrip().startswith("투자"):
            raise ValueError("투자 대상 국가 표현과 날짜 구분")
        if tag == "DT" and "AF" in replacements and name.endswith("시간") and re.match(r"\s*\d+일", following):
            raise ValueError("날짜 앞의 현지 시간대와 제품명 구분")
        if tag == "LC" and "OG" in replacements and re.match(
            r"(?:로|으로) 복귀해|[을를] 다시 찾을|\s*(?:뮤지컬이다|의회예산국|건국 기념일)|인의 소유권", following
        ):
            raise ValueError("복귀·방문 지역, 문화·국적 수식과 행위 기관 구분")
        if tag == "AF" and (
            "OG" in replacements and re.match(r"\s*토큰|\(구 트위터\)", following)
            or "EV" in replacements and re.match(r"\s*지수", following)
        ):
            raise ValueError("거래 토큰·플랫폼·시장 지수와 운영 조직·행사 구분")
        if tag == "LC" and "DT" in replacements and name == "경기":
            raise ValueError("지역명 경기와 시간 표현 구분")
        if tag == "LC" and "OG" in replacements and re.match(
            r"\s*(?:증시|브랜드|식재료|남성|자연휴양림|공업 기업)|의\s*(?:사과|만감류|젖줄|문화, 기술)"
            r"|(?:에|과.{1,10}에)\s*투자유치단을 파견", following
        ):
            raise ValueError("지역 시장·농특산물·파견지와 행정 주체 구분")
        if tag == "AF" and (
            "LC" in replacements and (name.endswith("운하") and following.lstrip().startswith("운항")
                or name.endswith(("로", "길")) and re.match(r"\s*(?:상권|일대 출퇴근)", following))
            or "EV" in replacements and name.endswith("트레일") and "개통" in following[:42]
        ):
            raise ValueError("교통로·탐방로와 지역·행사 구분")
        if (tag == "DT" and "EV" in replacements and name == "크리스마스" and "맞아" in following[:12]
            or tag == "DT" and "LC" in replacements and following.lstrip().startswith("태조")):
            raise ValueError("기념일·왕조 연대와 행사·장소 구분")
        if tag == "AF" and "OG" in replacements and (
            name.endswith(("우", "우선주")) and re.search(r"순매도|순매수", following[:40])
            or name.endswith(("적금", "예금")) and following.lstrip().startswith("만기")
            or "운영 중인" in following[:55] and "유튜브 채널" in following[:75]
            or name == "네이버 지도" or re.match(r"[’']?\s*\d+개소\s*\d+가구", following)
        ):
            raise ValueError("주식 종목·금융상품·서비스와 발행·운영 기관 구분")
        if tag == "DT" and (
            "EV" in replacements and (name in {"추석", "제헌절", "블랙프라이데이", "사이버먼데이"}
                                       or name.endswith("의날") and "기념식" in following[:12])
            or "AF" in replacements and re.fullmatch(r"\d+(?:시간|년형)", name)
            or "LC" in replacements and (name.endswith("시간") or re.match(r"\s*제\d+대 임금", following))
        ):
            raise ValueError("명절·기념일·시간·연식·왕조와 행사·제품·장소 구분")
        if (tag == "AF" and "PS" in replacements and following.lstrip().startswith("핵잠수함")
            or tag == "AF" and "LC" in replacements and following.lstrip().startswith("버너")
            or tag == "AF" and "EV" in replacements and name in {"현역가왕2", "최강야구"}):
            raise ValueError("함선·설비·프로그램 명칭과 인물·장소·행사 구분")
        if tag == "LC" and (
            "OG" in replacements and re.match(r"\s*(?:초콜릿|현지 인력|전체 기업 순위|금리 상승|내\s+\S+\s*부품|수출은)", following)
            or "PS" in replacements and name.endswith("인") and re.match(r"\s*무비자 입국", following)
        ):
            raise ValueError("원산지·현지 경제 지표·국적과 국가 행위 주체 또는 인명 구분")
        if tag == "OG" and "LC" in replacements and name == "EU" and following.lstrip().startswith("집행위원회"):
            raise ValueError("집행위원회의 상위 조직과 지역 구분")
        if tag == "AF" and (
            "OG" in replacements and (
                name.endswith("호") and re.search(r"비행이 예정|발사가 예정", following[:70])
                or re.match(r"\s*(?:노조 측|의 다목적홀)|[을를] 거점으로", following))
            or "EV" in replacements and (name.endswith(("독트린", "성명")) or name == "NBS" and "결과" in following[:10])
            or "LC" in replacements and (
                name.endswith("대교") and re.match(r"(?:에)?서\s*차", following)
                or name.endswith("역") and "공사에 들어" in following[:40])
        ):
            raise ValueError("운송 수단·시설·정책 문서·조사와 기관·장소·행사 구분")
        if tag == "EV" and "DT" in replacements and (
            name.endswith("대 국회") or re.fullmatch(r"\d{1,2}·\d{1,2}", name)
            and re.match(r"\s*\d+주년", following)
        ):
            raise ValueError("국회 대수·기념하는 역사적 사건과 날짜 구분")
        if tag == "OG" and "LC" in replacements and re.search(r"상대로.{0,30}승리|대회.{0,45}우승", following[:70]):
            raise ValueError("경기 상대·우승 주체인 대표팀과 국가 지명 구분")
        if tag == "LC" and "OG" in replacements and (
            re.match(r"\s*(?:최초 사립|경제 성장률|기준금리 역전|국방·AI 융합)", following)
            or preceding.endswith("對") and following.startswith(") 투자")
        ):
            raise ValueError("지역 수식·경제 지표·투자 대상과 국가 행위 주체 구분")
        if tag == "AF" and "PS" in replacements and re.search(r"태풍\s*[‘'“]?$", preceding):
            raise ValueError("태풍 명칭을 인명으로 바꾸는 제안 확인")
        if tag == "AF" and (
            "LC" in replacements and name.endswith("로") and following.lstrip().startswith("벚꽃")
            or "OG" in replacements and name == "페이스북" and "SNS" in preceding[-18:]
        ):
            raise ValueError("고유 도로명·서비스명과 위치·운영 조직 구분")
        if tag == "LC" and (
            "OG" in replacements and (
                re.match(r"(?:으)?로 파병|\s*(?:의원들|대사관|상원 군사위원회|사람들의)", following)
                or "주요 글로벌 시장" in following[:25])
            or "PS" in replacements and name.endswith("인") and re.match(r"\s*방한 관광객|이라고 부를", following)
        ):
            raise ValueError("목적지·지역구·국적·시장과 행위 주체 또는 인명 구분")
        if tag == "LC" and "EV" in replacements and following.startswith("에서") and "메달" in following[:24]:
            raise ValueError("대회 개최지와 대회 자체의 명칭 구분")
        if tag == "AF" and (
            "DT" in replacements and re.search(r"제창|합창", following[:15])
            or "EV" in replacements and (
                re.match(r"[’']?\s*(?:안건|에 따라|[을를].{0,15}복원)", following)
                or re.search(r"프로그램\s*[‘']?$", preceding))
            or "OG" in replacements and re.search(r"건립 공사|정식 개관|연간 방문 예상|응용 프로그래밍 인터페이스|거래지원 종료", following[:55])
            or "LC" in replacements and name.endswith("로") and re.match(r"\s*(?:전역|차없는 거리)", following)
        ):
            raise ValueError("작품·정책 문서·시설·기술 명칭과 날짜·행사·기관·장소 구분")
        if tag == "OG" and "LC" in replacements and (
            name == "국회" and re.search(r"\d+대\s*$", preceding)
            or following.lstrip().startswith("감독") and "리그" in following[:55]
        ):
            raise ValueError("대수로 지칭한 국회·감독이 소속된 구단과 장소 구분")
        if (tag == "DT" and replacements & {"EV", "OG", "AF"} and (
            name.endswith("의 달") or name == "하누카" and following.lstrip().startswith("행사")
            or name == "봄날" and "되찾" in following[:15])
            or tag == "EV" and "OG" in replacements and name in {"전국지표조사", "NBS"} and "결과" in following[:14]):
            raise ValueError("기념 시기·계절·조사 명칭과 행사·작품·주관 조직 구분")
        if tag == "LC" and replacements & {"OG", "DT"} and (
            re.match(r"\s*(?:방송을 통해|국무부|질병통제예방센터|요리|음식 문화|고생물학 연구소|\S+대(?:\s|,)|\S+ 주립대)", following)
            or re.search(r"연구기관과 대학이 참여", following[:27])
            or following.startswith("에는") and "역사와 문화가 공존" in following[:60]
            or name.endswith("인") and re.match(r"[을를] 고용", following)
        ):
            raise ValueError("지역·국적·문화·기관 소재지와 국가 행위 주체 구분")
        if tag == "EV" and ("OG" in replacements or "AF" in replacements and name.endswith("컵")) and re.match(r"\s*\d+\s*(?:위|회\s*우승)", following):
            raise ValueError("순위·우승 횟수를 기록한 대회와 운영 조직 구분")
        if tag == "OG" and "EV" in replacements and re.match(r"[이가]?\s*출범", following):
            raise ValueError("출범한 리그 조직과 경기 대회 구분")
        if tag == "DT" and "EV" in replacements and (name.endswith("시즌") or name.endswith("의 날")):
            raise ValueError("시즌 기간·기념일과 개별 경기·행사 구분")
        if tag == "OG" and "LC" in replacements and (
            following.startswith("전 이후") or following.startswith("에서 커리어를")
        ):
            raise ValueError("상대 구단·선수 소속팀과 지명 구분")
        if tag == "LC" and "OG" in replacements and re.match(r"\s*(?:시각|시간\)|야후스포츠)|발 공급과잉", following):
            raise ValueError("시간대·매체·공급지 수식과 국가의 행위 구분")
        if tag == "AF" and "OG" in replacements and (
            name.endswith(("통계", "펀드")) or name == "카카오톡"
            or re.match(r"\s*(?:리모델링|등 민간 오피스)", following)
        ):
            raise ValueError("통계·상품·시설과 운영 기관 구분")
        if tag == "AF" and "EV" in replacements and (
            re.search(r"출연해|최종회|매주.{0,28}공개|첫공", following[:85])
            or name.startswith("더 시즌즈-")
        ):
            raise ValueError("방송·공연 작품명과 개별 공연 행사 구분")
        if tag == "PS" and replacements & {"OG", "AF"} and (
            name.endswith("캐릭터즈") or following.lstrip().startswith(("컬래버레이션", "예린"))
        ):
            raise ValueError("캐릭터·음악 그룹과 작품·소속사 구분")
        if tag == "AF" and (
            "OG" in replacements and (name == "GFCI" or name.endswith("사이트") or following.startswith("에서 열린"))
            or "EV" in replacements and (name.endswith(("협약", "정책방향", "of the Year")) or name == "UN CBD")
            or "LC" in replacements and name.endswith("공항") and re.search(r"수용 인원|미래 자산", following[:30])
        ):
            raise ValueError("지수·사이트·시설·문서·상 명칭과 운영 기관·사건 구분")
        if tag == "LC" and "OG" in replacements and (
            re.match(r"산\s+[A-Za-z가-힣]", following) or "출생아 수 증가율" in following[:45]
        ):
            raise ValueError("원산지·지역 인구 통계와 행정 주체 구분")
        if tag == "EV" and "DT" in replacements and name.endswith("주년"):
            raise ValueError("기념 횟수와 날짜·행사명 구분")
        if tag == "DT" and "EV" in replacements and (
            name.endswith("기념일") or name in {"광복절", "부활절"}
        ):
            raise ValueError("기념일·축일과 해당 날짜에 열린 행사 구분")
        if tag == "EV" and (
            "DT" in replacements and following.lstrip().startswith("후보")
            or "AF" in replacements and name in {"대학수학능력시험", "수능"} and "실시" in following[:20]
        ):
            raise ValueError("후보가 출마한 선거·실시 대상 시험의 사건명 확인")
        if tag == "AF" and (
            name.endswith("호선") and "OG" in replacements
            or name.endswith("선") and "LC" in replacements and following.lstrip().startswith("좌석")
            or name.endswith("길") and "LC" in replacements and following.lstrip().startswith("옆")
        ):
            raise ValueError("교통 노선·도로명과 운영 기관·주변 장소 구분")
        if tag == "AF" and (
            "OG" in replacements and re.match(r"[을를] 안내|에서\s*\d+박", following)
            or "LC" in replacements and re.match(r"\s*건설사업|의 단계·연차별 정비", following)
            or "OG" in replacements and name == "제네시스" and "팔렸다" in following[:85]
            or "EV" in replacements and name.endswith(("담화", "협정"))
        ):
            raise ValueError("시설·제품·문서와 기관·장소·발표 사건 구분")
        if tag == "LC" and "OG" in replacements and re.match(
            r"(?:으로|로) 초청|에 발사|\s*(?:주요 대학|최대 전기차 업체|식품검사청)"
            r"|\(\d[\d,.]*(?:건|%)\)", following
        ):
            raise ValueError("목적지·국가별 통계·기관 소재지와 행위 주체 구분")
        if tag == "OG" and "LC" in replacements and (
            re.match(r"\s*이적|의\s*에이스|[을를]\s*\d+-\d+로\s*꺾", following)
            or re.match(r"[은는].{0,35}(?:홈 경기|경기에서 승리)", following)
            or "지독한 먹이사슬" in following[:25] and "경기는" in preceding[-20:]
        ):
            raise ValueError("경기·이적 문맥의 팀 명칭과 연고지 구분")
        if tag == "EV" and "OG" in replacements and (
            re.match(r"\s*\d+라운드", following) or name == "월드투어" and "우승" in following[:60]
        ):
            raise ValueError("라운드·우승 문맥의 대회와 운영 조직 구분")
        if tag == "AF" and replacements & {"EV", "OG"} and (
            re.search(r"(?:방송하는|채널|예능|플랫폼)\s*[‘'“(]?$", preceding)
            or re.search(r"방송|뮤직쇼|라는 코너", following[:85])
            or name in {"더 트롯쇼", "정관용의 시사본부", "스틸힐링클럽", "뽈룬티어", "FLO"}
        ):
            raise ValueError("방송 프로그램·채널·플랫폼과 개별 행사·운영사 구분")
        if (tag == "PS" and "AF" in replacements and (
                "과학자" in preceding[-8:] or following.startswith("의 절망")
                or re.match(r"[’']?\s*내한 공연", following))
            or tag == "PS" and "OG" in replacements and following.lstrip().startswith("메인보컬")
            or tag == "AF" and "PS" in replacements and "유튜브 채널" in preceding[-12:]):
            raise ValueError("실존 인물·음악 그룹과 작품·채널 구분")
        if tag == "LC" and "OG" in replacements and (
            re.match(r"\s*(?:뉴욕주|몰리뉴 스타디움|DP월드투어)|에서\s*(?:첫 단독|.{0,25}머물)", following)
            or re.search(r"초고령화 사회에 진입|인기 있는 항해 목적", following[:90])
            or re.match(r"[과와]\s*\S+에서 첫 단독", following)
        ):
            raise ValueError("거주·행사 장소·지역 통계와 조직 구분")
        if tag == "AF" and "OG" in replacements and (
            name.endswith(("지수", "교부금")) or name in {"코스피", "코스닥"}
            or re.match(r"[은는].{0,60}플랫폼으로 운영", following)
        ):
            raise ValueError("시장 지수·재원·플랫폼과 운영 기관 구분")
        if tag == "EV" and "AF" in replacements and name in {"코로나19", "코로나"}:
            raise ValueError("감염병 유행 사건과 질병명의 문맥 확인")
        if tag == "OG" and "LC" in replacements and (
            re.match(r"\s*측[은는이가]", following)
            or re.match(r"[은는이가].{0,22}의장국으로 선출", following)
        ):
            raise ValueError("협상 당사자·의장국과 지명 구분")
        if tag == "LC" and "OG" in replacements and re.match(
            r"(?:의\s*)?\s*(?:경제에|경기침체|잠재성장률|각지|여행 예약|수입품|우수한 식품|"
            r"(?:새\s*)?정부|재무부|국무원|백악관|식품의약국|해병대|니혼게이자이신문)"
            r"|에서\s*이뤄진|에\s*수출된|발\s*관세|[와과]\s*\S+\s*수입품"
            r"|\s*\S+(?:\s+\S+)?\s*공식 온라인 스토어", following
        ):
            raise ValueError("국가명 수식·산지·경제 지표와 정부 행위 주체 구분")
        if tag == "OG" and "LC" in replacements and name.endswith("법원") and re.match(r"\s*\d+부", following):
            raise ValueError("법원 재판부와 법원 소재지 구분")
        if tag == "LC" and "OG" in replacements and (
            re.match(r"(?:에서\s*(?:열리|열린|개최)|[을를]\s*(?:공식\s*)?(?:실무\s*)?방문|\s*(?:여행사\s*대표단|유소년\s*축구\s*지도자))", following)
            or re.match(r"\s*[^\s]+(?:대로|로|길)\s+\d+", following)
            or name.endswith("산업단지") and following.lstrip().startswith("보상")
        ):
            raise ValueError("행사·방문 장소, 주소 및 지역 수식어와 행정 주체 구분")
        if tag == "AF" and "OG" in replacements and (
            re.match(r"\s*(?:노선\s*개통|야외광장)", following)
            or name == "청약홈" or "제품군에 부착" in following[:100]
        ):
            raise ValueError("교통 노선·행사 시설·서비스·제품 표식과 운영 기관 구분")
        if tag == "AF" and "LC" in replacements and (
            name.endswith("길") and following.lstrip().startswith("일원")
            or name.endswith("선") and re.match(r"의\s*(?:실질적인\s*)?운행", following)
        ):
            raise ValueError("도로·철도 노선명과 주변 지역 구분")
        if tag == "AF" and "EV" in replacements and name.endswith("코스") and "개방" in following[:60]:
            raise ValueError("개방 대상인 탐방 코스와 개최 행사 구분")
        if tag == "OG" and "LC" in replacements and re.search(r"(?:시|도|군|구)$", name):
            if not re.match(r"\s*(?:전역|일대|관내|지역|역사문화 현장|약\s*[\d만]+.*?가구)", following):
                raise ValueError("행정구역의 장소 의미와 지자체의 행정 주체 역할 확인")
        if tag == "LC" and "OG" in replacements and re.match(
            r"(?:\s*(?:최종\s*)?(?:사전투표율|투표율|전역|수출액|예술인|대통령|행정부|정부)"
            r"|(?:으)?로\s*(?:도주|이동)|(?:,\s*[^,]{1,15}){0,3}\s*국적)", following
        ):
            raise ValueError("지역 통계·국적·목적지·직함 수식과 행정 주체 구분")
        if tag == "AF" and "LC" in replacements and (
            name.endswith(("고속도로","국도","철로")) or name.endswith("선") and re.match(r"\s*(?:교각|하부)", following)
        ):
            raise ValueError("고유 도로·철로명(AF)과 소재지(LC) 구분")
        if tag == "AF" and "OG" in replacements and (
            name.endswith(("센터","기념관")) and re.search(r"착공|준공|개관", following[:55])
            or name.endswith("백과사전") or name == "카카오맵"
        ):
            raise ValueError("건축물·간행물·서비스와 운영 기관 구분")
        if ((tag == "OG" and "PS" in replacements and name.endswith("시민"))
                or (tag == "LC" and "AF" in replacements and "라는 공간" in following[:12])
                or (tag == "AF" and "LC" in replacements and "개최한" in following[:25])):
            raise ValueError("주민 집단·공간·행사 주최자의 문맥상 개체 유형 확인")
        if (tag == "EV" and any(kind == "OG" for *_, kind in after_entities)
                and re.search(r"리그|^(?:EPL|UEL|UCL|MLB|MLS|NBA|KBO|KBL|V-?리그)$", name, re.I)):
            following = original[b:].lstrip()
            if not re.match(r"(?:에\s*)?(?:가입|소속|출신|구단|출범)|(?:의\s*)?팀(?:\s|[.,은는이가을를])", following):
                raise ValueError("리그 대회·라운드(EV)와 소속·운영 조직(OG)의 문맥 확인")
        if tag=="EV" and re.search(r"\d{1,2}[·ㆍ∙]\d{1,2}",name) and re.search(
            r"대선|총선|계엄|혁명|전쟁|운동|사태|참사|선언",name
        ):
            raise ValueError("현행 EV 기준: 가운뎃점 날짜와 사건명 전체 유지")
        if tag=="DT" and not after_entities and (name=="하루" or re.fullmatch(r"\d+\s*(?:년|개월|달|주|일)",name)):
            # 나이·순번·일 이상 기간의 의미가 경합하면 과거 무유보 판정만으로 삭제하지 않는다.
            if not re.match(r"차(?=$|[\s은는이가을를의])",original[b:]):
                raise ValueError("현행 DT 기준: 일 이상 기간 삭제는 의미 재확인 필요")
        if tag=="LC" and any(kind=="OG" for *_,kind in after_entities) and re.match(
            r"(?:에\s*(?:주소|거주|소재|위치|본사)|에서\s*(?:거주|살|태어)|\s*(?:소재|출신|지역|일대|관내))",original[b:]
        ):
            raise ValueError("현행 LC 기준: 주소·소재지·출신 문맥의 지명 유지")


def omitted_date_review(original, sid, row):
    """위치가 확인된 DT 미출력 점검에만 현행 날짜 기준의 비교 구간을 만든다."""
    reason = row.get("reason") or ""
    if not reason.startswith("[자동점검:DT 미출력]") or row.get("corrected_span"):
        return row
    target = row.get("target_span")
    anchor = locate_review(original, sid, dict(row, corrected_span=target))
    a, b = anchor["a"], anchor["b"]
    entities = spans(target)
    if len(entities) != 1 or entities[0][-1] != "DT":
        return row
    name = entities[0][-2]
    if "순번 'N일차'" in reason and re.fullmatch(r"\d+\s*일\s*차", name):
        corrected = name
    else:
        prefix = re.search(r"(?<!\w)오는\s+$", original[:a])
        suffix = re.match(r"\s*(부터만?|까지만?|중(?=$|[^\w]|에|인\b))", original[b:])
        if "태그 앞 '오는'" in reason and prefix and re.search(r"년|월|일|주|요일", name):
            a = prefix.start()
        elif suffix and f"태그 뒤 '{suffix[1].removesuffix('만')}'" in reason:
            b += suffix.end()
            if suffix[1] == "중" and (re.match(r"\s*(?:가장|최[고대저소]|하나|일부)", original[b:])
                    or re.search(r"(?:또는|혹은|내지|이나|와|과|·|,)\s*$", original[:a])):
                return dict(row, reason="날짜 한정과 비교·선택의 '중' 구별 필요")
        else:
            return row
        corrected = f"<{plain(original[a:b])}: DT>"
    return dict(row, target_span=original[a:b], corrected_span=corrected,
                review_needed=False, date_check=True)


def included_date_check(form, row, edit):
    return row.get("date_check") and edit["after"].endswith(": DT>") and any(
        tag == "DT" and lo <= edit["start"] and edit["end"] <= hi
        and "부터" in name and name.endswith(("까지", "까지만"))
        for _, _, lo, hi, name, tag in spans(form))


def refine_review(key, original, current, reviews, *, assess_completion=False, frequencies=None):
    """검수 상태를 바꾸지 않고 수정문·적용 내역·남은 보류 사유를 반환한다."""
    sid = key[2]
    original = normalize_review_tags(original)
    if plain(original) != plain(current):
        return dict(form=current,applied=[],pending=[dict(reason="기존 수정문의 본문이 원문과 다름")])
    current = normalize_review_tags(current)
    starting = current
    original_entities = {tuple(span[2:]) for span in spans(original)}
    current_entities = {tuple(span[2:]) for span in spans(starting)}
    protected_positions = [(lo, hi) for lo, hi, _, _ in original_entities ^ current_entities]
    protected = [a for a in mistag_actions(original)
                 if a["rule"] in REQUIRED_REVIEW_RULES and a["status"] in {"manual","excluded"}]
    edits, pending, applied = [], [], []
    reviews = [omitted_date_review(original, sid, row) for row in reviews]
    errors = [r for r in reviews if r.get("review_status") == "error"]
    if assess_completion and not reviews:
        pending.append(dict(reason="이 문장의 LLM 검수 결과가 없음"))
    anchors = {f"{sid}.E{i}": (lo, hi, original[a:b])
               for i, (a,b,lo,hi,*_) in enumerate(spans(original), 1)}
    if assess_completion and reviews and anchors.keys() - {row.get("entity_id") for row in reviews}:
        pending.append(dict(reason="원문 개체 일부의 LLM 판정이 없음"))
    normal_windows = set()
    for row in reviews:
        if row not in errors and (row.get("review_status") != "normal"
                or row.get("llm_review_status") != "reviewed" or row.get("review_needed") is not False):
            pending.append(dict(reason="완결된 LLM 판정이 없음", entity_id=row.get("entity_id")))
        elif row.get("review_status") == "normal" and row.get("entity_id"):
            anchor = anchors.get(row["entity_id"])
            if anchor and anchor[2] == normalize_review_tags(row.get("target_span") or ""):
                normal_windows.add(anchor)
            else:
                pending.append(dict(reason="LLM 정상 판정의 원문 위치 불일치", entity_id=row["entity_id"]))
    for review in errors:
        note = {k:review.get(k) for k in ("entity_id","target_span","corrected_span","error_lv1","error_lv2")}
        try:
            if review.get("review_needed") is not False or review.get("llm_review_status") != "reviewed":
                raise ValueError(review.get("reason") or "LLM이 확인을 요청했거나 검수 실패")
            if "[자동검증" in (review.get("reason") or ""):
                raise ValueError("자동검증 경고가 있는 수정안")
            peers = [r for r in reviews if r.get("entity_id") == review.get("entity_id")
                     and (review.get("entity_id") or r.get("target_span") == review.get("target_span"))]
            if any(r.get("review_needed") is not False or r.get("llm_review_status") != "reviewed" for r in peers):
                raise ValueError("동일 개체의 다른 판정에 검수 유보 또는 실패가 있음")
            if any((r.get("review_status"),r.get("target_span"),r.get("corrected_span")) !=
                   (review.get("review_status"),review.get("target_span"),review.get("corrected_span")) for r in peers):
                raise ValueError("동일 개체의 판정 또는 수정안 불일치")
            edit = locate_review(original,sid,review)
            if edit["before"] == edit["after"]:
                raise ValueError("오류 판정에 구체적인 수정안이 없음")
            if included_date_check(current, review, edit):
                continue
            left,right = plain_window(current,edit["start"],edit["end"])
            if current[left:right] == edit["after"]:
                check_project_rules(original,edit)
                continue
            if current[left:right] != edit["before"]:
                raise ValueError("기존 수정문이 LLM 원본 구간과 다름")
            if any(a["a"] < edit["b"] and edit["a"] < a["b"] for a in protected):
                raise ValueError("사업·역사적 사건·호칭 등 필수 의미 검수 구간")
            check_project_rules(original,edit)
            affected = {f"{sid}.E{i}" for i,(a,b,*_) in enumerate(spans(original),1)
                        if a < edit["b"] and edit["a"] < b}
            if len(affected)>1:
                agreed = {r.get("entity_id") for r in errors if r.get("review_needed") is False
                    and r.get("llm_review_status") == "reviewed"
                    and (r.get("target_span"),r.get("corrected_span")) ==
                        (review.get("target_span"),review.get("corrected_span"))}
                if not affected <= agreed:
                    raise ValueError("병합·확장의 참여 개체 판정이 모두 일치하지 않음")
            edits.append(dict(a=left,b=right,before=current[left:right],after=edit["after"],
                rule="LLM:"+(review.get("error_lv2") or review.get("error_lv1") or "unknown"),
                entity_id=review.get("entity_id"),reason=review.get("reason")))
        except ValueError as exc:
            pending.append(dict(note,reason=str(exc)))
    accepted, conflicts = select_edits(edits)
    pending.extend(conflicts)
    current = apply_events(current,accepted)
    validate_edit(2,sid,starting,current)
    applied.extend(accepted)
    # 문장 전체 승인 이력을 재생하지 않고 현재 문장에 명시적 정제 규칙만 적용한다.
    for step in (1,2,3,4):
        for attempt in range(4):
            actions = proposals(step,key,current,{}, {},frequencies or {},original)
            edits = []
            for action in actions:
                if action["status"] != "apply":
                    continue
                reason = date_boundary_reason(action["after"], action["before"])
                if reason:
                    pending.append(dict(rule=action["rule"], reason=reason))
                    continue
                lo = len(plain(current[:action["a"]]))
                hi = lo + len(plain(action["before"]))
                if re.search(r"\s전:\s*DT>\s*$", action["after"]) and re.match(r"\s*(?:구청장|시장|의원|대통령|장관)", plain(current[action["b"]:])):
                    pending.append(dict(rule=action["rule"], reason="날짜의 ‘전’과 직함 앞 ‘전’의 경계 확인"))
                    continue
                if re.search(r"\s전:\s*DT>\s*$", action["after"]) and re.match(r"\s*(?:세계|구간)", plain(current[action["b"]:])):
                    pending.append(dict(rule=action["rule"], reason="전체를 뜻하는 ‘전’과 날짜의 선후 표현 구분"))
                    continue
                if any(lo < end and start < hi for start, end in protected_positions):
                    pending.append(dict(rule=action["rule"], reason="기존 수정 구간과 정제 규칙 충돌"))
                else:
                    edits.append(action)
            selected, conflicts = select_edits(edits)
            pending.extend(conflicts)
            if not selected:
                break
            modified = apply_events(current,selected)
            validate_edit(step,sid,current,modified)
            if modified == current:
                break
            current = modified
            applied.extend(selected)
        else:
            raise ValueError("정제 규칙이 반복 적용 후에도 수렴하지 않음")
    # 두 날짜가 직접 이웃한 범위만 병합한다. 기존에 편집한 경계는 보존한다.
    date_range = re.compile(r"<[^<>]+부터:\s*DT>\s*<(?P<end>[^<>]+)까지(?:만)?:\s*DT>")
    for match in reversed(list(date_range.finditer(current))):
        if "부터" in match["end"]:
            # 뒤 태그가 이미 별도의 시작점과 종료점을 모두 가진 구간이다.
            continue
        lo = len(plain(current[:match.start()]))
        hi = lo + len(plain(match[0]))
        if any(lo < end and start < hi for start, end in protected_positions):
            pending.append(dict(reason="인접한 시작일·종료일과 기존 수정 경계의 병합 확인"))
            continue
        merged = f"<{plain(match[0])}: DT>"
        applied.append(dict(rule="B-DATE-RANGE", before=match[0], after=merged))
        current = current[:match.start()] + merged + current[match.end():]
    if assess_completion:
        confirmed_windows = normal_windows.copy()
        for row in errors:
            if any(note.get("entity_id") == row.get("entity_id") and "entity_id" in note for note in pending):
                continue
            try:
                edit = locate_review(original,sid,row)
                if included_date_check(current, row, edit):
                    continue
                left,right = plain_window(current,edit["start"],edit["end"])
                if current[left:right] != edit["after"]:
                    raise ValueError("최종 수정문과 LLM 수정안 불일치")
                for a,b,lo,hi,_,_ in spans(edit["after"]):
                    confirmed_windows.add((edit["start"]+lo, edit["start"]+hi, edit["after"][a:b]))
            except ValueError as exc:
                pending.append(dict(entity_id=row.get("entity_id"), reason=str(exc)))
        for step in (2,3,4):
            for action in proposals(step,key,current,{}, {},frequencies or {},original):
                if action["status"] == "manual":
                    lo = len(plain(current[:action["a"]]))
                    hi = lo + len(plain(action["before"]))
                    if action["rule"] == "F-MULTI" and (lo, hi, action["before"]) in confirmed_windows:
                        continue
                    pending.append(action)
    validate_edit(2,sid,starting,current)
    if assess_completion:
        reason = date_boundary_reason(current)
        if reason:
            pending.append(dict(reason=reason))
    return dict(form=current,applied=applied if current!=starting else [],pending=pending)
