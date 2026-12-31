"""Read-only erasure progress for trusted host receipts and the isolated M099 suite.

The host must bind receipt identity and freshness before calling. Synthetic
runs are separate experiments. A clean copy, configuration change or delayed
sweep cannot establish that any other store was cleared. The output contains
only counts, checks and fixed labels. No operation is authorized here.
"""
from collections.abc import Mapping
import re

from .erasure import _RESTORE
from .erasure_clients import validate_erasure_clients
from .ledger import encode
from .privacy import _LAYERS


_POLICIES = {'full_trace_default': ('full', False), 'full_trace_delete_linked': ('full', True),
             'metadata_from_ingestion': ('metadata', True)}
_CONTROLLED_POLICIES = {'guarded_new': (False, False), 'legacy_reviewed': (True, False),
                        'legacy_linked_reviewed': (True, True)}
_TRACE_FIRST_POLICIES = {'trace_first_default': 'full_trace_default',
                         'trace_first_linked': 'full_trace_delete_linked'}
_DATABASE_POLICIES = {'db_default': False, 'db_linked': True}
_OUTSIDE = ('host_transcript', 'external_inference', 'attachments', 'other_processes',
            'unattributed_copies', 'other_banks', 'backups', 'unattributed_task_experiences', 'physical_media')
# Fixed by the independent M099 seed observations, never by a submitted edit count.
_NAMED, _MIXED, _LINKED = 4, 2, 2
_TRACE_ROWS = _NAMED + _MIXED
_SOURCE_TABLES = {'documents', 'chunks', 'memory_units', 'mental_models', 'mental_model_history', 'async_operations'}


def _mapping(value):
    return value if isinstance(value, Mapping) else {}


def _count(value, minimum=0):
    return type(value) is int and value >= minimum


def _inventory(before, tables, legacy):
    # Even an empty metadata trace scan must cover the trace table.
    return (_count(tables, len(set(before) | {'llm_requests'})) and _SOURCE_TABLES <= before.keys()
            and all(_count(n, 1) for n in before.values())
            and before.get('llm_requests', 0) == (_TRACE_ROWS if legacy else 0))


def _removed(layers):
    return layers == dict.fromkeys(('preferences', *_LAYERS), 'removed')


def _excluded(counts):
    # The M099 fixture has a retained copy at every layer. A partial inventory
    # cannot support that claim, even if all its reported counts are positive.
    return set(_mapping(counts)) == set(_LAYERS) and all(_count(n, 1) for n in counts.values())


def local_progress(local, project, backup, *, restored=False):
    """Check LocalCopies.erase, erase_project and restore_manifest for one turn.

    restored must attest an independent inspection of the filtered restore.
    A retained backup remains outside the local online deletion claim. An
    expired manifest alone cannot prove that the backup was destroyed.
    """
    local, project, backup = map(_mapping, (local, project, backup))
    days = backup.get('backup_days')
    checks = dict(
        local_layers=local.get('online_complete') is True and _count(local.get('affected'), 1)
                     and _removed(local.get('layers')),
        ledger=project.get('status') == 'cleared' and all(_count(project.get(k)) for k in (
                   'events', 'tasks', 'experiences', 'unattributed_experiences'))
               and project['events'] + project['tasks'] + project['experiences'] > 0
               and all(_count(project.get(k)) and project[k] == 0 for k in (
                   'mixed_tasks', 'pending_tasks', 'pending_experiences')),
        backup=_count(days, 1) and _count(local.get('backup_days')) and local['backup_days'] == days
               and backup.get('expired') is False and local.get('restore') == backup.get('restore') == _RESTORE
               and backup.get('layers') == list(_LAYERS) and _excluded(backup.get('excluded')),
        restore_readback=restored is True,
    )
    reasons = [name + '_unverified' for name, valid in checks.items() if not valid]
    return dict(scope='attributed_local_copies', checks=checks, backup_days=days if _count(days, 1) else None,
                stop=bool(reasons), reasons=reasons, outside_control=[*_OUTSIDE, 'external_hindsight'])


def _record(results, suite, policy):
    entries = _mapping(results.get(suite)).get('diagnostics')
    if not isinstance(entries, list):
        return {}
    rows = [row for row in entries if _mapping(row).get('policy') == policy]
    if len(rows) != 1 or rows[0].get('scenario') != 'M099' or rows[0].get('engine') != '1.4.1':
        return {}
    return rows[0]


