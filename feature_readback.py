"""Conservative offline comparison of raw Genesis FEATURES snapshots."""
from collections import Counter
import re
import math

_HEADER = re.compile(r'^\s*#(\d+)\s+#([LAP])\s+(.+?)\s*$')
_FIELDS = {'L': 7, 'P': 7, 'A': 10}


def _snapshot(lines):
    if not isinstance(lines, list) or any(not isinstance(line, str) for line in lines):
        raise ValueError('snapshot must be a list of strings')
    records = []
    indices = set()
    for line in lines:
        if not line.strip() or line.lstrip().startswith('###'):
            continue
        match = _HEADER.fullmatch(line.rstrip('\r\n'))
        if not match:
            raise ValueError('unsupported or malformed record')
        index, kind, payload = match.groups()
        index = int(index)
        if index in indices:
            raise ValueError('duplicate feature index')
        indices.add(index)
        if ';' in payload:
            raise ValueError('attributes are not supported')
        fields = payload.split()
        if len(fields) != _FIELDS[kind]:
            raise ValueError('unexpected primitive field count')
        numeric = {'L': (0, 1, 2, 3), 'P': (0, 1, 5), 'A': (0, 1, 2, 3, 4, 5)}[kind]
        try:
            if any(not math.isfinite(float(fields[i])) for i in numeric):
                raise ValueError('non-finite primitive field')
            polarity_index, dcode_index = {'L': (5, 6), 'P': (3, 4), 'A': (7, 8)}[kind]
            int(fields[dcode_index])
            if fields[polarity_index] not in ('P', 'N') or (kind in ('P', 'A') and fields[-1] not in ('Y', 'N')):
                raise ValueError('unrecognized primitive enum')
        except (ValueError, OverflowError) as exc:
            raise ValueError('invalid primitive fields') from exc
        records.append((kind, *fields))
    return Counter(records)


def compare_single_primitive(before, after, unit):
    """Compare exact raw primitive multisets; evidence is not provenance proof."""
    if unit not in ('mm', 'inch'):
        raise ValueError('explicit unit must be mm or inch')
    try:
        old = _snapshot(before)
        new = _snapshot(after)
    except ValueError as exc:
        return {'status': 'indeterminate', 'reason': str(exc), 'unit': unit}
    removed, added = old - new, new - old
    if not removed and sum(added.values()) == 1:
        record = next(iter(added))
        return {'status': 'single_addition_observed', 'unit': unit, 'record': list(record), 'prior_identical_count': old[record],
                'warning': 'Exact raw-record delta only; no expected-geometry match, complete-snapshot guarantee or provenance proof.'}
    return {'status': 'indeterminate', 'unit': unit,
            'reason': f'expected one addition and no removals; observed {sum(added.values())} additions and {sum(removed.values())} removals'}


def compare_expected_raw_additions(before, after, expected, unit):
    """Check exact expected raw INFO additions; no completeness or provenance proof."""
    if unit not in ('mm', 'inch'):
        raise ValueError('explicit unit must be mm or inch')
    values = (before, after, expected)
    if not all(isinstance(value, list) for value in values) or any(not isinstance(line, str) for value in values for line in value):
        raise ValueError('snapshots and expected records must be lists of strings')
    old, new, want = Counter(before), Counter(after), Counter(expected)
    removed, added = old - new, new - old
    missing, unexpected = want - added, added - want
    if removed or missing or unexpected:
        return {'status': 'mismatch', 'unit': unit, 'removed': list(removed.elements()), 'missing_expected': list(missing.elements()), 'unexpected_added': list(unexpected.elements()),
                'added_counts': dict(Counter(added)), 'expected_counts': dict(want),
                'warning': 'Exact INFO raw-line comparison only; snapshot completeness and provenance are not established.'}
    return {'status': 'expected_additions_observed', 'unit': unit, 'added_records': list(want.elements()),
            'added_counts': dict(Counter(added)), 'expected_counts': dict(want),
            'warning': 'Exact INFO raw-line comparison only; snapshot completeness and provenance are not established.'}
