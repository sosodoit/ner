# -*- coding: utf-8 -*-
"""정제 대상 DB 조회와 결과 일괄 저장. 정제 규칙은 cleanup_rules를 사용한다."""
import json
import re
from itertools import groupby, islice
from pathlib import Path

from src.config import get_postgre_connect
from src.ner_review.cleanup import packed, start_run
from src.ner_review.cleanup_rules import REQUIRED_REVIEW_RULES
from src.data_processing.prepare.tagged_text import normalize_review_tags


# 대상 선정 — 원문 버전과 언론사별 검수 버전은 서로 다른 값이다.
def review_versions(directory, presses):
    versions = {}
    for path in sorted(Path(directory).glob("*.csv")):
        match = re.fullmatch(r"\d{8}_\d{6}_(.+)", path.stem)
        if not match:
            continue
        press = match[1]
        if presses and press not in presses:
            continue
        if press in versions:
            raise ValueError(f"{press}의 검수 버전이 둘 이상입니다. 버전 폴더를 확인하세요.")
        versions[press] = path.stem
    if not versions or set(presses) - versions.keys():
        raise ValueError("선택한 언론사의 검수 버전 CSV를 찾을 수 없습니다.")
    return versions


def review_rows(review_case, source_version, versions, batch_size):
    """서버 커서로 읽어 SQLite에 전달한다. 전체 문장을 메모리에 쌓지 않는다."""
    outside = review_case == "검수대상 밖"
    # 기존 검수대상은 검수화면의 오류 기사 수보다 범위가 넓다.
    # ner_human_review에 있는 미완료 문장을 검수 방법·담당자·LLM 정상/오류 구분 없이 읽는다.
    # 따라서 LLM이 정상으로 판정한 문장도 DB 상태가 미완료이면 포함한다.
    # 기사 수는 이 조건의 문장이 하나라도 있는 doc_id를 중복 제거해 센다.
    query = """
        SELECT n.sentence_id, n.data_version, n.publisher, n.doc_id, n.form,
               n.form, COALESCE(a.modified_form, n.form), a.xmin::text
        FROM public.ner_documents n
        LEFT JOIN public.ner_human_review_add a
          ON (a.data_version,a.press,a.doc_id,a.sentence_id)
             = (%s,n.publisher,n.doc_id,n.sentence_id)
        WHERE n.publisher=%s AND n.data_version=%s
          AND NOT EXISTS (
              SELECT 1 FROM public.ner_human_review h
              WHERE (h.data_version,h.press,h.doc_id,h.sentence_id)
                    = (%s,n.publisher,n.doc_id,n.sentence_id))
    """ if outside else """
        SELECT h.sentence_id,h.data_version,h.press,h.doc_id,n.form,
               n.form,
               coalesce(h.modified_form,h.original_form,n.form),h.xmin::text
        FROM public.ner_human_review h
        JOIN public.ner_documents n ON (n.doc_id,n.sentence_id)=(h.doc_id,h.sentence_id)
        WHERE h.data_version=%s AND h.press=%s AND h.review_status='미완료'
          AND n.publisher=h.press AND n.data_version=%s
    """
    with get_postgre_connect() as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        for press, version in versions.items():
            params = ((source_version,press,source_version,version) if outside
                      else (version,press,source_version))
            with connection.cursor(name="cleanup_scope") as cursor:
                cursor.itersize = batch_size
                cursor.execute(query, params)
                for row in cursor:
                    if "REVIEW_" in row[4] and normalize_review_tags(row[4]) != row[4]:
                        raise ValueError("ner_documents에 REVIEW_가 남아 있습니다. 원문 적재 정규화를 먼저 완료하세요.")
                    yield row


