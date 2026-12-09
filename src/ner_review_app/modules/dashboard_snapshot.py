# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 검수현황 스냅샷 조회 및 검증
# * 작성일: 2026-12-03
# * 설명: 검증 완료된 동일 시점의 집계 조회와 정합성 검사
# ***************************************************
from numbers import Integral
from src.config.source_versions import VISIBLE_SOURCE_VERSION, selected_source_versions
import json
from src.ner_review_app.modules.source_access import require_source_access
from pathlib import Path
import subprocess
import sys
from threading import Lock

import pandas as pd
import streamlit as st

from src.config import get_postgre_connect


JOB_LOCK = 'ner_review_dashboard_snapshot_refresh'
AUTOMATIC_SCOPE_VERSION = 1
SNAPSHOT_SCOPE_SQL = """AND (%s OR s.verification->'source_data_versions'=%s::jsonb)"""


class DashboardSnapshotMissing(ValueError):
    """선택 범위의 최초 집계가 아직 저장되지 않음."""


def snapshot_scope_params(source):
    return (source == VISIBLE_SOURCE_VERSION, json.dumps(list(selected_source_versions(source))))
LATEST_REFRESH_STATUS_SQL = f"""(
    SELECT CASE WHEN status='running' AND pg_try_advisory_xact_lock(hashtextextended('{JOB_LOCK}:' || source_data_version,0))
                THEN 'failed' ELSE status END
    FROM public.ner_review_dashboard_refresh_log WHERE source_data_version=%s ORDER BY refresh_id DESC LIMIT 1
)"""


@st.cache_resource
def _refresh_process():
    return Lock(), {}


def dashboard_refresh_pending(source_version=VISIBLE_SOURCE_VERSION):
    lock, state = _refresh_process()
    with lock:
        process = state.get(source_version)
        return process is not None and process.poll() is None


