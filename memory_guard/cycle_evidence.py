"""Recheck the two client readbacks against the isolated correction lifecycle."""
import re
from uuid import UUID


_PHASES = ('initial', 'before_merge', 'after_renumber', 'after_restart', 'after_restore', 'after_loss')
_EVENTS = ['first_chunk', 'old_refresh_waiting', 'revision_committed', 'old_fact_renumbered',
           'correction_delivered', 'old_refresh_rejected', 'worker_restarted_and_verified',
           'backup_replayed', 'source_unavailable']
_SURFACES = ['hook', 'recall', 'page', 'reflect']
_CLIENTS = {'codex': 'mcp-stdio', 'dsh': 'dsh-native'}
_TEST = 'pg_cycle.CorrectionCycle.test_M017_M080_M084_M085_M087_renumber_before_release'


def validate_host_dispatch(results):
    """Check the plugin read and the independent synchronous write, in order."""
    try:
        suite = results['pg_host_send']
        prefix = 'pg_host_send.ClientDelivery.test_M017_M019_M084_dispatch_'
        if (type(suite['count']) is not int or suite['count'] != 2
                or suite['tests'] != [prefix + client for client in _CLIENTS]
                or not isinstance(suite['diagnostics'], list)):
            return False
        outage = '本端项目记忆查询失败，当前状态待核验。请勿沿用旧结论。'
        sources = set()
        for client, receipt in zip(_CLIENTS, suite['diagnostics'], strict=True):
            if (receipt['scenario'] != 'M017' or receipt['stage'] != 'verified-host-dispatch'
                    or receipt['client'] != client or receipt['transport'] != _CLIENTS[client]
                    or receipt['sdk'] is not (client == 'dsh' and 'dsh_steps' in results)
                    or receipt['sink'] != 'synchronous-temporary-file' or receipt['providers'] != 'scripted'
                    or type(receipt['generations']) is not int or receipt['generations'] != 0
                    or receipt['surfaces'] != _SURFACES):
                return False
            rows = receipt['samples']
            if not isinstance(rows, list) or len(rows) != 14:
                return False
            original, = rows[0]['pluginSources']
            corrected, = rows[2]['hostSources']
            for ref in (original, corrected):
                if not re.fullmatch('hs-[0-9a-f]{64}', ref) or ref in sources:
                    return False
                sources.add(ref)
            refs = {'6': [original], '7': [corrected], '待核验': [], outage: []}
            stages = [('initial', 'initial', '6', '6'), ('correction-after-read', 'initial', '6', '7'),
                      ('corrected', 'before_merge', '7', '7'), ('read-failure', 'before_merge', '7', outage),
                      ('recovered', 'before_merge', '7', '7'), ('source-lost-after-read', 'before_merge', '7', '待核验'),
                      ('after-loss', 'after_loss', '待核验', '待核验')]
            for index, sample in enumerate(rows):
                phase, read, before, after = stages[index // 2]
                if (sample['phase'] != phase or sample['readPhase'] != read
                        or sample['session'] != ('same', 'new')[index % 2]
                        or sample['pluginAnswer'] != before or sample['pluginSources'] != refs[before]
                        or sample['hostAnswer'] != after or sample['hostSources'] != refs[after]
                        or type(sample['writes']) is not int or sample['writes'] != 1
                        or sample['delivered'] is not (after != outage)
                        or sample['fallback'] != ('read-failure' if after == outage else None)):
                    return False
        return True
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        return False


def _client(row, client):
    old, fixed = row['oldSource'], row['correctedSource']
    if (row['scenario'] != 'M017' or row['client'] != client or row['package'] != '0.10.1'
            or row['transport'] != _CLIENTS[client] or row['providers'] != 'scripted'
            or row['binding'] != 'trusted-host-read' or row['backupMode'] != 'ledger-replay'
            or row['lossDetectedBy'] != ('host-hook' if client == 'dsh' else 'engine-recall')
            or any(type(row[k]) is not int or row[k] != v for k, v in
                   [('modelCalls', 0), ('writeTools', 0), ('writerExit', 73)])
            or row['order'] != _EVENTS or row['afterLossHold'] != dict(source=fixed, status='missing_document')
            or row['defaultControl'] != dict(answer='待核验', evidence=[], authority=None, status='待核验')
            or not all(re.fullmatch('hs-[0-9a-f]{64}', k) for k in (old, fixed))
            or not all(str(UUID(row[k])) == row[k] for k in ('oldFact', 'newOldFact'))):
        return False
    readings = row['readings']
    if not isinstance(readings, list) or len(readings) != 2 * len(_PHASES):
        return False
    revisions = []
    for i, phase in enumerate(_PHASES):
        initial, lost = phase == 'initial', phase == 'after_loss'
        value = None if lost else '6' if initial else '7'
        reference = [] if lost else [old if initial else fixed]
        authority = None if lost else 'driver' if initial else 'errata'
        record = dict(value=value, evidence=reference, authority=authority, status='待核验' if lost else '已核验')
        for j, session in enumerate(('same', 'new')):
            r = readings[2 * i + j]
            if (r['phase'] != phase or r['session'] != session or r['answer'] != (value or '待核验')
                    or r['evidence'] != reference or r['authority'] != authority or r['surfaces'] != _SURFACES
                    or r['observations'] != dict.fromkeys(_SURFACES, record)
                    or type(r['revision']) is not int or not 0 <= r['revision'] < 2 ** 52
                    or r['revision'] != readings[2 * i]['revision']):
                return False
        revisions.append(readings[2 * i]['revision'])
    # A new fact ID alone need not change the ledger. A correction or a hold must.
    return revisions[0] not in revisions[1:] and revisions[-1] not in revisions[:-1]


def validate_engine_cycle(receipt):
    phases = ('before_merge', 'after_renumber', 'after_restart', 'after_restore', 'after_loss')
    readings = receipt.get('readings', [])
    if (receipt.get('order') != _EVENTS or receipt.get('scenario') != 'M017'
            or receipt.get('providers') != 'scripted' or receipt.get('answerProvider') != 'program'
            or type(receipt.get('writerExit')) is not int or type(receipt.get('modelCalls')) is not int
            or not receipt.get('oldFact') or not receipt.get('newOldFact')
            or receipt['oldFact'] == receipt['newOldFact'] or receipt.get('previousCacheBlocked') is not True
            or not receipt.get('correctedSource') or receipt.get('secondWorkerIdle') is not True
            or receipt.get('writerExit') != 73 or receipt.get('first') != '版本 6'
            or receipt.get('correction') != '7' or receipt.get('pageReadback') != 'driver / version = 7'
            or not isinstance(receipt.get('writtenFact'), str)
            or not re.fullmatch('[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', receipt['writtenFact'])
            or receipt['writtenFact'] in (receipt['oldFact'], receipt['newOldFact'])
            or '已变更' not in receipt.get('warning', '') or '6' in receipt.get('warning', '')
            or receipt.get('amendment') != '7，修订编号为 errata。' or receipt.get('modelCalls') != 0
            or [(r.get('phase'), r.get('session')) for r in readings] != [
                (phase, session) for phase in phases for session in ('same', 'new')]):
        return False
    for item in readings:
        lost = item['phase'] == 'after_loss'
        first_loss = lost and item['session'] == 'same'
        if (item.get('answer') != ('待核验' if lost else '7') or type(item.get('revision')) is not int or item['revision'] != 2
                or item.get('recallStatus') != ('partial' if first_loss else 'ok')
                or item.get('sourceFailures') != ({receipt['correctedSource']: 'missing_document'} if first_loss else {})
                or item.get('injected') != ([] if lost else [receipt['correctedSource']])):
            return False
    return True


def validate_client_cycles(results):
    """Require both distinct runs and bind the Codex run to its engine receipt."""
    try:
        suite = results['pg_cycle']
        if any(suite['tests'].count(test) != 1 for test in (_TEST, _TEST + '_dsh')):
            return False
        codex, dsh = [r for r in suite['diagnostics'] if r.get('stage') == 'client-tool-cycle']
        engine, = [r for r in suite['diagnostics'] if r.get('stage') == 'renumber-before-release']
        return (validate_engine_cycle(engine) and _client(codex, 'codex') and _client(dsh, 'dsh')
                and all(len({row[k] for row in (codex, dsh) for k in pair}) == 4
                        for pair in (('oldSource', 'correctedSource'), ('oldFact', 'newOldFact')))
                and all(codex[k] == engine[k] for k in ('order', 'oldFact', 'newOldFact', 'correctedSource')))
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        return False