def start_review_run(review_case, source, source_version, presses, version_dir, output, batch_size=5000):
    """대상 문장을 먼저 고르고 필요한 기사만 작업 사본에 적재한다."""
    if review_case not in {"검수대상 밖", "기존 검수대상"}:
        raise ValueError("DB 정제 모드를 확인하세요.")
    if batch_size < 1:
        raise ValueError("한 번에 읽을 문장 수는 1 이상이어야 합니다.")
    versions = review_versions(version_dir, presses)
    # JSON 폴더명과 독립적으로 명시한 원문 DB 버전을 사용한다.
    rows = review_rows(review_case, source_version, versions, batch_size)
    try:
        db = start_run("pre", source, list(versions), [], output, review_rows=rows)
    finally:
        rows.close()
    # 첫 셀을 다시 실행한 뒤 이전 작업 사본에 잘못된 모드로 저장하는 경우를 막는다.
    context = dict(review_case=review_case, source_version=source_version, versions=versions)
    db.execute("CREATE TABLE review_context(body TEXT)")
    db.execute("INSERT INTO review_context VALUES (?)", (packed(context),))
    db.commit()
    manifest_path = Path(output) / "run.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest.update(context)
    manifest_path.write_text(packed(manifest), encoding="utf-8")
    return db


# 배치 저장 — 언론사별 기사 수를 제한해 트랜잭션과 재시도 범위를 작게 유지한다.
def save_review_batch(connection, rows, review_case, source_version, assignee, versions=None):
    if review_case == "검수대상 밖" and (
        not versions or any(row[0] != source_version for row in rows)
    ):
        raise ValueError("원본 버전 기준 작업 사본을 새로 생성한 뒤 저장하세요.")
    with connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        connection.execute("""CREATE TEMP TABLE cleanup_result (
            data_version text,press text,doc_id text,sentence_id text,source text,
            original_form text,modified_form text,row_version text,review_status text,
            PRIMARY KEY(data_version,press,doc_id,sentence_id)
        ) ON COMMIT DROP""")
        with connection.cursor() as cursor, cursor.copy("COPY cleanup_result FROM STDIN") as batch:
            for row in rows:
                batch.write_row(tuple(row))
        connection.execute("ANALYZE cleanup_result")

        # 원문 변경 또는 작업 도중 새로 등록된 검수대상은 이번 저장에서 제외한다.
        connection.execute("""DELETE FROM cleanup_result r WHERE NOT EXISTS (
            SELECT 1 FROM public.ner_documents n
            WHERE (n.doc_id,n.sentence_id)=(r.doc_id,r.sentence_id)
              AND n.publisher=r.press AND n.data_version=%s AND n.form=r.source)
        """, (source_version,))
        match = "(t.data_version,t.press,t.doc_id,t.sentence_id)=(r.data_version,r.press,r.doc_id,r.sentence_id)"
        if review_case == "검수대상 밖":
            connection.execute("""DELETE FROM cleanup_result r
                USING public.ner_human_review t
                WHERE t.press=r.press AND t.doc_id=r.doc_id AND t.sentence_id=r.sentence_id
                  AND t.data_version=ANY(%s)
            """, (list(versions.values()),))
            # 미통합 검수 버전의 행과 중복 저장하지 않는다.
            connection.execute("""DELETE FROM cleanup_result r WHERE EXISTS (
                SELECT 1 FROM public.ner_human_review_add a
                WHERE a.press=r.press AND a.doc_id=r.doc_id AND a.sentence_id=r.sentence_id
                  AND a.original_form=r.source
                  AND a.data_version=(%s::jsonb ->> r.press)
            )""", (json.dumps(versions,ensure_ascii=False),))
            # 작업 사본 이후 변경과 담당자명이 자동정제로 유지된 화면 저장을 모두 보호한다.
            # 기존 original_form은 갱신하지 않는다. 불일치는 원문 적재 상태를 바로잡은 뒤 처리한다.
            updated = connection.execute(f"""UPDATE public.ner_human_review_add t SET
                modified_form=r.modified_form,
                review_status=r.review_status,review_method='일괄처리',
                is_modified=(r.modified_form IS DISTINCT FROM r.source),
                updated_at=CASE WHEN r.review_status='완료' THEN now() END,
                change_log=COALESCE(t.change_log,'[]'::jsonb) || jsonb_build_array(
                    jsonb_build_object('작업','대상 밖 자동정제','작업자',%s::text,'시각',now(),
                                       '검수실행버전',(%s::jsonb ->> r.press),
                                       '이전값',to_jsonb(t)-'change_log',
                                       '검수문',r.modified_form,'이후상태',r.review_status))
                FROM cleanup_result r WHERE {match} AND t.xmin::text=r.row_version
                  AND t.original_form IS NOT DISTINCT FROM r.source
                  AND t.assignee = '자동정제'
                  AND NOT (
                      COALESCE(t.change_log, '[]'::jsonb) @> '[{{"작업":"추가검수 수정"}}]'::jsonb
                      OR COALESCE(t.change_log, '[]'::jsonb) @> '[{{"작업":"기사조회 수정"}}]'::jsonb
                  )
            """, (assignee,json.dumps(versions,ensure_ascii=False))).rowcount
            inserted = connection.execute("""INSERT INTO public.ner_human_review_add (
                data_version,press,doc_id,sentence_id,original_form,modified_form,
                review_status,review_method,is_modified,assignee,updated_at,change_log)
                SELECT data_version,press,doc_id,sentence_id,source,modified_form,
                       review_status,'일괄처리',modified_form IS DISTINCT FROM source,%s,
                       CASE WHEN review_status='완료' THEN now() END,
                       jsonb_build_array(jsonb_build_object('작업','대상 밖 자동정제',
                           '작업자',%s::text,'시각',now(),'검수문',modified_form,'이후상태',review_status,
                           '검수실행버전',(%s::jsonb ->> press)))
                FROM cleanup_result WHERE row_version IS NULL
                ON CONFLICT (data_version,press,doc_id,sentence_id) DO NOTHING
            """, (assignee,assignee,json.dumps(versions,ensure_ascii=False))).rowcount
        else:
            inserted = 0
            updated = connection.execute(f"""UPDATE public.ner_human_review t SET
                modified_form=r.modified_form,review_status=r.review_status,
                is_modified=(r.modified_form IS DISTINCT FROM r.source),
                updated_at=CASE WHEN r.review_status='완료' THEN now() END
                FROM cleanup_result r WHERE {match} AND t.xmin::text=r.row_version
                  AND t.review_status='미완료'
                  AND t.original_form IS NOT DISTINCT FROM r.source
            """).rowcount
    return dict(proposed=len(rows),inserted=inserted,updated=updated,
                skipped=len(rows)-inserted-updated)


