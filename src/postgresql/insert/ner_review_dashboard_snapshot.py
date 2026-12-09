# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 검수현황 스냅샷 집계 및 적재
# * 작성일: 2026-12-03
# * 설명: 동일 원천 시점의 현황·상세 집계 검증과 원자적 저장
# ***************************************************
import argparse
from src.config.source_versions import VISIBLE_SOURCE_VERSION, SOURCE_LABELS, selected_source_versions
import json
import sys
from pathlib import Path
from time import perf_counter

import pandas as pd
from psycopg.types.json import Jsonb

from src.config import get_postgre_connect
from src.ner_review_app.modules.review_statistics import collect_review_data
from src.ner_review_app.modules.dashboard_snapshot import JOB_LOCK, KEY_COLUMNS, validate_snapshot, AUTOMATIC_SCOPE_VERSION


BASE_DIR = Path(__file__).resolve().parents[3]
SCHEMA_PATH = BASE_DIR / 'src/postgresql/schema/ner_review_dashboard_snapshot.sql'

def create_table():
    with get_postgre_connect() as connection:
        connection.execute(SCHEMA_PATH.read_text(encoding='utf-8'))


def refresh_snapshot(source_version=VISIBLE_SOURCE_VERSION, *, wait=False):
    """원천에는 읽기만 수행하고 새 집계와 성공 이력을 한 트랜잭션으로 저장한다."""
    if source_version not in SOURCE_LABELS:
        raise ValueError('지원하지 않는 원본 버전입니다.')
    started = perf_counter()
    with get_postgre_connect() as connection:
        connection.autocommit = True
        source_lock = connection.execute('SELECT pg_try_advisory_lock(hashtextextended(%s,0))',
                                         (JOB_LOCK + ':' + source_version,)).fetchone()[0]
        if not source_lock:
            raise RuntimeError('선택한 데이터의 검수현황 집계가 이미 실행 중입니다.')
        if wait:
            connection.execute("SET lock_timeout='15min'")
            connection.execute('SELECT pg_advisory_lock(hashtextextended(%s,0))', (JOB_LOCK,))
            connection.execute("SET lock_timeout='0'")
            locked = True
        else:
            locked = connection.execute('SELECT pg_try_advisory_lock(hashtextextended(%s,0))', (JOB_LOCK,)).fetchone()[0]
        if not locked:
            connection.execute('SELECT pg_advisory_unlock(hashtextextended(%s,0))', (JOB_LOCK + ':' + source_version,))
            raise RuntimeError('다른 검수현황 집계가 실행 중입니다.')
        refresh_id = None
        try:
            # 이전 프로세스가 종료된 경우 세션 잠금 해제로 중단 이력 판별
            connection.execute("""UPDATE public.ner_review_dashboard_refresh_log
                SET status='failed',finished_at=clock_timestamp(),error_message='이전 집계 프로세스 중단'
                WHERE status='running'""")
            refresh_id = connection.execute("""INSERT INTO public.ner_review_dashboard_refresh_log
                (source_data_version) VALUES (%s) RETURNING refresh_id""", (source_version,)).fetchone()[0]
            with connection.transaction():
                connection.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
                connection.execute("SET LOCAL statement_timeout='240s'")
                connection.execute("SET LOCAL lock_timeout='2s'")
                connection.execute("SET LOCAL work_mem='64MB'")
                source_as_of, source_snapshot = connection.execute(
                    'SELECT clock_timestamp(),pg_current_snapshot()::text'
                ).fetchone()
                data = collect_review_data(connection, source_version)
                validate_snapshot(data)
                payload = {name: frame.to_dict(orient='records') for name, frame in data.items()}
                verification = {
                    'source_checks': True, 'detail_checks': True, 'roundtrip_checks': True,
                    'source_data_version': source_version,
                    'source_data_versions': list(selected_source_versions(source_version)),
                    'automatic_scope_version': AUTOMATIC_SCOPE_VERSION,
                    'method_scope_version': 1,
                    'row_counts': {name: len(frame) for name, frame in data.items()},
                }
                snapshot_id = connection.execute("""INSERT INTO public.ner_review_dashboard_snapshot
                    (refresh_id,source_as_of,source_snapshot,payload,verification)
                    VALUES (%s,%s,%s,%s,%s) RETURNING snapshot_id""",
                    (refresh_id, source_as_of, source_snapshot, Jsonb(payload), Jsonb(verification))).fetchone()[0]
                stored = connection.execute("""SELECT payload FROM public.ner_review_dashboard_snapshot
                    WHERE snapshot_id=%s""", (snapshot_id,)).fetchone()[0]
                restored = {name: pd.DataFrame(stored[name], columns=frame.columns) for name, frame in data.items()}
                validate_snapshot(restored)
                for name, frame in data.items():
                    keys = KEY_COLUMNS[name]
                    pd.testing.assert_frame_equal(
                        frame.sort_values(keys).reset_index(drop=True),
                        restored[name].sort_values(keys).reset_index(drop=True), check_dtype=False,
                    )
                connection.execute("""UPDATE public.ner_review_dashboard_snapshot
                    SET completed_at=clock_timestamp() WHERE snapshot_id=%s""", (snapshot_id,))
                connection.execute("""UPDATE public.ner_review_dashboard_refresh_log
                    SET status='succeeded',finished_at=clock_timestamp() WHERE refresh_id=%s""", (refresh_id,))
            return {
                'snapshot_id': snapshot_id, 'source_as_of': source_as_of.isoformat(),
                'seconds': round(perf_counter() - started, 3), **verification,
            }
        except Exception as exc:
            if refresh_id is not None:
                connection.execute("""UPDATE public.ner_review_dashboard_refresh_log
                    SET status='failed',finished_at=clock_timestamp(),error_message=%s
                    WHERE refresh_id=%s""", (str(exc), refresh_id))
            raise
        finally:
            connection.execute('SELECT pg_advisory_unlock(hashtextextended(%s,0))', (JOB_LOCK,))
            connection.execute('SELECT pg_advisory_unlock(hashtextextended(%s,0))', (JOB_LOCK + ':' + source_version,))


def main():
    parser = argparse.ArgumentParser(description='검수현황 집계테이블 생성 및 수동 집계·검증')
    parser.add_argument('--create-table', action='store_true')
    parser.add_argument('--refresh', action='store_true')
    parser.add_argument('--wait', action='store_true', help='다른 버전 집계가 끝날 때까지 대기')
    parser.add_argument('--source-version', choices=list(SOURCE_LABELS), default=VISIBLE_SOURCE_VERSION)
    args = parser.parse_args()
    if not args.create_table and not args.refresh:
        parser.error('--create-table 또는 --refresh를 지정하세요.')
    if args.create_table:
        create_table()
        if sys.stdout is not None:
            print('검수현황 집계·실행이력 테이블 생성 완료', flush=True)
    if args.refresh:
        result = refresh_snapshot(args.source_version, wait=True) if args.wait else refresh_snapshot(args.source_version)
        if sys.stdout is not None:
            print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)


if __name__ == '__main__':
    main()
