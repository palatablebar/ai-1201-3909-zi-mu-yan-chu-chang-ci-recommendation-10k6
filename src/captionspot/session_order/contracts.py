from dataclasses import dataclass, field
from typing import Mapping

from ..model import ContractError, integer, mapping, number


@dataclass(frozen=True)
class DisplayPolicy:
    floor: float
    request_cap: int
    settings: Mapping = field(default_factory=dict)

    @classmethod
    def load(cls, policy):
        params = mapping(policy.get('selection', {}), 'selection')
        return cls(number(params.get('floor', .08), 'score floor', 0, 20),
                   integer(params.get('request_cap', 15), 'request_cap', 1, 30), params)


def render(candidate):
    return {'key': candidate.key, 'title': candidate.row['title'], 'score': round(candidate.score, 7),
            'revision': candidate.row['revision'], 'group': candidate.row['group'],
            'source': candidate.source, 'evidence': [item for item in candidate.evidence if item['type'] != 'passage']}


# Ordering tier for the anti-inversion guard. The protected class is an exact
# whole-phrase match whose venue carries a survey layout; approximate recall
# at a layout-less venue must never sort ahead of it.
GUARD_EXACT_SURVEYED = 1


def is_exact_surveyed(candidate):
    attributes = candidate.row.get('attributes') if isinstance(candidate.row, dict) else None
    surveyed = isinstance(attributes, dict) and attributes.get('layout') is not None
    return candidate.source == 'phrase' and surveyed


def order_guard(candidate):
    # The accessibility adjudication may attach an explicit tier on the
    # Candidate; otherwise derive the protected class from the retrieval
    # method and the published survey payload so the guard holds at every
    # ordering entry point.
    return candidate.guard or (GUARD_EXACT_SURVEYED if is_exact_surveyed(candidate) else 0)


def surviving(pool, policy):
    return [hit for hit in pool if hit.score > 0 and hit.score >= policy.floor]


def canonical_order(pool):
    # The guard tier prevents ranking inversion: an exact match at a surveyed
    # venue stays ahead of approximate recall at an unsurveyed venue even when
    # its raw score is lower. Within the same tier the documented
    # score/revision/key order applies and stays stable across input order.
    return sorted(pool, key=lambda hit: (-order_guard(hit), -hit.score, -hit.row['revision'], hit.key))


def demand_limit(request, policy):
    return min(request.limit, policy.request_cap)


def selection_metrics(pool, items):
    by_key = {item.key: item for item in pool}
    shown = [by_key[item['key']] for item in items]
    count = len(shown)
    groups_available = {hit.row['group'] for hit in pool}
    groups_shown = {hit.row['group'] for hit in shown}
    from math import fsum
    total_score = fsum(item.score for item in shown)
    return {'shown': count, 'eligible': len(pool), 'groups_shown': len(groups_shown),
            'groups_eligible': len(groups_available), 'mean_score': round(total_score/count, 7) if count else None}
