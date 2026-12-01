from collections import Counter
from dataclasses import replace
import math

from ..model import ContractError, mapping
from .subtitle_sightlines_rules import check, settings


# Candidate.guard tier that protects the exact-match + surveyed class from
# being overtaken by approximate recall at an unsurveyed venue.
GUARD_EXACT_SURVEYED = 1


def validate(body):
    return settings(mapping(body.get('operation', {}), 'operation'))


def ranking_guard(prior):
    surveyed = prior.row['attributes'].get('layout') is not None
    return GUARD_EXACT_SURVEYED if prior.source == 'phrase' and surveyed else 0


def assess(snapshot, request, entries, route):
    limits = validate(snapshot.policy)
    accepted, reasons = [], Counter()
    for prior in entries:
        try:
            verdict = check(prior.row, request, limits, route)
        except ContractError:
            reasons['INVALID_OPERATION_FIELDS'] += 1
            continue
        if verdict.denial:
            reasons[verdict.denial] += 1
        else:
            if not math.isfinite(verdict.multiplier) or not 0 <= verdict.multiplier <= 3:
                raise ContractError('INVALID_DOMAIN_WEIGHT')
            details = ({'type':'operator_check',**verdict.details},) if verdict.details else ()
            accepted.append(replace(prior, signal=prior.signal*verdict.multiplier,
                                    evidence=(*prior.evidence,*details),
                                    guard=ranking_guard(prior)))
    return accepted, dict(reasons)