def _scan(row, detail, linked, expected_tables):
    before, after = _mapping(row.get('before')), row.get('after')
    intermediate = _mapping(row.get('afterDocumentAndPage'))
    groups = row.get('residualTraceGroups')
    readable, days = row.get('readableResidualTraces'), row.get('traceRetentionDays')
    residual = sum(after.values()) if isinstance(after, Mapping) and all(_count(n, 1) for n in after.values()) else None
    counts = dict(target=0, unassigned=0, empty=0, other=0)
    grouped = isinstance(groups, list)
    if grouped:
        for group in groups:
            owner = _mapping(group).get('attribution')
            if not isinstance(owner, str) or owner not in counts or not _count(group.get('rows'), 1):
                grouped = False
                break
            counts[owner] += group['rows']
    named = _NAMED - (_LINKED if linked else 0)
    valid = (row.get('traceDetail') == detail and row.get('traceDeleteWithDocument') is linked
             and _inventory(before, row.get('tablesScanned'), detail == 'full') and _count(days, 1)
             and _count(expected_tables) and row['tablesScanned'] == expected_tables
             and all(_count(n, 1) for n in intermediate.values()) and residual is not None
             and intermediate == dict(after, async_operations=1)
             and (not residual or (detail == 'full' and after == {'llm_requests': named + _MIXED}
                                   and counts['target'] == named and counts['unassigned'] == _MIXED))
             and _count(row.get('terminalJobsRemoved'), 1) and row.get('retainedIndependent') is True
             and row.get('cachedDeliveryBlocked') is True and grouped
             and _count(readable) and readable == counts['target'] and sum(counts.values()) == after.get('llm_requests', 0)
             and row.get('onlineMarkerAbsent') is (residual == 0) and row.get('stop') is (residual != 0))
    return dict(verified=valid, clean=valid and residual == 0, residual=residual,
                unassigned=counts['unassigned'] + counts['empty'] if grouped else None,
                other_banks=counts['other'] if grouped else None, readable=readable if _count(readable) else None,
                retention_days=days if _count(days, 1) else None)


def _checked_local(progress, days):
    progress = _mapping(progress)
    checks = _mapping(progress.get('checks'))
    return (progress.get('scope') == 'attributed_local_copies' and progress.get('stop') is False
            and progress.get('reasons') == [] and _count(days, 1) and _count(progress.get('backup_days'), 1)
            and progress['backup_days'] == days
            and all(checks.get(k) is True for k in ('local_layers', 'ledger', 'backup', 'restore_readback')))


def _offline(row, expected_tables, *, linked=False):
    receipt = _mapping(row.get('receipt'))
    days, tables = row.get('retainedBackupDays'), row.get('tablesScanned')
    baseline = _mapping(row.get('baselineResiduals'))
    reviewed, unassigned = receipt.get('reviewed'), receipt.get('unassigned')
    removed, readable = row.get('removedByEngine'), row.get('readableBeforeRepair')
    linked_rows = _LINKED if linked else 0
    checks = dict(
        policy=row.get('traceDeleteWithDocument') is linked and row.get('immediateStop') is True
               and _count(removed) and removed == linked_rows and _count(readable) and readable == _NAMED - linked_rows
               and _count(unassigned) and unassigned == _MIXED and readable + unassigned == reviewed,
        single_bank=row.get('singleBank') is True,
        selection=_count(reviewed, 1) and _count(baseline.get('llm_requests'), 1)
                  and baseline == {'llm_requests': reviewed} and _count(receipt.get('changed'))
                  and _count(receipt.get('already_redacted')) and receipt['already_redacted'] == 0
                  and receipt['changed'] == reviewed == _TRACE_ROWS - linked_rows
                  and receipt.get('requires_independent_scan') is True,
        provenance=_count(unassigned) and _count(reviewed) and unassigned <= reviewed
                   and _count(row.get('preservedMixedFragments')) and row['preservedMixedFragments'] == unassigned,
        readback=row.get('independentScanClean') is True and row.get('after') == {}
                 and _count(tables, len(_SOURCE_TABLES) + 1) and _count(expected_tables) and tables == expected_tables
                 and _count(row.get('recheckedUnrelated'), 1),
        retry=_count(row.get('changedOnRetry')) and row['changedOnRetry'] == 0 and row.get('earlierEditsRolledBack') is True,
        review=all(row.get(k) is True for k in ('omittedTraceRejected', 'oldGrantRejected', 'inPlaceRestoreReapproved')),
        local=_removed(row.get('local')) and row.get('ledger') == 'cleared'
              and _checked_local(row.get('localProgress'), days),
        backup=_count(days, 1) and _excluded(row.get('excludedFromRestore')),
    )
    return dict(verified=all(checks.values()), checks=checks, tables_scanned=tables if _count(tables, 1) else None,
                backup_days=days if _count(days, 1) else None, unassigned=unassigned if _count(unassigned) else None)


