-- 검수현황 집계 실행 이력과 검증 완료 스냅샷
CREATE TABLE IF NOT EXISTS public.ner_review_dashboard_refresh_log (
    refresh_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    started_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    finished_at TIMESTAMPTZ,
    status TEXT NOT NULL DEFAULT 'running',
    error_message TEXT,
    source_data_version TEXT,
    CONSTRAINT ck_dashboard_refresh_status CHECK (status IN ('running', 'succeeded', 'failed')),
    CONSTRAINT ck_dashboard_refresh_finished CHECK (
        (status = 'running' AND finished_at IS NULL)
        OR (status <> 'running' AND finished_at IS NOT NULL AND finished_at >= started_at)
    ),
    CONSTRAINT ck_dashboard_refresh_error CHECK (
        (status = 'failed' AND error_message IS NOT NULL)
        OR (status <> 'failed' AND error_message IS NULL)
    )
);

CREATE TABLE IF NOT EXISTS public.ner_review_dashboard_snapshot (
    snapshot_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    refresh_id BIGINT NOT NULL UNIQUE
        REFERENCES public.ner_review_dashboard_refresh_log (refresh_id),
    schema_version INTEGER NOT NULL DEFAULT 1 CHECK (schema_version = 1),
    source_as_of TIMESTAMPTZ NOT NULL,
    source_snapshot TEXT NOT NULL,
    completed_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    payload JSONB NOT NULL,
    verification JSONB NOT NULL,
    CONSTRAINT ck_dashboard_snapshot_time CHECK (completed_at >= source_as_of),
    CONSTRAINT ck_dashboard_snapshot_payload CHECK (
        jsonb_typeof(payload) = 'object'
        AND payload ?& ARRAY['summary', 'methods', 'assignments', 'sample_summary',
                             'dashboard_summary', 'method_details']
        AND jsonb_typeof(payload->'summary') = 'array'
        AND jsonb_typeof(payload->'methods') = 'array'
        AND jsonb_typeof(payload->'assignments') = 'array'
        AND jsonb_typeof(payload->'sample_summary') = 'array'
        AND jsonb_typeof(payload->'dashboard_summary') = 'array'
        AND jsonb_typeof(payload->'method_details') = 'array'
    ),
    CONSTRAINT ck_dashboard_snapshot_verified CHECK (
        jsonb_typeof(verification) = 'object'
        AND verification @> '{"source_checks": true, "detail_checks": true, "roundtrip_checks": true}'::jsonb
    )
);

COMMENT ON TABLE public.ner_review_dashboard_snapshot IS
    '동일 원천 스냅샷에서 집계·교차 검증·저장 후 재조회 검증을 통과한 검수현황. 화면 미연결.';
COMMENT ON COLUMN public.ner_review_dashboard_snapshot.source_as_of IS
    '원천 조회 스냅샷을 획득한 기준시각. 집계 완료시각과 구분.';
COMMENT ON COLUMN public.ner_review_dashboard_snapshot.source_snapshot IS
    '집계에 사용한 PostgreSQL MVCC 스냅샷 식별자. 과거 원천 데이터 복원 기능은 아님.';

-- 기존 실행 이력과 호환하는 버전별 진행 상태
ALTER TABLE public.ner_review_dashboard_refresh_log
    ADD COLUMN IF NOT EXISTS source_data_version TEXT;
UPDATE public.ner_review_dashboard_refresh_log l
SET source_data_version=s.verification->>'source_data_version'
FROM public.ner_review_dashboard_snapshot s
WHERE s.refresh_id=l.refresh_id AND l.source_data_version IS NULL;
