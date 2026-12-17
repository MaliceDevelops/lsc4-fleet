"""Build worker dashboard size bands from already verified local index and address sets."""
import csv
import io

from lsc4fleet.portal.standing import by_size
from lsc4fleet.portal.astra_feed import SIZE_FIELDS


def bands(index, matched, sdk):
    """Use original Fleet buckets; split unknown sizes out without changing totals."""
    rows = by_size(index, matched, [], {}, sdk=sdk)
    unsized = [r['address'].upper() for r in csv.DictReader(io.StringIO(index))
               if not int(r['size'] or 0) and r['status'] != 'not code' and not r['status'].startswith('part of')]
    unknown = dict(hi='unknown', total=len(unsized), matched=sum(a in matched for a in unsized),
                   sdk=sum(a not in matched and a in sdk for a in unsized), bytes=0, matched_bytes=0, sdk_bytes=0)
    for field in SIZE_FIELDS:
        rows[0][field] -= unknown[field]
    if unknown['total']:
        rows.append(unknown)
    return [{key: r[key] for key in ('hi', *SIZE_FIELDS)} for r in rows]