def prepare_review_results(db, approved_final, review_case):
    """DB 쓰기 없이 작업 사본에 저장 예정 문장과 검수 상태를 준비한다."""
    outside = review_case == "검수대상 밖"
    # 확인한 결과를 저장할 때 재계산하지 않도록 문장과 미완료 기준을 함께 고정한다.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='review_result'").fetchone():
        db.execute("""CREATE TEMP TABLE IF NOT EXISTS cleanup_approved (
            press TEXT,doc TEXT,sid TEXT,form TEXT,PRIMARY KEY(press,doc,sid))""")
        db.execute("DELETE FROM cleanup_approved")
        db.executemany("INSERT INTO cleanup_approved VALUES (?,?,?,?)",
                       ((*key, form) for key, form in approved_final.items()))
        # 사업·호칭처럼 의미 검수가 필수인 문장은 승인 이력이 있어도 미완료로 남긴다.
        db.execute("CREATE TEMP TABLE IF NOT EXISTS cleanup_required(sid TEXT PRIMARY KEY)")
        db.execute("DELETE FROM cleanup_required")
        marks = ",".join("?" for _ in REQUIRED_REVIEW_RULES)
        db.execute(f"""INSERT INTO cleanup_required
            SELECT DISTINCT sid FROM event WHERE status='manual' AND rule IN ({marks})""",
            REQUIRED_REVIEW_RULES)
        db.execute("""CREATE TABLE review_result AS
            SELECT r.version AS data_version,r.press,r.doc AS doc_id,r.sid AS sentence_id,
                   r.source,r.source AS original_form,s.form AS modified_form,r.row_version,
                   CASE WHEN m.sid IS NOT NULL THEN '미완료'
                        WHEN a.form=s.form OR (? AND NOT EXISTS (
                       SELECT 1 FROM event e WHERE e.sid=r.sid AND e.status='manual'))
                        THEN '완료' ELSE '미완료' END AS review_status
            FROM review_input r JOIN sentence s ON s.sid=r.sid
            LEFT JOIN cleanup_approved a ON (a.press,a.doc,a.sid)=(r.press,r.doc,r.sid)
            LEFT JOIN cleanup_required m ON m.sid=r.sid
            WHERE s.form<>r.starting OR (? AND r.row_version IS NOT NULL)
               OR (? AND a.form=s.form)
               OR m.sid IS NOT NULL
        """, (outside,outside,not outside))
        db.execute("CREATE INDEX review_result_docs ON review_result(press,doc_id,sentence_id)")
        db.commit()