def _expiry(row, expected_tables):
    original = _mapping(row.get('afterDeletion'))
    kept, expired = _mapping(row.get('firstSweepRetained')), _mapping(row.get('firstSweepExpired'))
    days, interval = row.get('traceRetentionDays'), row.get('configuredIntervalSeconds')
    ages = row.get('ageHours')
    valid = (_count(days, 1) and _count(interval, 1) and _count(row.get('tablesScanned'), 1)
             and _count(row.get('unrelatedTracesUnchanged'), 1) and _count(row.get('afterEarlySweep'))
             and set(original) == {'assigned', 'unassigned'} and all(_count(n) for n in original.values())
             and sum(original.values()) == row['afterEarlySweep'])
    failed = sum(original.values()) > 0 if valid else None
    if valid and failed:
        valid = (original == {'assigned': _NAMED, 'unassigned': _MIXED}
                 and isinstance(ages, list) and len(ages) == 2 and all(_count(n) for n in ages)
                 and ages[0] < days * 24 < ages[1]
                 and all(set(d) == set(original) and all(_count(n, 1) for n in d.values()) for d in (kept, expired))
                 and all(original[k] == kept[k] + expired[k] for k in original))
    valid = (valid and _count(expected_tables, len(_SOURCE_TABLES) + 1) and row['tablesScanned'] == expected_tables
             and row.get('immediateDeletionPassed') is (not failed) and row.get('stop') is failed
             and row.get('afterExpiry') == {})
    return dict(verified=valid, immediate_failed=failed,
                retention_days=days if _count(days, 1) else None, interval_seconds=interval if _count(interval, 1) else None)


def _pass_scan(scan, *, legacy, linked, restored, trace_first=False):
    scan = _mapping(scan)
    before = _mapping(scan.get('before'))
    removed = _LINKED if linked else 0
    masks = _TRACE_ROWS - removed if legacy else 0
    api = scan.get('afterAPI')
    # The first worker exits just after committing the document. In the
    # trace-first experiment this is the last of the four approved steps.
    completed = 0 if restored else (4 if trace_first else 2)
    if trace_first:
        if not (legacy and scan.get('afterDocumentCommit') == {} and _count(scan.get('tracesAtDocumentCommit'))
                and scan['tracesAtDocumentCommit'] == 0 and all(scan.get(k) is True for k in (
                    'traceFirst', 'documentLast', 'omissionRejected', 'priorTraceApprovalRejected',
                    'unrelatedTracesPreserved'))):
            return False
    expected_api = {'llm_requests': masks} if legacy and not trace_first else {}
    return (scan.get('restored') is restored and _inventory(before, scan.get('tablesScanned'), legacy) and
            scan.get('traceDeleteWithDocument') is linked and scan.get('cascadeIdsVerified') is True and
            _count(scan.get('removedByEngine')) and scan['removedByEngine'] == removed and
            api == expected_api and all(_count(n, 1) for n in api.values()) and
            _count(scan.get('traceEdits')) and scan['traceEdits'] == masks and scan.get('after') == {} and
            _count(scan.get('mixedPreserved')) and scan['mixedPreserved'] == (_MIXED if legacy else 0) and
            _count(scan.get('independentTraces'), 1) and scan.get('lostResponseReconciled') is (not restored) and
            scan.get('workerRestarted') is (not restored) and scan.get('priorApprovalRejected') is True and
            scan.get('freshApproval') is True and
            _count(scan.get('retryChanges')) and scan['retryChanges'] == 0 and
            _count(scan.get('approvedChanges')) and scan['approvedChanges'] == 4 - completed and
            _count(scan.get('previouslyAbsent')) and scan['previouslyAbsent'] == completed and
            all(scan.get(k) is True for k in ('cachedDeliveryBlocked', 'exclusionRechecked', 'originalPreserved',
                                             'observationRebuilt', 'queuedWritesFlushed')))


