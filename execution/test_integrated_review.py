"""임시 PostgreSQL에서만 통합검수와 기존 검수방식 완료 집계를 대조한다."""
from tempfile import TemporaryDirectory
from unittest import TestCase
from execution.test_quality_review_db import cluster
from execution import integrated_review as ir
from src.ner_review_app.modules.review_targets import method_status_ctes
from pathlib import Path
import hashlib

VERSION='review_ner_tagged_1'
PRESS='강원일보'
FORM='<당시: DT> 상황이다.'


def item(sid):
    rule=next(x for x in ir.rows(ir.RULES) if x['rule_id']=='C024')
    return dict(press=PRESS,source_version=VERSION,doc_id='d',sentence_id=sid,source_form=FORM,
                before_form=FORM,proposed_form='당시 상황이다.',review_refs=[],record_id=sid,
                assignee='담당',quality_result='수정필요',context_checked=True,reverified=True,
                recheck_reason='당시는 앞 문장 시점을 가리킨다.',conflict=False,
                changes=[dict(start=0,end=2,rule='C024',version=rule['version'],original='<당시: DT>',
                              replacement='당시',reason=rule['decision'])])


class Integrated(TestCase):
    def test_block(self):
        for change in [dict(conflict=True),dict(reverified=False),dict(context_checked=False),
                       dict(quality_result='판단보류'),dict(proposed_form='내용 변경'),dict(changes=[])]:
            with self.assertRaises(ValueError):
                ir.approval([dict(item('s'),**change)],PRESS,VERSION)
        with self.assertRaises(ValueError):
            ir.apply_approved(None,[item('s')],press=PRESS,version=VERSION,approved_sha256='bad')

    def test_original_methods(self):
        with TemporaryDirectory() as tmp,cluster(Path(tmp)) as connect:
            tools=['LLM검수','휴먼검수','일괄처리']
            items=[item(str(i)) for i in range(5)]
            with connect() as c:
                c.autocommit=True
                c.execute(Path('src/postgresql/schema/ner_quality_review_status.sql').read_text(encoding='utf8'))
                for j,x in enumerate(items):
                    c.execute('INSERT INTO ner_documents VALUES (%s,%s,%s,%s,%s)',(PRESS,'d',str(j),VERSION,FORM))
                    if j<4:
                        c.execute("""INSERT INTO ner_human_review
                           (press,doc_id,sentence_id,data_version,original_form,modified_form,review_method,assignee,review_status)
                           VALUES (%s,'d',%s,%s,%s,%s,%s,'담당',%s)""",
                           (PRESS,str(j),VERSION,FORM,FORM,tools[j%3],'미완료' if j<3 else '완료'))
                    x['review_refs']=[list(a[:4]) for a in ir.db.snapshot(c,x)]
            def stats():
                with connect() as c:
                    return c.execute('WITH '+method_status_ctes('ner_human_review')+
                        ' SELECT review_method,target_sentences,completed_sentences,completed FROM method_articles ORDER BY 1').fetchall()
            self.assertEqual(sum(x[2] for x in stats()),1)
            with self.assertRaises(ValueError):
                ir.approval(items,PRESS,VERSION)
            for batch,pending in [(items[3:],False),(items[:3],True)]:
                sha=hashlib.sha256(ir.approval(batch,PRESS,VERSION,pending=pending)).hexdigest()
                ir.apply_approved(connect,batch,press=PRESS,version=VERSION,approved_sha256=sha,approved_pending=pending)
            self.assertEqual(set(stats()),{('LLM검수',2,2,True),('휴먼검수',1,1,True),('일괄처리',1,1,True)})
            with connect() as c:
                self.assertEqual(c.execute('select review_method,review_status from ner_human_review_add').fetchall(),[('일괄처리','완료')])
                self.assertEqual(c.execute('select distinct form from ner_documents').fetchall(),[(FORM,)])
            with self.assertRaises(ValueError):
                ir.apply_approved(connect,batch,press=PRESS,version=VERSION,approved_sha256=sha,approved_pending=True)
