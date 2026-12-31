"""Only synthetic in-memory receipts. No database, host settings or model."""
from copy import deepcopy
import json
import unittest

from memory_guard.erasure import _RESTORE
from memory_guard.erasure_status import (controlled_erasure, database_trace_prevention, integrated_erasure, local_progress,
                                         summarize_erasure, trace_first_erasure)
from tests_guard.test_erasure_clients import client_receipt


LAYERS = ('original', 'facts', 'observations', 'pages', 'index', 'cache')


def local_receipts():
    local = dict(layers=dict.fromkeys((*LAYERS, 'preferences'), 'removed'), affected=6, online_complete=True,
                 backup_days=14, restore=_RESTORE)
    project = dict(status='cleared', events=1, tasks=1, mixed_tasks=0, pending_tasks=0, experiences=0,
                   pending_experiences=0, unattributed_experiences=0)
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


def _lifecycle_rows(policies, *, trace_first=False):
    rows = []
    for policy, masks, removed in policies:
        legacy = policy != 'guarded_new'
        traces = {'llm_requests': masks} if legacy and not trace_first else {}
        before = dict(documents=1, chunks=1, memory_units=2, mental_models=1, mental_model_history=1,
                      async_operations=1)
        if legacy:
            before['llm_requests'] = 6
        sample = dict(tablesScanned=20, before=before, afterAPI=traces, after={}, retryChanges=0,
                      traceDeleteWithDocument=bool(removed), removedByEngine=removed, cascadeIdsVerified=True,
                      traceEdits=masks, independentTraces=4, mixedPreserved=2 if legacy else 0,
                      cachedDeliveryBlocked=True, exclusionRechecked=True, originalPreserved=True,
                      observationRebuilt=True, queuedWritesFlushed=True, priorApprovalRejected=True, freshApproval=True)
        if trace_first:
            sample.update(traceFirst=True, documentLast=True, tracesAtDocumentCommit=0, afterDocumentCommit={},
                          omissionRejected=True,
                          priorTraceApprovalRejected=True, unrelatedTracesPreserved=True)
        initial_changes, absent = (0, 4) if trace_first else (2, 2)
        digest = str(len(rows) + (4 if trace_first else 1)) * 64
        backup = dict(format='pg_dump custom', beforeDeletion=True, digest=digest,
                      restoreIntoNewDatabase=True, oldApprovalRejected=True, retained='temporary test only')
        rows.append(dict(scenario='M099', engine='1.4.1', policy=policy,
                         stop=False, excluded=dict.fromkeys(LAYERS, 1), pgBackup=backup,
                         progress=local_progress(*local_receipts(), restored=True),
                         initial=dict(sample, restored=False, approvedChanges=initial_changes, previouslyAbsent=absent,
                                      lostResponseReconciled=True, workerRestarted=True),
                         restored=dict(deepcopy(sample), restored=True, approvedChanges=4, previouslyAbsent=0,
                                       lostResponseReconciled=False, workerRestarted=False)))
    return rows


def controlled_receipts():
    rows = _lifecycle_rows([('legacy_reviewed', 6, 0), ('guarded_new', 0, 0), ('legacy_linked_reviewed', 4, 2)])
    return {'pg_delete': {'diagnostics': rows}}


def trace_first_receipts():
    rows = _lifecycle_rows([('trace_first_default', 6, 0), ('trace_first_linked', 4, 2)], trace_first=True)
    return dict(receipts(), pg_trace_first={'diagnostics': rows})


def integrated_receipts():
    data = trace_first_receipts()
    before = dict(sessions=1, turns=1, documents=1, chunks=1, facts=1)
    after = dict(before, sessions=0, turns=0)
    empty = {k: 0 for k in before}
    data['pg_session_erasure'] = dict(diagnostics=[dict(scenario='M099', providers='scripted', traceMode='metadata',
        tablesScanned=20, sessionDeletionOnly=dict(before=before, after=after, nativeReplayAccepted=True),
        guardedSessionDeletion=dict(before=before, afterSession=after, afterDocument=empty,
            beforeMarkers={'async_operations': 1, 'chunks': 1, 'documents': 1, 'memory_units': 1, 'session_turns': 1},
            afterDocumentMarkers={'async_operations': 1}, terminalJobsRemoved=2, afterReplay=empty,
            finalMarkers={}, blockedReplay=dict(original=True, knownDerivative=True, newDerivative=True),
            engineCallsForReplay=dict(append=0, retain=0), exclusionsCommittedBeforeDelete=2,
            unrelatedPreserved=True, newTurnAccepted=True))])
    for row, client, digest in zip(data['pg_trace_first']['diagnostics'], ('codex', 'dsh'), ('e', 'f'), strict=True):
        row.update(clientErasure=client_receipt(client),
                   attributedExperience=dict(removed=1, pending=0, unattributed=0, replayBlocked=True,
                                             retainedIndependent=True, localFileChecked=True),
                   ledgerBackup=dict(digest=digest * 64, defaultRejected=True, oldBodyRemainsInBackup=True,
                                     filteredRestore=True, exclusionsReplayed=True, taskStoreNotImported=True))
    return data


