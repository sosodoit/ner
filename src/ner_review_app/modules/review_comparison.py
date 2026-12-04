# -*- coding: utf-8 -*-
# ***************************************************
# * 모듈명: 검수 변경 구간 비교
# * 작성일: 2026-12-02
# * 설명: 태그 단위 원문·수정문 빨강·초록 강조
# ***************************************************
import html
import re
from difflib import SequenceMatcher
from src.ner_review_app.modules.entity_tags import ENTITY_TAG_PATTERN

TAG_PATTERN = re.compile(ENTITY_TAG_PATTERN)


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


