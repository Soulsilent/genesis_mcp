"""Conservative, offline parsing of Genesis layer FEATURES output.

The INFO example in the supplied Genesis PDF demonstrates #S, #OB and #OS;
GenesisClasses.Text documents the #T field order.  Unknown records and fields
are retained, not interpreted. Coordinates and dimensions remain in input units.
"""
from __future__ import annotations

import math
import re
import shlex
from collections.abc import Iterable
from typing import Any

_RECORD = re.compile(r'^\s*(?:#(?:(\d+)\s+|\s+))?#([A-Za-z]+)(?:\s|$)')


def _number(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError('non-finite number')
    return value


def parse_feature_info(lines: Iterable[str]) -> dict[str, Any]:
    """Parse surface and text records, retaining every input line verbatim.

    ``raw_lines`` is the authoritative ordered input; surface/contour raw lines
    are additional references. Warnings carry one-based input line numbers.
    Neither this function nor the module connects to Genesis.
    """
    raw_lines = list(lines)
    if len(raw_lines) > 100000 or any(not isinstance(raw, str) or len(raw) > 65536 for raw in raw_lines):
        raise ValueError('FEATURES input exceeds safety limits')
    result: dict[str, Any] = {'raw_lines': raw_lines, 'surfaces': [], 'texts': [],
                              'warnings': []}
    surface = None
    contour = None

    def warn(number: int, message: str) -> None:
        result['warnings'].append({'line': number, 'message': message})

    for number, raw in enumerate(raw_lines, 1):
        match = _RECORD.match(raw)
        if not match:
            if surface is not None:
                surface['raw_lines'].append(raw)
                if contour is not None:
                    contour['raw_lines'].append(raw)
            if raw.strip() and not raw.lstrip().startswith('###'):
                warn(number, 'unrecognized record preserved')
            continue
        index = int(match.group(1)) if match.group(1) is not None else None
        kind = match.group(2)
        payload = raw[match.end():].strip()
        if (index is not None or kind in ('S', 'T', 'L', 'A', 'P')) and contour is not None:
            warn(number, 'new feature encountered before contour end; previous contour may be incomplete')
            contour = None
        if index is not None:
            surface = None
        if kind == 'S':
            surface = {'index': index, 'raw_lines': [raw], 'contours': []}
            result['surfaces'].append(surface)
            contour = None
            # The PDF example shows P and 0, but does not name these fields.
            surface['header_tokens'] = payload.split()
        elif kind == 'T':
            surface = contour = None
            text: dict[str, Any] = {'index': index, 'raw_line': raw}
            result['texts'].append(text)
            try:
                # Locate the attribute delimiter without treating a quoted or
                # escaped semicolon in the actual text as an attribute marker.
                quote = None
                escaped = False
                split_at = None
                for i, char in enumerate(payload):
                    if escaped:
                        escaped = False
                    elif char == '\\' and quote != "'":
                        escaped = True
                    elif quote and char == quote:
                        quote = None
                    elif not quote and char in ("'", '"'):
                        quote = char
                    elif not quote and char == ';':
                        split_at = i
                        break
                body = payload if split_at is None else payload[:split_at]
                tokens = shlex.split(body, posix=True)
                if len(tokens) != 11:
                    raise ValueError('expected 11 text fields')
                if tokens[3] not in ('P', 'N') or tokens[5] not in ('Y', 'N'):
                    raise ValueError('unknown polarity or mirror code')
                text.update({'x': _number(tokens[0]), 'y': _number(tokens[1]),
                             'font_name': tokens[2], 'polarity': tokens[3],
                             'angle': _number(tokens[4]), 'mirror': tokens[5],
                             'x_size': _number(tokens[6]), 'y_size': _number(tokens[7]),
                             'width_factor': _number(tokens[8]), 'text': tokens[9],
                             'version': tokens[10]})
                text['body_parse_status'] = 'parsed'
                if split_at is not None:
                    try:
                        text['attribute_tokens'] = shlex.split(payload[split_at + 1:], posix=True)
                        text['attribute_parse_status'] = 'parsed'
                    except ValueError as exc:
                        text['attribute_parse_status'] = 'failed'
                        text['attribute_parse_error'] = str(exc)
                        warn(number, 'text attribute parse failed: ' + str(exc))
                else:
                    text['attribute_parse_status'] = 'absent'
            except ValueError as exc:
                text['body_parse_status'] = 'failed'
                text['body_parse_error'] = str(exc)
                text['attribute_parse_status'] = 'not_parsed'
                warn(number, 'text parse failed: ' + str(exc))
        elif kind in ('OB', 'OS'):
            if surface is None:
                warn(number, 'contour record outside surface preserved')
                continue
            surface['raw_lines'].append(raw)
            if kind == 'OB':
                if contour is not None:
                    warn(number, 'contour start encountered before previous contour end')
                contour = {'raw_lines': [raw], 'records': []}
                surface['contours'].append(contour)
            elif contour is None:
                warn(number, 'contour segment without contour start preserved')
                continue
            else:
                contour['raw_lines'].append(raw)
            record: dict[str, Any] = {'kind': kind, 'raw_line': raw}
            contour['records'].append(record)
            tokens = payload.split()
            try:
                expected = 3 if kind == 'OB' else 2
                if len(tokens) != expected:
                    raise ValueError('unexpected field count')
                record.update({'x': _number(tokens[0]), 'y': _number(tokens[1])})
                if kind == 'OB':
                    record['marker'] = tokens[2]
            except ValueError as exc:
                warn(number, 'contour parse failed: ' + str(exc))
        elif kind in ('OC', 'OE', 'SE') and surface is not None:
            surface['raw_lines'].append(raw)
            if contour is not None:
                contour['raw_lines'].append(raw)
                contour['records'].append({'kind': kind, 'raw_line': raw})
            if kind in ('OC', 'OE') and contour is None:
                warn(number, 'contour record without contour start preserved: ' + kind)
            if kind == 'SE' and contour is not None:
                warn(number, 'surface end encountered before contour end')
            if kind == 'OC':
                warn(number, 'contour arc fields not documented; preserved raw')
            else:
                warn(number, 'contour boundary assumed from common convention; fields not independently verified')
            if kind in ('OE', 'SE'):
                contour = None
            if kind == 'SE':
                surface = None
        elif kind in ('L', 'A', 'P'):
            surface = contour = None
            # Parsed by the primitive analyzer; raw input remains authoritative.
        elif surface is not None and index is None:
            surface['raw_lines'].append(raw)
            if contour is not None:
                contour['raw_lines'].append(raw)
                contour['records'].append({'kind': kind, 'raw_line': raw})
            warn(number, 'unsupported surface record preserved: ' + kind)
        else:
            surface = contour = None
            # Other feature types are deliberately outside this parser's scope.
            warn(number, 'unsupported record preserved: ' + kind)
    if contour is not None:
        warn(len(raw_lines), 'input ended before contour end; contour may be incomplete')
    summaries = []
    for item in result['surfaces']:
        contours = item['contours']
        records = [record for contour_item in contours for record in contour_item['records']]
        summaries.append({'index': item['index'], 'contour_count': len(contours),
                          'contour_starts': sum(r['kind'] == 'OB' for r in records),
                          'line_segments': sum(r['kind'] == 'OS' for r in records),
                          'arc_records': sum(r['kind'] == 'OC' for r in records),
                          'warning': 'Counts reflect recognized records only; not proof of valid or complete geometry.'})
    result['surface_summaries'] = summaries
    return result