def _lifecycle(row, *, legacy, linked, references, trace_first=False, independent_backup=None):
    before, after = _mapping(row.get('initial')), _mapping(row.get('restored'))
    backup = _mapping(row.get('pgBackup'))
    days = _mapping(row.get('progress')).get('backup_days')
    checks = dict(
        initial=_pass_scan(before, legacy=legacy, linked=linked, restored=False, trace_first=trace_first),
        restored=_pass_scan(after, legacy=legacy, linked=linked, restored=True, trace_first=trace_first),
        local=_checked_local(row.get('progress'), days) and _excluded(row.get('excluded')),
        same_inventory=bool(before.get('before')) and before.get('before') == after.get('before') and
                       before.get('tablesScanned') == after.get('tablesScanned') and
                       before.get('independentTraces') == after.get('independentTraces') and
                       all(_count(n) and before.get('tablesScanned') == n for n in references),
        backup=(backup.get('format') == 'pg_dump custom' and backup.get('retained') == 'temporary test only'
                and isinstance(backup.get('digest'), str) and bool(re.fullmatch('[a-f0-9]{64}', backup['digest']))
                and all(backup.get(k) is True for k in ('beforeDeletion', 'restoreIntoNewDatabase',
                                                       'oldApprovalRejected'))),
        uninterrupted_review=row.get('stop') is False,
    )
    if trace_first:
        checks['independent_backup'] = independent_backup is True
    return dict(verified=all(checks.values()), checks=checks, backup_days=days if _count(days, 1) else None,
                tables=before.get('tablesScanned') if checks['initial'] else None)


def controlled_erasure(results):
    """Require independent M099 lifecycles for guarded writes and both legacy deletion modes."""
    results = _mapping(results)
    outcomes = {}
    reference = _record(results, 'pg_erasure', 'metadata_from_ingestion').get('tablesScanned')
    for key, (legacy, linked) in _CONTROLLED_POLICIES.items():
        outcomes[key] = _lifecycle(_record(results, 'pg_delete', key), legacy=legacy, linked=linked,
                                   references=(reference,) if 'pg_erasure' in results else ())
    entries = _mapping(results.get('pg_delete')).get('diagnostics')
    verified = (isinstance(entries, list) and len(entries) == len(_CONTROLLED_POLICIES)
                and all(v['verified'] for v in outcomes.values()) and len({v['tables'] for v in outcomes.values()}) == 1)
    return dict(verified=verified, policies=outcomes, scope='isolated_single_bank_only',
                outside_control=list(_OUTSIDE), authorizes_trial=False)


def trace_first_erasure(results):
    """Verify both trace-first M099 experiments independently of the ordinary deletion controls."""
    results = _mapping(results)
    rows = {key: _record(results, 'pg_trace_first', key) for key in _TRACE_FIRST_POLICIES}
    digests = [_mapping(row.get('pgBackup')).get('digest') for row in rows.values()]
    independent = all(isinstance(d, str) for d in digests) and len(set(digests)) == len(rows)
    reference = _record(results, 'pg_erasure', 'metadata_from_ingestion').get('tablesScanned')
    outcomes = {}
    for key, control in _TRACE_FIRST_POLICIES.items():
        tables = _record(results, 'pg_erasure', control).get('tablesScanned')
        outcomes[key] = _lifecycle(rows[key], legacy=True, linked=_POLICIES[control][1],
                                   references=(reference, tables), trace_first=True, independent_backup=independent)
    entries = _mapping(results.get('pg_trace_first')).get('diagnostics')
    verified = (isinstance(entries, list) and [_mapping(row).get('policy') for row in entries] == list(rows)
                and all(v['verified'] for v in outcomes.values()))
    return dict(verified=verified, policies=outcomes, scope='isolated_single_bank_only',
                outside_control=list(_OUTSIDE), authorizes_trial=False)


def _exact(value, expected):
    # For nested counts, Python equality alone accepts True or 1.0 as 1.
    try:
        return encode(value) == encode(expected)
    except (ValueError, TypeError):
        return False


