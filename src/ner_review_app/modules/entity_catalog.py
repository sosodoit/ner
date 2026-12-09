# -*- coding: utf-8 -*-
"""완료된 수정 문장을 반영해 기사 단위로 개체명 목록을 갱신한다."""
#---------------------------------------------------------------------------------------------------------
# 기본 설정 - 라이브러리 및 데이터베이스 연결 모듈
#---------------------------------------------------------------------------------------------------------
import os
from src.config.source_versions import SOURCE_LABELS, VISIBLE_SOURCE_VERSION, source_version_sql, selected_source_versions, original_source_versions
from contextlib import nullcontext
from src.ner_review_app.modules.postgredb import get_postgre_connect
from src.ner_review_app.modules.entity_tags import ENTITY_TAG_PATTERN


#---------------------------------------------------------------------------------------------------------
# 기본 설정 - 개체명 목록 조회용 인덱스
#---------------------------------------------------------------------------------------------------------
INDEX_STATEMENTS = (
    "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS idx_entity_frequency_name_type_source "
    "ON public.ner_entity_frequency (data_version, entity_name, entity_type)",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_entity_frequency_count_source "
    "ON public.ner_entity_frequency (data_version, mention_count DESC, entity_name DESC, entity_type DESC)",
    "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS idx_entity_press_frequency_key_source "
    "ON public.ner_entity_press_frequency (data_version, press_id, entity_name, entity_type)",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_entity_press_frequency_count_source "
    "ON public.ner_entity_press_frequency (data_version, press_id, mention_count DESC, entity_name DESC, entity_type DESC)",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_entity_location_press_entity_source "
    "ON public.ner_entity_location (data_version, press_id, entity_name, entity_type, doc_id, sentence_id)",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_entity_location_entity_source "
    "ON public.ner_entity_location (data_version, entity_name, entity_type, doc_id, sentence_id)",
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_entity_location_doc_source "
    "ON public.ner_entity_location (data_version, doc_id)",
)
REQUIRED_INDEXES = {
    "idx_entity_frequency_name_type_source",
    "idx_entity_frequency_count_source",
    "idx_entity_press_frequency_key_source",
    "idx_entity_press_frequency_count_source",
    "idx_entity_location_press_entity_source",
    "idx_entity_location_entity_source",
    "idx_entity_location_doc_source",
}

# 화면의 기사별 재집계와 노트북의 목록 추출·배치 적재에서 같은 최종 문장을 사용한다.
#---------------------------------------------------------------------------------------------------------
# 공통 쿼리 - 최신 수정완료 문장을 반영한 원문 구성
#---------------------------------------------------------------------------------------------------------
ENTITY_SOURCE_CTE_SQL = rf"""
    WITH source AS (
        SELECT d.data_version, COALESCE(d.publisher, split_part(d.doc_id, '.', 1)) AS press_id,
               split_part(d.doc_id, '.', 1) AS file_id,
               d.doc_id, d.paragraph_id, d.sentence_id, d.topic, d.form,
               COALESCE(r.modified_form, d.form) AS final_form
        FROM (SELECT * FROM public.ner_documents WHERE data_version=%s) d
        LEFT JOIN LATERAL (
            SELECT modified_form FROM (
                SELECT h.modified_form, h.updated_at, h.data_version, 0 AS source_priority
                FROM public.ner_human_review h
                WHERE h.press = d.publisher AND h.doc_id = d.doc_id
                  AND h.sentence_id = d.sentence_id
                  AND {source_version_sql('h.data_version')} = d.data_version
                  AND h.review_status = '완료' AND h.is_modified
                  AND h.modified_form IS NOT NULL
                UNION ALL
                SELECT a.modified_form, a.updated_at, a.data_version, 1 AS source_priority
                FROM public.ner_human_review_add a
                WHERE a.press = d.publisher AND a.doc_id = d.doc_id
                  AND a.sentence_id = d.sentence_id
                  AND {source_version_sql('a.data_version')} = d.data_version
                  AND a.review_status = '완료' AND a.is_modified
                  AND a.modified_form IS NOT NULL
            ) completed
            -- 수정 시각과 버전까지 같으면 참고 문장의 추가 검수 결과를 우선한다.
            ORDER BY updated_at DESC NULLS LAST, data_version DESC, source_priority DESC
            LIMIT 1
        ) r ON TRUE
        WHERE d.doc_id = ANY(%s)
    )
"""
#---------------------------------------------------------------------------------------------------------
# 공통 쿼리 - 최종 문장의 개체명 출현 목록 적재
#---------------------------------------------------------------------------------------------------------
ENTITY_MENTIONS_INSERT_SQL = ENTITY_SOURCE_CTE_SQL + rf"""
    INSERT INTO public.ner_entity_mentions
        (data_version, press_id, file_id, doc_id, paragraph_id, sentence_id,
         topic, form, final_form, entity_name, entity_type)
    SELECT s.data_version, s.press_id, s.file_id, s.doc_id, s.paragraph_id,
           s.sentence_id, s.topic, s.form, s.final_form,
           regexp_replace(m[1], '^\s+|\s+$', '', 'g'), m[2]
    FROM source s
    CROSS JOIN LATERAL regexp_matches(
        s.final_form, '{ENTITY_TAG_PATTERN}', 'g'
    ) m
"""


