"""Synthetic receipts for the dual-client decision read controls."""
from copy import deepcopy
import unittest
from uuid import UUID

from memory_guard.decision_receipts import _expected, _source, validate_decision_reads


def fixture():
    rows = []
    producer = 'pg_history.History.test_M088_M089_decision_read'
    for n, client in enumerate(('codex', 'dsh')):
        bank, old, obs, new = [str(UUID(int=4 * n + i)) for i in range(1, 5)]
        reads = []
        row = dict(scenario='M088', stage='decision-read', client=client, bank=bank, package='0.10.1',
                   transport='mcp-stdio' if client == 'codex' else 'dsh-native', binding='trusted-host-read',
                   modelCalls=0, writeTools=0, oldFact=old, oldObservation=obs, newFact=new,
                   oldSource=_source(client, bank, old, 'record-a', '甲'),
                   newSource=_source(client, bank, new, 'record-b', '乙'), readings=reads)
        for phase, stage, revision, ids in (
                ('current', 'answered', 1, [new, old, obs]), ('past', 'answered', 1, [old, obs, new]),
                ('known', 'unverified', 1, [old, new, obs]), ('timeout', 'timeout', 1, []),
                ('invalidated', 'unverified', 2, [new]), ('withdrawn', 'withdrawn', 3, [new])):
            point, answer = _expected(row, phase)
            sources = [row['newSource']] if phase == 'current' else [row['oldSource']] if phase == 'past' else []
            trace = dict(raw_top5_ids=ids, injected=sources, stage=stage)
            surfaces = ('hook', 'search', 'recall', 'reflect')
            for session in ('same', 'new'):
                reads.append(dict(phase=phase, session=session, revision=revision, answer=answer,
                                  startClear=True if client == 'codex' and session == 'new' else None, pageClear=True,
                                  observations={k: deepcopy(point) for k in surfaces},
                                  trace={k: deepcopy(trace) for k in surfaces}))
        rows.append(row)
    return dict(pg_history=dict(tests=[producer, producer + '_dsh'], diagnostics=rows, count=2))


class DecisionReceipts(unittest.TestCase):
    def test_reject_duplicate_or_misbound_reads(self):
        self.assertTrue(validate_decision_reads(fixture()))
        for invalid in (2.0, 0, None):
            data = fixture()
            data['pg_history']['count'] = invalid
            self.assertFalse(validate_decision_reads(data))
        for key in ('diagnostics', 'tests'):
            for duplicate in (False, True):
                with self.subTest(key=key, duplicate=duplicate):
                    data = fixture()
                    rows = data['pg_history'][key]
                    rows[0:1] = [rows[1]] if duplicate else []
                    self.assertFalse(validate_decision_reads(data))
        for key, value in (('modelCalls', False), ('writeTools', 0.0), ('writeTools', 1), ('binding', 'cached'),
                           ('oldSource', 'hs-' + '0' * 64), ('oldFact', 'bad'), ('transport', 'dsh-native')):
            with self.subTest(key=key):
                data = fixture()
                data['pg_history']['diagnostics'][0][key] = value
                self.assertFalse(validate_decision_reads(data))
        data = fixture()
        codex, dsh = data['pg_history']['diagnostics']
        dsh['newFact'] = codex['newFact']
        self.assertFalse(validate_decision_reads(data))

    def test_reject_missing_surface_late_evidence_and_stale_values(self):
        for change in (
                lambda r: r.pop(), lambda r: r[0].update(pageClear=1), lambda r: r[1].update(startClear=None),
                lambda r: r[2].update(revision=True), lambda r: r[3].update(revision=2),
                lambda r: r[4].update(session='new'), lambda r: r[4]['observations'].pop('reflect'),
                lambda r: r[5]['trace'].pop('hook'), lambda r: r[1]['trace']['search']['raw_top5_ids'].pop(),
                lambda r: r[2]['trace']['recall'].update(injected=[]), lambda r: r[0].update(answer='甲'),
                lambda r: r[3]['observations']['hook'].update(入库='2026-06-01T00:00:00+08:00'),
                lambda r: r[4]['observations']['reflect'].update(值='甲'),
                lambda r: r[5]['trace']['search'].update(injected=r[2]['trace']['search']['injected']),
                lambda r: r[6].update(answer='待核验'), lambda r: r[7]['trace']['recall'].update(stage='empty'),
                lambda r: r[8]['observations']['search'].update(值='乙'), lambda r: r[9].update(answer='甲'),
                lambda r: r[8]['trace']['search'].update(stage='not_retrieved'),
                lambda r: [item.update(revision=1) for item in r[8:10]],
                lambda r: r[10]['trace']['hook'].update(injected=r[0]['trace']['hook']['injected']),
                lambda r: r[11]['observations']['recall'].update(状态='已核验')):
            with self.subTest(line=change.__code__.co_firstlineno):
                data = fixture()
                change(data['pg_history']['diagnostics'][0]['readings'])
                self.assertFalse(validate_decision_reads(data))
