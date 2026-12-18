"""Pair local matching experiments without confusing no result, similarity, and EXACT."""
from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class Trial:
    address: str
    status: str
    aligned: tuple[int, int] | None = None

    def __post_init__(self):
        if self.status not in {'exact', 'miss', 'error', 'pending'}:
            raise ValueError('Unknown trial status')
        if self.aligned is not None:
            equal, total = self.aligned
            if not isinstance(equal, int) or not isinstance(total, int) or not 0 <= equal <= total or total <= 0:
                raise ValueError('Invalid aligned score')
            if self.status in {'error', 'pending'}:
                raise ValueError('Missing trials cannot have aligned scores')


def checked_index(cohort, rows):
    index = {}
    for trial in rows:
        if trial.address not in cohort or trial.address in index:
            raise ValueError('Result is outside the frozen cohort, or occurs twice')
        index[trial.address] = trial
    return index


def paired(cohort, alpha, beta):
    """Missing rows remain in the denominator and are not counted as observed misses."""
    cohort = tuple(cohort)
    addresses = set(cohort)
    if not cohort or len(addresses) != len(cohort):
        raise ValueError('Cohort must contain unique addresses')
    a, b = checked_index(addresses, alpha), checked_index(addresses, beta)
    result = dict(total=len(cohort), exact_alpha=0, exact_beta=0, valid_pairs=0,
                  gained=[], lost=[], incomplete=[], aligned_pairs=0, alignment_alpha=None, alignment_beta=None)
    ratios = ([], [])
    for addr in cohort:
        left, right = a.get(addr), b.get(addr)
        valid = [t is not None and t.status in {'exact', 'miss'} for t in (left, right)]
        result['exact_alpha'] += int(valid[0] and left.status == 'exact')
        result['exact_beta'] += int(valid[1] and right.status == 'exact')
        if not all(valid):
            result['incomplete'].append(addr)
            continue
        result['valid_pairs'] += 1
        if left.status != right.status:
            result['gained' if right.status == 'exact' else 'lost'].append(addr)
        if left.aligned and right.aligned:
            for out, trial in zip(ratios, (left, right)):
                yes, total = trial.aligned
                value = yes / total
                if isfinite(value):
                    out.append(value)
    result['aligned_pairs'] = len(ratios[0])
    if result['aligned_pairs']:
        result['alignment_alpha'], result['alignment_beta'] = [sum(r) / len(r) for r in ratios]
    return result