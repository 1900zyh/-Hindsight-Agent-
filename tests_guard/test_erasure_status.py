"""Only synthetic in-memory receipts. No database, host settings or model."""
from copy import deepcopy
import json
import unittest

from memory_guard.erasure import _RESTORE
from memory_guard.erasure_status import controlled_erasure, local_progress, summarize_erasure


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
    # Match the independent synthetic controller fixture in test_trial.
    common = dict(scenario='M099', engine='1.4.1', providers='scripted', tablesScanned=20)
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
                   omittedTraceRejected=True, oldGrantRejected=True, inPlaceRestoreReapproved=True,
                   traceDeleteWithDocument=False, removedByEngine=0, immediateStop=True, readableBeforeRepair=4,
                   baselineResiduals={'llm_requests': 6}, after={}, independentScanClean=True,
                   recheckedUnrelated=11, preservedMixedFragments=2, changedOnRetry=0,
                   receipt=dict(reviewed=6, changed=6, already_redacted=0, unassigned=2, requires_independent_scan=True),
                   local=local['layers'], ledger=project['status'], retainedBackupDays=backup['backup_days'],
                   excludedFromRestore=backup['excluded'], earlierEditsRolledBack=True,
                   localProgress=local_progress(local, project, backup, restored=True))
    expiry = dict(common, policy='default_trace_expiry', immediateDeletionPassed=False, stop=True,
                  traceRetentionDays=1, configuredIntervalSeconds=3600, afterDeletion=dict(assigned=4, unassigned=2),
                  afterEarlySweep=6, ageHours=[23, 25], firstSweepRetained=dict(assigned=1, unassigned=1),
                  firstSweepExpired=dict(assigned=3, unassigned=1), afterExpiry={}, unrelatedTracesUnchanged=11)
    linked = dict(deepcopy(offline), policy='reviewed_after_linked_delete', traceDeleteWithDocument=True,
                  removedByEngine=2, readableBeforeRepair=2, baselineResiduals=dict(llm_requests=4),
                  receipt=dict(offline['receipt'], reviewed=4, changed=4))
    return dict(pg_erasure=dict(diagnostics=scans), pg_cleanup=dict(diagnostics=[offline]),
                pg_linked_cleanup=dict(diagnostics=[linked]),
                pg_expiry=dict(diagnostics=[expiry]))


def controlled_receipts():
    rows = []
    for legacy in (True, False):
        masks = 6 if legacy else 0
        traces = {'llm_requests': masks} if legacy else {}
        before = dict(documents=1, chunks=1, memory_units=2, mental_models=1, mental_model_history=1,
                      async_operations=1, **traces)
        sample = dict(tablesScanned=20, before=before, afterAPI=traces, after={}, retryChanges=0,
                      traceEdits=masks, independentTraces=4, mixedPreserved=2 if legacy else 0,
                      cachedDeliveryBlocked=True, exclusionRechecked=True, originalPreserved=True,
                      observationRebuilt=True, queuedWritesFlushed=True, priorApprovalRejected=True, freshApproval=True)
        backup = dict(format='pg_dump custom', beforeDeletion=True, digest=('a' if legacy else 'b') * 64,
                      restoreIntoNewDatabase=True, oldApprovalRejected=True, retained='temporary test only')
        rows.append(dict(scenario='M099', engine='1.4.1', policy='legacy_reviewed' if legacy else 'guarded_new',
                         stop=False, excluded=dict.fromkeys(LAYERS, 1), pgBackup=backup,
                         progress=local_progress(*local_receipts(), restored=True),
                         initial=dict(sample, restored=False, approvedChanges=2, previouslyAbsent=2,
                                      lostResponseReconciled=True, workerRestarted=True),
                         restored=dict(sample, restored=True, approvedChanges=4, previouslyAbsent=0,
                                       lostResponseReconciled=False, workerRestarted=False)))
    return {'pg_delete': {'diagnostics': rows}}


