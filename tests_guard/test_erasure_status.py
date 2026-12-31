"""Only synthetic in-memory receipts. No database, host settings or model."""
from copy import deepcopy
import json
import unittest

from memory_guard.erasure import _RESTORE
from memory_guard.erasure_status import local_progress, summarize_erasure


LAYERS = ('original', 'facts', 'observations', 'pages', 'index', 'cache')


def local_receipts():
    local = dict(layers=dict.fromkeys((*LAYERS, 'preferences'), 'removed'), affected=6, online_complete=True,
                 backup_days=14, restore=_RESTORE)
    project = dict(status='cleared', events=1, tasks=1, mixed_tasks=0, pending_tasks=0)
    backup = dict(layers=list(LAYERS), expired=False, excluded=dict.fromkeys(LAYERS, 1),
                  backup_days=14, restore=_RESTORE)
    return local, project, backup


def receipts():
    local, project, backup = local_receipts()
    common = dict(scenario='M099', engine='1.4.1', providers='scripted', tablesScanned=33)
    scans = []
    for policy, linked, detail, count in [('full_trace_default', False, 'full', 6),
                                          ('full_trace_delete_linked', True, 'full', 4),
                                          ('metadata_from_ingestion', True, 'metadata', 0)]:
        before = dict(documents=1, chunks=1, memory_units=2, mental_models=1, mental_model_history=1, async_operations=1)
        groups = []
        after = {}
        if count:
            before['llm_requests'] = 6
            groups = [dict(attribution='target', rows=count - 2), dict(attribution='unassigned', rows=2)]
            after = dict(llm_requests=count)
        scans.append(dict(common, policy=policy, traceRetentionDays=1, traceDetail=detail,
                          traceDeleteWithDocument=linked, before=before, after=after, terminalJobsRemoved=2,
                          afterDocumentAndPage=dict(async_operations=1, **after), retainedIndependent=True,
                          cachedDeliveryBlocked=True, onlineMarkerAbsent=not after, stop=bool(after),
                          residualTraceGroups=groups, readableResidualTraces=max(0, count - 2)))
    offline = dict(common, policy='reviewed_offline_embedding_inputs', singleBank=True,
                   baselineResiduals={'llm_requests': 6}, after={}, independentScanClean=True,
                   recheckedUnrelated=11, preservedMixedFragments=2, changedOnRetry=0,
                   receipt=dict(reviewed=6, changed=6, already_redacted=0, unassigned=2, requires_independent_scan=True),
                   local=local['layers'], ledger=project['status'], retainedBackupDays=backup['backup_days'],
                   excludedFromRestore=backup['excluded'], earlierEditsRolledBack=True)
    expiry = dict(common, policy='default_trace_expiry', immediateDeletionPassed=False, stop=True,
                  traceRetentionDays=1, configuredIntervalSeconds=3600, afterDeletion=dict(assigned=4, unassigned=2),
                  afterEarlySweep=6, ageHours=[23, 25], firstSweepRetained=dict(assigned=1, unassigned=1),
                  firstSweepExpired=dict(assigned=3, unassigned=1), afterExpiry={}, unrelatedTracesUnchanged=11)
    return dict(pg_erasure=dict(diagnostics=scans), pg_cleanup=dict(diagnostics=[offline]),
                pg_expiry=dict(diagnostics=[expiry]))


