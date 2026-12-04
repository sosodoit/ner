# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 기사 최종 검수 결과 조회 및 편집
# * 작성일: 2026-12-02
# * 설명: 전체 원문에 완료 결과 반영, 진행 상태 표시, 관리자 수정
# ***************************************************
import re
from src.config.source_versions import VISIBLE_SOURCE_VERSION, source_version, visible_version_sql, scoped_review_sql
from src.ner_review_app.modules.source_access import require_source_access
from src.ner_review_app.modules.postgredb import get_postgre_connect
from src.ner_review_app.modules.reviewer_auth import is_review_admin
from src.ner_review_app.modules.review_snapshot import save_human_review
from src.ner_review_app.modules.additional_reviews import save_added_review


PRESS_BY_PREFIX = {
    'NIRW2600000001':'노컷뉴스','NIRW2600000002':'마이데일리',
    'NLRW2600000001':'강원일보','NLRW2600000002':'경기일보','NLRW2600000003':'부산일보','NLRW2600000004':'충청일보',
    'NPRW2600000001':'디지털타임스','NPRW2600000002':'스포츠경향','NPRW2600000003':'스포츠투데이',
    'NPRW2600000004':'이데일리','NPRW2600000005':'이투데이',
    'NWRW2600000001':'경향신문','NWRW2600000002':'서울신문','NWRW2600000003':'세계일보',
    'NWRW2600000004':'아시아투데이','NWRW2600000005':'일간투데이',
    'NZRW2600000001':'뉴스1','NZRW2600000002':'뉴스핌','NZRW2600000003':'뉴시스',
}


def press_from_id(value):
    match = re.match(r'^([A-Za-z]{4}\d{10})(?:\.|$)',value.strip())
    return PRESS_BY_PREFIX.get(match[1].upper()) if match else None


def version_key(value):
    return tuple((1,int(part)) if part.isdigit() else (0,part.lower()) for part in re.split(r'(\d+)',str(value)))


def result_key(row):
    return (row['updated_at'].timestamp() if row.get('updated_at') else float('-inf'),
            version_key(row['data_version']), row['storage']=='add')


def review_name(row):
    if row['storage']=='add' or row.get('review_method')=='일괄처리':
        return '자동검수'
    return {'LLM검수':'휴먼검수','휴먼검수':'계엄기사'}.get(row.get('review_method'),'휴먼검수')


def resolve_sentence(source, reviews, snapshot):
    valid = [r for r in reviews if r['original_form']==source['form']
             and source_version(r['data_version'])==source['data_version']]
    completed = [r for r in valid if r['review_status']=='완료']
    final = max(completed,key=result_key) if completed else None
    final_form = (final['modified_form'] if final['is_modified'] and final['modified_form'] is not None
                  else source['form']) if final else source['form']
    latest = {}
    for r in valid:
        name = review_name(r)
        if name not in latest or (version_key(r['data_version']),result_key(r)) > (version_key(latest[name]['data_version']),result_key(latest[name])):
            latest[name] = r
    labels = []
    for name,r in sorted(latest.items()):
        status = ('수정완료' if r['is_modified'] else '이상없음') if r['review_status']=='완료' else '검수중'
        labels.append(f'{name} · {status}')
    pending = [r for r in latest.values() if r['review_status']!='완료']
    target = max(pending,key=lambda r:(version_key(r['data_version']),result_key(r))) if pending else final
    if target is None:
        target = dict(storage='add',data_version=source['data_version'],press=source['publisher'],
            doc_id=source['doc_id'],sentence_id=source['sentence_id'],original_form=source['form'],
            modified_form=source['form'],review_method='LLM검수',review_status='미완료',is_modified=False,
            assignee=None,row_version=None)
    target = dict(target,review_snapshot=snapshot,source_data_version=source['data_version'])
    blocked = target['row_version'] is None and str(source['data_version']) in snapshot['add']
    return dict(source,press=source['publisher'],final_form=final_form,labels=labels or ['미검수'],
                edit_row=target,review_snapshot=snapshot,editable=not blocked)


def load_article_view(press, doc_id, sentence_id=None, selected_source=VISIBLE_SOURCE_VERSION):
    require_source_access(selected_source)
    with get_postgre_connect() as conn:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        documents = conn.execute('''SELECT d.*,d.xmin::text AS row_version FROM public.ner_documents d
            WHERE publisher=%s AND doc_id=%s AND data_version=%s ORDER BY sentence_id''',(press,doc_id,selected_source)).fetchall()
        if not documents:
            return []
        reviews = []
        for storage,table in [('human','ner_human_review'),('add','ner_human_review_add')]:
            rows = conn.execute(f'''SELECT data_version,press,doc_id,sentence_id,original_form,modified_form,
                review_method,review_status,is_modified,assignee,updated_at,xmin::text AS row_version
                FROM public.{table} WHERE press=%s AND doc_id=%s AND {scoped_review_sql(visible_version_sql('data_version'), selected_source)}''',(press,doc_id)).fetchall()
            reviews.extend(dict(r,storage=storage) for r in rows)
        if selected_source != VISIBLE_SOURCE_VERSION:
            reviews = []  # 이번 공개 범위는 원본·룰 조회만
    snapshots, by_sentence = {}, {}
    for storage,rows in [('documents',documents),('human',[r for r in reviews if r['storage']=='human']),
                         ('add',[r for r in reviews if r['storage']=='add'])]:
        for r in rows:
            token = snapshots.setdefault(r['sentence_id'],dict(documents={},human={},add={}))
            token[storage][str(r['data_version'])] = r['row_version']
    for r in reviews:
        by_sentence.setdefault(r['sentence_id'],[]).append(r)
    latest_version = max((r['data_version'] for r in documents),key=version_key)
    result = []
    for source in documents:
        if source['data_version']!=latest_version or sentence_id is not None and source['sentence_id']!=sentence_id:
            continue
        result.append(resolve_sentence(source,by_sentence.get(source['sentence_id'],[]),snapshots[source['sentence_id']]))
        if selected_source != VISIBLE_SOURCE_VERSION:
            result[-1]['editable'] = False
    result.sort(key=lambda row: tuple(
        (0,int(part)) if part.isdigit() else (1,part)
        for part in row['sentence_id'].split('.')
    ))
    return result


def save_article_sentence(row, form, reviewer, no_issue=False):
    if row.get('data_version') != VISIBLE_SOURCE_VERSION:
        raise PermissionError('리뷰데이터1차는 조회 전용입니다.')
    if not is_review_admin(reviewer):
        raise ValueError('기사조회 전체 편집 권한이 없습니다.')
    if not row['editable']:
        raise ValueError('현재 원문과 다른 기존 검수행이 있어 먼저 버전 정합성을 확인해야 합니다.')
    if not isinstance(form,str) or (form!=row['form'])==no_issue:
        raise ValueError('수정한 문장은 수정완료를, 원문과 같은 문장은 이상없음을 눌러주세요.')
    target = row['edit_row']
    if target['storage']=='human':
        save_human_review(target,form,'완료',reviewer,operation='기사조회 수정')
    else:
        save_added_review(target,form,'완료',reviewer,allow_insert=target['row_version'] is None,operation='기사조회 수정')
