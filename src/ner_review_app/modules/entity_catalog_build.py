# -*- coding: utf-8 -*-
"""선택한 원본 버전의 개체명을 배치 적재하고 빈도·위치를 함께 반영한다."""
import json

from src.config.source_versions import VISIBLE_SOURCE_VERSION
from src.ner_review_app.modules.entity_catalog import (
    ENTITY_MENTIONS_INSERT_SQL, catalog_ready, check_catalog_source,
)
from src.ner_review_app.modules.entity_refresh_jobs import CHANGES_SQL, JOB_LOCK
from src.ner_review_app.modules.postgredb import get_postgre_connect


def build_entity_catalog(source_version=VISIBLE_SOURCE_VERSION, batch_size=500, reset=False):
    check_catalog_source(source_version)
    if not isinstance(batch_size, int) or isinstance(batch_size, bool) or batch_size < 1:
        raise ValueError('배치 크기는 1 이상의 정수로 지정하세요.')
    if not catalog_ready():
        raise ValueError('버전별 스키마·키·인덱스 전환을 먼저 완료하세요.')
    job_name = 'ner_entity_mentions_full'
    source_lock = JOB_LOCK + ':' + source_version
    with get_postgre_connect() as conn:
        conn.autocommit = True
        if not conn.execute('SELECT pg_try_advisory_lock_shared(hashtext(%s)) AS locked',
                            (JOB_LOCK,)).fetchone()['locked']:
            raise ValueError('개체명 스키마 전환 중입니다.')
        source_locked = False
        try:
            source_locked = conn.execute('SELECT pg_try_advisory_lock(hashtext(%s)) AS locked',
                                         (source_lock,)).fetchone()['locked']
            if not source_locked:
                raise ValueError('선택 버전의 목록 생성 또는 재집계 작업이 진행 중입니다.')
            with conn.transaction():
                conn.execute("SET LOCAL lock_timeout='500ms'")
                conn.execute("SET LOCAL statement_timeout='120s'")
                progress = conn.execute('''SELECT last_doc_id,processed_docs,status
                    FROM public.ner_entity_build_progress WHERE data_version=%s AND job_name=%s
                    FOR UPDATE''', (source_version, job_name)).fetchone()
                if progress and progress['status'] == 'completed' and not reset:
                    print(f'{source_version}: 이미 생성 완료. 재생성은 reset=True로 지정하세요.')
                    return dict(data_version=source_version, processed_docs=progress['processed_docs'], status='completed')
                if reset or progress is None:
                    # 조회 화면의 기존 빈도·위치는 최종 반영까지 보존한다.
                    conn.execute('DELETE FROM public.ner_entity_mentions WHERE data_version=%s', (source_version,))
                    conn.execute('DELETE FROM public.ner_entity_refresh_log WHERE data_version=%s', (source_version,))
                    conn.execute('''INSERT INTO public.ner_entity_build_progress
                        (data_version,job_name,last_doc_id,processed_docs,status)
                        VALUES (%s,%s,'',0,'running')
                        ON CONFLICT (data_version,job_name) DO UPDATE SET
                            last_doc_id='',processed_docs=0,status='running',updated_at=CURRENT_TIMESTAMP''',
                                 (source_version, job_name))
                    last_doc_id, processed_docs = '', 0
                else:
                    last_doc_id = progress['last_doc_id'] or ''
                    processed_docs = progress['processed_docs'] or 0
            while True:
                batch = conn.execute('''SELECT DISTINCT doc_id FROM public.ner_documents
                    WHERE data_version=%s AND doc_id>%s ORDER BY doc_id LIMIT %s''',
                                     (source_version, last_doc_id, batch_size)).fetchall()
                doc_ids = [row['doc_id'] for row in batch]
                if not doc_ids:
                    break
                with conn.transaction():
                    # 출현 목록·반영한 검수 상태·재개 위치를 같은 스냅샷에서 저장한다.
                    conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
                    conn.execute("SET LOCAL lock_timeout='500ms'")
                    conn.execute("SET LOCAL statement_timeout='120s'")
                    conn.execute('''DELETE FROM public.ner_entity_mentions
                        WHERE data_version=%s AND doc_id=ANY(%s)''', (source_version, doc_ids))
                    conn.execute(ENTITY_MENTIONS_INSERT_SQL, (source_version, doc_ids))
                    states = conn.execute('WITH ' + CHANGES_SQL + '''
                        SELECT doc_id,jsonb_object_agg(state_key,state_value) AS state
                        FROM changes WHERE doc_id=ANY(%s) GROUP BY doc_id''',
                        (source_version, None, None, source_version, None, None, doc_ids)).fetchall()
                    state_by_doc = {row['doc_id']: row['state'] for row in states}
                    presses = conn.execute('''SELECT doc_id,MAX(publisher) AS press
                        FROM public.ner_documents WHERE data_version=%s AND doc_id=ANY(%s)
                        GROUP BY doc_id''', (source_version, doc_ids)).fetchall()
                    with conn.cursor() as cursor:
                        cursor.executemany('''INSERT INTO public.ner_entity_refresh_log
                            (data_version,doc_id,refreshed_at,source_state,source_press)
                            VALUES (%s,%s,CURRENT_TIMESTAMP,%s::jsonb,%s)
                            ON CONFLICT (data_version,doc_id) DO UPDATE SET
                                refreshed_at=EXCLUDED.refreshed_at,source_state=EXCLUDED.source_state,
                                source_press=EXCLUDED.source_press''', [
                            (source_version, row['doc_id'],
                             json.dumps(state_by_doc.get(row['doc_id'], {}), ensure_ascii=False), row['press'])
                            for row in presses
                        ])
                    next_processed = processed_docs + len(doc_ids)
                    conn.execute('''UPDATE public.ner_entity_build_progress SET last_doc_id=%s,
                        processed_docs=%s,status='running',updated_at=CURRENT_TIMESTAMP
                        WHERE data_version=%s AND job_name=%s''',
                                 (doc_ids[-1], next_processed, source_version, job_name))
                # 커밋된 위치만 다음 배치에 사용한다.
                last_doc_id, processed_docs = doc_ids[-1], next_processed
                print(f'{source_version}: {processed_docs:,}기사 / last_doc_id={last_doc_id}')
            with conn.transaction():
                conn.execute("SET LOCAL lock_timeout='500ms'")
                conn.execute("SET LOCAL statement_timeout='0'")
                # 선택 버전의 집계만 한 번에 교체하고 다른 버전과 테이블 정의는 유지한다.
                conn.execute('DELETE FROM public.ner_entity_frequency WHERE data_version=%s', (source_version,))
                conn.execute('''INSERT INTO public.ner_entity_frequency
                    (data_version,entity_name,entity_type,mention_count)
                    SELECT data_version,entity_name,entity_type,COUNT(*)
                    FROM public.ner_entity_mentions WHERE data_version=%s GROUP BY 1,2,3''', (source_version,))
                conn.execute('DELETE FROM public.ner_entity_press_frequency WHERE data_version=%s', (source_version,))
                conn.execute('''INSERT INTO public.ner_entity_press_frequency
                    (data_version,press_id,entity_name,entity_type,mention_count)
                    SELECT data_version,press_id,entity_name,entity_type,COUNT(*)
                    FROM public.ner_entity_mentions WHERE data_version=%s GROUP BY 1,2,3,4''', (source_version,))
                conn.execute('DELETE FROM public.ner_entity_location WHERE data_version=%s', (source_version,))
                conn.execute('''INSERT INTO public.ner_entity_location
                    (data_version,press_id,entity_name,entity_type,file_id,doc_id,paragraph_id,sentence_id,mention_count)
                    SELECT data_version,press_id,entity_name,entity_type,file_id,doc_id,paragraph_id,sentence_id,COUNT(*)
                    FROM public.ner_entity_mentions WHERE data_version=%s GROUP BY 1,2,3,4,5,6,7,8''', (source_version,))
                conn.execute('''UPDATE public.ner_entity_build_progress
                    SET status='completed',updated_at=CURRENT_TIMESTAMP WHERE data_version=%s AND job_name=%s''',
                             (source_version, job_name))
            print(f'{source_version}: 개체명 목록 생성 완료 ({processed_docs:,}기사)')
            return dict(data_version=source_version, processed_docs=processed_docs, status='completed')
        finally:
            if not conn.closed:
                if source_locked:
                    conn.execute('SELECT pg_advisory_unlock(hashtext(%s))', (source_lock,))
                conn.execute('SELECT pg_advisory_unlock_shared(hashtext(%s))', (JOB_LOCK,))
