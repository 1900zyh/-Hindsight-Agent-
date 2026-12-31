import unittest

from memory_guard.resume_receipts import _CLIENTS, _expected, _PHASES, _SURFACES, _TEST, validate_task_reads


def fixture():
    rows = []
    for client, transport in _CLIENTS.items():
        reads = []
        for i, phase in enumerate(_PHASES):
            view, answer = _expected(phase)
            for session in ('same', 'new'):
                reads.append(dict(phase=phase, session=session, revision=i, answer=answer,
                                  observations={k: dict(view) for k in _SURFACES}, pageClear=True,
                                  startClear=True if client == 'codex' and session == 'new' else None,
                                  probeCalls=8 if phase in ('running', 'lost', 'exited') else 0))
        rows.append(dict(scenario='M035', stage='task-resume', client=client, binding='trusted-host-read',
                         package='0.10.1', transport=transport, processStarts=1, processExit=0,
                         modelCalls=0, writeTools=0, gitBuilds=['a' * 40, 'b' * 40], readings=reads))
    return dict(pg_cycle=dict(tests=[_TEST, _TEST + '_dsh'], diagnostics=rows))


class ResumeReceipts(unittest.TestCase):
    def test_reject_missing_client_or_misreported_probe(self):
        results = fixture()
        self.assertTrue(validate_task_reads(results))
        results['pg_cycle']['tests'].pop()
        self.assertFalse(validate_task_reads(results))
        for mutate in (lambda r: r.update(client='dsh'), lambda r: r.update(processStarts=2),
                       lambda r: r.update(processExit=False), lambda r: r.update(modelCalls=1),
                       lambda r: r.update(gitBuilds=['a' * 40] * 2), lambda r: r['readings'].pop(),
                       lambda r: r['readings'][0]['observations']['hook'].update(批准='old'),
                       lambda r: r['readings'][1].update(startClear=None),
                       lambda r: r['readings'][4]['observations']['recall'].update(test='verified'),
                       lambda r: r['readings'][12].update(probeCalls=0),
                       lambda r: r['readings'][14].update(answer='已完成'),
                       lambda r: r['readings'][17].update(revision=0)):
            with self.subTest(mutate=mutate):
                results = fixture()
                mutate(results['pg_cycle']['diagnostics'][0])
                self.assertFalse(validate_task_reads(results))
