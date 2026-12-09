-- 새 환경의 버전별 개체명 테이블 정의.
-- 기존 운영 DB는 01_prepare → 02_indexes → 03_keys 순으로 전환한다.
-- 원본 관계: ner_documents(data_version, doc_id, sentence_id).
-- 검수 실행 버전은 source_versions.py로 원본 버전에 매핑해 연결한다.
-- 아래 테이블은 파생 집계이므로 원본/검수 테이블에 새 FK·삭제 연쇄는 추가하지 않는다.

CREATE TABLE IF NOT EXISTS public.ner_entity_mentions (
    data_version TEXT NOT NULL,
    press_id TEXT,
    file_id TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    paragraph_id TEXT,
    sentence_id TEXT NOT NULL,
    topic TEXT,
    form TEXT,
    final_form TEXT,
    entity_name TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    built_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);
-- 한 문장 내 같은 개체의 반복 출현은 각각 한 행으로 보존한다.

CREATE TABLE IF NOT EXISTS public.ner_entity_frequency (
    data_version TEXT NOT NULL,
    entity_name TEXT,
    entity_type TEXT,
    mention_count BIGINT
);

CREATE TABLE IF NOT EXISTS public.ner_entity_press_frequency (
    data_version TEXT NOT NULL,
    press_id TEXT,
    entity_name TEXT,
    entity_type TEXT,
    mention_count BIGINT
);

CREATE TABLE IF NOT EXISTS public.ner_entity_location (
    data_version TEXT NOT NULL,
    press_id TEXT,
    entity_name TEXT,
    entity_type TEXT,
    file_id TEXT,
    doc_id TEXT,
    paragraph_id TEXT,
    sentence_id TEXT,
    mention_count BIGINT
);

CREATE TABLE IF NOT EXISTS public.ner_entity_build_progress (
    data_version TEXT NOT NULL,
    job_name TEXT NOT NULL,
    last_doc_id TEXT,
    processed_docs BIGINT DEFAULT 0,
    status TEXT,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (data_version, job_name)
);

CREATE TABLE IF NOT EXISTS public.ner_entity_refresh_log (
    data_version TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    refreshed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    source_state JSONB,
    source_press TEXT,
    PRIMARY KEY (data_version, doc_id)
);

-- 빈도 고유키와 조회 인덱스는 02_indexes.sql로 준비한다.
