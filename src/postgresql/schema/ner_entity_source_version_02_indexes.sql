-- 2단계 준비: 트랜잭션 밖에서 동시 인덱스를 만든다.
-- 기존 키/인덱스는 유지한다. 동일 이름의 무효 인덱스가 있으면 원인 확인 후 재준비한다.
-- psql -X -v ON_ERROR_STOP=1 -f <이 파일>
SET lock_timeout = '500ms';
SET statement_timeout = '0';
SET max_parallel_maintenance_workers = 0;
SET maintenance_work_mem = '128MB';

CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS idx_entity_frequency_name_type_source
    ON public.ner_entity_frequency (data_version, entity_name, entity_type);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_entity_frequency_count_source
    ON public.ner_entity_frequency (data_version, mention_count DESC, entity_name DESC, entity_type DESC);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS idx_entity_press_frequency_key_source
    ON public.ner_entity_press_frequency (data_version, press_id, entity_name, entity_type);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_entity_press_frequency_count_source
    ON public.ner_entity_press_frequency (data_version, press_id, mention_count DESC, entity_name DESC, entity_type DESC);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_entity_location_press_entity_source
    ON public.ner_entity_location (data_version, press_id, entity_name, entity_type, doc_id, sentence_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_entity_location_entity_source
    ON public.ner_entity_location (data_version, entity_name, entity_type, doc_id, sentence_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_entity_location_doc_source
    ON public.ner_entity_location (data_version, doc_id);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_entity_mentions_doc_source
    ON public.ner_entity_mentions (data_version, doc_id, sentence_id);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS idx_entity_build_progress_source
    ON public.ner_entity_build_progress (data_version, job_name);
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS idx_entity_refresh_log_source
    ON public.ner_entity_refresh_log (data_version, doc_id);

RESET lock_timeout;
RESET statement_timeout;
RESET max_parallel_maintenance_workers;
RESET maintenance_work_mem;
