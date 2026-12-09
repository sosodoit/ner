-- 공통 코드 반영과 함께 수행하는 최종 키 전환.
-- 02_indexes 완료 후 적용. 개체명 생성/재집계만 중지하고, 검수 저장은 계속 허용한다.
-- 구버전 커널/개체명 작업이 남아 있는 동안에는 적용하지 않는다.
-- psql -X -v ON_ERROR_STOP=1 -f <이 파일>
BEGIN;
SET LOCAL lock_timeout = '500ms';
SET LOCAL statement_timeout = '5s';

DO $$
BEGIN
    IF NOT pg_try_advisory_xact_lock(hashtext('ner_entity_catalog_refresh_job')) THEN
        RAISE EXCEPTION '개체명 생성/재집계 작업 종료 후 전환하세요.' USING ERRCODE='55P03';
    END IF;
    IF (SELECT count(*) FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND i.indisvalid AND i.indisready AND c.relname IN (
            'idx_entity_frequency_name_type_source','idx_entity_frequency_count_source',
            'idx_entity_press_frequency_key_source','idx_entity_press_frequency_count_source',
            'idx_entity_location_press_entity_source','idx_entity_location_entity_source',
            'idx_entity_location_doc_source','idx_entity_mentions_doc_source',
            'idx_entity_build_progress_source','idx_entity_refresh_log_source')) <> 10 THEN
        RAISE EXCEPTION '02_indexes의 버전별 인덱스 준비를 먼저 완료하세요.';
    END IF;
END
$$;

LOCK TABLE public.ner_entity_build_progress, public.ner_entity_frequency,
    public.ner_entity_location, public.ner_entity_mentions,
    public.ner_entity_press_frequency, public.ner_entity_refresh_log
IN ACCESS EXCLUSIVE MODE NOWAIT;

ALTER TABLE public.ner_entity_build_progress DROP CONSTRAINT ner_entity_build_progress_pkey;
ALTER TABLE public.ner_entity_build_progress ADD CONSTRAINT ner_entity_build_progress_pkey
    PRIMARY KEY USING INDEX idx_entity_build_progress_source;
ALTER TABLE public.ner_entity_refresh_log DROP CONSTRAINT ner_entity_refresh_log_pkey;
ALTER TABLE public.ner_entity_refresh_log ADD CONSTRAINT ner_entity_refresh_log_pkey
    PRIMARY KEY USING INDEX idx_entity_refresh_log_source;

-- 기존 고유키는 다른 버전의 같은 개체를 저장할 수 없으므로 제거한다.
DROP INDEX public.idx_entity_frequency_name_type;
DROP INDEX public.idx_entity_press_frequency_key;

-- 이후의 모든 쓰기는 원본 버전을 명시한다. 버전 누락 시 오류로 중단한다.
ALTER TABLE public.ner_entity_mentions ALTER COLUMN data_version DROP DEFAULT;
ALTER TABLE public.ner_entity_frequency ALTER COLUMN data_version DROP DEFAULT;
ALTER TABLE public.ner_entity_press_frequency ALTER COLUMN data_version DROP DEFAULT;
ALTER TABLE public.ner_entity_location ALTER COLUMN data_version DROP DEFAULT;
ALTER TABLE public.ner_entity_build_progress ALTER COLUMN data_version DROP DEFAULT;
ALTER TABLE public.ner_entity_refresh_log ALTER COLUMN data_version DROP DEFAULT;

COMMIT;