class ErasureStatusTests(unittest.TestCase):
    def test_M099_repair_and_expiry_do_not_override_immediate_residues(self):
        results = receipts()
        snapshot = deepcopy(results)
        status = summarize_erasure(results)
        self.assertEqual(results, snapshot)
        self.assertTrue(status['stop'])
        self.assertTrue(status['offline']['verified'])
        self.assertTrue(status['expiry']['verified'])
        self.assertTrue(status['expiry']['immediate_failed'])
        self.assertTrue(status['prevention'])
        self.assertEqual(status['offline']['backup_days'], 14)
        self.assertEqual(status['expiry']['retention_days'], 1)
        self.assertIn('host_transcript', status['outside_control'])
        for k, n in [('full_trace_default', 6), ('full_trace_delete_linked', 4)]:
            scan = status['policies'][k]
            self.assertTrue(scan['verified'])
            self.assertFalse(scan['clean'])
            self.assertEqual((scan['residual'], scan['unassigned'], scan['readable']), (n, 2, n - 2))
            self.assertIn(k + '_residue', status['reasons'])

    def test_M099_an_unassigned_or_other_bank_residue_is_not_a_clean_scan(self):
        results = receipts()
        row = results['pg_erasure']['diagnostics'][2]
        for label in ('unassigned', 'empty', 'other', 'unsupported'):
            row.update(after={'llm_requests': 1}, stop=True, onlineMarkerAbsent=False,
                       residualTraceGroups=[dict(attribution=label, rows=1)])
            status = summarize_erasure(results)
            self.assertFalse(status['prevention'])
            self.assertIn('metadata_from_ingestion_residue', status['reasons'])
        row.update(after={}, stop=False, onlineMarkerAbsent=True)
        self.assertFalse(summarize_erasure(results)['prevention'])

    def test_M099_later_configuration_and_incomplete_scans_are_unverified(self):
        for key, value in [('before', {'llm_requests': 1}), ('traceDetail', 'full'), ('tablesScanned', True),
                           ('cachedDeliveryBlocked', 1), ('after', None), ('residualTraceGroups', [None]),
                           ('readableResidualTraces', False), ('terminalJobsRemoved', 0)]:
            with self.subTest(field=key):
                data = receipts()
                data['pg_erasure']['diagnostics'][2][key] = value
                self.assertFalse(summarize_erasure(data)['prevention'])
        data = receipts()
        scans = data['pg_erasure']['diagnostics']
        scans[2]['before']['llm_requests'] = 1
        self.assertFalse(summarize_erasure(data)['prevention'])
        scans.append(dict(scans[0]))
        self.assertFalse(summarize_erasure(data)['policies']['full_trace_default']['verified'])

    def test_M099_offline_must_have_provenance_complete_layers_and_independent_readback(self):
        for key, value in [('singleBank', False), ('ledger', 'partial'), ('independentScanClean', 1),
                           ('after', {'llm_requests': 1}), ('recheckedUnrelated', 0), ('retainedBackupDays', None),
                           ('excludedFromRestore', {'facts': 1}), ('changedOnRetry', False), ('local', {}),
                           ('preservedMixedFragments', 1), ('receipt', {'reviewed': 6, 'changed': 6})]:
            with self.subTest(field=key):
                data = receipts()
                data['pg_cleanup']['diagnostics'][0][key] = value
                self.assertFalse(summarize_erasure(data)['offline']['verified'])

    def test_M099_expiry_needs_before_and_after_sweep_evidence(self):
        for key, value in [('ageHours', [1, 2]), ('afterEarlySweep', 4), ('firstSweepExpired', {}),
                           ('immediateDeletionPassed', True), ('afterExpiry', {'llm_requests': 2})]:
            data = receipts()
            data['pg_expiry']['diagnostics'][0][key] = value
            self.assertFalse(summarize_erasure(data)['expiry']['verified'])

    def test_M099_missing_receipts_are_unknown_and_do_not_echo_payloads(self):
        marker = 'private-unit-canary'
        for data in (None, False, {}, {'pg_erasure': {'diagnostics': [marker]}}):
            status = summarize_erasure(data)
            self.assertTrue(status['stop'])
            self.assertFalse(status['offline']['verified'])
            self.assertIsNone(status['policies']['full_trace_default']['residual'])
            self.assertNotIn(marker, json.dumps(status))

    def test_M099_local_work_and_restore_remain_separate_from_external_stores(self):
        local, project, backup = local_receipts()
        status = local_progress(local, project, backup, restored=True)
        self.assertFalse(status['stop'])
        self.assertIn('external_hindsight', status['outside_control'])
        self.assertIn('backups', status['outside_control'])
        self.assertTrue(local_progress(local, project, backup)['stop'])
        for key in ('mixed_tasks', 'pending_tasks'):
            self.assertTrue(local_progress(local, {**project, key: 1}, backup, restored=True)['stop'])
        for key, value in [('expired', True), ('backup_days', 30), ('excluded', None)]:
            self.assertTrue(local_progress(local, project, {**backup, key: value}, restored=True)['stop'])
        local['layers']['cache'] = 'unverified'
        self.assertTrue(local_progress(local, project, backup, restored=True)['stop'])