class ErasureStatusTests(unittest.TestCase):
    def test_M099_integrated_needs_sessions_both_clients_and_independent_archives(self):
        data = integrated_receipts()
        valid = integrated_erasure(data)
        self.assertTrue(valid['verified'])
        self.assertFalse(valid['authorizes_trial'])
        self.assertTrue(summarize_erasure(data)['stop'])
        for section, phase, field, value in (
            ('pg_session_erasure', 'sessionDeletionOnly', 'nativeReplayAccepted', False),
            ('pg_session_erasure', 'guardedSessionDeletion', 'finalMarkers', {'session_turns': 1}),
            ('pg_session_erasure', 'guardedSessionDeletion', 'exclusionsCommittedBeforeDelete', 2.0),
            ('pg_trace_first', 'attributedExperience', 'unattributed', 1),
            ('pg_trace_first', 'attributedExperience', 'removed', True),
            ('pg_trace_first', 'ledgerBackup', 'oldBodyRemainsInBackup', 1),
            ('pg_trace_first', 'ledgerBackup', 'digest', 'f' * 64),
        ):
            with self.subTest(phase=phase, field=field, value=value):
                case = deepcopy(data)
                case[section]['diagnostics'][0][phase][field] = value
                self.assertFalse(integrated_erasure(case)['verified'])
        row = data['pg_trace_first']['diagnostics'][0]['clientErasure']['readings'][4]
        row['targetAnswer'] = 'target'
        self.assertFalse(integrated_erasure(data)['verified'])

    @staticmethod
    def trace_database():
        rows = []
        for linked in (False, True):
            scan = dict(tablesScanned=20, before=dict(async_operations=1, chunks=1, documents=1,
                        memory_units=2, mental_model_history=1, mental_models=1), afterDocumentCommit={},
                        afterAPI={}, after={}, traceRows=10, unassignedRows=2, rawMarkerRows=6, freshProbeRows=1,
                        traceDeleteWithDocument=linked, removedByEngine=2 if linked else 0, cascadeIdsVerified=True,
                        policyVerified=True, queuedWritesFlushed=True, retainedIndependent=True,
                        observationRebuilt=True, cachedDeliveryBlocked=True, terminalJobsRemoved=2,
                        directInsertVerified=True, directUpdateVerified=True, usageVerified=True)
            backup = dict(format='pg_dump custom', beforeDeletion=True, digest=('b' if linked else 'a') * 64,
                          restoreIntoNewDatabase=True, retained='temporary test only')
            rows.append(dict(policy='db_linked' if linked else 'db_default', engine='1.4.1', scenario='M099',
                             providers='scripted', traceDetail='full', stop=False, traceDeleteWithDocument=linked,
                             pgBackup=backup, initial=dict(scan, restored=False), restored=dict(deepcopy(scan), restored=True)))
        return dict(receipts(), pg_trace_policy=dict(diagnostics=rows))

    def test_M099_database_prevention_never_changes_negative_controls(self):
        data = self.trace_database()
        original = deepcopy(data)
        result = database_trace_prevention(data)
        self.assertIs(result['verified'], True)
        self.assertIs(result['authorizes_trial'], False)
        self.assertEqual(list(result['policies']), ['db_default', 'db_linked'])
        self.assertIn('preexisting_traces', result['outside_control'])
        self.assertEqual(data, original)
        baseline = summarize_erasure(data)
        self.assertIs(baseline['stop'], True)
        self.assertEqual([v['residual'] for v in baseline['policies'].values()], [6, 4, 0])
        del data['pg_trace_policy']
        self.assertIs(database_trace_prevention(data)['verified'], False)
        self.assertEqual(summarize_erasure(data), baseline)

    def test_M099_database_prevention_requires_independent_backup_and_verified_writes(self):
        data = self.trace_database()
        first, second = data['pg_trace_policy']['diagnostics']
        for rows in ([], [first], [first, first], [second, first], [first, dict(second, pgBackup=first['pgBackup'])],
                     [first, dict(second, stop=0)], [first, dict(second, traceDetail='metadata')]):
            data['pg_trace_policy']['diagnostics'] = rows
            self.assertIs(database_trace_prevention(data)['verified'], False)
        for key, value in dict(rawMarkerRows=0, traceRows=0, freshProbeRows=True, after={'llm_requests': 1},
                               afterDocumentCommit=[], afterAPI=None, unassignedRows=2.0, policyVerified=1,
                               cascadeIdsVerified=False, tablesScanned=33, terminalJobsRemoved=1,
                               directInsertVerified=1, directUpdateVerified=False, usageVerified=False,
                               queuedWritesFlushed=False, restored=False, removedByEngine=0).items():
            with self.subTest(field=key):
                scan = dict(second['restored'], **{key: value})
                data['pg_trace_policy']['diagnostics'] = [first, dict(second, restored=scan)]
                self.assertIs(database_trace_prevention(data)['verified'], False)

    def test_M099_trace_first_is_separate_from_ordinary_deletion_and_trial_decisions(self):
        data = trace_first_receipts()
        snapshot = deepcopy(data)
        status = trace_first_erasure(data)
        self.assertTrue(status['verified'])
        self.assertEqual(list(status['policies']), ['trace_first_default', 'trace_first_linked'])
        self.assertFalse(status['authorizes_trial'])
        self.assertEqual(data, snapshot)
        self.assertFalse(controlled_erasure(data)['verified'])
        data.update(controlled_receipts())
        self.assertEqual(trace_first_erasure(data), status)
        self.assertTrue(controlled_erasure(data)['verified'])
        self.assertTrue(summarize_erasure(data)['stop'])
        del data['pg_trace_first']
        self.assertFalse(trace_first_erasure(data)['verified'])
        self.assertTrue(controlled_erasure(data)['verified'])

    def test_M099_trace_first_requires_both_policies_once_in_order(self):
        data = trace_first_receipts()
        first, second = data['pg_trace_first']['diagnostics']
        guarded = controlled_receipts()['pg_delete']['diagnostics'][1]
        for entries in (None, [], [first], [second, first], [first, first], [first, guarded],
                        [first, second, guarded], [first, dict(second, engine='other')], [first, 'private-canary']):
            data['pg_trace_first']['diagnostics'] = entries
            status = trace_first_erasure(data)
            self.assertFalse(status['verified'])
            self.assertFalse(status['authorizes_trial'])
            self.assertNotIn('private-canary', json.dumps(status))

    def test_M099_trace_first_requires_typed_evidence_on_both_passes(self):
        data = trace_first_receipts()
        for index, row in enumerate(data['pg_trace_first']['diagnostics']):
            edits, removed = ((6, 0), (4, 2))[index]
            invalid = {key: (None, False, 1) for key in ('traceFirst', 'documentLast', 'omissionRejected',
                                                         'priorTraceApprovalRejected', 'unrelatedTracesPreserved',
                                                         'cascadeIdsVerified')}
            invalid.update(tracesAtDocumentCommit=(None, 1, False, 0.0), afterAPI=(None, [], {'llm_requests': edits}),
                           afterDocumentCommit=(None, [], {'async_operations': 1}, {'llm_requests': 1}),
                           after=({'llm_requests': 1},), removedByEngine=(2 - removed, float(removed), False),
                           traceEdits=(edits - 1, float(edits)), mixedPreserved=(1, 2.0), retryChanges=(1, False),
                           approvedChanges=(2, False, 4.0), previouslyAbsent=(2, False, 4.0),
                           traceDeleteWithDocument=(not bool(removed), int(bool(removed))))
            for phase in ('initial', 'restored'):
                for key, values in invalid.items():
                    for value in values:
                        with self.subTest(policy=row['policy'], phase=phase, key=key, value=value):
                            case = deepcopy(data)
                            scan = case['pg_trace_first']['diagnostics'][index][phase]
                            if value is None:
                                del scan[key]
                            else:
                                scan[key] = value
                            status = trace_first_erasure(case)
                            self.assertFalse(status['verified'])
                            self.assertFalse(status['policies'][row['policy']]['checks'][phase])

    def test_M099_trace_first_requires_full_independent_inventory(self):
        data = trace_first_receipts()
        for index in range(3):
            for value in (None, 19, 20.0):
                with self.subTest(control=index, tables=value):
                    case = deepcopy(data)
                    case['pg_erasure']['diagnostics'][index]['tablesScanned'] = value
                    self.assertFalse(trace_first_erasure(case)['verified'])
        for row in data['pg_trace_first']['diagnostics']:
            for phase in ('initial', 'restored'):
                row[phase]['tablesScanned'] -= 1
        self.assertFalse(trace_first_erasure(data)['verified'])
        del data['pg_erasure']
        self.assertFalse(trace_first_erasure(data)['verified'])

    def test_M099_trace_first_requires_distinct_verified_backups_and_local_restores(self):
        data = trace_first_receipts()
        digest = data['pg_trace_first']['diagnostics'][0]['pgBackup']['digest']
        for section, key, value in [('pgBackup', 'digest', digest), ('pgBackup', 'digest', []),
                                    ('pgBackup', 'digest', 'X' * 64), ('pgBackup', 'beforeDeletion', 1),
                                    ('pgBackup', 'oldApprovalRejected', False), ('pgBackup', 'restoreIntoNewDatabase', 1),
                                    ('progress', 'backup_days', True), ('excluded', 'facts', 1.0),
                                    ('restored', 'independentTraces', 3), ('restored', 'workerRestarted', True)]:
            with self.subTest(section=section, key=key, value=value):
                case = deepcopy(data)
                case['pg_trace_first']['diagnostics'][1][section][key] = value
                self.assertFalse(trace_first_erasure(case)['verified'])
        data['pg_trace_first']['diagnostics'][0]['progress']['checks']['restore_readback'] = False
        self.assertFalse(trace_first_erasure(data)['verified'])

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

    def test_M099_each_controlled_policy_must_appear_once(self):
        data = controlled_receipts()
        expected = {'guarded_new', 'legacy_reviewed', 'legacy_linked_reviewed'}
        self.assertEqual(set(controlled_erasure(data)['policies']), expected)
        for index, row in enumerate(data['pg_delete']['diagnostics']):
            for change in ('missing', 'duplicate', 'substitution'):
                with self.subTest(policy=row['policy'], change=change):
                    case = deepcopy(data)
                    entries = case['pg_delete']['diagnostics']
                    if change == 'missing':
                        entries.pop(index)
                    elif change == 'duplicate':
                        entries.append(deepcopy(row))
                    else:
                        entries[index] = deepcopy(entries[index - 1])
                    status = controlled_erasure(case)
                    self.assertFalse(status['verified'])
                    self.assertFalse(status['policies'][row['policy']]['verified'])

    def test_M099_require_typed_cascade_evidence_on_each_pass(self):
        data = controlled_receipts()
        for index, row in enumerate(data['pg_delete']['diagnostics']):
            linked = row['policy'] == 'legacy_linked_reviewed'
            for phase in ('initial', 'restored'):
                for key, invalid in [('traceDeleteWithDocument', (None, not linked, int(linked))),
                                     ('removedByEngine', (None, 0 if linked else 2, 2.0 if linked else False)),
                                     ('cascadeIdsVerified', (None, False, 1))]:
                    for value in invalid:
                        with self.subTest(policy=row['policy'], phase=phase, key=key, value=value):
                            case = deepcopy(data)
                            scan = case['pg_delete']['diagnostics'][index][phase]
                            if value is None:
                                del scan[key]
                            else:
                                scan[key] = value
                            status = controlled_erasure(case)
                            self.assertFalse(status['verified'])
                            self.assertFalse(status['policies'][row['policy']]['checks'][phase])

    def test_M099_linked_legacy_requires_six_original_traces_and_four_reviewed_edits(self):
        for field, value in [('before', 4), ('afterAPI', {'llm_requests': 6}), ('afterAPI', {'llm_requests': 4.0}),
                             ('traceEdits', 6), ('mixedPreserved', 1), ('tablesScanned', 19), ('freshApproval', False)]:
            with self.subTest(field=field):
                data = controlled_receipts()
                row = data['pg_delete']['diagnostics'][2]
                for phase in ('initial', 'restored'):
                    if field == 'before':
                        row[phase]['before']['llm_requests'] = value
                    else:
                        row[phase][field] = value
                self.assertFalse(controlled_erasure(data)['verified'])

    def test_M099_require_all_lifecycles_without_clearing_the_stop_rule(self):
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
        self.assertTrue(controlled_erasure(data)['verified'])
        self.assertTrue(summarize_erasure(data)['stop'])
        self.assertFalse(controlled_erasure(data)['authorizes_trial'])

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
        only_experience = dict(project, events=0, tasks=0, experiences=1)
        self.assertFalse(local_progress(local, only_experience, backup, restored=True)['stop'])
        for key in ('mixed_tasks', 'pending_tasks', 'pending_experiences'):
            self.assertTrue(local_progress(local, {**project, key: 1}, backup, restored=True)['stop'])
            missing = dict(project)
            del missing[key]
            self.assertTrue(local_progress(local, missing, backup, restored=True)['stop'])
        for key, value in [('expired', True), ('backup_days', 30), ('excluded', None)]:
            self.assertTrue(local_progress(local, project, {**backup, key: value}, restored=True)['stop'])
        local['layers']['cache'] = 'unverified'
        self.assertTrue(local_progress(local, project, backup, restored=True)['stop'])
