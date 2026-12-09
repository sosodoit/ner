# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 샘플 추가검수 조회 및 저장
# * 작성일: 2026-12-01
# * 설명: 추가 검수의 버전별 작업 목록과 문장별 검수 결과 저장
# ***************************************************
import json
from src.config.source_versions import visible_version_sql
import streamlit as st

from src.ner_review_app.modules.postgredb import get_postgre_connect
from src.ner_review_app.modules.review_rows import invalidate_review_rows
from src.ner_review_app.modules.review_statistics import load_review_data, load_method_data
from src.ner_review_app.modules.review_snapshot import lock_and_check, advance_snapshot, invalidate_sentence, snapshot_expression
from src.ner_review_app.modules.source_access import require_review_write


@st.cache_data(ttl=30, show_spinner=False)
def load_added_review_scopes():
    """수정 여부·담당자·원본 기사 존재 여부와 무관하게 모든 추가검수 범위 조회."""
    with get_postgre_connect() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        return conn.execute(f"""
            SELECT press, data_version, COUNT(*) AS sentence_count,
                   COUNT(*) FILTER (WHERE review_status IS DISTINCT FROM '완료') AS pending_count
            FROM public.ner_human_review_add
            WHERE {visible_version_sql('data_version')}
            GROUP BY press, data_version ORDER BY press, data_version DESC
        """).fetchall()


def load_added_review_articles(press, version, status, search, after="", retained_doc_id=None):
    conditions = ["press = %s", visible_version_sql("data_version")]
    params = [press]
    if version is not None:
        conditions.append("data_version = %s")
        params.append(version)
    having = []
    if search:
        having.append("BOOL_OR(doc_id ILIKE %s OR sentence_id ILIKE %s)")
        params.extend([f"%{search}%"] * 2)
    if status != "전체":
        status_condition = "review_status = '완료'" if status == "완료" else "review_status IS DISTINCT FROM '완료'"
        having.append(f"(BOOL_OR({status_condition}) OR doc_id = %s)")
        params.append(retained_doc_id)
    params.extend([after, 11])
    with get_postgre_connect() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        rows = conn.execute(f"""
            SELECT doc_id, COUNT(*) AS sentence_count,
                   COUNT(*) FILTER (WHERE review_status IS DISTINCT FROM '완료') AS pending_count
            FROM public.ner_human_review_add
            WHERE {' AND '.join(conditions)}
            GROUP BY doc_id HAVING ({' AND '.join(having) or 'TRUE'}) AND doc_id > %s
            ORDER BY doc_id LIMIT %s
        """, params).fetchall()
    return rows[:10], len(rows) > 10


def load_added_review_sentences(press, doc_id, version=None):
    params = [press, doc_id]
    version_condition = ""
    if version is not None:
        version_condition = "AND data_version = %s"
        params.append(version)
    with get_postgre_connect() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        return conn.execute(f"""
            SELECT a.*, a.xmin::text AS row_version,
                   {snapshot_expression('a.press','a.doc_id','a.sentence_id')} AS review_snapshot,
                   a.change_log -> -1 AS last_change,
                   EXISTS (SELECT 1 FROM public.ner_documents n
                           WHERE n.publisher=a.press AND n.doc_id=a.doc_id AND n.sentence_id=a.sentence_id
                             AND n.data_version=a.data_version AND n.form=a.original_form) AS is_source_version
            FROM public.ner_human_review_add a
            WHERE a.press = %s AND a.doc_id = %s {version_condition} AND {visible_version_sql('a.data_version')}
            ORDER BY a.data_version DESC, a.sentence_id
        """, params).fetchall()


