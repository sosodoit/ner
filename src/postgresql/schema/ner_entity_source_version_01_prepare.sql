-- 1단계: 운영 중인 올패스 코드와 호환되는 원본 버전 컬럼 추가.
-- 적용 전 사용자 확인 필요. 이 파일은 한 번만 실행한다.
-- 기존 데이터는 PostgreSQL의 상수 기본값으로 올패스 버전을 부여한다.
-- 기존 INSERT가 버전을 생략해도 동작하도록 기본값을 전환 기간에 유지한다.
-- 기존 기본키/고유 인덱스는 유지하므로 이 단계에서 리뷰데이터를 적재하지 않는다.
--
-- 다음 단계의 전제:
-- 1. 모든 조회/갱신/삭제/집계와 검수 결과 연결에 원본 버전 조건 반영.
-- 2. 버전별 인덱스를 준비한 뒤 기본키/고유키와 ON CONFLICT를 함께 전환.
-- 3. 버전별 적재/재개/초기화와 재집계 잠금, 캐시/화면 상태 분리.
-- 4. 기존 실행 커널을 종료하고 새 코드로 재시작한 뒤 리뷰데이터 적재.
-- 구버전 run_ner_table.ipynb의 DROP/CREATE 및 TRUNCATE 경로는 실행하지 않는다.
-- 구버전 기사 재집계 코드는 이 단계에서 기존 키로 계속 동작한다.

BEGIN;

-- 잠금을 오래 기다려 운영 쿼리를 대기시키지 않도록 즉시 중단한다.
SET LOCAL lock_timeout = '500ms';
SET LOCAL statement_timeout = '5s';

DO $$
BEGIN
    -- 기존 언론사별 재집계 작업과 같은 잠금 키.
    IF NOT pg_try_advisory_xact_lock(hashtext('ner_entity_catalog_refresh_job')) THEN
        RAISE EXCEPTION '개체명 재집계 작업이 실행 중입니다. 작업 종료 후 적용하세요.'
            USING ERRCODE = '55P03';
    END IF;
END
$$;

-- 사용 중인 테이블이 하나라도 있으면 변경하지 않고 전체 트랜잭션을 취소한다.
-- 상수 DEFAULT를 사용하는 메타데이터 변경이며 전체 행 UPDATE는 하지 않는다.
LOCK TABLE
    public.ner_entity_build_progress,
    public.ner_entity_frequency,
    public.ner_entity_location,
    public.ner_entity_mentions,
    public.ner_entity_press_frequency,
    public.ner_entity_refresh_log
IN ACCESS EXCLUSIVE MODE NOWAIT;

ALTER TABLE public.ner_entity_build_progress
    ADD COLUMN data_version TEXT NOT NULL DEFAULT 'all_pass_ner_tagged_5';

ALTER TABLE public.ner_entity_frequency
    ADD COLUMN data_version TEXT NOT NULL DEFAULT 'all_pass_ner_tagged_5';

ALTER TABLE public.ner_entity_location
    ADD COLUMN data_version TEXT NOT NULL DEFAULT 'all_pass_ner_tagged_5';

ALTER TABLE public.ner_entity_mentions
    ADD COLUMN data_version TEXT NOT NULL DEFAULT 'all_pass_ner_tagged_5';

ALTER TABLE public.ner_entity_press_frequency
    ADD COLUMN data_version TEXT NOT NULL DEFAULT 'all_pass_ner_tagged_5';

ALTER TABLE public.ner_entity_refresh_log
    ADD COLUMN data_version TEXT NOT NULL DEFAULT 'all_pass_ner_tagged_5';

-- 기본값은 모든 실행 경로가 data_version을 명시하도록 전환한 뒤 제거한다.
-- 빈도/위치/진행상황/갱신이력 및 기존 키와 인덱스는 그대로 보존한다.
COMMIT;