# 저장 후보 — 결과를 고정하고 완료한 기사 배치는 SQLite에 기록한다.
def save_review_run(db, output, approved_final, assignee, article_batch_size=500):
    output = Path(output)
    if article_batch_size < 1:
        raise ValueError("배치당 기사 수는 1 이상이어야 합니다.")
    if db.execute("SELECT count(*) FROM stage").fetchone()[0] != 4:
        raise ValueError("네 정제 단계를 먼저 실행하세요.")
    context = json.loads(db.execute("SELECT body FROM review_context").fetchone()[0])
    outside = context["review_case"] == "검수대상 밖"
    if outside and not assignee.strip():
        raise ValueError("신규 추가 검수 문장의 담당자명을 입력하세요.")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS review_save(body TEXT);
        CREATE TABLE IF NOT EXISTS review_save_batch(batch_key TEXT PRIMARY KEY,stats TEXT);
        CREATE TABLE IF NOT EXISTS review_save_options(body TEXT);
    """)
    saved = db.execute("SELECT body FROM review_save").fetchone()
    if saved:
        return json.loads(saved[0])
    options = db.execute("SELECT body FROM review_save_options").fetchone()
    if options:
        options = json.loads(options["body"])
        article_batch_size, assignee = options["article_batch_size"], options["assignee"]
    else:
        options = dict(article_batch_size=article_batch_size,assignee=assignee)
        db.execute("INSERT INTO review_save_options VALUES (?)", (packed(options),))
        db.commit()

    prepare_review_results(db, approved_final, context["review_case"])

    # 기사 경계에서만 배치를 끊는다. 한 기사의 문장들은 같은 트랜잭션으로 저장한다.
    cursor = db.execute("SELECT * FROM review_result ORDER BY press,doc_id,sentence_id")
    result = dict(review_case=context["review_case"],proposed=0,inserted=0,updated=0,skipped=0)
    with get_postgre_connect() as connection:
        for press, press_rows in groupby(cursor, key=lambda row: row["press"]):
            documents = groupby(press_rows, key=lambda row: row["doc_id"])
            while True:
                selected = [list(article_rows) for _, article_rows in islice(documents, article_batch_size)]
                if not selected:
                    break
                rows = [row for article_rows in selected for row in article_rows]
                batch_key = packed([press,rows[0]["doc_id"],rows[-1]["doc_id"]])
                saved = db.execute("SELECT stats FROM review_save_batch WHERE batch_key=?", (batch_key,)).fetchone()
                if saved:
                    stats = json.loads(saved["stats"])
                    print(press, "완료 배치 건너뜀", len(selected), "기사", flush=True)
                else:
                    stats = save_review_batch(connection, rows, context["review_case"],
                                              context["source_version"], assignee, context.get("versions"))
                    db.execute("INSERT INTO review_save_batch VALUES (?,?)", (batch_key,packed(stats)))
                    db.commit()
                    print(press, len(selected), "기사 저장", packed(stats), flush=True)
                for name in ("proposed","inserted","updated","skipped"):
                    result[name] += stats[name]
    db.execute("INSERT INTO review_save VALUES (?)", (packed(result),))
    db.commit()
    (output / "db_save.json").write_text(packed(result), encoding="utf-8")
    return result
