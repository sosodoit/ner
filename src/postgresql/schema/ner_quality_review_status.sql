-- 별도 승인 후 1회 실행. 잠금을 즉시 얻지 못하면 전체 취소.
BEGIN;
SET LOCAL lock_timeout = '250ms';
SET LOCAL statement_timeout = '2s';
LOCK TABLE public.ner_human_review, public.ner_human_review_add IN ACCESS EXCLUSIVE MODE NOWAIT;
ALTER TABLE public.ner_human_review
    ADD COLUMN quality_review_status text,
    ADD CONSTRAINT ck_human_quality_status CHECK
        (quality_review_status IN ('수정필요','판단보류','확인완료')) NOT VALID;
ALTER TABLE public.ner_human_review_add
    ADD COLUMN quality_review_status text,
    ADD CONSTRAINT ck_add_quality_status CHECK
        (quality_review_status IN ('수정필요','판단보류','확인완료')) NOT VALID;
COMMIT;
