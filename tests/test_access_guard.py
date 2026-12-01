"""Accessibility gating and ranking-guard regressions.

Covers the follow-up contract for hearing-impaired searches that use short
names:

* venues without a survey (``attributes.layout`` absent) keep the light
  ``unverified_layout`` penalty only when no receiver/language/wheelchair
  condition is requested;
* with ``caption_receiver`` / ``subtitle_locale`` / ``access_section`` the
  unsurveyed venue must run the same facility checks and fail closed;
* approximate recall of an unsurveyed venue can never overtake an exact
  phrase match at a surveyed venue (ordering guard);
* when accessibility conditions reject every surveyed venue, the answer is
  ``no_match`` with the denial reasons preserved and identical on rerun.
"""

import json

from captionspot.model import Request
from tests.fixture import Base, QUERY, REGISTRY


def hall(*, receivers=None, tracks=None, wheelchair=None, angle_x=0, distance_y=10, width=2.3):
    layout = {
        'seat': [0, 0, 0],
        'screen': [angle_x, distance_y, 3],
        'width': width,
        'dividers': [],
    }
    if receivers is not None:
        layout['receivers'] = receivers
    if tracks is not None:
        layout['tracks'] = tracks
    if wheelchair is not None:
        layout['wheelchair_positions'] = wheelchair
    return layout


def venue(key, title, *, layout=None, tags=None, available=0.9, confidence=0.9, revision=1):
    attributes = {'forecast': {'schema': 2, 'observed_at': 11990,
                               'available': available, 'confidence': confidence}}
    if layout is not None:
        attributes['layout'] = layout
    return {
        'key': key, 'revision': revision, 'title': title, 'body': title,
        'region': 'central', 'group': 'main', 'roles': [],
        'tags': list(tags or [title, '字幕场']),
        'starts': 11000, 'ends': 15000, 'attributes': attributes,
    }


EQUIPPED = hall(
    receivers={'loop': 3},
    tracks=[{'locale': 'zh', 'channel': 'zh-sub', 'starts': 0, 'ends': 10**9}],
    wheelchair=[{'section': 'A', 'row': 3, 'reserved': False}],
)
UNVERIFIED = None


