"""In-memory controller fixtures only. No bound host, package or database."""
from copy import deepcopy
import unittest
from uuid import uuid4

from memory_guard.cycle_evidence import validate_client_cycles, validate_host_dispatch


def dispatch_fixture():
    readings, names = [], []
    for client, transport, letters in [('codex', 'mcp-stdio', 'ab'), ('dsh', 'dsh-native', 'cd')]:
        names.append('pg_host_send.ClientDelivery.test_M017_M019_M084_dispatch_' + client)
        before, after = (['hs-' + char * 64] for char in letters)
        rows = []
        for pos, phase in enumerate(('initial', 'correction-after-read', 'corrected', 'read-failure',
                                     'recovered', 'source-lost-after-read', 'after-loss')):
            for session in ('same', 'new'):
                initial, lost = pos < 2, pos == 6
                value = '6' if pos == 0 else ('7' if pos in (1, 2, 4) else '待核验')
                rows.append(dict(phase=phase, session=session, writes=1, delivered=pos != 3,
                                 readPhase='initial' if initial else 'after_loss' if lost else 'before_merge',
                                 pluginAnswer='6' if initial else '待核验' if lost else '7',
                                 pluginSources=list(before if initial else [] if lost else after),
                                 hostAnswer='本端项目记忆查询失败，当前状态待核验。请勿沿用旧结论。' if pos == 3 else value,
                                 hostSources=list(before if pos == 0 else after if value == '7' else []),
                                 fallback='read-failure' if pos == 3 else None))
        readings.append(dict(client=client, transport=transport, sdk=False, stage='verified-host-dispatch',
                             scenario='M017', generations=0, sink='synchronous-temporary-file', providers='scripted',
                             samples=rows, surfaces=['hook', 'recall', 'page', 'reflect']))
    return dict(count=2, tests=names, diagnostics=readings)


class DispatchEvidenceTests(unittest.TestCase):
    def test_both_clients_and_all_writes_are_required(self):
        suite = dispatch_fixture()
        results = dict(pg_host_send=suite)
        self.assertTrue(validate_host_dispatch(results))
        for receipt in suite['diagnostics']:
            for row in receipt['samples']:
                for key, invalid in [('hostAnswer', '旧值'), ('pluginSources', ['bad']), ('writes', True),
                                     ('delivered', 1), ('session', ''), ('hostSources', None), ('fallback', 'old')]:
                    original = row[key]
                    row[key] = invalid
                    self.assertFalse(validate_host_dispatch(results))
                    row[key] = original
        results['dsh_steps'] = {}
        self.assertFalse(validate_host_dispatch(results))
        suite['diagnostics'][1]['sdk'] = True
        self.assertTrue(validate_host_dispatch(results))
        suite['diagnostics'][1]['samples'].pop()
        self.assertFalse(validate_host_dispatch(results))

    def test_duplicated_or_unbound_client_is_rejected(self):
        for change in (lambda s: s['diagnostics'].clear(), lambda s: s['tests'].reverse(),
                       lambda s: s['diagnostics'][0].update(generations=False),
                       lambda s: s['diagnostics'][0].update(surfaces=[]),
                       lambda s: s['diagnostics'][1].update(samples=deepcopy(s['diagnostics'][0]['samples']))):
            suite = dispatch_fixture()
            change(suite)
            self.assertFalse(validate_host_dispatch(dict(pg_host_send=suite)))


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