def check_catalog_source(source_version):
    if source_version not in SOURCE_LABELS and source_version not in original_source_versions():
        raise ValueError('지원하지 않는 원본 버전입니다.')
    return source_version


def catalog_available(source_version=VISIBLE_SOURCE_VERSION):
    check_catalog_source(source_version)
    with get_postgre_connect() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        return conn.execute('''WITH sources AS (
                SELECT version FROM unnest(%s::text[]) AS requested(version)
                WHERE EXISTS (SELECT 1 FROM public.ner_documents d WHERE d.data_version=version)
            ) SELECT COUNT(*)>0 AND COALESCE(BOOL_AND(
                EXISTS (SELECT 1 FROM public.ner_entity_frequency f WHERE f.data_version=version)
                OR EXISTS (SELECT 1 FROM public.ner_entity_build_progress p
                    WHERE p.data_version=version AND p.job_name='ner_entity_mentions_full' AND p.status='completed')
            ),FALSE) AS ready FROM sources
        ''', (list(selected_source_versions(source_version)),)).fetchone()['ready']


def catalog_build_status(source_version=VISIBLE_SOURCE_VERSION):
    check_catalog_source(source_version)
    with get_postgre_connect() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        rows = conn.execute('''SELECT status FROM public.ner_entity_build_progress
            WHERE data_version=ANY(%s) AND job_name='ner_entity_mentions_full' ''',
            (list(selected_source_versions(source_version)),)).fetchall()
    return next((row['status'] for row in rows if row['status'] != 'completed'), 'completed' if rows else None)


#---------------------------------------------------------------------------------------------------------
# 기능 - 관리자 비밀번호 확인
#---------------------------------------------------------------------------------------------------------
def check_admin_password(password):
    expected = os.getenv("NER_ASSIGNMENT_PASSWORD", "")
    return bool(expected) and password == expected


#---------------------------------------------------------------------------------------------------------
# 기능 - 인덱스 및 재집계 이력 테이블 준비 상태 조회
#---------------------------------------------------------------------------------------------------------
def catalog_ready():
    with get_postgre_connect() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            rows = cursor.execute(
                """
                SELECT index_class.relname AS indexname
                FROM pg_index index_info
                JOIN pg_class index_class ON index_class.oid = index_info.indexrelid
                JOIN pg_namespace index_schema ON index_schema.oid = index_class.relnamespace
                WHERE index_schema.nspname = 'public' AND index_info.indisvalid
                  AND index_class.relname = ANY(%s)
                """,
                (list(REQUIRED_INDEXES),),
            ).fetchall()
            log_exists = cursor.execute("""SELECT COUNT(*)=2 AS exists
                FROM pg_constraint WHERE contype='p' AND array_length(conkey,1)=2
                  AND conrelid IN ('public.ner_entity_refresh_log'::regclass,
                                   'public.ner_entity_build_progress'::regclass)""").fetchone()['exists']
    return log_exists and REQUIRED_INDEXES <= {row["indexname"] for row in rows}


#---------------------------------------------------------------------------------------------------------
# 기능 - 개체명 목록 인덱스 및 재집계 이력 테이블 준비
#---------------------------------------------------------------------------------------------------------
def prepare_catalog(password):
    if not check_admin_password(password):
        raise ValueError("관리 비밀번호가 올바르지 않습니다.")
    # 스키마/키 전환은 승인된 SQL로 수행한다. 화면에서는 인덱스만 준비한다.
    with get_postgre_connect() as conn:
        conn.autocommit = True
        for statement in INDEX_STATEMENTS:
            conn.execute(statement)