class TestAccessGuard(Base):
    def publish_custom(self, records, aliases='default'):
        if aliases == 'default':
            aliases = {'星光': '星光剧场'}
        payload = {
            'expected_epoch': 0, 'operator': 'access-guard-test', 'records': records,
            'policy': {'aliases': aliases or {},
                       'selection': {}, 'guard': {}, 'signal': {}, 'operation': {}},
        }
        return self.desk.catalog.promote(payload)

    def recommend(self, query='星光', facets=None, request_id='access-case', **extra):
        request = {'query': query, 'at': 12000, 'limit': 10, 'request_id': request_id}
        if facets:
            request['facets'] = facets
        request.update(extra)
        return self.desk.find(request)

    def test_unsurveyed_still_soft_passes_without_access_demand(self):
        self.publish_custom([
            venue('surveyed', '星光剧场周末字幕场', layout=EQUIPPED),
            venue('unsurveyed', '星光剧场加演字幕场', layout=UNVERIFIED),
        ])
        result = self.recommend(request_id='no-demand')
        self.assertEqual(result['status'], 'ready')
        self.assertEqual([item['key'] for item in result['items']], ['surveyed', 'unsurveyed'])
        unverified = result['items'][1]
        self.assertTrue(any(e.get('sightline') == 'unverified_layout'
                            for e in unverified['evidence']))

    def test_receiver_demand_blocks_unsurveyed_but_keeps_equipped_surveyed(self):
        self.publish_custom([
            venue('surveyed', '星光剧场周末字幕场', layout=EQUIPPED),
            venue('unsurveyed', '星光剧场加演字幕场', layout=UNVERIFIED),
        ])
        result = self.recommend(facets={'caption_receiver': 'loop'}, request_id='receiver')
        self.assertEqual(result['status'], 'ready')
        self.assertEqual([item['key'] for item in result['items']], ['surveyed'])
        self.assertEqual(result['filtered'], {'CAPTION_RECEIVER_UNAVAILABLE': 1})

    def test_language_demand_blocks_unsurveyed(self):
        self.publish_custom([
            venue('surveyed', '星光剧场周末字幕场', layout=EQUIPPED),
            venue('unsurveyed', '星光剧场加演字幕场', layout=UNVERIFIED),
        ])
        result = self.recommend(facets={'subtitle_locale': 'zh'}, request_id='locale')
        self.assertEqual([item['key'] for item in result['items']], ['surveyed'])
        self.assertEqual(result['filtered'], {'CAPTION_LANGUAGE_UNAVAILABLE': 1})

    def test_wheelchair_demand_blocks_unsurveyed(self):
        self.publish_custom([
            venue('surveyed', '星光剧场周末字幕场', layout=EQUIPPED),
            venue('unsurveyed', '星光剧场加演字幕场', layout=UNVERIFIED),
        ])
        result = self.recommend(facets={'access_section': 'A'}, request_id='wheelchair')
        self.assertEqual([item['key'] for item in result['items']], ['surveyed'])
        self.assertEqual(result['filtered'], {'WHEELCHAIR_SLOT_UNAVAILABLE': 1})

    def test_each_access_condition_fails_closed_when_surveyed_also_lacks_facility(self):
        # Surveyed geometry exists but the hall records none of the demanded
        # facilities; the unsurveyed sibling must not slip through either.
        self.publish_custom([
            venue('surveyed', '星光剧场周末字幕场', layout=hall()),
            venue('unsurveyed', '星光剧场加演字幕场', layout=UNVERIFIED),
        ])
        cases = [
            ({'caption_receiver': 'loop'}, 'CAPTION_RECEIVER_UNAVAILABLE'),
            ({'subtitle_locale': 'zh'}, 'CAPTION_LANGUAGE_UNAVAILABLE'),
            ({'access_section': 'A'}, 'WHEELCHAIR_SLOT_UNAVAILABLE'),
        ]
        for index, (facets, reason) in enumerate(cases):
            with self.subTest(reason=reason):
                result = self.desk.find({'query': '星光', 'at': 12000, 'limit': 10,
                                        'request_id': f'all-reject-{index}', 'facets': facets})
                self.assertEqual(result['status'], 'no_match')
                self.assertEqual(result['items'], [])
                self.assertEqual(result['filtered'], {reason: 2})
                # Reasons are retained in the persisted receipt as well.
                receipt = self.desk.receipts.recall_decision(result['epoch'],
                                                             f'all-reject-{index}')
                self.assertEqual(receipt['response']['filtered'], {reason: 2})

    def test_ranking_guard_keeps_exact_surveyed_before_approx_unsurveyed(self):
        # Searching with the short name "星光" rewrites to "星光剧场". The
        # exact surveyed venue has a weak forecast signal; the approximate
        # one-character-variant unsurveyed venue has a strong forecast and
        # would win on raw score. The guard must prevent the inversion.
        self.publish_custom([
            venue('exact_surveyed', '星光剧场周末字幕场',
                  layout=hall(distance_y=21, width=1.6),
                  available=0.0, confidence=0.99),
            venue('near_unsurveyed', '星光剧坊周末字幕场', layout=UNVERIFIED,
                  tags=['星光剧坊', '字幕场'], available=1.0, confidence=1.0),
        ])
        result = self.recommend(request_id='inversion')
        keys = [item['key'] for item in result['items']]
        self.assertEqual(keys, ['exact_surveyed', 'near_unsurveyed'])
        scores = {item['key']: item['score'] for item in result['items']}
        methods = {item['key']: item['source'] for item in result['items']}
        self.assertEqual(methods['exact_surveyed'], 'phrase')
        self.assertEqual(methods['near_unsurveyed'], 'near_phrase')
        # The raw business scores really do invert; only the guard restores order.
        self.assertGreater(scores['near_unsurveyed'], scores['exact_surveyed'])
        # Pagination checkpoints stay deterministic for the guarded order.
        self.assertEqual(result['integrity']['first_score'], scores['exact_surveyed'])

    def test_no_match_conclusion_is_stable_on_rerun_and_restart(self):
        self.publish_custom([
            venue('surveyed', '星光剧场周末字幕场', layout=hall()),
            venue('unsurveyed', '星光剧场加演字幕场', layout=UNVERIFIED),
        ])
        request = {'query': '星光', 'at': 12000, 'limit': 10,
                   'request_id': 'stable-no-match', 'facets': {'access_section': 'A'}}
        first = self.desk.find(dict(request))
        second = self.desk.find(dict(request))
        self.assertEqual(first['status'], 'no_match')
        self.assertEqual(first['items'], [])
        self.assertEqual(first['filtered'], {'WHEELCHAIR_SLOT_UNAVAILABLE': 2})
        self.assertEqual(second, first)  # same input replays the stored decision

        restarted = self.restart()
        after_restart = restarted.find(dict(request))
        self.assertEqual(after_restart, first)

        # Same body under a fresh request id recomputes to the same conclusion.
        fresh_id = self.desk.find({**request, 'request_id': 'stable-no-match-2'})
        self.assertEqual([i['key'] for i in fresh_id['items']], [])
        self.assertEqual(fresh_id['status'], first['status'])
        self.assertEqual(fresh_id['filtered'], first['filtered'])

    def test_shipped_sample_accessibility_demand_yields_reasoned_no_match(self):
        self.publish()
        for facet, reason in [
            ({'caption_receiver': 'loop'}, 'CAPTION_RECEIVER_UNAVAILABLE'),
            ({'subtitle_locale': 'zh'}, 'CAPTION_LANGUAGE_UNAVAILABLE'),
            ({'access_section': 'A'}, 'WHEELCHAIR_SLOT_UNAVAILABLE'),
        ]:
            with self.subTest(reason=reason):
                result = self.desk.find({**QUERY, 'request_id': 'sample-' + reason,
                                         'facets': facet})
                self.assertEqual(result['status'], 'no_match')
                self.assertEqual(result['items'], [])
                # The surveyed seed hall has sightline geometry but no facility
                # survey; the layout-less sibling must be gated identically.
                self.assertEqual(result['filtered'], {reason: 2})

    def test_canonical_order_guard_holds_for_bare_candidates(self):
        # The ordering layer itself must enforce the invariant even when the
        # adjudication stage did not attach an explicit tier.
        from captionspot.model import Candidate
        from captionspot.session_order.contracts import canonical_order

        surveyed_row = {'title': '星光剧场周末场', 'revision': 1, 'group': 'main',
                        'attributes': {'layout': {'seat': [0, 0, 0],
                                                  'screen': [0, 1, 1],
                                                  'width': 2.0, 'dividers': []}}}
        plain_row = {'title': '星光剧坊周末场', 'revision': 1, 'group': 'side',
                    'attributes': {}}
        exact_surveyed = Candidate('exact_sv', surveyed_row, 1.0,
                                   source='phrase', signal=0.45)   # score 0.45
        approx_unsurveyed = Candidate('near_un', plain_row, 0.98,
                                      source='near_phrase', signal=1.2)  # score 1.176
        self.assertGreater(approx_unsurveyed.score, exact_surveyed.score)
        for pool in ([approx_unsurveyed, exact_surveyed], [exact_surveyed, approx_unsurveyed]):
            self.assertEqual([hit.key for hit in canonical_order(pool)],
                             ['exact_sv', 'near_un'])

    def test_request_contract_still_parses_access_facets(self):
        parsed = Request.parse({'query': '星光', 'at': 1,
                                'facets': {'caption_receiver': 'loop',
                                           'subtitle_locale': 'zh',
                                           'access_section': 'A',
                                           'step_free': 'yes'}})
        self.assertEqual(parsed.facets, {'caption_receiver': 'loop',
                                         'subtitle_locale': 'zh',
                                         'access_section': 'A',
                                         'step_free': 'yes'})
        # The fixture registry itself remains valid JSON seed data.
        self.assertEqual(REGISTRY['policy']['aliases']['故城信'], '旧城来信')
        self.assertTrue(json.loads(json.dumps(REGISTRY)))
