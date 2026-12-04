# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: ner_human_review 초기 적재
# * 설명: ner_rule_results_3를 기준으로 문장 단위 검수 관리행을 생성
# ***************************************************
import argparse
from pathlib import Path

import pandas as pd

from src.config import get_postgre_connect


BASE_DIR = Path(__file__).resolve().parents[3]
SCHEMA_PATH = BASE_DIR / "src/postgresql/schema/ner_human_review.sql"
MARTIAL_LAW_RESULTS_DIR = BASE_DIR / "data/filter/rule_detect_data/all_pass_ner_tagged_5_martial_law"


def create_table():
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with get_postgre_connect() as connection:
        connection.execute(schema_sql)
    print("ner_human_review 테이블 생성 완료")


def drop_table():
    with get_postgre_connect() as connection:
        connection.execute("DROP TABLE IF EXISTS ner_human_review")
    print("ner_human_review 테이블 삭제 완료")


def _load_martial_law_rows(data_version):
    rows = []
    if not MARTIAL_LAW_RESULTS_DIR.is_dir():
        return rows

    press = data_version.rsplit("_", 1)[-1]
    rule_file = MARTIAL_LAW_RESULTS_DIR / f"{press}.csv"
    rule_files = [rule_file] if rule_file.is_file() else []

    for rule_file in rule_files:
        rule_data = pd.read_csv(rule_file, encoding="utf-8-sig")
        required_columns = {"doc_id", "sentence_id", "form", "EXT_S001"}
        if not required_columns.issubset(rule_data.columns):
            continue

        emergency_doc_ids = set(rule_data.loc[rule_data["EXT_S001"].fillna(False), "doc_id"].dropna())
        emergency_data = rule_data[rule_data["doc_id"].isin(emergency_doc_ids)]
        emergency_data = emergency_data.drop_duplicates(subset=["doc_id", "sentence_id"])

        rows.extend(
            (
                data_version,
                rule_file.stem,
                row.doc_id,
                row.sentence_id,
                None if pd.isna(row.form) else row.form,
                None if pd.isna(row.form) else row.form,
                "휴먼검수",
                "미완료",
                False,
                None,
                None,
            )
            for row in emergency_data.itertuples(index=False)
        )

    return rows


def insert_ner_human_review(data_version=None, include_martial_law=False, *, full_results=False):
    if full_results and (not data_version or include_martial_law):
        raise ValueError("전체 결과 등록은 data_version을 지정하고 include_martial_law=False로 실행합니다.")
    version_filter = "AND r.data_version = %s" if data_version else ""
    query = f"""
        INSERT INTO ner_human_review (
            data_version, press, doc_id, sentence_id, original_form,
            modified_form, review_method, review_status, is_modified,
            assignee, updated_at
        )
        SELECT DISTINCT
            r.data_version,
            COALESCE(to_jsonb(r)->>'publisher', regexp_replace(r.data_version, '^.*_', '')) AS press,
            r.doc_id,
            r.sentence_id,
            r.form AS original_form,
            r.form AS modified_form,
            COALESCE(to_jsonb(r)->>'review_method', CASE
                WHEN EXISTS (
                    SELECT 1
                    FROM ner_rule_results_3 emergency
                    WHERE emergency.data_version = r.data_version
                      AND emergency.doc_id = r.doc_id
                      AND emergency.form ILIKE '%%계엄%%'
                ) THEN '휴먼검수'
                WHEN EXISTS (
                    SELECT 1
                    FROM jsonb_each_text(to_jsonb(r)) AS rule(key, value)
                    WHERE rule.key LIKE 'EXT_E003_%%'
                      AND rule.key NOT LIKE '%%_PATTERN'
                      AND rule.value = 'true'
                )
                AND NOT EXISTS (
                    SELECT 1
                    FROM jsonb_each_text(to_jsonb(r)) AS rule(key, value)
                    WHERE rule.key LIKE 'EXT_%%'
                      AND rule.key NOT LIKE '%%_PATTERN'
                      AND rule.key NOT LIKE 'EXT_E003_%%'
                      AND rule.value = 'true'
                ) THEN '일괄처리'
                ELSE 'LLM검수'
            END) AS review_method,
            '미완료' AS review_status,
            FALSE AS is_modified,
            NULL::TEXT AS assignee,
            NULL::TIMESTAMPTZ AS updated_at
        FROM ner_rule_results_3 r
        WHERE 1 = 1
          AND COALESCE((to_jsonb(r)->>'review_candidate')::boolean, TRUE)
          {version_filter}
        ON CONFLICT (data_version, press, doc_id, sentence_id) DO NOTHING
    """

    if full_results:
        # 새 실행의 분류 열을 직접 사용. 기존 검수행/수정문/담당자는 갱신하지 않는다.
        query = """
            INSERT INTO ner_human_review (
                data_version, press, doc_id, sentence_id, original_form,
                modified_form, review_method, review_status, is_modified,
                assignee, updated_at
            )
            SELECT DISTINCT data_version, publisher, doc_id, sentence_id, form,
                   form, review_method, '미완료', FALSE, NULL::TEXT, NULL::TIMESTAMPTZ
            FROM ner_rule_results_3
            WHERE data_version = %s AND source_data_version IS NOT NULL
              AND review_candidate IS TRUE
              AND review_method IN ('휴먼검수', '일괄처리', 'LLM검수')
            ON CONFLICT (data_version, press, doc_id, sentence_id) DO NOTHING
        """

    parameters = (data_version,) if data_version else ()
    legacy_versions = [data_version] if data_version else None
    legacy_rows = []

    with get_postgre_connect() as connection:
        if include_martial_law and legacy_versions is None:
            version_rows = connection.execute(
                "SELECT DISTINCT data_version FROM ner_rule_results_3"
            ).fetchall()
            legacy_versions = [row[0] for row in version_rows]

        with connection.cursor() as cursor:
            cursor.execute(query, parameters)
            row_count = cursor.rowcount

            if include_martial_law:
                for legacy_version in legacy_versions:
                    # 전체 결과에 계엄기사 전체가 이미 포함된 새 실행은 과거 CSV를 섞지 않는다.
                    full_run = cursor.execute("""
                        SELECT EXISTS (
                            SELECT 1 FROM ner_rule_results_3 r
                            WHERE data_version = %s
                              AND to_jsonb(r)->>'source_data_version' IS NOT NULL
                        )
                    """, (legacy_version,)).fetchone()[0]
                    if full_run:
                        continue
                    legacy_rows.extend(_load_martial_law_rows(legacy_version))

            if legacy_rows:
                cursor.executemany(
                    """
                    INSERT INTO ner_human_review (
                        data_version, press, doc_id, sentence_id, original_form,
                        modified_form, review_method, review_status, is_modified,
                        assignee, updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (data_version, press, doc_id, sentence_id)
                    DO NOTHING
                    """,
                    legacy_rows,
                )
                row_count += cursor.rowcount

    print(f"ner_human_review 초기 적재 완료: {row_count}건")
    return row_count


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-version")
    parser.add_argument("--include-martial-law", action="store_true")
    parser.add_argument("--create-table", action="store_true")
    parser.add_argument("--reset-table", action="store_true")
    args = parser.parse_args()

    if args.create_table and args.reset_table:
        parser.error("--create-table과 --reset-table은 동시에 사용할 수 없습니다.")

    if args.reset_table:
        drop_table()
        create_table()
    elif args.create_table:
        create_table()

    insert_ner_human_review(
        data_version=args.data_version,
        include_martial_law=args.include_martial_law,
    )


if __name__ == "__main__":
    main()
