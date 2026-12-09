# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: ner_documents 적재
# * 설명:
# * - 테이블 생성 후 적재
# * - python -m src.postgresql.insert.ner_documents data/test/test_data_v2/강원일보.json --create-table
# * - 기존 테이블 삭제 후 재생성
# * - python -m src.postgresql.insert.ner_documents data/test/test_data_v2/강원일보.json --reset-table
# * - 데이터만 적재
# * - python -m src.postgresql.insert.ner_documents data/test/test_data_v2/강원일보.json
# ***************************************************
import json
import argparse
import pickle
from datetime import datetime, timezone
from pathlib import Path
from psycopg.types.json import Jsonb
from src.config import get_postgre_connect
from src.data_processing.prepare.tagged_text import normalize_review_tags
from src.postgresql.article_status import register_articles

BASE_DIR = Path(__file__).resolve().parents[3]
SCHEMA_PATH = BASE_DIR / "src/postgresql/schema/ner_documents.sql"

# 테이블 생성
def create_table():
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with get_postgre_connect() as connection:
        connection.execute(schema_sql)
    print("ner_documents 테이블 생성 완료")

# 테이블 삭제
def drop_table():
    with get_postgre_connect() as connection:
        connection.execute("DROP TABLE IF EXISTS ner_documents")
    print("ner_documents 테이블 삭제 완료")

# 정보 추출
def make_document_rows(input_path, data_version=None):
    if not data_version:
        raise ValueError("data_version 인자가 필요합니다.")
    input_path = Path(input_path)
    if input_path.suffix == ".pkl":
        with input_path.open("rb") as file:
            input_data = pickle.load(file)
    else:
        input_data = json.loads(input_path.read_text(encoding="utf-8-sig"))
    corpus_metadata = Jsonb(input_data.get("metadata"))
    rows = []

    for document_order, document in enumerate(input_data["document"], start=1):
        document_metadata = document.get("metadata", {})

        for paragraph_order, paragraph in enumerate(document["paragraph"], start=1):
            for sentence_order, sentence in enumerate(paragraph["sentence"], start=1):
                # DB 원문은 적재 시점에 REVIEW_ 표기를 제거한 값으로 확정한다.
                # 태그 자체와 기사 본문은 보존하며 JSON·PKL 입력에 같은 기준을 적용한다.
                form = sentence["form"]
                if "REVIEW_" in form:
                    form = normalize_review_tags(form)
                rows.append(
                    (
                        data_version,
                        document["id"],
                        document_order,
                        paragraph["id"],
                        sentence["id"],
                        corpus_metadata,
                        document_metadata.get("title"),
                        document_metadata.get("author"),
                        document_metadata.get("publisher"),
                        document_metadata.get("date"),
                        document_metadata.get("topic"),
                        document_metadata.get("original_topic"),
                        form,
                        paragraph_order,
                        sentence_order,
                    )
                )

    return rows

# 적재
def insert_ner_documents(input_path, data_version=None, *, track_status=False):
    rows = make_document_rows(input_path, data_version=data_version)
    if not rows:
        return 0

    with get_postgre_connect() as connection:
        version_key_ready = connection.execute("""
            SELECT EXISTS (
                SELECT 1 FROM pg_index i
                WHERE i.indrelid='ner_documents'::regclass
                  AND i.indisunique AND i.indisvalid AND i.indisready
                  AND i.indpred IS NULL AND i.indexprs IS NULL
                  AND i.indnkeyatts=3
                  AND (SELECT array_agg(a.attname::text ORDER BY k.ordinality)
                       FROM unnest(i.indkey::smallint[]) WITH ORDINALITY k(attnum,ordinality)
                       JOIN pg_attribute a ON a.attrelid=i.indrelid AND a.attnum=k.attnum
                       WHERE k.ordinality<=i.indnkeyatts)
                      = ARRAY['data_version','doc_id','sentence_id']::text[]
            )
        """).fetchone()[0]
    conflict_columns = 'data_version, doc_id, sentence_id' if version_key_ready else 'doc_id, sentence_id'
    insert_sql = f"""
        INSERT INTO ner_documents (
            data_version,
            doc_id,
            document_order,
            paragraph_id,
            sentence_id,
            corpus_metadata,
            document_title,
            author,
            publisher,
            date,
            topic,
            original_topic,
            form,
            paragraph_order,
            sentence_order
        )
        VALUES (
            %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s
        )
        ON CONFLICT ({conflict_columns}) DO UPDATE SET
            document_order = EXCLUDED.document_order,
            paragraph_id = EXCLUDED.paragraph_id,
            corpus_metadata = EXCLUDED.corpus_metadata,
            document_title = EXCLUDED.document_title,
            author = EXCLUDED.author,
            publisher = EXCLUDED.publisher,
            date = EXCLUDED.date,
            topic = EXCLUDED.topic,
            original_topic = EXCLUDED.original_topic,
            form = EXCLUDED.form,
            paragraph_order = EXCLUDED.paragraph_order,
            sentence_order = EXCLUDED.sentence_order
        WHERE ner_documents.data_version = EXCLUDED.data_version
    """

    with get_postgre_connect() as connection:
        with connection.cursor() as cursor:
            if track_status:
                register_articles(connection, data_version, list({row[1] for row in rows}))
            cursor.executemany(insert_sql, rows)
            if cursor.rowcount != len(rows):
                raise ValueError('다른 원본 버전의 동일 ID가 있습니다. 원본 복합키 전환 후 재적재하세요.')
            if track_status:
                register_articles(connection, data_version, list({row[1] for row in rows}),
                                  added_at=datetime.now(timezone.utc))

    return len(rows)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("input_path")
    parser.add_argument("--data-version", required=True)
    parser.add_argument("--track-status", action="store_true", help="상태 테이블 반영 후 기사 상태 기록")
    parser.add_argument("--create-table", action="store_true", help="테이블 생성")
    parser.add_argument("--reset-table", action="store_true", help="기존 테이블 삭제 후 재생성")
    args = parser.parse_args()

    if args.create_table and args.reset_table:
        parser.error("--create-table과 --reset-table은 동시에 사용할 수 없습니다.")

    if args.reset_table:
        drop_table()
        create_table()

    elif args.create_table:
        create_table()

    row_count = insert_ner_documents(args.input_path, data_version=args.data_version, track_status=args.track_status)
    print(f"ner_documents 적재 완료: {row_count}건")


if __name__ == "__main__":
    main()