#---------------------------------------------------------------------------------------------------------
# 기능 - 개체명 검색어의 특수문자 처리
#---------------------------------------------------------------------------------------------------------
def entity_search_pattern(value):
    """LIKE의 특수문자도 검색어 자체로 취급한다."""
    value = value.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{value}%"


#---------------------------------------------------------------------------------------------------------
# 데이터 조회 - 개체명 출현빈도 목록 및 페이지 이동
#---------------------------------------------------------------------------------------------------------
def load_catalog_page(after=None, search_text="", limit=50, entity_type=None, press_id=None, source_version=VISIBLE_SOURCE_VERSION):
    check_catalog_source(source_version)
    conditions = ["data_version = ANY(%s)"]
    params = [list(selected_source_versions(source_version))]
    table = "ner_entity_frequency" if press_id is None else "ner_entity_press_frequency"
    if press_id is not None:
        conditions.append("press_id = %s")
        params.append(press_id)
    if entity_type:
        conditions.append("entity_type = %s")
        params.append(entity_type)
    if search_text.strip():
        conditions.append("(entity_name ILIKE %s OR entity_type ILIKE %s)")
        params.extend([entity_search_pattern(search_text)] * 2)
    page_condition = 'TRUE'
    if after is not None:
        page_condition = "(mention_count, entity_name, entity_type) < (%s, %s, %s)"
        params.extend(after)
    params.append(limit)
    with get_postgre_connect() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            cursor.execute("SET LOCAL statement_timeout = '15s'")
            return cursor.execute(
                f"""
                WITH entities AS (
                    SELECT entity_name, entity_type, SUM(mention_count)::bigint AS mention_count
                    FROM public.{table} WHERE {" AND ".join(conditions)}
                    GROUP BY entity_name, entity_type
                ) SELECT * FROM entities WHERE {page_condition}
                ORDER BY mention_count DESC, entity_name DESC, entity_type DESC
                LIMIT %s
                """,
                params,
            ).fetchall()


#---------------------------------------------------------------------------------------------------------
# 데이터 조회 - 개체명 목록의 언론사 선택지
#---------------------------------------------------------------------------------------------------------
def load_catalog_presses(source_version=VISIBLE_SOURCE_VERSION):
    check_catalog_source(source_version)
    with get_postgre_connect() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            return [row["press_id"] for row in cursor.execute(
                "SELECT DISTINCT press_id FROM public.ner_entity_press_frequency "
                "WHERE data_version = ANY(%s) AND press_id IS NOT NULL ORDER BY press_id",
                (list(selected_source_versions(source_version)),)
            ).fetchall()]


#---------------------------------------------------------------------------------------------------------
# 데이터 조회 - 선택 개체의 출현 위치
#---------------------------------------------------------------------------------------------------------
def load_locations(entity_name, entity_type, after=None, limit=50, press_id=None, source_version=VISIBLE_SOURCE_VERSION):
    check_catalog_source(source_version)
    with get_postgre_connect() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            where = "" if after is None else "AND (doc_id, sentence_id, data_version) > (%s, %s, %s)"
            after_key = (*after, '') if after is not None and len(after) == 2 else after
            versions = list(selected_source_versions(source_version))
            params = (versions, entity_name, entity_type, limit) if after is None else (versions, entity_name, entity_type, *after_key, limit)
            if press_id is not None:
                where += " AND press_id = %s"
                params = (*params[:-1], press_id, limit)
            return cursor.execute(
                f"""
                SELECT data_version, press_id, file_id, doc_id, paragraph_id, sentence_id, mention_count
                FROM public.ner_entity_location
                WHERE data_version = ANY(%s) AND entity_name = %s AND entity_type = %s {where}
                  AND EXISTS (SELECT 1 FROM public.ner_documents d
                      WHERE d.data_version=ner_entity_location.data_version
                        AND d.doc_id=ner_entity_location.doc_id AND d.sentence_id=ner_entity_location.sentence_id)
                ORDER BY doc_id, sentence_id, data_version
                LIMIT %s
                """,
                params,
            ).fetchall()


#---------------------------------------------------------------------------------------------------------
# 데이터 조회 - 수정완료된 재집계 대기 기사
#---------------------------------------------------------------------------------------------------------
def load_pending_articles(press, limit=100, source_version=VISIBLE_SOURCE_VERSION):
    from src.ner_review_app.modules.entity_refresh_jobs import load_refresh_preview
    return load_refresh_preview(press, limit, source_version)


