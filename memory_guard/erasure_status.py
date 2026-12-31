"""Read-only erasure progress for trusted host receipts and the isolated M099 suite.

The host must bind receipt identity and freshness before calling. Synthetic
runs are separate experiments. A clean copy, configuration change or delayed
sweep cannot establish that any other store was cleared. The output contains
only counts, checks and fixed labels. No operation is authorized here.
"""
from collections.abc import Mapping

from .erasure import _RESTORE
from .privacy import _LAYERS


_POLICIES = {'full_trace_default': ('full', False), 'full_trace_delete_linked': ('full', True),
             'metadata_from_ingestion': ('metadata', True)}
_OUTSIDE = ('host_transcript', 'external_inference', 'attachments', 'other_processes',
            'unattributed_copies', 'other_banks', 'backups', 'task_experiences', 'physical_media')


def _mapping(value):
    return value if isinstance(value, Mapping) else {}


def _count(value, minimum=0):
    return type(value) is int and value >= minimum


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
        ledger=project.get('status') == 'cleared' and _count(project.get('events')) and _count(project.get('tasks'))
               and project['events'] + project['tasks'] > 0
               and all(_count(project.get(k)) and project[k] == 0 for k in ('mixed_tasks', 'pending_tasks')),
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


def _scan(row, detail, linked):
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
    valid = (row.get('traceDetail') == detail and row.get('traceDeleteWithDocument') is linked
             and _count(row.get('tablesScanned'), len(before)) and _count(days, 1)
             and all(_count(before.get(k), 1) for k in ('documents', 'chunks', 'memory_units', 'mental_models',
                                                       'mental_model_history', 'async_operations'))
             and (('llm_requests' not in before and 'llm_requests' not in intermediate)
                  if detail == 'metadata' else _count(before.get('llm_requests'), 1))
             and _count(intermediate.get('async_operations'), 1)
             and _count(row.get('terminalJobsRemoved'), 1) and row.get('retainedIndependent') is True
             and row.get('cachedDeliveryBlocked') is True and residual is not None and grouped
             and _count(readable) and readable == counts['target'] and sum(counts.values()) == after.get('llm_requests', 0)
             and row.get('onlineMarkerAbsent') is (residual == 0) and row.get('stop') is (residual != 0))
    return dict(verified=valid, clean=valid and residual == 0, residual=residual,
                unassigned=counts['unassigned'] + counts['empty'] if grouped else None,
                other_banks=counts['other'] if grouped else None, readable=readable if _count(readable) else None,
                retention_days=days if _count(days, 1) else None)


def _offline(row):
    receipt = _mapping(row.get('receipt'))
    days, tables = row.get('retainedBackupDays'), row.get('tablesScanned')
    baseline = _mapping(row.get('baselineResiduals'))
    reviewed, unassigned = receipt.get('reviewed'), receipt.get('unassigned')
    checks = dict(
        single_bank=row.get('singleBank') is True,
        selection=_count(reviewed, 1) and _count(baseline.get('llm_requests'), 1)
                  and baseline == {'llm_requests': reviewed} and _count(receipt.get('changed'))
                  and _count(receipt.get('already_redacted')) and reviewed == receipt['changed'] + receipt['already_redacted']
                  and receipt.get('requires_independent_scan') is True,
        provenance=_count(unassigned) and _count(reviewed) and unassigned <= reviewed
                   and _count(row.get('preservedMixedFragments')) and row['preservedMixedFragments'] == unassigned,
        readback=row.get('independentScanClean') is True and row.get('after') == {} and _count(tables, 1)
                 and _count(row.get('recheckedUnrelated'), 1),
        retry=_count(row.get('changedOnRetry')) and row['changedOnRetry'] == 0 and row.get('earlierEditsRolledBack') is True,
        local=_removed(row.get('local')) and row.get('ledger') == 'cleared',
        backup=_count(days, 1) and _excluded(row.get('excludedFromRestore')),
    )
    return dict(verified=all(checks.values()), checks=checks, tables_scanned=tables if _count(tables, 1) else None,
                backup_days=days if _count(days, 1) else None, unassigned=unassigned if _count(unassigned) else None)


def _expiry(row):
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
        valid = (isinstance(ages, list) and len(ages) == 2 and all(_count(n) for n in ages)
                 and ages[0] < days * 24 < ages[1]
                 and all(set(d) == set(original) and all(_count(n, 1) for n in d.values()) for d in (kept, expired))
                 and all(original[k] == kept[k] + expired[k] for k in original))
    valid = (valid and row.get('immediateDeletionPassed') is (not failed) and row.get('stop') is failed
             and row.get('afterExpiry') == {})
    return dict(verified=valid, immediate_failed=failed,
                retention_days=days if _count(days, 1) else None, interval_seconds=interval if _count(interval, 1) else None)


def summarize_erasure(results):
    """Summarize tests_guard.report results from synthetic, separate banks only."""
    results = _mapping(results)
    policies = {k: _scan(_record(results, 'pg_erasure', k), *args) for k, args in _POLICIES.items()}
    offline = _offline(_record(results, 'pg_cleanup', 'reviewed_offline_embedding_inputs'))
    expiry = _expiry(_record(results, 'pg_expiry', 'default_trace_expiry'))
    reasons = []
    for key, scan in policies.items():
        if not scan['verified']:
            reasons.append(key + '_unverified')
        if scan['residual'] or scan['readable'] or scan['other_banks'] or scan['unassigned']:
            reasons.append(key + '_residue')
    if not offline['verified']:
        reasons.append('offline_repair_unverified')
    if not expiry['verified']:
        reasons.append('expiry_unverified')
    if expiry['immediate_failed']:
        reasons.append('residue_before_expiry')
    return dict(scope='synthetic_M099', policies=policies, prevention=policies['metadata_from_ingestion']['clean'],
                offline=offline, expiry=expiry, stop=bool(reasons), reasons=reasons, outside_control=list(_OUTSIDE))
