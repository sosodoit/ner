# -*- coding: utf-8 -*-
"""언론사별 휴먼 검수 현황 화면"""
#---------------------------------------------------------------------------------------------------------
# 기본 설정 - 라이브러리 불러오기
#---------------------------------------------------------------------------------------------------------
import sys
import os
import pandas as pd
from psycopg.errors import DeadlockDetected, LockNotAvailable, SerializationFailure
from src.ner_review_app.modules.source_access import selected_source, selected_version_sql as visible_version_sql
from src.config.source_versions import VISIBLE_SOURCE_VERSION, SOURCE_LABELS, response_press_sql
import streamlit as st
from pathlib import Path
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

#---------------------------------------------------------------------------------------------------------
# 기본 설정 - 프로젝트 경로 및 모듈 불러오기
#---------------------------------------------------------------------------------------------------------
PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config.postgredb import get_postgre_connect
from src.ner_review_app.modules.review_rows import load_review_rows
from src.ner_review_app.modules.review_targets import METHOD_DISPLAY_NAMES
from src.ner_review_app.modules.dashboard_snapshot import (
    load_dashboard_snapshot, request_dashboard_refresh, dashboard_refresh_pending, load_dashboard_refresh_state,
    DashboardSnapshotMissing,
)
from src.ner_review_app.modules.review_statistics import load_assignment_status, refresh_dashboard


#---------------------------------------------------------------------------------------------------------
# 기본 설정 - 검수 방식 및 환경 변수
#---------------------------------------------------------------------------------------------------------
METHOD_ORDER = ["일괄처리", "휴먼검수", "LLM검수"]
ASSIGNMENT_PASSWORD_ENV = "NER_ASSIGNMENT_PASSWORD"
ASSIGNMENT_ERROR_TYPES = {
    "tagging_error": "태그 오류", "tagging_wrong": "오태깅", "tagging_miss": "태깅 누락",
    "span_error": "범위 오류", "etc": "기타",
}


def assignment_target_query(press, review_methods, completion_status, error_types):
    query = f"""
        WITH assignment_articles AS (
            SELECT h.data_version, h.press, h.doc_id, h.review_method,
                   BOOL_AND(h.review_status IS NOT DISTINCT FROM '완료') AS completed,
                   BOOL_OR(%s OR EXISTS (
                       SELECT 1 FROM public.ner_reviews v
                       JOIN public.ner_runs run USING (run_id)
                       WHERE run.data_version = h.data_version
                         AND {response_press_sql('run')} = h.press
                         AND v.doc_id = h.doc_id AND v.sentence_id = h.sentence_id
                         AND v.review_status = 'error'
                         AND COALESCE(NULLIF(BTRIM(v.error_lv1), ''), 'etc') = ANY(%s)
                   ) OR EXISTS (
                       SELECT 1 FROM public.ner_rule_results_3 r
                       CROSS JOIN LATERAL jsonb_each(to_jsonb(r)) AS rule(key, value)
                       WHERE r.data_version = h.data_version AND r.doc_id = h.doc_id
                         AND r.sentence_id = h.sentence_id AND rule.value = 'true'::jsonb
                         AND CASE
                             WHEN rule.key LIKE 'EXT_E003_%%' THEN 'tagging_wrong'
                             WHEN rule.key = 'EXT_S003'
                               OR rule.key LIKE 'EXT_E004_%%'
                               OR rule.key LIKE 'EXT_E005_%%'
                               OR rule.key LIKE 'EXT_E006_%%' THEN 'span_error'
                         END = ANY(%s)
                         AND NOT EXISTS (
                             SELECT 1 FROM public.ner_reviews v
                             JOIN public.ner_runs run USING (run_id)
                             WHERE run.data_version = r.data_version
                               AND {response_press_sql('run')} = h.press
                               AND v.doc_id = r.doc_id AND v.sentence_id = r.sentence_id
                               AND (v.entity_id = r.entity_id OR r.entity_id IS NULL)
                               AND v.review_status IN ('error', 'normal')
                               AND STRPOS(COALESCE(v.reason, ''), '[자동검증 실패]') = 0
                         )
                   )) AS matches_error
            FROM public.ner_human_review h
            WHERE h.press = %s AND h.review_method = ANY(%s)
              AND {visible_version_sql('h.data_version')}
            GROUP BY h.data_version, h.press, h.doc_id, h.review_method
            UNION ALL
            SELECT a.data_version, a.press, a.doc_id, '일괄처리',
                   BOOL_AND(a.review_status IS NOT DISTINCT FROM '완료'), TRUE
            FROM public.ner_human_review_add a
            WHERE a.press = %s AND '일괄처리' = ANY(%s)
              AND {visible_version_sql('a.data_version')}
              AND %s
            GROUP BY a.data_version, a.press, a.doc_id
        )
        SELECT data_version, press, doc_id, review_method FROM assignment_articles
        GROUP BY data_version, press, doc_id, review_method
        HAVING BOOL_OR(matches_error) AND (%s OR BOOL_AND(completed) = %s)
    """
    params = (
        set(error_types) == set(ASSIGNMENT_ERROR_TYPES), list(error_types), list(error_types),
        press, list(review_methods), press, list(review_methods), set(error_types) == set(ASSIGNMENT_ERROR_TYPES),
        completion_status == "전체", completion_status == "완료",
    )
    return query, params


