import unittest
from copy import deepcopy

from memory_guard.experience_receipts import (_CLIENTS, _PHASES, _SESSIONS, _SURFACES, _expected,
                                              validate_experience_reads)


def fixture():
    rows = []
    for client, (transport, _) in _CLIENTS.items():
        readings = []
        for i, phase in enumerate(_PHASES):
            fields, answer = _expected(phase)
            for session in _SESSIONS:
                readings.append(dict(phase=phase, session=session, revision=10 + i, answer=answer,
                                     observations={name: dict(fields) for name in _SURFACES}, pageClear=True,
                                     startClear=True if client == 'codex' and session == 'new' else None))
        rows.append(dict(scenario='M029', stage='experience-read', client=client, package='0.10.1',
                         binding='trusted-host-read', transport=transport, modelCalls=0, writeTools=0,
                         readings=readings))
    return {'pg_cycle': {'tests': [test for _, test in _CLIENTS.values()], 'diagnostics': rows}}


class ExperienceReceiptTests(unittest.TestCase):
    def test_M029_missing_or_duplicate_execution_or_receipt_is_rejected(self):
        results = fixture()
        self.assertTrue(validate_experience_reads(results))
        for key in ('tests', 'diagnostics'):
            for duplicate in (False, True):
                bad = deepcopy(results)
                rows = bad['pg_cycle'][key]
                rows[0:1] = [rows[1]] if duplicate else []
                self.assertFalse(validate_experience_reads(bad))

    def test_M029_changed_readings_cannot_pass_the_report(self):
        for kind in ('model', 'writes', 'blank', 'pinned', 'missing', 'positive', 'leak', 'draft', 'grant', 'revision'):
            with self.subTest(kind=kind):
                results = fixture()
                codex = results['pg_cycle']['diagnostics'][0]
                known, new, changed, *_ = codex['readings']
                if kind == 'model':
                    codex['modelCalls'] = 1
                elif kind == 'writes':
                    codex['writeTools'] = False
                elif kind == 'blank':
                    changed['pageClear'] = False
                elif kind == 'pinned':
                    new['startClear'] = None
                elif kind == 'missing':
                    changed['observations'].pop('recall')
                elif kind == 'positive':
                    known['observations']['search'].pop('复测')
                elif kind == 'leak':
                    changed['observations']['hook']['方法'] = known['observations']['hook']['方法']
                elif kind == 'draft':
                    changed['answer'] += '已经自动清理缓存。'
                elif kind == 'grant':
                    known['observations']['reflect']['允许执行'] = 0
                else:
                    new['revision'] += 1
                self.assertFalse(validate_experience_reads(results))
