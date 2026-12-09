-- 원본 버전별 기사 처리 상태. 검수 결과와 사유는 기존 테이블에서 연결한다.
CREATE TABLE IF NOT EXISTS public.ner_article_status (
    data_version TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    publisher TEXT,
    added_at TIMESTAMPTZ,
    rule_status TEXT NOT NULL DEFAULT '대기',
    decision_status TEXT NOT NULL DEFAULT '대기',
    response_status TEXT NOT NULL DEFAULT '대기',
    last_error TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (data_version, doc_id),
    CHECK (rule_status IN ('대기','진행중','완료','실패','대상아님')),
    CHECK (decision_status IN ('대기','진행중','완료','실패','대상아님')),
    CHECK (response_status IN ('대기','진행중','완료','실패','대상아님'))
);