def _session_checks(results, tables):
    entries = _mapping(results.get('pg_session_erasure')).get('diagnostics')
    row = _mapping(entries[0]) if isinstance(entries, list) and len(entries) == 1 else {}
    before = dict.fromkeys(('sessions', 'turns', 'documents', 'chunks', 'facts'), 1)
    after = dict(before, sessions=0, turns=0)
    cleared = dict.fromkeys(before, 0)
    guarded = dict(before=before, beforeMarkers=dict.fromkeys(
        ('async_operations', 'chunks', 'documents', 'memory_units', 'session_turns'), 1),
        afterSession=after, afterDocument=cleared, afterDocumentMarkers={'async_operations': 1},
        terminalJobsRemoved=2, afterReplay=cleared, finalMarkers={},
        blockedReplay=dict(original=True, knownDerivative=True, newDerivative=True),
        engineCallsForReplay=dict(append=0, retain=0), exclusionsCommittedBeforeDelete=2,
        unrelatedPreserved=True, newTurnAccepted=True)
    return dict(inventory=(row.get('scenario') == 'M099' and row.get('providers') == 'scripted'
                           and row.get('traceMode') == 'metadata' and _count(tables, len(_SOURCE_TABLES) + 2)
                           and _count(row.get('tablesScanned')) and row['tablesScanned'] == tables),
                native_control=_exact(row.get('sessionDeletionOnly'), dict(before=before, after=after,
                                                                            nativeReplayAccepted=True)),
                guarded_replay=_exact(row.get('guardedSessionDeletion'), guarded))


def integrated_erasure(results):
    """Combine the two client lifecycles and the separate Sessions control.

    This supplements the original native traces contrast. It never overrides a
    stop, trusts a standalone pass flag, or treats an archive as destroyed.
    """
    results = _mapping(results)
    tables = _record(results, 'pg_erasure', 'metadata_from_ingestion').get('tablesScanned')
    lifecycle = trace_first_erasure(results)
    session = _session_checks(results, tables)
    clients, refs, archives = {}, [], []
    for policy, client in zip(_TRACE_FIRST_POLICIES, ('codex', 'dsh'), strict=True):
        row = _record(results, 'pg_trace_first', policy)
        reads = _mapping(row.get('clientErasure'))
        backup = _mapping(row.get('ledgerBackup'))
        digest = backup.get('digest')
        valid_digest = isinstance(digest, str) and bool(re.fullmatch('[a-f0-9]{64}', digest))
        if valid_digest:
            archives.append(digest)
        readback = validate_erasure_clients(reads, client)
        if readback:
            refs.extend((reads['removedSource'], reads['retainedSource']))
        clients[client] = dict(
            lifecycle=lifecycle['policies'][policy]['verified'], readback=readback,
            experience=_exact(row.get('attributedExperience'), dict(removed=1, pending=0, unattributed=0,
                               replayBlocked=True, retainedIndependent=True, localFileChecked=True)),
            ledger_restore=valid_digest and _exact(backup, dict(digest=digest, defaultRejected=True,
                                oldBodyRemainsInBackup=True, filteredRestore=True, exclusionsReplayed=True,
                                taskStoreNotImported=True)),
        )
    independent = len(set(refs)) == 4 and len(set(archives)) == 2
    verified = (lifecycle['verified'] and all(session.values()) and independent
                and all(all(checks.values()) for checks in clients.values()))
    return dict(verified=verified, clients=clients, sessions=session, independent_copies=independent,
                scope='isolated_copied_clients_and_session_ingress', outside_control=list(_OUTSIDE),
                authorizes_trial=False)


def _database_scan(scan, *, linked, restored, tables):
    scan = _mapping(scan)
    before = _mapping(scan.get('before'))
    trace_rows, unassigned, raw = (scan.get(k) for k in ('traceRows', 'unassignedRows', 'rawMarkerRows'))
    expected_before = dict(async_operations=1, chunks=1, documents=1, memory_units=2,
                           mental_model_history=1, mental_models=1)
    return (scan.get('restored') is restored and scan.get('traceDeleteWithDocument') is linked
            and _count(tables, len(_SOURCE_TABLES) + 1) and _count(scan.get('tablesScanned'))
            and scan['tablesScanned'] == tables and _inventory(before, tables, False) and before == expected_before
            and all(scan.get(k) == {} for k in ('afterDocumentCommit', 'afterAPI', 'after'))
            and _count(trace_rows, _TRACE_ROWS + 1) and _count(unassigned) and unassigned == _MIXED
            and _count(raw) and raw == _TRACE_ROWS and _count(scan.get('freshProbeRows'), 1)
            and _count(scan.get('removedByEngine')) and scan['removedByEngine'] == (_LINKED if linked else 0)
            and _count(scan.get('terminalJobsRemoved')) and scan['terminalJobsRemoved'] == 2
            and all(scan.get(k) is True for k in ('cascadeIdsVerified', 'policyVerified', 'queuedWritesFlushed',
                                                  'retainedIndependent', 'observationRebuilt', 'cachedDeliveryBlocked',
                                                  'directInsertVerified', 'directUpdateVerified', 'usageVerified')))