#---------------------------------------------------------------------------------------------------------
# 기능 - 기사 담당자 배정
#---------------------------------------------------------------------------------------------------------
def assign_articles(press, review_methods, assignee, article_count, password, completion_status, error_types):
    selected_source()
    expected_password = os.getenv(ASSIGNMENT_PASSWORD_ENV, "")
    if not expected_password or password != expected_password:
        return False, "비밀번호가 올바르지 않거나 서버에 배정 비밀번호가 설정되지 않았습니다."

    target_query, params = assignment_target_query(press, review_methods, completion_status, error_types)
    update_query = f"""
        WITH target_articles AS (
            {target_query}
            ORDER BY data_version, doc_id, review_method
            LIMIT %s
        ), updated AS (
            UPDATE public.ner_human_review AS h
            SET assignee = %s
            FROM target_articles AS t
            WHERE h.data_version = t.data_version
              AND h.press = t.press
              AND h.doc_id = t.doc_id
              AND h.review_method = t.review_method
            RETURNING h.data_version, h.press, h.doc_id, h.review_method
        ), updated_add AS (
            UPDATE public.ner_human_review_add AS a SET assignee = %s
            FROM target_articles AS t
            WHERE a.data_version = t.data_version AND a.press = t.press AND a.doc_id = t.doc_id
              AND t.review_method = '일괄처리' AND %s
            RETURNING a.data_version, a.press, a.doc_id, t.review_method
        )
        SELECT COUNT(*) FROM (SELECT * FROM updated UNION SELECT * FROM updated_add) AS assigned
    """

    try:
        with get_postgre_connect() as connection:
            # 같은 언론사의 동시 재배정과 대상 선정 이후의 검수행 변경을 감지한다.
            connection.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
            connection.execute("SET LOCAL lock_timeout='2s'")
            locked = connection.execute(
                'SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))',
                (f'ner_review_assignment:{press}',),
            ).fetchone()[0]
            if not locked:
                return False, '같은 언론사의 배정이 진행 중입니다. 완료 후 다시 시도하세요.'
            assigned_count = connection.execute(update_query, (*params, article_count, assignee, assignee,
                set(error_types) == set(ASSIGNMENT_ERROR_TYPES))).fetchone()[0]
    except (SerializationFailure, LockNotAvailable, DeadlockDetected):
        return False, '배정 중 검수 상태나 담당자가 변경되었습니다. 대상 조건을 다시 확인하고 시도하세요.'

    if assigned_count == 0:
        return True, "배정할 기사가 없습니다."
    return True, f"{assigned_count:,}건의 기사를 {assignee} 담당으로 배정/재배정했습니다."


#---------------------------------------------------------------------------------------------------------
# 화면 - 검수 현황 렌더링
#---------------------------------------------------------------------------------------------------------
def format_review_counts(sentences, articles):
    return [f'{int(s):,} ({int(a):,})' for s, a in zip(sentences, articles)]


