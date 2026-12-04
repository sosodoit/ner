# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: NER 원본 JSON 읽기
# * 작성일: 2026-12-05
# * 설명: 기사 단위 순차 읽기와 원본 바이트 해시 계산
# ***************************************************
import ijson


class _DigestReader:
    def __init__(self, source, digest):
        self.source = source
        self.digest = digest

    def read(self, size=-1):
        chunk = self.source.read(size)
        self.digest.update(chunk)
        return chunk


def stream_source(path, *, digest=None, require_document=False):
    """document 배열은 기사 단위로 순회하고 다른 최상위 필드는 원형 보존."""
    with path.open("rb") as source:
        prefix = source.read(3)
        if prefix != b"\xef\xbb\xbf":
            source.seek(0)
        elif digest is not None:
            digest.update(prefix)
        reader = source if digest is None else _DigestReader(source, digest)
        events = iter(ijson.parse(reader, use_float=True))
        if next(events) != ("", "start_map", None):
            raise ValueError(str(path))

        found_document = False
        for prefix, event, key in events:
            if event == "end_map":
                break
            if prefix or event != "map_key":
                raise ValueError(str(path))
            if key == "document":
                if require_document and found_document:
                    raise ValueError(f"중복 document 배열: {path.name}")
                found_document = True
                if next(events)[:2] != ("document", "start_array"):
                    raise ValueError("document 배열 필요")
                for _, kind, value in events:
                    if kind == "end_array":
                        break
                    if kind != "start_map":
                        raise ValueError("기사 객체 필요")
                    yield True, key, _read_value(events, kind, value)
            else:
                _, kind, value = next(events)
                yield False, key, _read_value(events, kind, value)

        if require_document and not found_document:
            raise KeyError("document")
        if require_document or digest is not None:
            # 닫는 중괄호 이후의 오류 검사와 파일 끝까지의 해시 계산
            next(events, None)


def _read_value(events, kind, value):
    builder = ijson.common.ObjectBuilder()
    builder.event(kind, value)
    depth = int(kind in {"start_map", "start_array"})
    while depth:
        _, kind, value = next(events)
        builder.event(kind, value)
        depth += int(kind in {"start_array", "start_map"}) - int(kind in {"end_array", "end_map"})
    return builder.value


def sentences(doc):
    for paragraph in doc["paragraph"]:
        yield from paragraph["sentence"]
