"""운영 연결 없이 Streamlit 화면과 저장 요청을 검사한다."""
import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from execution import quality_screen as ui


class QualityScreen(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        path = root/'2026-12-09'/'신문'/'20261209_test'/'batch-0001.jsonl'
        path.parent.mkdir(parents=True)
        r = dict(press='신문',doc_id='기사',sentence_id='문장',source_version='review_ner_tagged_2',
                 schema_version=2,review_type='quality',stage='proposed',quality_result='수정필요',
                 source_form='서울 서울',before_form='서울 서울',proposed_form='서울 <서울:LC>',
                 reasons=[dict(kind='change',target='서울',position=dict(start=3,end=5),text='두 번째 지명',
                               rule_refs=[],evidence_refs=[],error_type='누락')])
        rid = hashlib.sha256(json.dumps(r,sort_keys=True).encode()).hexdigest()
        path.write_text(json.dumps(dict(r,record_id=rid)),encoding='utf8')
        self.row = dict(r,storage='ner_human_review',data_version=r['source_version'],assignee='검수자',
                        row_version='1',review_status='미완료',quality_review_status='수정필요',
                        review_method='휴먼검수',modified_form=r['before_form'],
                        event={'근거':rid,'판정':'수정필요','실행':'20261209_test','배치':'batch-0001'})
        self.save = unittest.mock.Mock(return_value=('ner_human_review',r['source_version'],'완료','2',
            r['proposed_form'],None,None,None,True,'확인완료',None,[{'결정':'채택','사유':'문맥상 지역명'}]))
        self.history = path.parent/'confirmed'
        mock = patch.multiple(ui,OUTPUT=root,queue=lambda *a:[] if self.save.called else [self.row],confirm=self.save,
                              get_authenticated_reviewer=lambda:'검수자',selected_source=lambda:r['source_version'],
                              require_review_write=lambda *a:None,invalidate_sentence=lambda *a:None)
        mock.start()
        self.addCleanup(mock.stop)

    def screen(self):
        app = AppTest.from_string("from execution.quality_screen import render_quality; render_quality('검수자')",default_timeout=15).run()
        self.assertFalse(app.exception)
        return app

    def test_decision(self):
        app = self.screen()
        self.assertEqual([e.label for e in app.expander],['애니알어시스턴트(품질검증)'])
        self.assertEqual(len(app.main.get('column')[-1].get('expander')),1)
        self.assertEqual(app.text_area[0].value,'서울 서울')
        app.button[1].click().run()
        self.save.assert_not_called()
        app.button[0].click().run()
        self.assertEqual(app.text_area[0].value,'서울 <서울:LC>')
        app.radio[0].set_value('채택')
        app.text_area[1].set_value('문맥상 지역명')
        app.button[1].click().run()
        self.assertFalse(app.exception)
        self.save.assert_called_once()
        self.assertEqual(len(list(self.history.glob('*.jsonl'))),1)
        self.assertEqual(self.save.call_args.args[1]['human_decision']['결정'],'채택')

    def test_guard(self):
        app = self.screen()
        self.row['row_version']='2'
        app.button[1].click().run()
        self.assertTrue(app.warning)
        self.save.assert_not_called()
        self.row['assignee']='타인'
        self.assertTrue(self.screen().text_area[0].disabled)
        self.row['event']['근거']='missing'
        self.assertTrue(self.screen().warning)
        self.assertFalse(self.screen().expander)

    def test_regular_pages(self):
        from src.ner_review_app.modules import review_work, reviewer_auth, source_access, review_reasons
        path = Path('src/ner_review_app/pages/review_data.py')
        page = path.read_text(encoding='utf8')
        row = dict(self.row,storage='human',original_form='서울 서울',is_modified=False,
                   source_data_version=self.row['source_version'],article_count=1)
        response = [dict(sentence_id='문장',target_span='서울',corrected_span='서울',reason='문맥 검토')]
        record = dict(row,stage='confirmed',record_id='test',result='수정완료',
                      _decided_at=datetime.now(timezone.utc),after_form=row['proposed_form'])
        histories = {review_reasons.review_reason_key(row):[record]}
        with patch.object(reviewer_auth,'authenticate_reviewer',return_value='검수자'), \
             patch.object(source_access,'selected_source',return_value=row['source_version']), \
             patch.object(review_reasons,'load_review_reasons',return_value=histories), \
             patch.multiple(review_work,load_work_presses=lambda:['신문'],load_work_articles=lambda *a:[row],
                            load_work_sentences=lambda *a:[row],load_work_evidence=lambda *a:(response,[])):
            for method in ('휴먼검수','LLM검수','일괄처리'):
                app = AppTest.from_string(f'REVIEW_WORK_METHOD={method!r}\n'+page,default_timeout=15).run()
                self.assertFalse(app.exception)
                self.assertEqual([e.label for e in app.expander],['애니알어시스턴트(수습)','애니알어시스턴트(정규)'])
                self.assertEqual(len(app.main.get('column')[-1].get('expander')),2)
                self.assertIn('두 번째 지명',[e.value for e in app.text])
                self.assertIn('문맥 검토',[e.value for e in app.text])
                self.assertFalse(app.dataframe)