def render_method_statistics(row, methods, sentence_view):
    values = methods.loc[methods['press'] == row.press].set_index('review_method')
    method_order = ['자동수정', '휴먼검수', 'LLM검수']
    # method_order += [
    #     name for name in ('자동수정(일괄처리)','자동수정(추가검수)') if name in values.index]
    values = values[[
        'assigned_count', 'target_count', 'completed_count',
        'assigned_sentences', 'target_sentences', 'completed_sentences', 'rule_sentences',
    ]].reindex(method_order, fill_value=0).copy()
    automatic_completed = getattr(row, 'automatic_completed_count', None)
    if automatic_completed is not None:
        values.loc['자동수정', ['assigned_count', 'target_count']] = row.automatic_count
        values.loc['자동수정', 'completed_count'] = automatic_completed
        values.loc['자동수정', ['assigned_sentences', 'target_sentences']] = row.automatic_sentences
        values.loc['자동수정', 'completed_sentences'] = row.automatic_completed_sentences
    values['룰검출대상'] = values['assigned_count']
    values['rule_display_sentences'] = values['assigned_sentences']
    values.loc['LLM검수', '룰검출대상'] = row.rule_count
    values.loc['LLM검수', 'rule_display_sentences'] = values.loc['LLM검수', 'rule_sentences']
    values['LLM검수대상'] = 0
    values['llm_display_sentences'] = 0
    values.loc['LLM검수', 'LLM검수대상'] = values.loc['LLM검수', 'assigned_count']
    values.loc['LLM검수', 'llm_display_sentences'] = values.loc['LLM검수', 'assigned_sentences']
    values['미완료 기사'] = values['target_count'] - values['completed_count']
    values['pending_sentences'] = values['target_sentences'] - values['completed_sentences']
    completed, target = ('completed_sentences', 'target_sentences') if sentence_view else ('completed_count', 'target_count')
    values['완료율'] = values[completed].div(values[target].replace(0, float('nan'))).mul(100)
    pending = (values[completed] < values[target]) | (values['미완료 기사'] > 0)
    values.loc[pending, '완료율'] = values.loc[pending, '완료율'].clip(upper=99.9)
    if automatic_completed is None or values.loc['자동수정', 'target_count'] == 0:
        values.loc['자동수정', '완료율'] = float('nan')
    for articles, sentences in (
        ('룰검출대상', 'rule_display_sentences'), ('LLM검수대상', 'llm_display_sentences'),
        ('target_count', 'target_sentences'), ('completed_count', 'completed_sentences'),
        ('미완료 기사', 'pending_sentences'),
    ):
        first, second = (sentences, articles) if sentence_view else (articles, sentences)
        values[articles] = format_review_counts(values[first], values[second])
    if automatic_completed is None:
        values.loc['자동수정', ['target_count', 'completed_count', '미완료 기사']] = '—'
        st.caption('자동수정 완료분은 다음 검증된 집계에서 표시됩니다.')
    values.index = values.index.map(lambda method: METHOD_DISPLAY_NAMES.get(method, method)).rename('검수방식')
    display = values[['룰검출대상', 'LLM검수대상', 'target_count', 'completed_count', '미완료 기사', '완료율']].reset_index().rename(
        columns={'target_count': '최종검수대상', 'completed_count': '완료기사'},
    )
    styled = display.style.set_properties(subset=['최종검수대상'], **{'color': '#2563eb'}).set_properties(
        subset=['완료기사'], **{'color': '#15803d'},
    ).set_properties(subset=['미완료 기사'], **{'color': '#c2410c'})
    st.dataframe(styled, width='stretch', hide_index=True, alt=f'{row.press} 검수방식별 현황', column_config={
        '완료율': st.column_config.ProgressColumn(min_value=0, max_value=100, format='%.1f%%'),
    })


def watch_dashboard_refresh(snapshot_id, refreshing, refresh_status, source_as_of):
    source = selected_source()
    try:
        state = load_dashboard_refresh_state(source)
    except Exception:
        st.warning('집계 진행 상태를 확인하지 못했습니다. 기존 현황을 유지합니다.')
        return
    running = state['status'] == 'running' or dashboard_refresh_pending(selected_source())
    # 화면을 열거나 조작할 때 집계가 오래되었으면 재집계 요청.
    now = datetime.now(timezone.utc)
    request_key = f'dashboard_auto_refresh_requested_at_{source}'
    last_request = st.session_state.get(request_key)
    retry_interval = 300 if state['status'] == 'failed' else 60
    if (not running and state['snapshot_id'] == snapshot_id and (now - source_as_of).total_seconds() >= 900
            and (last_request is None or (now - last_request).total_seconds() >= retry_interval)):
        st.session_state[request_key] = now
        try:
            running = request_dashboard_refresh(source) or dashboard_refresh_pending(selected_source())
        except Exception:
            st.warning('자동 재집계를 시작하지 못했습니다. 기존 현황을 유지합니다.')
    if running:
        st.caption('재집계 중입니다. 완료되면 화면이 자동으로 갱신됩니다.')
    if state['snapshot_id'] != snapshot_id or state['status'] != refresh_status or running != refreshing:
        load_dashboard_snapshot.clear()
        st.rerun()


