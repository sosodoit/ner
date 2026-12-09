# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 문장 검수 동시 수정 보호
# * 작성일: 2026-12-02
# * 설명: 원본·두 검수 테이블의 버전을 함께 검사하고 실제 수정자 기록
# ***************************************************
import json
from src.config.source_versions import VISIBLE_SOURCE_VERSION, source_version, source_version_sql
from src.ner_review_app.modules.postgredb import get_postgre_connect
from src.ner_review_app.modules.reviewer_auth import is_review_admin, REVIEW_ADMINS
from src.ner_review_app.modules.review_rows import invalidate_review_rows
from src.ner_review_app.modules.review_statistics import load_review_data, load_method_data
from src.ner_review_app.modules.source_access import require_review_write


def snapshot_expression(press, doc_id, sentence_id, source_sql=None):
    """호출부의 고정 SQL 컬럼명을 받아 현재 문장의 버전 객체를 구성한다."""
    source_sql = source_sql or repr(VISIBLE_SOURCE_VERSION)
    parts = []
    for name, table, publisher in [('documents','ner_documents','publisher'),
                                   ('human','ner_human_review','press'),('add','ner_human_review_add','press')]:
        parts.append(f"'{name}', (SELECT COALESCE(jsonb_object_agg(t.data_version::text,t.xmin::text),'{{}}'::jsonb)"
                     f' FROM public.{table} t WHERE t.{publisher}={press} AND t.doc_id={doc_id}'
                     f' AND t.sentence_id={sentence_id} AND {source_version_sql("t.data_version")}={source_sql})')
    return 'jsonb_build_object(' + ','.join(parts) + ')'


def lock_and_check(conn, row, storage):
    conn.execute("SET LOCAL lock_timeout='2s'")
    source = source_version(row['data_version'])
    if row.get('source_data_version') not in (None, source):
        raise ValueError('원본 버전과 검수 실행 버전이 일치하지 않습니다.')
    identity = [row['press'],row['doc_id'],row['sentence_id'],source]
    conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',(json.dumps(identity,ensure_ascii=False),))
    current = {}
    for name,table,publisher,lock in [('documents','ner_documents','publisher','SHARE'),
            ('human','ner_human_review','press','UPDATE'),('add','ner_human_review_add','press','UPDATE')]:
        quality = 'NULL::text' if name=='documents' else 'quality_review_status'
        rows = conn.execute(f'''SELECT data_version,xmin::text AS row_version,{quality} AS quality_state FROM public.{table}
            WHERE {publisher}=%s AND doc_id=%s AND sentence_id=%s
              AND {source_version_sql('data_version')}=%s ORDER BY data_version FOR {lock}''',identity).fetchall()
        if any(r['quality_state'] in ('수정필요','판단보류') for r in rows):
            raise ValueError('품질검증 대기 문장입니다. 자동검수의 품질검증에서 확인해주세요.')
        current[name] = {str(r['data_version']):r['row_version'] for r in rows}
    expected = row.get('review_snapshot')
    if expected is not None and expected != current:
        raise ValueError('다른 작업자가 원본 또는 검수 결과를 변경했습니다. 입력은 보존되며 최신 내용 확인 후 다시 저장해야 합니다.')
    if expected is None and row.get('row_version') is not None:
        if current[storage].get(str(row['data_version'])) != row['row_version']:
            raise ValueError('다른 작업에서 이 문장이 변경되었습니다. 최신 내용을 확인하세요.')
    return current


def advance_snapshot(row, snapshot, storage, version):
    snapshot = {name:dict(values) for name,values in snapshot.items()}
    snapshot[storage][str(row['data_version'])] = version
    row['review_snapshot'] = snapshot
    row['row_version'] = version


def invalidate_sentence(row, reviewer):
    for owner in {row.get('assignee'),reviewer,*REVIEW_ADMINS}:
        invalidate_review_rows(row['press'],owner,[row['doc_id']], source_version=source_version(row['data_version']))
    load_review_data.clear()
    load_method_data.clear()


def save_human_review(row, form, status, reviewer, *, operation='휴먼검수 수정', required_method=None, assigned_only=False):
    require_review_write(row['data_version'], reviewer)
    if not reviewer or not isinstance(form,str) or status not in ('완료','미완료'):
        raise ValueError('담당자와 수정문, 검수 상태를 확인하세요.')
    with get_postgre_connect() as conn:
        snapshot = lock_and_check(conn,row,'human')
        version = snapshot['human'].get(str(row['data_version']))
        source = conn.execute('''SELECT 1 FROM public.ner_documents WHERE publisher=%s AND doc_id=%s
            AND sentence_id=%s AND form=%s AND data_version=%s LIMIT 1''',(row['press'],row['doc_id'],row['sentence_id'],row['original_form'],source_version(row['data_version']))).fetchone()
        if not source:
            raise ValueError('현재 원문과 일치하지 않아 저장할 수 없습니다. 최신 내용을 확인하세요.')
        history = json.dumps({'작업':operation,'작업자':reviewer,'검수문':form,'이후상태':status},ensure_ascii=False)
        saved = conn.execute('''UPDATE public.ner_human_review h
            SET modified_form=%s,review_status=%s,is_modified=(%s IS DISTINCT FROM COALESCE(original_form,'')),
                updated_at=CASE WHEN %s='완료' THEN CURRENT_TIMESTAMP ELSE NULL END,
                change_log=COALESCE(change_log,'[]'::jsonb)||jsonb_build_array(
                    %s::jsonb||jsonb_build_object('시각',now(),'이전값',to_jsonb(h)-'change_log'))
            WHERE data_version=%s AND press=%s AND doc_id=%s AND sentence_id=%s AND xmin::text=%s
              AND (%s OR assignee=%s) AND (%s::text IS NULL OR review_method=%s)
            RETURNING xmin::text AS row_version
        ''',(form,status,form,status,history,row['data_version'],row['press'],row['doc_id'],row['sentence_id'],
             version,not assigned_only and is_review_admin(reviewer),reviewer,required_method,required_method)).fetchone()
        if saved is None:
            raise ValueError('담당자가 변경되었거나 저장 권한이 없습니다. 최신 내용을 확인하세요.')
    advance_snapshot(row,snapshot,'human',saved['row_version'])
    invalidate_sentence(row,reviewer)
    return saved['row_version']
