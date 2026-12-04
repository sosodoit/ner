# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 원본 버전 복합키 단계별 전환
# * 작성일: 2026-12-04
# * 설명: 동시 인덱스·외래키 준비·배치 보정·검증·원자적 기본키 전환
# ***************************************************
import argparse
import json
import re

from src.config import get_postgre_connect
from src.config.source_versions import source_version_sql


TABLES = ('ner_reviews', 'ner_rule_results')


def namespace(schema):
    if not re.fullmatch(r'[a-z_][a-z0-9_]*', schema):
        raise ValueError('스키마명을 확인하세요.')
    return '"' + schema + '"'


def inspect(connection, schema='public'):
    ns = namespace(schema)
    constraints = connection.execute('''SELECT c.conrelid::regclass::text,c.conname,
        c.contype,c.convalidated,pg_get_constraintdef(c.oid)
        FROM pg_constraint c JOIN pg_namespace n ON n.oid=c.connamespace
        WHERE n.nspname=%s AND c.conrelid IN
        (to_regclass(%s),to_regclass(%s),to_regclass(%s)) ORDER BY 1,2''',
        (schema, f'{schema}.ner_documents', f'{schema}.ner_reviews', f'{schema}.ner_rule_results')).fetchall()
    indexes = connection.execute('''SELECT t.relname,i.relname,p.indisvalid,p.indisready
        FROM pg_index p JOIN pg_class i ON i.oid=p.indexrelid
        JOIN pg_class t ON t.oid=p.indrelid JOIN pg_namespace n ON n.oid=t.relnamespace
        WHERE n.nspname=%s AND t.relname IN ('ner_documents','ner_reviews','ner_rule_results')
        ORDER BY 1,2''', (schema,)).fetchall()
    return {'schema': ns, 'constraints': constraints, 'indexes': indexes}


def create_index(connection, name, definition, schema='public'):
    ns = namespace(schema)
    existing = connection.execute('''SELECT i.indisvalid,i.indisready,pg_get_indexdef(i.indexrelid)
        FROM pg_index i WHERE i.indexrelid=to_regclass(%s)''', (f'{schema}.{name}',)).fetchone()
    if existing:
        if not all(existing[:2]):
            raise ValueError(f'유효하지 않은 인덱스 {name}: 원인 확인 후 별도 정리하세요.')
        # 동일 이름의 잘못된 인덱스를 정상 준비로 간주하지 않는다.
        if definition.split(' USING ')[-1] not in existing[2]:
            raise ValueError(f'기존 인덱스 정의가 예상과 다릅니다: {name}')
        return
    connection.execute("SET lock_timeout='500ms'")
    try:
        connection.execute(f'CREATE {definition.split(" INDEX ")[0]} INDEX CONCURRENTLY "{name}" '
                           f'ON {ns}.{definition.split(" INDEX ",1)[1]}')
    finally:
        connection.execute('RESET lock_timeout')


def indexes(connection, schema='public'):
    create_index(connection, 'uq_ner_documents_source_key',
                 'UNIQUE INDEX ner_documents USING btree (data_version, doc_id, sentence_id)', schema)
    create_index(connection, 'idx_ner_documents_legacy_id',
                 ' INDEX ner_documents USING btree (doc_id, sentence_id)', schema)


def prepare(connection, schema='public'):
    ns = namespace(schema)
    with connection.transaction():
        connection.execute("SET LOCAL lock_timeout='500ms'")
        connection.execute("SET LOCAL statement_timeout='10s'")
        for table in TABLES:
            connection.execute(f'ALTER TABLE {ns}.{table} ADD COLUMN IF NOT EXISTS source_data_version text')
        connection.execute(f'''CREATE OR REPLACE FUNCTION {ns}.ner_set_source_version()
            RETURNS trigger LANGUAGE plpgsql AS $$
            DECLARE execution_version text; expected_source text;
            BEGIN
                IF TG_TABLE_NAME='ner_reviews' THEN
                    SELECT data_version INTO execution_version FROM {ns}.ner_runs WHERE run_id=NEW.run_id;
                ELSE execution_version:=NEW.data_version;
                END IF;
                expected_source:={source_version_sql('execution_version')};
                IF expected_source IS NULL THEN
                    RAISE EXCEPTION 'Unregistered source mapping: %', execution_version;
                END IF;
                IF NEW.source_data_version IS NOT NULL AND NEW.source_data_version<>expected_source THEN
                    RAISE EXCEPTION 'Source version mismatch';
                END IF;
                NEW.source_data_version:=expected_source;
                RETURN NEW;
            END $$''')
        for table in TABLES:
            connection.execute(f'''CREATE OR REPLACE TRIGGER ner_source_version_before_write
                BEFORE INSERT OR UPDATE ON {ns}.{table}
                FOR EACH ROW EXECUTE FUNCTION {ns}.ner_set_source_version()''')
            constraints = {r[0] for r in connection.execute('''SELECT conname FROM pg_constraint
                WHERE conrelid=to_regclass(%s)''',(f'{schema}.{table}',))}
            if table + '_source_fkey' not in constraints:
                connection.execute(f'''ALTER TABLE {ns}.{table} ADD CONSTRAINT {table}_source_fkey
                    FOREIGN KEY (source_data_version,doc_id,sentence_id)
                    REFERENCES {ns}.ner_documents(data_version,doc_id,sentence_id) NOT VALID''')
            if table + '_source_not_null' not in constraints:
                connection.execute(f'''ALTER TABLE {ns}.{table} ADD CONSTRAINT {table}_source_not_null
                    CHECK (source_data_version IS NOT NULL) NOT VALID''')