def render_review_statistics(data):
    review_source = selected_source() != VISIBLE_SOURCE_VERSION
    if data.get('empty'):
        st.markdown('**리뷰데이터**' if review_source else '**NER 검수 현황**')
        st.caption(SOURCE_LABELS[selected_source()])
        st.metric('원본기사', 0)
        st.info('아직 등록된 데이터가 없습니다.')
        return
    summary = data["dashboard_summary"]
    sentence_view = 'original_sentences' in summary

    #---------------------------------------------------------------------------------------------------------
    # 상단 - 검수 현황 안내 및 새로고침
    #---------------------------------------------------------------------------------------------------------
    with st.container(border=True):
        title_col, refresh_col = st.columns([10, 0.5], vertical_alignment="center")
        title_col.markdown('**리뷰데이터**' if review_source else '**NER 검수 현황**')
        st.caption(SOURCE_LABELS[selected_source()])
        metadata = data['snapshot']
        refreshing = metadata['refresh_status'] == 'running' or dashboard_refresh_pending(selected_source())
        if refresh_col.button('', icon=':material/refresh:', help='지금 재집계', type='tertiary', disabled=refreshing):
            try:
                request_dashboard_refresh(selected_source())
            except Exception as exc:
                st.error(f'재집계를 시작하지 못했습니다: {exc}')
            else:
                load_dashboard_snapshot.clear()
                st.rerun()
        source_time = metadata['source_as_of'].astimezone(ZoneInfo('Asia/Seoul'))
        completed_time = metadata['completed_at'].astimezone(ZoneInfo('Asia/Seoul'))
        st.caption(f"집계 기준: {source_time:%Y-%m-%d %H:%M:%S} · 완료: {completed_time:%H:%M:%S}")
        st.caption('화면을 열거나 조작할 때 15분 이상 지난 집계는 자동으로 갱신합니다.')
        st.caption("새로고침을 누르면 즉시 재집계를 시작합니다. 집계 중에는 직전 정상 결과를 표시합니다.")
        if metadata['refresh_status'] == 'failed':
            st.warning('최근 집계가 실패하여 직전 정상 집계를 표시하고 있습니다.')
        watch_refresh = st.fragment(run_every='3s' if refreshing else None)(watch_dashboard_refresh)
        watch_refresh(metadata['snapshot_id'], refreshing, metadata['refresh_status'], metadata['source_as_of'])
        if (datetime.now(timezone.utc) - metadata['source_as_of']).total_seconds() > 1800:
            st.warning('집계 기준시각이 30분 이상 지났습니다. 갱신 상태를 확인해 주세요.')
        if sentence_view:
            st.caption('건수는 문장건수 (기사건수)이며, 완료율은 완료 문장 ÷ 대상 문장입니다.')
        else:
            st.caption('직전 집계는 기사 기준입니다. 문장 기준 현황과 원본 처리 현황은 다음 정상 집계에서 표시됩니다.')
        st.caption('전체검수대상은 검수방식이 겹치는 문장과 기사를 한 번만 세며 기존 자동수정 미완료분을 포함합니다.')
        st.caption('미완료 대상 문장이 하나라도 남은 기사는 미완료 기사로 집계합니다.')
        st.caption('자동수정은 완료·미완료 전체 대상이며, 방식별 표와 자동검수 화면도 같은 기준을 사용합니다.')
        # st.caption("**자동수정**은 추가처리 문장의 최신 결과가 모두 완료된 기사와 일괄처리 기사의 합집합입니다. 괄호는 일괄처리 기사 수입니다.")
        # st.caption("기존 검수대상 기사 안의 비대상 문장도 추가처리 집계에 포함합니다. 데이터버전명으로 제한하지 않습니다.")
        # st.caption("**자동수정(미완료)**는 추가처리 문장 중 미완료가 남은 고유 기사 수입니다.")
        # st.caption("**전체검수대상**은 자동수정(미완료)·계엄기사·휴먼검수 대상의 합집합입니다. 항목 간 중복 기사는 한 번만 집계합니다.")
        # st.caption("**전체검수완료**는 해당 기사의 필요한 검수 문장이 모두 완료된 경우입니다. 자동수정만 해당하는 기사는 전체검수대상에 포함하지 않습니다.")
        # st.caption("문장에 개체 오류가 하나라도 있으면 오류로 판정합니다.")

    #---------------------------------------------------------------------------------------------------------
    # 본문 - 탭 구성
    #---------------------------------------------------------------------------------------------------------
    tab1, tab3 = st.tabs([
        "언론사별 검수 현황",
        # "언론사별 검수 방식",
        "담당자 배정",
    ], key='dashboard_tab', on_change='rerun')
    review_source = selected_source() != VISIBLE_SOURCE_VERSION
    if review_source:
        st.caption('리뷰데이터 · 김소희 전용')
    if tab1.open:
        with tab1:
            #---------------------------------------------------------------------------------------------------------
            # 본문 - 언론사별 검수 현황
            #---------------------------------------------------------------------------------------------------------
            count_labels = {
                "original_count": "원본기사", "automatic_count": "자동수정",
                "martial_count": "계엄기사", "rule_error_count": "휴먼검수",
                "target_count": "전체검수대상", "completed_count": "전체검수완료", "incomplete_count": "전체검수미완료",
            }
            count_columns = list(count_labels)
            display = summary[["press", *count_columns]].copy()
            if sentence_view:
                details = data['method_details']
                for method, source_column, column in (
                    ('휴먼검수', 'assigned_sentences', 'martial_sentences'),
                    ('LLM검수', 'error_sentences', 'human_sentences'),
                ):
                    counts = details.loc[details.review_method == method].set_index('press')[source_column]
                    display[column] = display.press.map(counts).fillna(0)
                sentence_columns = ['original_sentences', 'automatic_sentences', 'martial_sentences', 'human_sentences',
                                    'target_sentences', 'completed_sentences', 'incomplete_sentences']
                display = display.join(summary[['original_sentences', 'automatic_sentences', 'target_sentences', 'completed_sentences']])
                display['incomplete_sentences'] = display.target_sentences - display.completed_sentences
                count_columns += sentence_columns
            totals = display[count_columns].sum().to_dict()
            display = pd.concat([pd.DataFrame([{"press": "전체합계", **totals}]), display], ignore_index=True)
            completed, target = ('completed_sentences', 'target_sentences') if sentence_view else ('completed_count', 'target_count')
            display["완료율"] = display[completed].div(display[target].replace(0, float("nan"))).fillna(0).mul(100).round(1)
            pending = (display[completed] < display[target]) | (display['incomplete_count'] > 0)
            display.loc[pending, '완료율'] = display.loc[pending, '완료율'].clip(upper=99.9)
            if sentence_view:
                for articles, sentences in zip(count_labels, sentence_columns):
                    display[articles] = format_review_counts(display[sentences], display[articles])
            display = display[["press", *count_labels, "완료율"]].rename(columns={"press": "언론사", **count_labels})
            header_background = (
                st.get_option("theme.dataframeHeaderBackgroundColor")
                or st.get_option("theme.secondaryBackgroundColor")
                or ("#262730" if st.get_option("theme.base") == "dark" else "#f0f2f6")
            )
            total_display = display.iloc[:1].copy()
            display = display.iloc[1:].reset_index(drop=True)
            styled_totals = total_display.style.set_properties(
                **{"background-color": header_background, "font-weight": "bold"},
            )
            styled_display = display.style
            count_config = {'완료율': st.column_config.ProgressColumn(min_value=0, max_value=100, format='%.1f%%')}
            for column, color in {
                "전체검수대상": "#2563eb",
                "전체검수완료": "#15803d",
                "전체검수미완료": "#c2410c",
            }.items():
                styled_totals = styled_totals.set_properties(subset=[column], **{"color": color})
                styled_display = styled_display.set_properties(subset=[column], **{"color": color})
            st.dataframe(styled_totals, width="stretch", hide_index=True, height=73,
                         alt="전체 언론사 검수 현황 합계",
                         column_config=count_config)
            st.html('<style>.st-key-dashboard_detail {gap:0.25rem;}</style>')
            detail = st.container(key='dashboard_detail')
            selection = st.dataframe(styled_display, width="stretch", hide_index=True, height=(len(display) + 1) * 35 + 3,
                         key=f"dashboard_press_cells_{st.session_state.get('dashboard_selection_version', 0)}", on_select='rerun', selection_mode='single-cell',
                         alt="언론사별 자동수정 및 중복 제거한 전체 검수 현황",
                         column_config=count_config)
            with detail:
                cells = selection.selection.cells
                if cells:
                    index, column = cells[0]
                    if column == '언론사' and 0 <= index < len(display):
                        st.session_state['dashboard_selected_press'] = display.iloc[index]['언론사']
                selected_press = st.session_state.get('dashboard_selected_press')
                if selected_press in set(summary['press']):
                    with st.container(horizontal=True, vertical_alignment='center', gap=None):
                        st.markdown(f'**{selected_press} 검수방식별 현황**&nbsp;', width='content')
                        if st.button('', icon=':material/close:', key='dashboard_close_detail', type='tertiary', help='검수방식별 현황 닫기'):
                            st.session_state.pop('dashboard_selected_press', None)
                            st.session_state['dashboard_selection_version'] = st.session_state.get('dashboard_selection_version', 0) + 1
                            st.rerun()
                    row = next(row for row in summary.itertuples(index=False) if row.press == selected_press)
                    try:
                        render_method_statistics(row, data['method_details'], sentence_view)
                    except Exception as exc:
                        st.error(f'검수방식별 현황 조회 실패: {exc}')
                else:
                    st.caption('언론사명을 클릭하면 검수방식별 현황이 여기에 표시됩니다.')
            if sentence_view:
                st.markdown('**원본 처리 현황**')
                if review_source:
                    st.caption('미완료에 LLM 판정 대기 문장을 포함합니다. 검수방식 등록 전 데이터는 미검수로 표시합니다.')
                bottom_columns = {
                    '원본기사': ('original_sentences', 'original_count'),
                    '완료건수': ('original_review_completed_sentences', 'original_review_completed_count'),
                    '미완료건수': ('original_review_incomplete_sentences', 'original_review_incomplete_count'),
                }
                columns = [column for pair in bottom_columns.values() for column in pair]
                bottom = pd.concat([
                    pd.DataFrame([{'press': '전체합계', **summary[columns].sum().to_dict()}]),
                    summary[['press', *columns]],
                ], ignore_index=True).rename(columns={'press': '언론사'})
                bottom['unreviewed_sentences'] = bottom.original_sentences - bottom.original_review_completed_sentences - bottom.original_review_incomplete_sentences
                bottom['unreviewed_count'] = bottom.original_count - bottom.original_review_completed_count - bottom.original_review_incomplete_count
                bottom_columns['미검수건수'] = ('unreviewed_sentences', 'unreviewed_count')
                for label, (sentences, articles) in bottom_columns.items():
                    bottom[label] = format_review_counts(bottom[sentences], bottom[articles])
                st.dataframe(bottom[['언론사', *bottom_columns]], width='stretch', hide_index=True, alt='언론사별 원본 처리 현황')

    # if tab2.open:
    #     with tab2:
    #         try:
    #             methods = load_method_data()
    #         except Exception as exc:
    #             st.error(f'검수방식별 현황 조회 실패: {exc}')
    #             return
    #         st.caption("제목의 휴먼검수대상은 계엄기사·휴먼검수의 고유 기사 수입니다. 방식 간 중복은 한 번만 세며 자동수정(미완료)은 포함하지 않습니다.")
    #         #---------------------------------------------------------------------------------------------------------
    #         # 본문 - 언론사별 검수 방식
    #         #---------------------------------------------------------------------------------------------------------
    #         for row in summary.itertuples(index=False):
    #             target_ratio = row.human_target_count / row.original_count * 100 if row.original_count else 0

    #             with st.expander(f"{row.press} · 원본 {row.original_count}건 · 휴먼검수대상 총 {row.human_target_count}건 (전체 {target_ratio:.0f}%)"):
    #                 render_method_statistics(row, methods)

    # with sample_tab:
    #     #---------------------------------------------------------------------------------------------------------
    #     # 본문 - 언론사별 샘플 검수 및 후처리 현황
    #     #---------------------------------------------------------------------------------------------------------
    #     st.caption("**샘플검수대상**은 원본기사 중 전체검수대상에 속하지 않는 고유 기사입니다.")
    #     st.caption("샘플검수대상 = 후처리완료 + 후처리미완료 + 후처리결과 미등록입니다.")
    #     st.caption("완료·미완료는 기사에 저장된 문장별 최신 결과로 판단합니다. 저장된 문장이 모두 완료여야 후처리완료입니다.")
    #     # st.caption("**후처리대상없음**은 저장된 결과가 없는 기사입니다. 정제 실행 여부나 수정 필요 여부를 이 기록만으로 확정할 수 없습니다.")
    #     sample_labels = {
    #         "original_count": "원본기사", "target_count": "전체검수대상", "sample_count": "샘플검수대상",
    #         "postprocessed_count": "후처리완료", "postprocess_incomplete_count": "후처리미완료",
    #         "unregistered_result_count": "후처리대상없음",
    #     }
    #     sample_summary = data["sample_summary"]
    #     sample_totals = sample_summary[list(sample_labels)].sum().to_dict()
    #     sample_display = pd.concat([
    #         pd.DataFrame([{"press": "전체합계", **sample_totals}]), sample_summary,
    #     ], ignore_index=True)
    #     sample_display = sample_display[["press", *sample_labels]].rename(
    #         columns={"press": "언론사", **sample_labels},
    #     )
    #     styled_sample = sample_display.style.set_properties(
    #         subset=(sample_display.index[sample_display["언론사"] == "전체합계"], slice(None)),
    #         **{"background-color": header_background, "font-weight": "bold"},
    #     ).set_properties(
    #         subset=["후처리완료"], **{"color": "#15803d"},
    #     ).set_properties(
    #         subset=["후처리미완료"], **{"color": "#c2410c"},
    #     )
    #     st.dataframe(
    #         styled_sample, width="stretch", hide_index=True, height=(len(sample_display) + 1) * 35 + 3,
    #         alt="원본 기사와 고유 검수대상, 샘플대상의 후처리 상태",
    #     )

    if tab3.open:
        with tab3:
            st.session_state.pop("assignment_count_filter", None)
            render_assignment_panel(data['assignments'])


