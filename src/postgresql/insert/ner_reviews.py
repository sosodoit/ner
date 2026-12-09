# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: ner_reviews 적재
# * 설명: NER 검토 결과 Parquet의 테이블 생성, 삭제, 적재
# ***************************************************
import argparse
from src.config.source_versions import source_version
import pandas as pd
from pathlib import Path
from contextlib import ExitStack
from src.config import get_postgre_connect
from src.postgresql.article_status import article_stage, refresh_article_status, set_article_status


BASE_DIR = Path(__file__).resolve().parents[3]
SCHEMA_PATH = BASE_DIR / "src/postgresql/schema/ner_reviews.sql"
PARQUET_NAME = "ner_reviews.parquet"
CSV_NAME = "ner_reviews.csv"
COLUMNS = (
    "run_id", "doc_id", "sentence_id", "entity_id", "target_span", "target_type",
    "corrected_span", "error_lv1", "error_lv2", "reason", "review_needed",
    "llm_review_status", "review_status", "load_dt",
)


def create_table():
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with get_postgre_connect() as connection:
        connection.execute(schema_sql)
    print("ner_reviews 테이블 생성 완료")


def drop_table():
    with get_postgre_connect() as connection:
        connection.execute("DROP TABLE IF EXISTS ner_reviews")
    print("ner_reviews 테이블 삭제 완료")


def _resolve_input(input_path):
    input_path = Path(input_path)
    if not input_path.is_dir():
        return input_path
    parquet_path = input_path / PARQUET_NAME
    csv_path = input_path / CSV_NAME
    if parquet_path.exists():
        return parquet_path
    return csv_path


def make_review_rows(input_path, run_id=None):
    input_path = _resolve_input(input_path)
    data = pd.read_parquet(input_path) if input_path.suffix == ".parquet" else pd.read_csv(input_path)
    if "run_id" not in data.columns:
        if run_id is None:
            raise ValueError("CSV 입력에는 run_id가 없어 run_id 인자가 필요합니다.")
        data["run_id"] = run_id
    for column in COLUMNS:
        if column not in data.columns:
            data[column] = None
    return [
        tuple(None if pd.isna(value) else value for value in row)
        for row in data[list(COLUMNS)].itertuples(index=False, name=None)
    ]


def insert_ner_reviews(input_path, run_id=None, *, track_status=False):
    rows = make_review_rows(input_path, run_id=run_id)
    if not rows:
        return 0

    insert_columns = list(COLUMNS)
    articles = {}
    with get_postgre_connect() as connection:
        source_ready = connection.execute("""SELECT EXISTS (
            SELECT 1 FROM pg_attribute WHERE attrelid='ner_reviews'::regclass
            AND attname='source_data_version' AND NOT attisdropped)""").fetchone()[0]
        if source_ready:
            run_ids = sorted({row[0] for row in rows})
            run_versions = dict(connection.execute(
                'SELECT run_id,data_version FROM ner_runs WHERE run_id=ANY(%s)', (run_ids,)).fetchall())
            missing = set(run_ids) - run_versions.keys()
            if missing:
                raise ValueError('원본 연결을 확인할 실행 정보가 없습니다.')
            rows = [(*row, source_version(run_versions[row[0]])) for row in rows]
            insert_columns.append('source_data_version')
            if track_status:
                for row in rows:
                    articles.setdefault(run_versions[row[0]], set()).add(row[1])
        elif track_status:
            raise ValueError('상태 기록에는 ner_reviews.source_data_version이 필요합니다.')
    placeholders = ", ".join(["%s"] * len(insert_columns))
    insert_sql = f"""
        INSERT INTO ner_reviews ({', '.join(insert_columns)})
        VALUES ({placeholders})
        ON CONFLICT (run_id, doc_id, sentence_id, entity_id) DO UPDATE SET
            target_span = EXCLUDED.target_span,
            target_type = EXCLUDED.target_type,
            corrected_span = EXCLUDED.corrected_span,
            error_lv1 = EXCLUDED.error_lv1,
            error_lv2 = EXCLUDED.error_lv2,
            reason = EXCLUDED.reason,
            review_needed = EXCLUDED.review_needed,
            llm_review_status = EXCLUDED.llm_review_status,
            review_status = EXCLUDED.review_status,
            load_dt = EXCLUDED.load_dt
    """

    with ExitStack() as stages, get_postgre_connect() as connection:
        if track_status:
            for version, ids in articles.items():
                stages.enter_context(article_stage(version, 'response', list(ids), enabled=True, preserve_failures=True))
        with connection.cursor() as cursor:
            entity_rows = [row for row in rows if row[3] is not None]
            missing_rows = [row for row in rows if row[3] is None]
            if entity_rows:
                cursor.executemany(insert_sql, entity_rows)
            if missing_rows:
                missing_sql = insert_sql.replace(
                    'ON CONFLICT (run_id, doc_id, sentence_id, entity_id)',
                    'ON CONFLICT (run_id, doc_id, sentence_id, target_span) WHERE entity_id IS NULL',
                )
                cursor.executemany(missing_sql, missing_rows)
            if track_status:
                for version, ids in articles.items():
                    response_runs = list({row[0] for row in rows if run_versions[row[0]] == version})
                    for row in rows:
                        if run_versions[row[0]] == version and row[11] == 'unreviewed':
                            set_article_status(connection, version, 'response', [row[1]], '실패',
                                               error=row[9] or 'Response 처리 실패 결과')
                    refresh_article_status(connection, version, 'response', list(ids), response_run_ids=response_runs)

    return len(rows)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("input_path")
    parser.add_argument("--run-id")
    parser.add_argument("--track-status", action="store_true", help="상태 테이블 반영 후 기사 상태 기록")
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

    row_count = insert_ner_reviews(args.input_path, run_id=args.run_id, track_status=args.track_status)
    print(f"ner_reviews 적재 완료: {row_count}건")


if __name__ == "__main__":
    main()
