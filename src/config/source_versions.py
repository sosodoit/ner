# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 원본·검수 실행 버전 연결
# * 작성일: 2026-12-04
# * 설명: 명시적 버전 매핑 및 현재 공개된 올패스 범위
# ***************************************************
# 화면의 차수 묶음과 실제 원본 버전을 구분한다. 버전은 숫자로 변환하지 않는다.
REVIEW_VERSION_GROUPS = {
    '리뷰데이터1차': ('review_ner_tagged_1', 'review_ner_tagged_1.1'),
    '리뷰데이터2차': ('review_ner_tagged_2',),
    '리뷰데이터3차': ('review_ner_tagged_3',),
}
REVIEW_ALL_VERSION = 'review_ner_tagged_all'
SOURCE_LABELS = {
    'all_pass_ner_tagged_5': '올패스데이터',
    REVIEW_ALL_VERSION: '리뷰데이터 전체',
    **{versions[0]: label for label, versions in REVIEW_VERSION_GROUPS.items() if versions},
}
# 다른 프로세스(검수현황 등)에서도 새 실행 연결을 사용하려면 manifest 경로를 여기에 추가한다.
REVIEW_MANIFEST_PATHS = (
    'data/filter/rule_detect_data/review_ner_tagged_1.1/20261208_191312/manifest.json',
    'data/filter/rule_detect_data/review_ner_tagged_2/20261208_191642/manifest.json',
)


def review_source_versions():
    return tuple(dict.fromkeys(version for versions in REVIEW_VERSION_GROUPS.values() for version in versions))


def original_source_versions():
    return (VISIBLE_SOURCE_VERSION, *review_source_versions())


def selected_source_versions(selection):
    """조회 선택값을 실제 원본 버전 목록으로 확장한다. 처리에는 source_version을 사용한다."""
    if selection == REVIEW_ALL_VERSION:
        return review_source_versions()
    for label, versions in REVIEW_VERSION_GROUPS.items():
        if selection == label or (versions and selection == versions[0]):
            return versions
    return (source_version(selection),)


def register_review_manifest(manifest):
    """이번 실행의 manifest로 실행 버전→실제 원본 연결을 등록한다. 파일은 변경하지 않는다."""
    if not isinstance(manifest, dict):
        import json
        from pathlib import Path
        path = Path(manifest)
        if not path.is_absolute():
            path = Path(__file__).resolve().parents[2] / path
        manifest = json.loads(path.read_text(encoding='utf-8'))
    source = manifest['source_data_version']
    if source not in review_source_versions():
        raise ValueError(f'리뷰 원본 버전을 REVIEW_VERSION_GROUPS에 등록하세요: {source}')
    for item in manifest['presses']:
        version = item['data_version']
        previous = DERIVED_SOURCE_VERSIONS.get(version)
        if previous is not None and previous != source:
            raise ValueError(f'다른 원본에 연결된 실행 버전입니다: {version}')
    DERIVED_SOURCE_VERSIONS.update({item['data_version']: source for item in manifest['presses']})

# 기존 검수 메뉴의 기본 범위. 리뷰 원본은 관리자 현황·기사조회에서만 선택한다.
VISIBLE_SOURCE_VERSION = 'all_pass_ner_tagged_5'
DERIVED_SOURCE_VERSIONS = {'20261117_191903_일간투데이': 'all_pass_ner_tagged_5', '20261117_192337_충청일보': 'all_pass_ner_tagged_5', '20261117_192958_강원일보': 'all_pass_ner_tagged_5', '20261117_193354_경기일보': 'all_pass_ner_tagged_5', '20261117_193858_경향신문': 'all_pass_ner_tagged_5', '20261117_195048_노컷뉴스': 'all_pass_ner_tagged_5', '20261117_200619_뉴스1': 'all_pass_ner_tagged_5', '20261117_205454_뉴스핌': 'all_pass_ner_tagged_5', '20261117_211815_뉴시스': 'all_pass_ner_tagged_5', '20261117_214532_디지털타임스': 'all_pass_ner_tagged_5', '20261117_215416_마이데일리': 'all_pass_ner_tagged_5', '20261117_220420_부산일보': 'all_pass_ner_tagged_5', '20261117_221226_서울신문': 'all_pass_ner_tagged_5', '20261117_222330_세계일보': 'all_pass_ner_tagged_5', '20261117_223601_스포츠경향': 'all_pass_ner_tagged_5', '20261117_224604_스포츠투데이': 'all_pass_ner_tagged_5', '20261117_225036_아시아투데이': 'all_pass_ner_tagged_5', '20261117_230351_이데일리': 'all_pass_ner_tagged_5', '20261117_233047_이투데이': 'all_pass_ner_tagged_5', '20261204_155423_강원일보': 'review_ner_tagged_1', '20261204_155423_경향신문': 'review_ner_tagged_1', '20261204_155423_스포츠투데이': 'review_ner_tagged_1', '20261204_155423_일간투데이': 'review_ner_tagged_1', '20261204_155423_충청일보': 'review_ner_tagged_1'}


def source_version(version):
    if version in original_source_versions():
        return version
    try:
        return DERIVED_SOURCE_VERSIONS[version]
    except KeyError:
        raise ValueError(f'원본 연결이 등록되지 않은 데이터 버전: {version}') from None


def source_version_sql(column):
    """개발자가 지정한 SQL 컬럼을 명시적 원본 버전으로 변환."""
    cases = []
    for source in original_source_versions():
        versions = [source, *(v for v, s in DERIVED_SOURCE_VERSIONS.items() if s == source)]
        values = ','.join("'" + v.replace("'", "''") + "'" for v in versions)
        cases.append(f"WHEN {column} IN ({values}) THEN '{source}'")
    return '(CASE ' + ' '.join(cases) + ' END)'


def response_press_sql(alias='run'):
    """실행 버전의 언론사를 사용하고 과거 실행 ID는 호환 조회한다."""
    return (f"COALESCE(substring({alias}.data_version FROM '^[0-9]{{8}}_[0-9]{{6}}_(.+)$'), "
            f"NULLIF(split_part({alias}.run_id, '_', 7), ''))")


def visible_version_sql(column):
    return f"{source_version_sql(column)} = '{VISIBLE_SOURCE_VERSION}'"


def visible_review_versions(press=None):
    return [v for v, source in DERIVED_SOURCE_VERSIONS.items()
            if source == VISIBLE_SOURCE_VERSION and (press is None or v.rsplit('_', 1)[-1] == press)]


def scoped_review_sql(query, selected_source):
    if selected_source not in original_source_versions():
        raise ValueError('지원하지 않는 원본 버전입니다.')
    if selected_source == VISIBLE_SOURCE_VERSION:
        return query
    import re
    for column in set(re.findall(r'CASE WHEN ([a-zA-Z_][a-zA-Z_0-9.]*) IN', query)):
        query = query.replace(visible_version_sql(column),
                              f"{source_version_sql(column)} = '{selected_source}'")
    return query.replace("data_version='all_pass_ner_tagged_5'", f"data_version='{selected_source}'")


for _manifest_path in REVIEW_MANIFEST_PATHS:
    register_review_manifest(_manifest_path)
