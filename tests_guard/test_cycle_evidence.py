"""In-memory controller fixtures only. No bound host, package or database."""
from copy import deepcopy
import unittest
from uuid import uuid4

from memory_guard.cycle_evidence import validate_client_cycles


def cycles():
    events = ['first_chunk', 'old_refresh_waiting', 'revision_committed', 'old_fact_renumbered',
              'correction_delivered', 'old_refresh_rejected', 'worker_restarted_and_verified',
              'backup_replayed', 'source_unavailable']
    phases = ('initial', 'before_merge', 'after_renumber', 'after_restart', 'after_restore', 'after_loss')
    test = 'pg_cycle.CorrectionCycle.test_M017_M080_M084_M085_M087_renumber_before_release'
    rows = []
    for client, transport, keys in [('codex', 'mcp-stdio', 'ab'), ('dsh', 'dsh-native', 'cd')]:
        old, fixed = ['hs-' + k * 64 for k in keys]
        readings = []
        for phase in phases:
            value, evidence, authority, stamp = ('6', [old], 'driver', 1) if phase == 'initial' else (
                (None, [], None, 3) if phase == 'after_loss' else ('7', [fixed], 'errata', 2))
            record = dict(value=value, evidence=evidence, authority=authority, status='已核验' if value else '待核验')
            for session in ('same', 'new'):
                entries = ['hook', 'recall', 'page', 'reflect']
                readings.append(dict(phase=phase, session=session, answer=value or '待核验', evidence=evidence,
                                     authority=authority, revision=stamp, surfaces=entries,
                                     observations={k: deepcopy(record) for k in entries}))
        rows.append(dict(scenario='M017', stage='client-tool-cycle', client=client, transport=transport,
                         defaultControl=dict(answer='待核验', evidence=[], authority=None, status='待核验'),
                         binding='trusted-host-read', order=list(events), package='0.10.1', providers='scripted',
                         lossDetectedBy='host-hook' if client == 'dsh' else 'engine-recall',
                         modelCalls=0, writeTools=0, oldFact=str(uuid4()), newOldFact=str(uuid4()),
                         writerExit=73, oldSource=old, correctedSource=fixed, backupMode='ledger-replay',
                         afterLossHold=dict(source=fixed, status='missing_document'), readings=readings))
    codex = rows[0]
    rows.append(dict(scenario='M017', stage='renumber-before-release', order=events, providers='scripted',
                     writerExit=73, answerProvider='program', modelCalls=0, first='版本 6', warning='已变更',
                     correction='7', pageReadback='driver / version = 7', writtenFact=str(uuid4()),
                     oldFact=codex['oldFact'], newOldFact=codex['newOldFact'], previousCacheBlocked=True,
                     correctedSource=codex['correctedSource'], secondWorkerIdle=True, amendment='7，修订编号为 errata。',
                     readings=[dict(phase=r['phase'], session=r['session'], answer=r['answer'], revision=2,
                                    injected=r['evidence'], recallStatus='ok', sourceFailures={})
                               for r in codex['readings'][2:]]))
    rows[-1]['readings'][-2].update(recallStatus='partial', sourceFailures={codex['correctedSource']: 'missing_document'})
    return dict(count=2, tests=[test, test + '_dsh'], diagnostics=rows)


class CycleEvidenceTests(unittest.TestCase):
    def test_each_surface_rechecks_original_and_lost_source(self):
        saved = cycles()
        self.assertTrue(validate_client_cycles(dict(pg_cycle=saved)))
        for client in (0, 1):
            for index in range(12):
                for name in ('hook', 'recall', 'page', 'reflect'):
                    group = deepcopy(saved)
                    reading = group['diagnostics'][client]['readings'][index]
                    reading['observations'][name]['value'] = '7' if index < 2 else '6'
                    self.assertFalse(validate_client_cycles(dict(pg_cycle=group)))

    def test_cannot_reuse_results_or_skip_a_control(self):
        for edit in (lambda rows: rows.pop(), lambda rows: rows.append(rows[0]),
                     lambda rows: rows[1].update(client='codex'), lambda rows: rows[0].update(writeTools=False),
                     lambda rows: rows[1].update(oldSource=rows[0]['correctedSource']),
                     lambda rows: rows[0]['readings'][4].update(revision=True),
                     lambda rows: rows[1]['readings'][5].update(revision=1),
                     lambda rows: rows[2].update(oldFact=str(uuid4())), lambda rows: rows[0]['order'].reverse(),
                     lambda rows: rows[2].update(correction='6'), lambda rows: rows[2].update(writtenFact=None),
                     lambda rows: rows[2].update(pageReadback='driver / version = 6'),
                     lambda rows: rows[2]['readings'][-2].update(sourceFailures={'wrong': 'timeout'}),
                     lambda rows: rows[1]['afterLossHold'].clear(), lambda rows: rows[1]['defaultControl'].clear()):
            group = cycles()
            edit(group['diagnostics'])
            self.assertFalse(validate_client_cycles(dict(pg_cycle=group)))
