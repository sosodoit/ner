# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: ner_rule_results_2 적재
# * 설명: candidate_rule_result의 평면 컬럼을 그대로 적재
# ***************************************************
import argparse
from pathlib import Path

import pandas as pd
from psycopg import sql

from src.config import get_postgre_connect


BASE_DIR = Path(__file__).resolve().parents[3]
SCHEMA_PATH = BASE_DIR / "src/postgresql/schema/ner_rule_results_2.sql"


def create_table():
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with get_postgre_connect() as connection:
        connection.execute(schema_sql)
    print("ner_rule_results_2 테이블 생성 완료")


def drop_table():
    with get_postgre_connect() as connection:
        connection.execute("DROP TABLE IF EXISTS ner_rule_results_2")
    print("ner_rule_results_2 테이블 삭제 완료")


def _is_detected(value):
    if pd.isna(value):
        return None
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"true", "1", "y", "yes"}


def _is_rule_column(column):
    return column.startswith(("EXT_S", "EXT_E")) and not column.endswith("_PATTERN")


def _to_db_value(column, value):
    if pd.isna(value) or value == "":
        return None
    if _is_rule_column(column):
        return _is_detected(value)
    return str(value)


def _make_insert_sql(columns):
    insert_columns = ["data_version", *columns]
    column_sql = sql.SQL(", ").join(sql.Identifier(column) for column in insert_columns)
    placeholders = sql.SQL(", ").join(sql.Placeholder() for _ in insert_columns)
    update_columns = [
        column
        for column in columns
        if column not in {"doc_id", "sentence_id", "entity_id"}
    ]
    update_sql = sql.SQL(", ").join(
        sql.SQL("{column} = EXCLUDED.{column}").format(column=sql.Identifier(column))
        for column in update_columns
    )
    return sql.SQL("""
        INSERT INTO ner_rule_results_2 ({columns})
        VALUES ({values})
        ON CONFLICT (data_version, doc_id, sentence_id, entity_id) DO UPDATE SET
            {updates}
    """).format(
        columns=column_sql,
        values=placeholders,
        updates=update_sql,
    )


def _make_chunk_rows(rule_data, columns, data_version):
    return [
        tuple(
            [data_version]
            + [
                _to_db_value(column, value)
                for column, value in zip(columns, row)
            ]
        )
        for row in rule_data.itertuples(index=False, name=None)
    ]


def insert_ner_rule_results_2(input_dir, data_version, chunk_size=1000, *, filename="candidate_rule_results.csv"):
    input_dir = Path(input_dir)
    if not data_version:
        raise ValueError("data_version 인자가 필요합니다.")
    if chunk_size <= 0:
        raise ValueError("chunk_size는 1 이상이어야 합니다.")

    result_path = input_dir / filename
    if not result_path.exists():
        raise FileNotFoundError(result_path)

    columns = list(pd.read_csv(result_path, encoding="utf-8-sig", nrows=0).columns)
    
    # 테이블 컬럼명 매칭(이미 DB 컬럼명과 동일한 경우 유지됨)
    column_mapping = {
        "EXT_E005_  EV_001": "EXT_E005_EV_001",
        "EXT_E005_  EV_002": "EXT_E005_EV_002",
        "EXT_E005_  EV_003": "EXT_E005_EV_003",
        "EXT_E005_  EV_004": "EXT_E005_EV_004",
        "EXT_E005_  EV_005": "EXT_E005_EV_005",
        "EXT_E005_  EV_001_PATTERN": "EXT_E005_EV_001_PATTERN",
        "EXT_E005_  EV_002_PATTERN": "EXT_E005_EV_002_PATTERN",
        "EXT_E005_  EV_003_PATTERN": "EXT_E005_EV_003_PATTERN",
        "EXT_E005_  EV_004_PATTERN": "EXT_E005_EV_004_PATTERN",
        "EXT_E005_  EV_005_PATTERN": "EXT_E005_EV_005_PATTERN",
    }

    columns = [column_mapping.get(col, col) for col in columns]

    insert_sql = _make_insert_sql(columns)
    total = 0

    with get_postgre_connect() as connection:
        with connection.cursor() as cursor:
            for rule_data in pd.read_csv(
                result_path,
                encoding="utf-8-sig",
                keep_default_na=False,
                chunksize=chunk_size,
            ):
                rows = _make_chunk_rows(rule_data, columns, data_version)
                if rows:
                    cursor.executemany(insert_sql, rows)
                    total += len(rows)
                print(f"ner_rule_results_2 적재 누계: {total}건")

    return total


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("input_dir")
    parser.add_argument("--data-version", required=True)
    parser.add_argument("--create-table", action="store_true")
    parser.add_argument("--reset-table", action="store_true")
    parser.add_argument("--chunk-size", type=int, default=1000)
    args = parser.parse_args()

    if args.create_table and args.reset_table:
        parser.error("--create-table과 --reset-table은 동시에 사용할 수 없습니다.")

    if args.reset_table:
        drop_table()
        create_table()
    elif args.create_table:
        create_table()

    row_count = insert_ner_rule_results_2(
        args.input_dir,
        data_version=args.data_version,
        chunk_size=args.chunk_size,
    )
    print(f"ner_rule_results_2 적재 완료: {row_count}건")


if __name__ == "__main__":
    main()