class ErasureStatusTests(unittest.TestCase):
    def test_M099_consistently_underreported_traces_do_not_pass_both_restores(self):
        for count, mixed in ((2, 1), (5, 2), (6, 1), (7, 2), (6.0, 2), (6, 2.0)):
            with self.subTest(count=count, mixed=mixed):
                data = controlled_receipts()
                row = data['pg_delete']['diagnostics'][0]
                for phase in ('initial', 'restored'):
                    scan = row[phase]
                    scan['before']['llm_requests'] = count
                    scan.update(afterAPI={'llm_requests': count}, traceEdits=count, mixedPreserved=mixed)
                self.assertFalse(controlled_erasure(data)['verified'])
        for key, value in [('approvedChanges', 2.0), ('afterAPI', {'llm_requests': 6.0}),
                           ('independentTraces', 5), ('tablesScanned', 7)]:
            with self.subTest(field=key):
                data = controlled_receipts()
                row = data['pg_delete']['diagnostics'][0]
                row['initial'][key] = value
                if key == 'tablesScanned':
                    row['restored'][key] = value
                self.assertFalse(controlled_erasure(data)['verified'])

    def test_M099_repairs_require_the_seed_inventory_and_full_table_scan(self):
        for suite, policy in [('pg_cleanup', 'offline'), ('pg_linked_cleanup', 'linked_repair')]:
            for change in ('omit', 'mixed', 'tables', 'removed', 'float', 'redacted'):
                with self.subTest(suite=suite, change=change):
                    data = receipts()
                    row = data[suite]['diagnostics'][0]
                    receipt = row['receipt']
                    if change == 'omit':
                        row['readableBeforeRepair'] -= 1
                        row['baselineResiduals']['llm_requests'] -= 1
                        receipt['reviewed'] -= 1
                        receipt['changed'] -= 1
                    elif change == 'mixed':
                        row['readableBeforeRepair'] += 1
                        row['preservedMixedFragments'] = receipt['unassigned'] = 1
                    elif change == 'tables':
                        row['tablesScanned'] -= 1
                    elif change == 'removed':
                        row['removedByEngine'] += 1
                    elif change == 'float':
                        row['baselineResiduals']['llm_requests'] = float(receipt['reviewed'])
                    else:
                        receipt['changed'] -= 1
                        receipt['already_redacted'] = 1
                    self.assertFalse(summarize_erasure(data)[policy]['verified'])

    def test_M099_incomplete_negative_control_is_still_a_stop(self):
        for key, value in [('before', 5), ('afterDocumentAndPage', 6.0), ('after', 4)]:
            with self.subTest(key=key):
                data = receipts()
                row = data['pg_erasure']['diagnostics'][0]
                row[key]['llm_requests'] = value
                if key == 'after':
                    row['afterDocumentAndPage']['llm_requests'] = value
                    row['readableResidualTraces'] = row['residualTraceGroups'][0]['rows'] = 2
                status = summarize_erasure(data)
                self.assertFalse(status['policies']['full_trace_default']['verified'])
                self.assertTrue(status['stop'])

    def test_M099_matching_partial_scans_cannot_replace_the_independent_inventory(self):
        data = {**receipts(), **controlled_receipts()}
        self.assertTrue(controlled_erasure(data)['verified'])
        for row in data['pg_delete']['diagnostics']:
            for phase in ('initial', 'restored'):
                row[phase]['tablesScanned'] -= 1
        self.assertFalse(controlled_erasure(data)['verified'])
        data['pg_erasure']['diagnostics'][0]['tablesScanned'] -= 1
        data['pg_cleanup']['diagnostics'][0]['tablesScanned'] -= 1
        data['pg_expiry']['diagnostics'][0]['tablesScanned'] -= 1
        status = summarize_erasure(data)
        self.assertFalse(status['offline']['verified'])
        self.assertFalse(status['expiry']['verified'])
        self.assertTrue(status['linked_repair']['verified'])
        self.assertIn('residue_before_expiry', status['reasons'])

    def test_M099_require_both_lifecycles_without_clearing_the_stop_rule(self):
        data = controlled_receipts()
        self.assertTrue(controlled_erasure(data)['verified'])
        for field in ('workerRestarted', 'priorApprovalRejected', 'freshApproval', 'lostResponseReconciled'):
            with self.subTest(field=field):
                case = deepcopy(data)
                case['pg_delete']['diagnostics'][1]['initial'][field] = False
                self.assertFalse(controlled_erasure(case)['verified'])
        for field, value in [('retryChanges', 1), ('originalPreserved', False), ('tablesScanned', 0),
                             ('after', {'llm_requests': 1}), ('traceEdits', 0)]:
            with self.subTest(field=field):
                case = deepcopy(data)
                case['pg_delete']['diagnostics'][0]['restored'][field] = value
                self.assertFalse(controlled_erasure(case)['verified'])
        data.update(receipts())
        self.assertTrue(summarize_erasure(data)['stop'])
        self.assertFalse(controlled_erasure(data)['authorizes_trial'])
        data['pg_delete']['diagnostics'].pop()
        self.assertFalse(controlled_erasure(data)['verified'])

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
        for field in ('omittedTraceRejected', 'oldGrantRejected', 'inPlaceRestoreReapproved'):
            for suite, name in (('pg_cleanup', 'offline'), ('pg_linked_cleanup', 'linked_repair')):
                with self.subTest(field=field, suite=suite):
                    data = receipts()
                    del data[suite]['diagnostics'][0][field]
                    self.assertFalse(summarize_erasure(data)[name]['verified'])
        for key, value in [('singleBank', False), ('ledger', 'partial'), ('independentScanClean', 1),
                           ('after', {'llm_requests': 1}), ('recheckedUnrelated', 0), ('retainedBackupDays', None),
                           ('excludedFromRestore', {'facts': 1}), ('changedOnRetry', False), ('local', {}),
                           ('preservedMixedFragments', 1), ('receipt', {'reviewed': 6, 'changed': 6}),
                           ('localProgress', {}), ('localProgress', dict(stop=True))]:
            with self.subTest(field=key):
                data = receipts()
                data['pg_cleanup']['diagnostics'][0][key] = value
                self.assertFalse(summarize_erasure(data)['offline']['verified'])

    def test_M099_linked_repair_requires_its_own_inventory_and_preserves_failure(self):
        status = summarize_erasure(receipts())
        self.assertTrue(status['linked_repair']['verified'])
        self.assertTrue(status['stop'])
        for key, value in [('traceDeleteWithDocument', False), ('removedByEngine', 0), ('immediateStop', False),
                           ('readableBeforeRepair', 4), ('changedOnRetry', 1), ('after', {'llm_requests': 2}),
                           ('preservedMixedFragments', 0), ('independentScanClean', False)]:
            with self.subTest(key=key):
                data = receipts()
                data['pg_linked_cleanup']['diagnostics'][0][key] = value
                self.assertIn('linked_repair_unverified', summarize_erasure(data)['reasons'])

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