#---------------------------------------------------------------------------------------------------------
# 기능 - 기사별 개체명 목록 재집계
#---------------------------------------------------------------------------------------------------------
def refresh_article(doc_id, password, *, connection=None, allow_unmodified=False, source_version=VISIBLE_SOURCE_VERSION):
    check_catalog_source(source_version)
    if not check_admin_password(password):
        raise ValueError("관리 비밀번호가 올바르지 않습니다.")
    # 연결을 전달하는 일괄 작업은 바깥의 기사별 트랜잭션에서 커밋한다.
    with (nullcontext(connection) if connection is not None else get_postgre_connect()) as conn:
        with conn.cursor() as cursor:
            #---------------------------------------------------------------------------------------------------------
            # 기사 재집계 - 동시 처리 방지 및 수정완료 원본 확인
            #---------------------------------------------------------------------------------------------------------
            if not cursor.execute("SELECT pg_try_advisory_xact_lock_shared(hashtext('ner_entity_catalog_refresh_job')) AS locked").fetchone()['locked']:
                raise ValueError('개체명 스키마 전환 중입니다. 잠시 후 실행하세요.')
            if not cursor.execute("SELECT pg_try_advisory_xact_lock(hashtext(%s)) AS locked",
                                  ('ner_entity_catalog_refresh_job:' + source_version,)).fetchone()['locked']:
                raise ValueError('선택 버전의 목록 생성 또는 재집계 작업이 진행 중입니다.')
            progress = cursor.execute("SELECT status FROM public.ner_entity_build_progress WHERE data_version=%s AND job_name='ner_entity_mentions_full'", (source_version,)).fetchone()
            if progress and progress['status'] != 'completed':
                raise ValueError('중단된 전체 목록 생성을 먼저 완료하세요.')
            if not progress and not cursor.execute('SELECT EXISTS (SELECT 1 FROM public.ner_entity_frequency WHERE data_version=%s) AS ready', (source_version,)).fetchone()['ready']:
                raise ValueError('선택 버전의 전체 개체명 목록을 먼저 생성하세요.')
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (source_version + ":" + doc_id,))
            valid = cursor.execute(
                f"""
                SELECT EXISTS (
                    SELECT 1 FROM public.ner_human_review
                    WHERE {source_version_sql('data_version')} = %s AND doc_id = %s AND review_status = '완료' AND is_modified
                    UNION ALL
                    SELECT 1 FROM public.ner_human_review_add
                    WHERE {source_version_sql('data_version')} = %s AND doc_id = %s AND review_status = '완료' AND is_modified
                ) AS valid
                """,
                (source_version, doc_id, source_version, doc_id),
            ).fetchone()["valid"]
            if not valid and not allow_unmodified:
                raise ValueError("수정완료된 검수 문장이 있는 기사만 재집계할 수 있습니다.")
            source_exists = cursor.execute(
                "SELECT EXISTS (SELECT 1 FROM public.ner_documents WHERE data_version=%s AND doc_id=%s) AS exists",
                (source_version, doc_id),
            ).fetchone()["exists"]
            if not source_exists:
                raise ValueError("원본 기사에 없는 기사 ID입니다.")

            #---------------------------------------------------------------------------------------------------------
            # 기사 재집계 - 기존 출현 목록 보관 및 최신 문장으로 교체
            #---------------------------------------------------------------------------------------------------------
            old_rows = cursor.execute(
                """
                SELECT press_id, entity_name, entity_type, COUNT(*) AS mention_count
                FROM public.ner_entity_mentions WHERE data_version = %s AND doc_id = %s
                GROUP BY press_id, entity_name, entity_type
                """,
                (source_version, doc_id),
            ).fetchall()
            cursor.execute("DELETE FROM public.ner_entity_mentions WHERE data_version = %s AND doc_id = %s", (source_version, doc_id))
            cursor.execute(
                ENTITY_MENTIONS_INSERT_SQL,
                (source_version, [doc_id]),
            )
            new_rows = cursor.execute(
                """
                SELECT press_id, entity_name, entity_type, COUNT(*) AS mention_count
                FROM public.ner_entity_mentions WHERE data_version = %s AND doc_id = %s
                GROUP BY press_id, entity_name, entity_type
                """,
                (source_version, doc_id),
            ).fetchall()
            #---------------------------------------------------------------------------------------------------------
            # 기사 재집계 - 개체별 출현빈도 증감 반영
            #---------------------------------------------------------------------------------------------------------
            old = {}
            new = {}
            for rows, counts in ((old_rows, old), (new_rows, new)):
                for row in rows:
                    key = (row["entity_name"], row["entity_type"])
                    counts[key] = counts.get(key, 0) + row["mention_count"]
            for key in sorted(old.keys() | new.keys()):
                delta = new.get(key, 0) - old.get(key, 0)
                if delta > 0:
                    cursor.execute(
                        """
                        INSERT INTO public.ner_entity_frequency
                            (data_version, entity_name, entity_type, mention_count)
                        VALUES (%s, %s, %s, %s)
                        ON CONFLICT (data_version, entity_name, entity_type) DO UPDATE
                        SET mention_count = ner_entity_frequency.mention_count + EXCLUDED.mention_count
                        """,
                        (source_version, *key, delta),
                    )
                elif delta < 0:
                    cursor.execute(
                        """
                        UPDATE public.ner_entity_frequency
                        SET mention_count = mention_count + %s
                        WHERE data_version = %s AND entity_name = %s AND entity_type = %s
                          AND mention_count >= %s
                        """,
                        (delta, source_version, *key, -delta),
                    )
                    if cursor.rowcount != 1:
                        raise ValueError("개체명 빈도표가 출현 원본과 일치하지 않습니다.")
                    cursor.execute(
                        """
                        DELETE FROM public.ner_entity_frequency
                        WHERE data_version = %s AND entity_name = %s AND entity_type = %s AND mention_count = 0
                        """,
                        (source_version, *key),
                    )

            # 언론사가 변경된 경우에도 이전 언론사에서 차감하고 새 언론사에 반영한다.
            old_press = {(r["press_id"], r["entity_name"], r["entity_type"]): r["mention_count"] for r in old_rows}
            new_press = {(r["press_id"], r["entity_name"], r["entity_type"]): r["mention_count"] for r in new_rows}
            for key in sorted(old_press.keys() | new_press.keys()):
                delta = new_press.get(key, 0) - old_press.get(key, 0)
                if delta > 0:
                    cursor.execute(
                        """
                        INSERT INTO public.ner_entity_press_frequency
                            (data_version, press_id, entity_name, entity_type, mention_count)
                        VALUES (%s, %s, %s, %s, %s)
                        ON CONFLICT (data_version, press_id, entity_name, entity_type) DO UPDATE
                        SET mention_count = ner_entity_press_frequency.mention_count + EXCLUDED.mention_count
                        """,
                        (source_version, *key, delta),
                    )
                elif delta < 0:
                    cursor.execute(
                        """
                        UPDATE public.ner_entity_press_frequency
                        SET mention_count = mention_count + %s
                        WHERE data_version = %s AND press_id = %s AND entity_name = %s AND entity_type = %s
                          AND mention_count >= %s
                        """,
                        (delta, source_version, *key, -delta),
                    )
                    if cursor.rowcount != 1:
                        raise ValueError("언론사별 개체명 빈도표가 출현 원본과 일치하지 않습니다.")
                    cursor.execute(
                        """
                        DELETE FROM public.ner_entity_press_frequency
                        WHERE data_version = %s AND press_id = %s AND entity_name = %s AND entity_type = %s AND mention_count = 0
                        """,
                        (source_version, *key),
                    )

            #---------------------------------------------------------------------------------------------------------
            # 기사 재집계 - 출현 위치 목록 갱신
            #---------------------------------------------------------------------------------------------------------
            cursor.execute("DELETE FROM public.ner_entity_location WHERE data_version = %s AND doc_id = %s", (source_version, doc_id))
            cursor.execute(
                """
                INSERT INTO public.ner_entity_location
                    (data_version, press_id, entity_name, entity_type, file_id, doc_id,
                     paragraph_id, sentence_id, mention_count)
                SELECT data_version, press_id, entity_name, entity_type, file_id, doc_id,
                       paragraph_id, sentence_id, COUNT(*)
                FROM public.ner_entity_mentions WHERE data_version = %s AND doc_id = %s
                GROUP BY data_version, press_id, entity_name, entity_type, file_id,
                         doc_id, paragraph_id, sentence_id
                """,
                (source_version, doc_id),
            )
            cursor.execute(
                """
                INSERT INTO public.ner_entity_refresh_log (data_version, doc_id, refreshed_at)
                VALUES (%s, %s, CURRENT_TIMESTAMP)
                ON CONFLICT (data_version, doc_id) DO UPDATE SET refreshed_at = EXCLUDED.refreshed_at
                """,
                (source_version, doc_id),
            )
    return sum(new.values())
