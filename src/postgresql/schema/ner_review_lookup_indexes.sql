-- 검수 기사 목록 조회용 인덱스. 트랜잭션 밖에서 각각 실행.
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_ner_human_review_press_version_method_doc
    ON public.ner_human_review (press, data_version, review_method, doc_id, sentence_id);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_ner_human_review_add_press_version_doc
    ON public.ner_human_review_add (press, data_version, doc_id, sentence_id);

-- 추가 승인: 올패스 원문 존재·언론사 확인을 위한 커버링 인덱스.
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_ner_documents_allpass_key_publisher
    ON public.ner_documents (doc_id, sentence_id) INCLUDE (publisher)
    WHERE data_version='all_pass_ner_tagged_5';
