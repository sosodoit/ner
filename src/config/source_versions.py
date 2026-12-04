# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 원본·검수 실행 버전 연결
# * 작성일: 2026-12-04
# * 설명: 명시적 버전 매핑 및 현재 공개된 올패스 범위
# ***************************************************
SOURCE_LABELS = {'all_pass_ner_tagged_5': '올패스데이터', 'review_ner_tagged_1': '리뷰데이터1차'}
# 기존 검수 메뉴의 기본 범위. 리뷰 원본은 관리자 현황·기사조회에서만 선택한다.
VISIBLE_SOURCE_VERSION = 'all_pass_ner_tagged_5'
DERIVED_SOURCE_VERSIONS = {'20261117_191903_일간투데이': 'all_pass_ner_tagged_5', '20261117_192337_충청일보': 'all_pass_ner_tagged_5', '20261117_192958_강원일보': 'all_pass_ner_tagged_5', '20261117_193354_경기일보': 'all_pass_ner_tagged_5', '20261117_193858_경향신문': 'all_pass_ner_tagged_5', '20261117_195048_노컷뉴스': 'all_pass_ner_tagged_5', '20261117_200619_뉴스1': 'all_pass_ner_tagged_5', '20261117_205454_뉴스핌': 'all_pass_ner_tagged_5', '20261117_211815_뉴시스': 'all_pass_ner_tagged_5', '20261117_214532_디지털타임스': 'all_pass_ner_tagged_5', '20261117_215416_마이데일리': 'all_pass_ner_tagged_5', '20261117_220420_부산일보': 'all_pass_ner_tagged_5', '20261117_221226_서울신문': 'all_pass_ner_tagged_5', '20261117_222330_세계일보': 'all_pass_ner_tagged_5', '20261117_223601_스포츠경향': 'all_pass_ner_tagged_5', '20261117_224604_스포츠투데이': 'all_pass_ner_tagged_5', '20261117_225036_아시아투데이': 'all_pass_ner_tagged_5', '20261117_230351_이데일리': 'all_pass_ner_tagged_5', '20261117_233047_이투데이': 'all_pass_ner_tagged_5', '20261204_155423_강원일보': 'review_ner_tagged_1', '20261204_155423_경향신문': 'review_ner_tagged_1', '20261204_155423_스포츠투데이': 'review_ner_tagged_1', '20261204_155423_일간투데이': 'review_ner_tagged_1', '20261204_155423_충청일보': 'review_ner_tagged_1'}


def source_version(version):
    if version in SOURCE_LABELS:
        return version
    try:
        return DERIVED_SOURCE_VERSIONS[version]
    except KeyError:
        raise ValueError(f'원본 연결이 등록되지 않은 데이터 버전: {version}') from None


def source_version_sql(column):
    """개발자가 지정한 SQL 컬럼을 명시적 원본 버전으로 변환."""
    cases = []
    for source in SOURCE_LABELS:
        versions = [source, *(v for v, s in DERIVED_SOURCE_VERSIONS.items() if s == source)]
        values = ','.join("'" + v.replace("'", "''") + "'" for v in versions)
        cases.append(f"WHEN {column} IN ({values}) THEN '{source}'")
    return '(CASE ' + ' '.join(cases) + ' END)'


def visible_version_sql(column):
    return f"{source_version_sql(column)} = '{VISIBLE_SOURCE_VERSION}'"


def visible_review_versions(press=None):
    return [v for v, source in DERIVED_SOURCE_VERSIONS.items()
            if source == VISIBLE_SOURCE_VERSION and (press is None or v.rsplit('_', 1)[-1] == press)]


def scoped_review_sql(query, selected_source):
    if selected_source not in SOURCE_LABELS:
        raise ValueError('지원하지 않는 원본 버전입니다.')
    if selected_source == VISIBLE_SOURCE_VERSION:
        return query
    import re
    for column in set(re.findall(r'CASE WHEN ([a-zA-Z_][a-zA-Z_0-9.]*) IN', query)):
        query = query.replace(visible_version_sql(column),
                              f"{source_version_sql(column)} = '{selected_source}'")
    return query.replace("data_version='all_pass_ner_tagged_5'", f"data_version='{selected_source}'")