#---------------------------------------------------------------------------------------------------------
# 화면 - 담당자 배정 독립 갱신
#---------------------------------------------------------------------------------------------------------
@st.fragment
def render_assignment_panel(snapshot_assignments):
    result_message = st.session_state.pop("assignment_result_message", None)
    if result_message:
        st.success(result_message)
    #---------------------------------------------------------------------------------------------------------
    # 본문 - 담당자 배정
    #---------------------------------------------------------------------------------------------------------
    with st.container(border=True):
        st.markdown("**배정 현황**")
        # st.caption("미배정 건수는 미배정 행에 표시됩니다. 선택 조건에 맞는 기사를 기사ID 순서로 배정/재배정합니다.")

        #---------------------------------------------------------------------------------------------------------
        # 담당자 배정 - 배정 현황 집계
        #---------------------------------------------------------------------------------------------------------
        include_totals = st.toggle('전체 배정 건수 표시', key='assignment_include_totals')
        try:
            assignments = load_assignment_status(include_totals,selected_source())
        except Exception as exc:
            st.error(f'배정 현황을 조회하지 못했습니다: {exc}')
            return
        assignment_display = assignments.pivot_table(
            index=["press", "assignee"], columns="review_method",
            values="pending_article_count", aggfunc="sum", fill_value=0,
        ).reindex(columns=METHOD_ORDER, fill_value=0).astype(int)
        assignment_display.columns = [f'{METHOD_DISPLAY_NAMES[method]} 미완료' for method in METHOD_ORDER]
        if include_totals:
            totals = assignments.pivot_table(
                index=['press', 'assignee'], columns='review_method', values='article_count',
                aggfunc='sum', fill_value=0,
            ).reindex(index=assignment_display.index, columns=METHOD_ORDER, fill_value=0).astype(int)
            totals.columns = [METHOD_DISPLAY_NAMES[method] for method in METHOD_ORDER]
            assignment_display = totals.join(assignment_display)
        assignment_display = assignment_display.reset_index().rename(
            columns={"press": "언론사", "assignee": "담당자"},
        )
        st.dataframe(assignment_display, width="stretch", hide_index=True)

        #---------------------------------------------------------------------------------------------------------
        # 담당자 배정 - 기사 배정 및 재배정 입력
        #---------------------------------------------------------------------------------------------------------
        st.divider()
        st.markdown("**기사 배정/재배정**")

        press_options = sorted((set(assignments['press'].dropna()) | set(snapshot_assignments['press'].dropna())) - {'미상'})
        existing_assignees = sorted(
            assignee
            for assignee in set(assignments['assignee'].dropna()) | set(snapshot_assignments['assignee'].dropna())
            if assignee != "미배정"
        )

        if not press_options:
            st.info("배정 가능한 언론사가 없습니다.")
        else:
            assign_col1, assign_col2, assign_col3 = st.columns(3)
            with assign_col1:
                selected_assignment_press = st.selectbox("언론사", press_options)
            with assign_col2:
                selected_assignment_methods = st.multiselect(
                    "검수방식",
                    METHOD_ORDER,
                    default=METHOD_ORDER,
                    format_func=lambda method: METHOD_DISPLAY_NAMES.get(method, method),
                )
            with assign_col3:
                selected_assignee = st.text_input(
                    "담당자",
                    value=existing_assignees[0] if existing_assignees else "",
                )
            status_col, error_col = st.columns([1, 2])
            with status_col:
                assignment_status = st.selectbox("검수 상태", ["전체", "미완료", "완료"])
            with error_col:
                assignment_error_types = st.multiselect(
                    "오류 유형", list(ASSIGNMENT_ERROR_TYPES),
                    default=list(ASSIGNMENT_ERROR_TYPES),
                    format_func=ASSIGNMENT_ERROR_TYPES.get,
                )
            count_filter = (
                selected_assignment_press, tuple(sorted(selected_assignment_methods)),
                assignment_status, tuple(sorted(assignment_error_types)),
            )
            if st.session_state.get("assignment_count_filter") != count_filter:
                target_query, target_params = assignment_target_query(
                    selected_assignment_press, selected_assignment_methods,
                    assignment_status, assignment_error_types,
                )
                with get_postgre_connect() as connection, connection.cursor() as cursor:
                    cursor.execute(f"SELECT COUNT(*) FROM ({target_query}) AS targets", target_params)
                    st.session_state["assignment_max_article_count"] = int(cursor.fetchone()[0])
                st.session_state["assignment_count_filter"] = count_filter
            max_article_count = st.session_state["assignment_max_article_count"]
            assignment_filter = (*count_filter, max_article_count)
            if st.session_state.get("assignment_filter") != assignment_filter:
                st.session_state["assignment_article_count"] = max_article_count
                st.session_state["assignment_filter"] = assignment_filter
            assignment_count = st.number_input(
                "배정 기사 수", min_value=1 if max_article_count else 0,
                max_value=max_article_count, value=max_article_count, step=1,
                key="assignment_article_count", disabled=max_article_count == 0,
                help="선택 조건에 맞는 최대 기사 수가 자동 입력됩니다. 여러 검수방식에서 합산한 건수입니다.",
            )
            st.caption(f"배정 가능한 최대 기사 수: {max_article_count:,}건 · 기존 담당자가 있는 기사도 재배정에 포함됩니다.")

            #---------------------------------------------------------------------------------------------------------
            # 담당자 배정 - 비밀번호 확인 및 배정 실행
            #---------------------------------------------------------------------------------------------------------
            assignment_password = st.text_input("배정 비밀번호", type="password")
            if st.button("기사 배정", type="primary", disabled=max_article_count == 0):
                if not selected_assignee.strip():
                    st.error("담당자를 입력해 주세요.")
                else:
                    success, message = assign_articles(
                        selected_assignment_press,
                        selected_assignment_methods,
                        selected_assignee.strip(),
                        int(assignment_count),
                        assignment_password,
                        assignment_status,
                        assignment_error_types,
                    )
                    if success:
                        load_assignment_status.clear()
                        st.session_state.pop('assignment_count_filter', None)
                        refresh_dashboard()
                        load_dashboard_snapshot.clear()
                        load_review_rows.clear()
                        st.session_state["assignment_result_message"] = message
                        st.rerun()
                    else:
                        st.error(message)


