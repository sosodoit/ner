"""품질검증 원본 범위. 올패스 삭제 예정 기사만 버전별로 제외한다."""
import csv
import hashlib
import io
import re
from functools import lru_cache
from pathlib import Path


VERSION = 'all_pass_ner_tagged_5'
FILE = (Path(__file__).resolve().parents[1] / 'outputs/ner_auto_review/management/exclusions'
        / 'all_pass_ner_tagged_5_deleted_ids_6238.csv')
SHA256 = '6f07cce5b1608422c78e0bf19104c470df1336401ff5fb5683598ce228b20d0a'


@lru_cache(maxsize=1)
def _load(path, size, modified):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError('올패스 제외 목록이 변경되었습니다. 원본과 다시 대조하세요.')
    rows = list(csv.DictReader(io.StringIO(data.decode('utf-8-sig'))))
    ids = frozenset(r['doc_id'] for r in rows)
    if len(rows) != 6238 or len(ids) != 6238 or any(
        r['제외'] != 'O' or not re.fullmatch(r'[A-Z]{4}\d{10}\.\d+', r['doc_id']) for r in rows
    ):
        raise ValueError('올패스 제외 목록의 수량·중복·표시·기사 ID 확인 필요')
    return ids


def excluded_ids(version):
    if version != VERSION:
        return frozenset()
    stat = FILE.stat()
    return _load(FILE, stat.st_size, stat.st_mtime_ns)


def check_scope(version, documents):
    excluded = excluded_ids(version)
    if any(row['doc_id'] in excluded for row in documents):
        raise ValueError('삭제 예정 기사가 포함된 이전 고정본입니다. 새로 고정하세요.')
