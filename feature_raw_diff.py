"""Offline conservative comparison of raw Genesis FEATURES snapshots.

No Genesis connection or write is performed. The multiset comparison ignores
numeric indices, blank lines, line terminators and leading header whitespace;
exact_lines_equal separately compares the original input lists.
"""
from collections import Counter
import re

_INDEX = re.compile(r'^(\s*)#(\d+)(\s+#\S.*)$')


def _records(lines):
    if not isinstance(lines, list) or any(not isinstance(line, str) for line in lines):
        raise ValueError('snapshot must be a list of strings')
    records, indexed_records, current, current_index, seen, prefix = [], [], None, None, set(), []
    for line in lines:
        text = line.rstrip('\r\n')
        if not text.strip():
            continue
        match = _INDEX.match(text)
        if match:
            index = int(match.group(2))
            if index in seen:
                raise ValueError('duplicate feature index')
            seen.add(index)
            if current is not None:
                records.append(tuple(current))
                indexed_records.append((current_index, tuple(current)))
            current_index = index
            current = [match.group(3).lstrip()]
        elif current is None:
            prefix.append(text)
        else:
            current.append(text)
    if current is not None:
        while current and not current[-1].strip():
            current.pop()
        records.append(tuple(current))
        indexed_records.append((current_index, tuple(current)))
    for _, record in indexed_records:
        if re.match(r'^#S(?:\s|$)', record[0]):
            depth = 0
            saw_start = False
            ended = False
            for line in record[1:]:
                match = re.match(r'^\s*(?:#\s+)?#(OB|OE|OS|OC|SE)(?:\s|$)', line)
                if not match:
                    continue
                marker = match.group(1)
                if ended:
                    raise ValueError('surface record follows surface end')
                if marker == 'OB':
                    if depth:
                        raise ValueError('nested surface contour boundaries')
                    depth = 1
                    saw_start = True
                elif marker == 'OE':
                    if not depth:
                        raise ValueError('surface contour end without start')
                    depth = 0
                elif marker in ('OS', 'OC') and not depth:
                    raise ValueError('surface segment outside contour')
                elif marker == 'SE':
                    if depth:
                        raise ValueError('surface end inside contour')
                    ended = True
            if depth or not saw_start:
                raise ValueError('surface contour boundaries incomplete or unsupported')
    return tuple(prefix), Counter(records), tuple(indexed_records)


def compare_raw_snapshots(before, after):
    """Report exact raw multiset changes, including unknown multiline records.

    Index removal, leading header whitespace and blank-line normalization are
    the only transformations. No geometry, completeness, unit or authorship is inferred.
    """
    try:
        old_prefix, old, old_indexed = _records(before)
        new_prefix, new, new_indexed = _records(after)
    except ValueError as exc:
        return {'status': 'indeterminate', 'reason': str(exc)}
    if not old_indexed or not new_indexed:
        return {'status': 'indeterminate', 'reason': 'empty or unrecognized snapshot; completeness cannot be established',
                'exact_lines_equal': before == after,
                'prefix_before': list(old_prefix), 'prefix_after': list(new_prefix)}
    removed, added = old - new, new - old
    def entries(counter):
        return [{'raw_lines': list(record), 'count': count}
                for record, count in sorted(counter.items())]
    same = not removed and not added and old_prefix == new_prefix
    return {'status': 'normalized_records_equal' if same else 'differences_observed',
            'exact_lines_equal': before == after,
            'prefix_before': list(old_prefix), 'prefix_after': list(new_prefix),
            'indexed_order_equal': old_prefix == new_prefix and old_indexed == new_indexed,
            'added': entries(added), 'removed': entries(removed),
            'warning': 'Normalized raw multiset comparison only; index identity and order are ignored. Not proof of snapshot completeness, geometry equivalence, units, or provenance. Concurrent edits can race.'}