def backfill(connection, schema='public', batch_size=1000):
    if not 1 <= batch_size <= 10000:
        raise ValueError('배치 크기는 1~10000입니다.')
    ns=namespace(schema)
    result={}
    for table in TABLES:
        create_index(connection, table + '_source_pending',
                     f' INDEX {table} USING btree (source_data_version) WHERE (source_data_version IS NULL)', schema)
        total=0
        while True:
            with connection.transaction():
                connection.execute("SET LOCAL lock_timeout='500ms'")
                connection.execute("SET LOCAL statement_timeout='5s'")
                connection.execute('SET LOCAL enable_seqscan=off')
                changed=connection.execute(f'''WITH batch AS (
                    SELECT ctid FROM {ns}.{table} WHERE source_data_version IS NULL
                    LIMIT %s FOR UPDATE SKIP LOCKED
                ) UPDATE {ns}.{table} t SET source_data_version=NULL
                  FROM batch b WHERE t.ctid=b.ctid RETURNING t.source_data_version''',(batch_size,)).fetchall()
            total+=len(changed)
            if total and total % 50000 == 0:
                print(f'{table}: source versions filled {total}', flush=True)
            if not changed:
                # SKIP LOCKED로 제외한 행을 보정 완료로 오인하지 않는다.
                pending=connection.execute(f'SELECT EXISTS(SELECT 1 FROM {ns}.{table} WHERE source_data_version IS NULL)').fetchone()[0]
                if pending:
                    raise ValueError(f'{table}: 잠긴 미보정 행이 남아 있습니다. 이후 backfill을 재실행하세요.')
                break
        result[table]=total
    return result


def validate(connection, schema='public'):
    ns=namespace(schema)
    for table in TABLES:
        for constraint in (table + '_source_fkey', table + '_source_not_null'):
            with connection.transaction():
                connection.execute("SET LOCAL lock_timeout='500ms'")
                connection.execute("SET LOCAL statement_timeout='120s'")
                connection.execute(f'ALTER TABLE {ns}.{table} VALIDATE CONSTRAINT {constraint}')


def cutover(connection, schema='public'):
    ns=namespace(schema)
    with connection.transaction():
        connection.execute("SET LOCAL lock_timeout='500ms'")
        connection.execute("SET LOCAL statement_timeout='15s'")
        # 관측과 DDL 사이에 새 참조가 추가되지 않도록 같은 트랜잭션에서 고정.
        connection.execute(f'LOCK TABLE {ns}.ner_documents,{ns}.ner_reviews,{ns}.ner_rule_results IN ACCESS EXCLUSIVE MODE')
        for table in TABLES:
            validated={r[0] for r in connection.execute('''SELECT conname FROM pg_constraint
                WHERE conrelid=to_regclass(%s) AND convalidated''',(f'{schema}.{table}',))}
            if not {table+'_source_fkey', table+'_source_not_null'} <= validated:
                raise ValueError('새 외래키와 NOT NULL 검증을 먼저 완료하세요.')
        actual=connection.execute('''SELECT conrelid::regclass::text,conname
            FROM pg_constraint WHERE contype='f' AND confrelid=to_regclass(%s)
            AND confkey=(SELECT conkey FROM pg_constraint
                         WHERE conrelid=to_regclass(%s) AND contype='p')''',
            (f'{schema}.ner_documents',f'{schema}.ner_documents')).fetchall()
        expected={(f'{schema}.ner_reviews','ner_reviews_doc_id_sentence_id_fkey'),
                  (f'{schema}.ner_rule_results','ner_rule_results_doc_id_sentence_id_fkey')}
        normalized={(t if '.' in t else schema+'.'+t,n) for t,n in actual}
        if normalized != expected:
            raise ValueError(f'기존 외래키 구성이 변경되었습니다: {normalized}')
        for table in TABLES:
            connection.execute(f'ALTER TABLE {ns}.{table} DROP CONSTRAINT {table}_doc_id_sentence_id_fkey')
            connection.execute(f'ALTER TABLE {ns}.{table} ALTER COLUMN source_data_version SET NOT NULL')
        connection.execute(f'ALTER TABLE {ns}.ner_documents DROP CONSTRAINT ner_documents_pkey')
        connection.execute(f'''ALTER TABLE {ns}.ner_documents ADD CONSTRAINT ner_documents_pkey
            PRIMARY KEY USING INDEX uq_ner_documents_source_key''')


def main():
    parser=argparse.ArgumentParser(description='원본 복합키 단계별 전환. 운영 실행 전 검수·적재 중단 및 코드 반영 절차 확인 필요.')
    parser.add_argument('phase',choices=['inspect','indexes','prepare','backfill','validate','cutover'])
    parser.add_argument('--batch-size',type=int,default=1000)
    parser.add_argument('--confirm-maintenance',action='store_true')
    args=parser.parse_args()
    if args.phase!='inspect' and not args.confirm_maintenance:
        parser.error('DB 변경은 검수·적재 적용 시점 확인 후 --confirm-maintenance를 지정하세요.')
    with get_postgre_connect() as connection:
        connection.autocommit=True
        connection.execute("SET application_name='ner_source_version_migration'")
        if args.phase=='inspect':
            connection.execute('BEGIN READ ONLY')
            connection.execute("SET LOCAL statement_timeout='5s'")
            try:
                result=inspect(connection)
            finally:
                connection.execute('ROLLBACK')
        elif args.phase=='backfill':
            result=backfill(connection,batch_size=args.batch_size)
        else:
            result=globals()[args.phase](connection)
    print(json.dumps(result,ensure_ascii=False,default=str))


if __name__=='__main__':
    main()