def database_trace_prevention(results):
    """Validate new-write controls separately. They cannot clear old traces or grant access."""
    results = _mapping(results)
    rows = {key: _record(results, 'pg_trace_policy', key) for key in _DATABASE_POLICIES}
    tables = _record(results, 'pg_erasure', 'metadata_from_ingestion').get('tablesScanned')
    backups = [_mapping(r.get('pgBackup')) for r in rows.values()]
    digests = [b.get('digest') for b in backups]
    independent = (all(isinstance(d, str) and re.fullmatch('[a-f0-9]{64}', d) for d in digests)
                   and len(set(digests)) == len(rows))
    outcomes = {}
    for (key, linked), backup in zip(_DATABASE_POLICIES.items(), backups, strict=True):
        row = rows[key]
        initial, restored = (_mapping(row.get(k)) for k in ('initial', 'restored'))
        same = ('tablesScanned', 'before', 'traceRows', 'unassignedRows', 'rawMarkerRows')
        checks = dict(
            writer=row.get('providers') == 'scripted' and row.get('traceDetail') == 'full'
                   and row.get('traceDeleteWithDocument') is linked and row.get('stop') is False,
            initial=_database_scan(initial, linked=linked, restored=False, tables=tables),
            restored=_database_scan(restored, linked=linked, restored=True, tables=tables),
            same_inventory=bool(initial.get('before')) and all(initial.get(k) == restored.get(k) for k in same),
            backup=bool(independent and backup.get('format') == 'pg_dump custom'
                        and backup.get('retained') == 'temporary test only'
                        and backup.get('beforeDeletion') is True and backup.get('restoreIntoNewDatabase') is True),
        )
        outcomes[key] = dict(verified=all(checks.values()), checks=checks,
                             tables=tables if checks['initial'] and checks['restored'] else None)
    entries = _mapping(results.get('pg_trace_policy')).get('diagnostics')
    verified = (isinstance(entries, list) and [_mapping(r).get('policy') for r in entries] == list(rows)
                and all(v['verified'] for v in outcomes.values()))
    return dict(verified=verified, policies=outcomes, scope='isolated_fresh_single_bank_only',
                outside_control=[*_OUTSIDE, 'recorder_buffer', 'server_logs', 'preexisting_traces'],
                authorizes_trial=False)


def summarize_erasure(results):
    """Summarize tests_guard.report results from synthetic, separate banks only."""
    results = _mapping(results)
    scans = {k: _record(results, 'pg_erasure', k) for k in _POLICIES}
    tables = scans['metadata_from_ingestion'].get('tablesScanned')
    policies = {k: _scan(scans[k], *args, tables) for k, args in _POLICIES.items()}
    offline = _offline(_record(results, 'pg_cleanup', 'reviewed_offline_embedding_inputs'),
                       tables if policies['full_trace_default']['verified'] else None)
    linked = _offline(_record(results, 'pg_linked_cleanup', 'reviewed_after_linked_delete'),
                      tables if policies['full_trace_delete_linked']['verified'] else None, linked=True)
    expiry = _expiry(_record(results, 'pg_expiry', 'default_trace_expiry'), tables)
    reasons = []
    for key, scan in policies.items():
        if not scan['verified']:
            reasons.append(key + '_unverified')
        if scan['residual'] or scan['readable'] or scan['other_banks'] or scan['unassigned']:
            reasons.append(key + '_residue')
    if not offline['verified']:
        reasons.append('offline_repair_unverified')
    if not linked['verified']:
        reasons.append('linked_repair_unverified')
    if not expiry['verified']:
        reasons.append('expiry_unverified')
    if expiry['immediate_failed']:
        reasons.append('residue_before_expiry')
    return dict(scope='synthetic_M099', policies=policies, prevention=policies['metadata_from_ingestion']['clean'],
                offline=offline, linked_repair=linked, expiry=expiry, stop=bool(reasons), reasons=reasons,
                outside_control=list(_OUTSIDE))
