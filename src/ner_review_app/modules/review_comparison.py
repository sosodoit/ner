# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 검수 변경 구간 비교
# * 작성일: 2026-12-02
# * 설명: 태그 단위 원문·수정문 빨강·초록 강조
# ***************************************************
import html
import re
from difflib import SequenceMatcher
from html.parser import HTMLParser
from src.data_processing.prepare.tagged_text import spans
from src.ner_review_app.modules.entity_tags import ENTITY_TAG_PATTERN

TAG_PATTERN = re.compile(ENTITY_TAG_PATTERN)


class _ReferenceUnderlineParser(HTMLParser):
    """기존 배경·태그 HTML을 보존하고 해당 개체명에만 회색 밑줄 추가."""
    def __init__(self, ranges):
        super().__init__(convert_charrefs=False)
        self.ranges = ranges
        self.text_offset = 0
        self.parts = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        self.parts.append(self.get_starttag_text())

    def handle_endtag(self, tag):
        self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        self.text.append(data)
        end = self.text_offset + len(data)
        boundaries = sorted({self.text_offset, end} | {
            point for start, stop in self.ranges for point in (start, stop)
            if self.text_offset < point < end
        })
        for left, right in zip(boundaries, boundaries[1:]):
            text = html.escape(data[left - self.text_offset:right - self.text_offset])
            active = any(start < right and left < stop for start, stop in self.ranges)
            self.parts.append(
                '<span class="ner-review-reference" style="text-decoration:underline solid #4b5563 2px;'
                f'text-underline-offset:3px;">{text}</span>' if active else text
            )
        self.text_offset = end

    def handle_entityref(self, name):
        self.handle_data(html.unescape(f"&{name};"))

    def handle_charref(self, name):
        self.handle_data(html.unescape(f"&#{name};"))


def highlight_reference_targets(form, markup, targets):
    """평문 범위의 개체명만 밑줄 표시하고 태그 문법·저장 문자열 보존."""
    entities = spans(form)

    def raw_offset(offset, is_end):
        shift = 0
        for left, right, start, end, _, _ in entities:
            if offset < start:
                break
            if start <= offset <= end:
                if offset == start and is_end:
                    return left
                if offset == end and not is_end:
                    return right
                return left + 1 + offset - start
            shift += right - left - (end - start)
        return offset + shift

    ranges = []
    for start, end in targets:
        # 태그 경계에서 나누어 ': DT>' 같은 태그 문법에는 밑줄을 넣지 않음.
        boundaries = sorted({start, end} | {
            point for _, _, left, right, _, _ in entities for point in (left, right)
            if start < point < end
        })
        ranges.extend((raw_offset(left, False), raw_offset(right, True))
                      for left, right in zip(boundaries, boundaries[1:]))
    parser = _ReferenceUnderlineParser(ranges)
    parser.feed(markup)
    parser.close()
    return "".join(parser.parts) if "".join(parser.text) == form else markup


def highlighted_form(form, entity_type=None, selected_entity=None, inline=False):
    """원문을 HTML 이스케이프한 뒤 태그와 선택한 개체만 강조한다."""
    parts = []
    previous = 0
    for tag in TAG_PATTERN.finditer(form):
        parts.append(html.escape(form[previous:tag.start()]))
        pair = (tag[1].strip(), tag[2].strip())
        selected = pair == selected_entity if selected_entity else entity_type == pair[1]
        style = "background:#fef08a;color:#713f12;font-weight:600" if selected else "background:#f1f5f9;color:#334155"
        parts.append(f'<span style="{style};padding:2px 4px;border-radius:4px">{html.escape(tag[0])}</span>')
        previous = tag.end()
    parts.append(html.escape(form[previous:]))
    text = "".join(parts)
    return text if inline else '<div style="white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.95;font-size:16px">' + text + '</div>'


def comparison_forms(original, modified, entity_type=None, selected_entity=None, *, original_renderer=None):
    """개체 태그를 쪼개지 않고 변경 전·후 구간을 같은 위치의 두 열에서 강조."""
    tokens = r"<[^<>]*>|\s+|[^\s<>]+|[<>]"
    before = re.findall(tokens, original)
    after = re.findall(tokens, modified)
    before_offsets = [0]
    for token in before:
        before_offsets.append(before_offsets[-1] + len(token))
    changed_ranges = []
    left, right = [], []
    for operation, i1, i2, j1, j2 in SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        if operation != 'equal' and i1 < i2:
            changed_ranges.append((before_offsets[i1], before_offsets[i2]))
        for parts, text, color in (
            (left, ''.join(before[i1:i2]), '#fee2e2'),
            (right, ''.join(after[j1:j2]), '#dcfce7'),
        ):
            markup = highlighted_form(text, entity_type, selected_entity, inline=True)
            if operation != 'equal' and text:
                markup = f'<span style="background:{color};border-bottom:2px solid {color};">{html.escape(text)}</span>'
            parts.append(markup)
    wrapper = '<div style="white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.95;font-size:16px">'
    original_markup = original_renderer(original, changed_ranges) if original_renderer else wrapper + ''.join(left) + '</div>'
    return original_markup, wrapper + ''.join(right) + '</div>'


