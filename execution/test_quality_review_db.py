"""운영 연결 없이 임시 PostgreSQL에서만 실행."""
import json
import secrets
import socket
import subprocess
from pathlib import Path

import psycopg
from contextlib import contextmanager
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from execution import quality_review_db as db

BIN = Path('C:/Program Files/PostgreSQL/18/bin')
VERSION = 'all_pass_ner_tagged_5'


@contextmanager
def cluster(root):
    data = root/'data'
    password = secrets.token_hex()
    (root/'pwd').write_text(password)
    def run(name,*args):
        subprocess.run([BIN/(name+'.exe'),'-D',data,*args],check=True,creationflags=subprocess.CREATE_NO_WINDOW)
    with socket.socket() as s:
        s.bind(('127.0.0.1',0))
        port = s.getsockname()[1]
    run('initdb','-U','tester','--locale=C','-E','UTF8','--auth=scram-sha-256','--pwfile',root/'pwd')
    run('pg_ctl','-l',root/'server.log','-o',f'-p {port} -h 127.0.0.1','-w','start')
    try:
        def connect():
            c = psycopg.connect(host='127.0.0.1',port=port,user='tester',password=password,dbname='postgres')
            assert Path(c.execute('show data_directory').fetchone()[0]).resolve()==data.resolve()
            c.commit()
            return c
        with connect() as c:
            c.execute('CREATE TABLE ner_documents(publisher text,doc_id text,sentence_id text,data_version text,form text)')
            for table in db.TABLES:
                sql = Path(f'src/postgresql/schema/{table}.sql').read_text(encoding='utf8').split(';')[0]
                c.execute(sql)
                c.execute(f'ALTER TABLE {table} ADD change_log jsonb, ADD change_source text')
            trigger = Path('src/postgresql/schema/ner_human_review.sql').read_text(encoding='utf8')
            c.execute(trigger[trigger.index('CREATE OR REPLACE FUNCTION'):trigger.index('EXECUTE FUNCTION set_ner_human_review_updated_at();')+len('EXECUTE FUNCTION set_ner_human_review_updated_at();')])
        yield connect
    finally:
        run('pg_ctl','-w','stop')


class Storage(TestCase):
    def test_storage(self):
        with TemporaryDirectory() as tmp, cluster(Path(tmp)) as local:
            exercise(self,local,Path(tmp))


def exercise(self,local,tmp_path):
    sql = Path('src/postgresql/schema/ner_quality_review_status.sql').read_text(encoding='utf8')
    with local() as busy, local() as c:
        busy.execute('SELECT * FROM ner_human_review_add')
        c.autocommit = True
        with self.assertRaises(psycopg.errors.LockNotAvailable):
            c.execute(sql)
        c.execute('ROLLBACK')
        busy.rollback()
        c.execute(sql)
    items = []
    with local() as c:
        for i in range(9):
            sid = str(i)
            r = dict(press='신문',doc_id='d',sentence_id=sid,source_version=VERSION,source_form='서울',
                     before_form='서울',record_id=sid,assignee='담당',quality_result=['이상없음','수정필요','판단보류'][i%3])
            c.execute("INSERT INTO ner_documents VALUES ('신문','d',%s,%s,'서울')",(sid,VERSION))
            if i>=3:
                table = db.TABLES[i%2]
                c.execute(f"""INSERT INTO {table} VALUES (%s,'신문','d',%s,'서울','서울','일괄처리',%s,false,'담당',now())""",
                          (VERSION,sid,'완료' if i<6 else '미완료'))
            r['review_refs'] = [list(x[:4]) for x in db.snapshot(c,r)]
            r['operation'] = db.action(r['review_refs'],r['quality_result'])
            if i==6:
                r.update(recheck_reason='원문과 저장문에서 지명 표기를 다시 대조함',proposed_form='서울')
            items.append(r)
    tmp_path = tmp_path/'20261209_test'
    directory = tmp_path/'2026-12-09'/tmp_path.parent.name/tmp_path.name
    directory.mkdir(parents=True)
    (tmp_path/'snapshot').mkdir()
    (tmp_path/'manifest.json').write_text(json.dumps(dict(version=VERSION,batches={'batch-0001':list(range(9))})))
    (tmp_path/'snapshot/documents.jsonl').write_text(''.join(json.dumps(x)+'\n' for x in items))
    (directory/'batch-0001.jsonl').write_text(''.join(json.dumps(dict(x,recorded_at='test'))+'\n' for x in items))
    patch = mock.patch.multiple(db,OUTPUT=tmp_path,prepare=lambda *_: iter(json.loads(json.dumps(items))))
    patch.start()
    self.addCleanup(patch.stop)
    assignments = {'1':'담당','2':'담당'}
    digest = db.preview(tmp_path,assignments)
    with self.assertRaises(ValueError):
        db.apply_approved(local,tmp_path,{},approved_sha256='bad',press='신문',version=VERSION)
    with local() as busy, local() as c:
        db.snapshot(busy,items[4],True)
        with self.assertRaises(ValueError):
            db.save(c,items[4])
    with self.assertRaisesRegex(ValueError,'rollback'):
        with local() as c:
            db.save(c,items[4])
            raise ValueError('rollback')
    with self.assertRaisesRegex(ValueError,'사용자 승인'):
        db.apply_approved(local,tmp_path,assignments,approved_sha256=digest,press='신문',version=VERSION)
    with local() as c, self.assertRaisesRegex(ValueError,'재검증'):
        db.save(c,dict(items[6],recheck_reason=''),approved_pending=True)
    report = db.apply_approved(local,tmp_path,assignments,approved_sha256=digest,press='신문',version=VERSION,approved_pending=True)
    assert report['complete'] and report['applied']==['1','2','4','5','6','7','8'],report
    with local() as c:
        for i,r in enumerate(items):
            x = db.snapshot(c,r)
            if i==6:
                assert x[0][2]=='완료' and x[0][9] is None and x[0][11][-1]['작업']=='일괄완료'
            elif i in (7,8):
                assert x[0][2]=='미완료' and x[0][4:8]==('서울','서울','담당','일괄처리') and x[0][9]==r['quality_result']
            elif i in (1,2,4,5):
                assert x[0][9]==r['quality_result'] and x[0][4]=='서울'
            else:
                db.check(r,x)
        with self.assertRaises(ValueError):
            db.save(c,items[4])
        r = dict(items[4],review_refs=[list(db.snapshot(c,items[4])[0][:4])])
    for actor,form in [('타인','서울'),('담당','서울 ')]:
        with self.assertRaises(ValueError):
            db.confirm(local,r,actor,form)
    db.confirm(local,r,'담당','<서울:LC>')
    with self.assertRaises(ValueError):
        db.confirm(local,r,'담당','서울')
    with local() as c:
        x = db.snapshot(c,r)[0]
        assert x[2]=='완료' and x[9]=='확인완료' and len(x[11])==2