def request_dashboard_refresh(source_version=VISIBLE_SOURCE_VERSION):
    """같은 앱의 중복 요청과 DB 집계 잠금을 확인한 뒤 창 없이 별도 프로세스를 시작한다."""
    require_source_access(source_version)
    lock, state = _refresh_process()
    with lock:
        process = state.get(source_version)
        if process is not None and process.poll() is None:
            return False
        with get_postgre_connect() as connection:
            connection.execute('SET TRANSACTION READ ONLY')
            connection.execute("SET LOCAL statement_timeout='3s'")
            acquired = connection.execute(
                'SELECT pg_try_advisory_lock(hashtextextended(%s,0))', (JOB_LOCK + ':' + source_version,)
            ).fetchone()[0]
            # 연결 종료 시 임시로 획득한 세션 잠금 해제. 최종 실행 잠금은 집계 프로세스가 획득.
            if not acquired:
                return False
        executable = Path(sys.executable)
        if sys.platform == 'win32':
            executable = executable.with_name('pythonw.exe')
        if not executable.is_file():
            raise FileNotFoundError('백그라운드 집계용 Python 실행 파일이 없습니다.')
        state[source_version] = subprocess.Popen(
            [str(executable), '-X', 'utf8', '-m', 'src.postgresql.insert.ner_review_dashboard_snapshot', '--wait', '--refresh', '--source-version', source_version],
            cwd=Path(__file__).resolve().parents[3], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    return True


def load_dashboard_refresh_state(source_version=VISIBLE_SOURCE_VERSION):
    """화면이 열려 있는 동안 최신 집계번호와 실행 상태만 가볍게 확인한다."""
    require_source_access(source_version)
    with get_postgre_connect() as connection:
        connection.execute('SET TRANSACTION READ ONLY')
        connection.execute("SET LOCAL statement_timeout='3s'")
        row = connection.execute(f"""SELECT
            (SELECT s.snapshot_id FROM public.ner_review_dashboard_snapshot s
             JOIN public.ner_review_dashboard_refresh_log l USING(refresh_id)
             WHERE s.schema_version=1 AND l.status='succeeded'
              AND s.verification->>'source_data_version'=%s {SNAPSHOT_SCOPE_SQL}
              ORDER BY s.snapshot_id DESC LIMIT 1),
            {LATEST_REFRESH_STATUS_SQL}
        """, (source_version, *snapshot_scope_params(source_version), source_version)).fetchone()
    return {'snapshot_id': row[0], 'status': row[1]}


KEY_COLUMNS = {
    'summary': ['press'], 'methods': ['press', 'review_method'],
    'assignments': ['press', 'assignee', 'review_method'],
    'sample_summary': ['press'], 'dashboard_summary': ['press'],
    'method_details': ['press', 'review_method'],
}

SUMMARY_COLUMNS = ['press', 'original_count', 'target_count', 'completed_count', 'rule_count',
                   'rule_error_count', 'rule_normal_count', 'batch_count', 'martial_count', 'incomplete_count']
METHOD_COLUMNS = ['press', 'review_method', 'rule_count', 'rule_error_count', 'rule_normal_count',
                  'assigned_count', 'target_count', 'completed_count', 'error_sentences']
DATA_COLUMNS = {
    'summary': SUMMARY_COLUMNS,
    'dashboard_summary': SUMMARY_COLUMNS + ['automatic_count', 'automatic_pending_count',
                                           'automatic_pending_sentences', 'human_target_count'],
    'methods': METHOD_COLUMNS,
    'method_details': METHOD_COLUMNS + ['assigned_sentences', 'target_sentences', 'completed_sentences', 'rule_sentences'],
    'assignments': ['press', 'assignee', 'review_method', 'article_count'],
    'sample_summary': ['press', 'original_count', 'target_count', 'completed_count', 'sample_count',
                       'postprocessed_count', 'postprocess_incomplete_count', 'unregistered_result_count',
                       'automatic_count', 'automatic_pending_count', 'automatic_pending_sentences',
                       'human_target_count', 'display_target_count', 'display_completed_count'],
}
AUTOMATIC_COMPLETED_COLUMNS = ['automatic_completed_count', 'automatic_completed_sentences']
DASHBOARD_SENTENCE_COLUMNS = [
    'original_sentences', 'automatic_sentences', 'target_sentences', 'completed_sentences',
    'original_review_completed_count', 'original_review_incomplete_count',
    'original_review_completed_sentences', 'original_review_incomplete_sentences',
]


@st.cache_data(ttl=15, max_entries=32, show_spinner=False)
def _load_dashboard_snapshot(source_version):
    """정상 완료된 한 스냅샷의 모든 표를 함께 조회한다. 원천 집계는 실행하지 않는다."""
    with get_postgre_connect() as connection:
        connection.execute('SET TRANSACTION READ ONLY')
        connection.execute("SET LOCAL statement_timeout='3s'")
        present = connection.execute('''SELECT EXISTS (
            SELECT 1 FROM unnest(%s::text[]) AS v(version)
            WHERE (SELECT d.doc_id FROM public.ner_documents d
                   WHERE d.data_version=v.version
                   ORDER BY d.doc_id,d.sentence_id LIMIT 1) IS NOT NULL)
        ''', (list(selected_source_versions(source_version)),)).fetchone()[0]
        if not present:
            return {'empty': True}
        row = connection.execute(f"""SELECT s.snapshot_id,s.source_as_of,s.completed_at,s.payload,s.verification,
                {LATEST_REFRESH_STATUS_SQL}
            FROM public.ner_review_dashboard_snapshot s
            JOIN public.ner_review_dashboard_refresh_log l USING(refresh_id)
            WHERE s.schema_version=1 AND l.status='succeeded'
              AND s.verification->>'source_data_version'=%s
              {SNAPSHOT_SCOPE_SQL}
            ORDER BY s.snapshot_id DESC LIMIT 1""", (source_version, source_version, *snapshot_scope_params(source_version))).fetchone()
    if row is None:
        raise DashboardSnapshotMissing('선택한 데이터 범위의 초기 집계가 아직 없습니다.')
    snapshot_id, source_as_of, completed_at, payload, verification, refresh_status = row
    if not all(verification.get(key) is True for key in ('source_checks', 'detail_checks', 'roundtrip_checks')):
        raise ValueError('정합성 검증이 완료되지 않은 집계입니다.')
    if set(payload) != set(DATA_COLUMNS):
        raise ValueError('저장된 집계의 데이터 구성이 올바르지 않습니다.')
    data_columns = dict(DATA_COLUMNS)
    if any('automatic_completed_count' in record for record in payload['dashboard_summary']):
        for name in ('dashboard_summary', 'sample_summary'):
            data_columns[name] = [*data_columns[name], *AUTOMATIC_COMPLETED_COLUMNS]
    if any('original_sentences' in record for record in payload['dashboard_summary']):
        data_columns['dashboard_summary'] = [*data_columns['dashboard_summary'], *DASHBOARD_SENTENCE_COLUMNS]
    for name, columns in data_columns.items():
        if not isinstance(payload[name], list) or any(set(record) != set(columns) for record in payload[name]):
            raise ValueError(f'{name}: 저장된 집계 컬럼이 올바르지 않습니다.')
    data = {name: pd.DataFrame(payload[name], columns=columns) for name, columns in data_columns.items()}
    if verification.get('row_counts') != {name: len(frame) for name, frame in data.items()}:
        raise ValueError('저장된 집계의 행 수가 검증 기록과 다릅니다.')
    validate_snapshot(data)
    if verification.get('automatic_scope_version') == AUTOMATIC_SCOPE_VERSION:
        validate_automatic_counts(data['dashboard_summary'])
    data['snapshot'] = {
        'snapshot_id': snapshot_id, 'source_as_of': source_as_of,
        'completed_at': completed_at, 'refresh_status': refresh_status,
        'source_data_version': source_version,
    }
    return data


def load_dashboard_snapshot(source_version=VISIBLE_SOURCE_VERSION):
    require_source_access(source_version)
    return _load_dashboard_snapshot(source_version)


load_dashboard_snapshot.clear = _load_dashboard_snapshot.clear


def validate_automatic_counts(frame):
    if not (
        (frame.automatic_count == frame.automatic_completed_count + frame.automatic_pending_count)
        & (frame.automatic_sentences == frame.automatic_completed_sentences + frame.automatic_pending_sentences)
    ).all():
        raise ValueError('자동검수 대상과 완료·미완료 기사·문장 합계가 일치하지 않습니다.')


def validate_snapshot(data):
    """집계 키·비음수 정수·기사 분할·요약과 상세의 일치를 저장 전후에 검사한다."""
    if set(data) != set(KEY_COLUMNS):
        raise ValueError('저장 대상 현황 데이터셋이 올바르지 않습니다.')
    for name, keys in KEY_COLUMNS.items():
        frame = data[name]
        if not set(keys).issubset(frame.columns) or frame.columns.duplicated().any():
            raise ValueError(f'{name}: 집계 키 또는 컬럼이 올바르지 않습니다.')
        if frame[keys].isna().any().any() or frame.duplicated(keys).any():
            raise ValueError(f'{name}: 집계 키 누락 또는 중복입니다.')
        for key in keys:
            if not frame[key].map(lambda value: isinstance(value, str) and bool(value.strip())).all():
                raise ValueError(f'{name}: 집계 키 값이 올바르지 않습니다.')
        for column in frame.columns.difference(keys):
            if not frame[column].map(
                lambda value: isinstance(value, Integral) and not isinstance(value, bool) and value >= 0
            ).all():
                raise ValueError(f'{name}.{column}: 음수·누락 또는 정수가 아닌 집계값입니다.')

    if data['summary'].empty or data['dashboard_summary'].empty:
        raise ValueError('원본 기사 현황이 비어 있어 집계를 공개할 수 없습니다.')
    for name in ('summary', 'dashboard_summary'):
        frame = data[name]
        if not (
            (frame.completed_count + frame.incomplete_count == frame.target_count)
            & (frame.completed_count <= frame.target_count)
            & (frame.target_count <= frame.original_count)
            & (frame.rule_error_count + frame.rule_normal_count == frame.rule_count)
        ).all():
            raise ValueError(f'{name}: 원본·대상·완료·판정 합계가 일치하지 않습니다.')

    sample = data['sample_summary'].set_index('press').sort_index()
    if not (
        (sample.original_count == sample.target_count + sample.sample_count)
        & (sample.sample_count == sample.postprocessed_count
           + sample.postprocess_incomplete_count + sample.unregistered_result_count)
        & (sample.completed_count <= sample.target_count)
    ).all():
        raise ValueError('원본·검수대상·샘플 및 후처리 분할이 일치하지 않습니다.')
    summary = data['summary'].set_index('press').sort_index()
    dashboard = data['dashboard_summary'].set_index('press').sort_index()
    pd.testing.assert_frame_equal(
        summary[['original_count', 'target_count', 'completed_count']],
        sample[['original_count', 'target_count', 'completed_count']], check_dtype=False,
    )
    for display, source in (
        ('original_count', 'original_count'), ('target_count', 'display_target_count'),
        ('completed_count', 'display_completed_count'), ('automatic_count', 'automatic_count'),
        ('automatic_pending_count', 'automatic_pending_count'),
        ('automatic_pending_sentences', 'automatic_pending_sentences'),
        ('human_target_count', 'human_target_count'),
    ):
        pd.testing.assert_series_equal(dashboard[display], sample[source], check_names=False, check_dtype=False)
    if set(AUTOMATIC_COMPLETED_COLUMNS) & (set(dashboard.columns) | set(sample.columns)):
        for column in AUTOMATIC_COMPLETED_COLUMNS:
            pd.testing.assert_series_equal(dashboard[column], sample[column], check_dtype=False)
        if ((dashboard.automatic_completed_count > dashboard.automatic_count)
                | (dashboard.automatic_completed_sentences < dashboard.automatic_completed_count)).any():
            raise ValueError('자동수정 완료 기사·문장 건수가 올바르지 않습니다.')
    if set(DASHBOARD_SENTENCE_COLUMNS) & set(dashboard.columns):
        if not set(DASHBOARD_SENTENCE_COLUMNS).issubset(dashboard.columns) or not (
            (dashboard.original_count <= dashboard.original_sentences)
            & (dashboard.completed_sentences <= dashboard.target_sentences)
            & (dashboard.completed_count <= dashboard.completed_sentences)
            & (dashboard.incomplete_count <= dashboard.target_sentences - dashboard.completed_sentences)
            & (dashboard.automatic_count <= dashboard.automatic_sentences)
            & (dashboard.original_review_completed_count + dashboard.original_review_incomplete_count <= dashboard.original_count)
            & (dashboard.original_review_completed_sentences + dashboard.original_review_incomplete_sentences <= dashboard.original_sentences)
            & (dashboard.original_review_completed_count <= dashboard.original_review_completed_sentences)
            & (dashboard.original_review_incomplete_count <= dashboard.original_review_incomplete_sentences)
        ).all():
            raise ValueError('검수현황과 원본 처리 현황의 문장·기사 건수가 올바르지 않습니다.')
    fixed = ['original_count', 'rule_count', 'rule_error_count', 'rule_normal_count',
             'batch_count', 'martial_count']
    pd.testing.assert_frame_equal(summary[fixed], dashboard[fixed], check_dtype=False)

    methods = data['methods'].set_index(['press', 'review_method']).sort_index()
    details = data['method_details'].set_index(['press', 'review_method']).sort_index()
    pd.testing.assert_frame_equal(methods, details[list(methods.columns)], check_dtype=False)
    for name in ('methods', 'method_details'):
        frame = data[name]
        if not ((frame.completed_count <= frame.target_count)
                & (frame.target_count <= frame.assigned_count)).all():
            raise ValueError(f'{name}: 방식별 기사 수 범위가 올바르지 않습니다.')
    if not ((details.completed_sentences <= details.target_sentences)
            & (details.target_sentences <= details.assigned_sentences)).all():
        raise ValueError('방식별 대상·완료 문장 수 범위가 올바르지 않습니다.')
    if '자동수정' in set(data['method_details'].review_method):
        automatic = data['method_details'].query("review_method == '자동수정'").set_index('press')
        for method_column,dashboard_column in (
            ('target_count','automatic_count'),('completed_count','automatic_completed_count'),
            ('target_sentences','automatic_sentences'),('completed_sentences','automatic_completed_sentences'),
        ):
            pd.testing.assert_series_equal(
                automatic[method_column].reindex(dashboard.index,fill_value=0),dashboard[dashboard_column],
                check_names=False,check_dtype=False)