def save_added_review(row, modified_form, status, reviewer, *, allow_insert=False, operation='추가검수 수정', assigned_only=False):
    """조회 시점의 행만 갱신하여 다른 담당자·자동처리의 변경 덮어쓰기 방지."""
    require_review_write(row['data_version'], reviewer)
    if status not in ("완료", "미완료"):
        raise ValueError("검수 상태를 확인하세요.")
    if not reviewer or not isinstance(modified_form, str):
        raise ValueError("담당자와 수정문을 확인하세요.")
    with get_postgre_connect() as conn:
        snapshot = lock_and_check(conn,row,'add')
        source = conn.execute("""
            SELECT data_version FROM public.ner_documents
            WHERE publisher = %s AND doc_id = %s AND sentence_id = %s AND form = %s AND data_version = %s
            FOR SHARE
        """, (row["press"], row["doc_id"], row["sentence_id"], row["original_form"], row["data_version"])).fetchone()
        if not source or source["data_version"] != row["data_version"]:
            raise ValueError("원본 데이터버전과 일치하지 않습니다. 기존 행은 통합 승인 후 수정할 수 있습니다.")
        history = json.dumps({"작업": operation, "작업자": reviewer,
                              "검수문": modified_form, "이후상태": status,
                              "검수실행버전": row.get("review_data_version")}, ensure_ascii=False)
        if allow_insert and row.get("row_version") is None:
            if assigned_only:
                owned = conn.execute('''SELECT 1 FROM public.ner_human_review
                    WHERE data_version=%s AND press=%s AND doc_id=%s AND assignee=%s
                    LIMIT 1 FOR SHARE''', (row.get('review_data_version'), row['press'], row['doc_id'], reviewer)).fetchone()
                if not owned or snapshot['human']:
                    raise ValueError('배정된 기사의 미배정 참고 문장만 추가 검수할 수 있습니다.')
            saved = conn.execute("""
                INSERT INTO public.ner_human_review_add (
                    data_version, press, doc_id, sentence_id, original_form, modified_form,
                    review_method, review_status, is_modified, assignee, updated_at, change_log
                ) SELECT %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
                         CASE WHEN %s = '완료' THEN CURRENT_TIMESTAMP END,
                         jsonb_build_array(%s::jsonb || jsonb_build_object('시각', now()))
                WHERE NOT EXISTS (
                    SELECT 1 FROM public.ner_human_review_add
                    WHERE press=%s AND doc_id=%s AND sentence_id=%s AND original_form=%s
                      AND data_version = ANY(%s)
                )
                ON CONFLICT (data_version, press, doc_id, sentence_id) DO NOTHING
                RETURNING xmin::text AS row_version
            """, (row["data_version"], row["press"], row["doc_id"], row["sentence_id"],
                  row["original_form"], modified_form,
                  "계엄기사" if row.get("review_method") == "휴먼검수" else row.get("review_method") or "LLM검수",
                  status, modified_form != row["original_form"], reviewer, status, history,
                  row["press"], row["doc_id"], row["sentence_id"], row["original_form"],
                  [row["data_version"], row.get("review_data_version") or row["data_version"]])).fetchone()
            if saved is None:
                raise ValueError("같은 문장의 기존 행이 있습니다. 다시 조회하거나 버전 통합 승인을 먼저 진행하세요.")
        else:
            saved = conn.execute("""
                UPDATE public.ner_human_review_add a
                SET modified_form = %s, review_status = %s,
                    is_modified = (%s IS DISTINCT FROM COALESCE(original_form, '')),
                    assignee = CASE WHEN %s IN ('김소희','김주영','정유민') THEN a.assignee ELSE %s END,
                    updated_at = CASE WHEN %s = '완료' THEN CURRENT_TIMESTAMP ELSE NULL END,
                    change_log = COALESCE(change_log, '[]'::jsonb) || jsonb_build_array(
                        %s::jsonb || jsonb_build_object('시각', now(), '이전값', to_jsonb(a) - 'change_log'))
                WHERE data_version = %s AND press = %s AND doc_id = %s AND sentence_id = %s
                  AND xmin::text = %s
                  AND (a.assignee = %s OR (NOT %s AND %s IN ('김소희', '김주영', '정유민')))
                RETURNING xmin::text AS row_version
            """, (modified_form, status, modified_form, reviewer, reviewer, status, history, row["data_version"],
                  row["press"], row["doc_id"], row["sentence_id"], row["row_version"], reviewer, assigned_only, reviewer)).fetchone()
            if saved is None:
                raise ValueError("다른 작업에서 이 문장이 변경되었거나 담당자가 달라 저장할 수 없습니다. 기사를 다시 불러온 뒤 확인하세요.")
    advance_snapshot(row,snapshot,'add',saved['row_version'])
    invalidate_sentence(row,reviewer)
    load_added_review_scopes.clear()
    load_review_data.clear()
    load_method_data.clear()
    for assignee in {row.get("assignee"), reviewer}:
        invalidate_review_rows(row["press"], assignee, [row["doc_id"]])
    return saved["row_version"]