#---------------------------------------------------------------------------------------------------------
# 실행 - 검수 데이터 조회 및 화면 표시
#---------------------------------------------------------------------------------------------------------
try:
    with st.spinner("검수 현황을 조회하는 중입니다..."):
        review_data = load_dashboard_snapshot(selected_source())
except DashboardSnapshotMissing as exc:
    st.markdown('**리뷰데이터**' if selected_source() != VISIBLE_SOURCE_VERSION else '**NER 검수 현황**')
    st.caption(SOURCE_LABELS[selected_source()])
    source = selected_source()
    st.info('선택한 데이터의 검수현황을 준비하고 있습니다.')
    if st.session_state.get('dashboard_initial_refresh') != source:
        try:
            if request_dashboard_refresh(source):
                st.session_state['dashboard_initial_refresh'] = source
        except Exception as refresh_error:
            st.error(f'집계를 시작하지 못했습니다: {refresh_error}')
    @st.fragment(run_every='3s')
    def wait_initial_snapshot():
        if dashboard_refresh_pending(selected_source()):
            st.caption('집계가 완료되면 현황표를 자동으로 표시합니다.')
            return
        load_dashboard_snapshot.clear()
        try:
            load_dashboard_snapshot(source)
        except DashboardSnapshotMissing:
            state = load_dashboard_refresh_state(source)
            if state['status'] == 'running':
                st.caption('선택한 데이터의 집계가 실행 중입니다.')
            elif st.session_state.get('dashboard_initial_refresh') != source:
                if request_dashboard_refresh(source):
                    st.session_state['dashboard_initial_refresh'] = source
                st.caption('다른 집계가 완료되면 순서대로 준비합니다.')
            else:
                st.error('최초 집계에 실패했습니다. 다시 시도해 주세요.')
                if st.button('집계 다시 시도'):
                    st.session_state.pop('dashboard_initial_refresh', None)
                    st.rerun()
        else:
            st.session_state.pop('dashboard_initial_refresh', None)
            st.rerun()
    wait_initial_snapshot()

except Exception as exc:
    st.error(f"검수 현황을 불러오지 못했습니다: {exc}")
else:
    render_review_statistics(review_data)
