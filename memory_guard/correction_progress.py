"""Read a host-selected correction receipt without changing the ledger or pages."""
import json

from .ledger import Claim, fingerprint, identifier, instant


_KNOWN_FAILURES = {
    'evidence_changed', 'expired', 'contradiction', 'missing_evidence', 'invalid_reference',
    'readback_mismatch', 'unverified_text', 'missing_document', 'missing_fact', 'missing_page',
    'stale_page', 'source_changed', 'excluded_source', 'timeout', 'superseded', 'wrong_scope',
}

_NEXT_STEPS = (
    ('not_effective', '请等撤回生效后再复查。'),
    ('withdrawn', '请复核各读取入口是否已停用旧结论。没有替代依据时维持待核验。'),
    ('missing_evidence', '请先复核当前依据，再核对受影响的页面。'),
    ('evidence_conflict', '请解决当前依据冲突，再核对受影响的页面。'),
    ('live_readback_required', '请实时核对外部原件和受影响页面，确认后再更新状态。'),
    ('no_bound_pages', '当前范围内未查到关联页面。请另行核对其他读取入口。'),
)


def _correction_snapshot(ledger, event_id, branch=''):
    """Return a redacted local receipt for a trusted host, or None if ineligible.

    The host must authorize the scope and select the event. It must re-query
    before delivery. A verified page count refers only to this ledger's local
    checks. External evidence and untracked routes need independent verification.
    """
    identifier(event_id)
    if branch != '':
        identifier(branch)
    with ledger.connect() as db:
        now = instant(ledger.clock())
        event = db.execute('''SELECT rev, claim, effective, json_extract(payload,'$.source') AS source
            FROM events WHERE id=? AND action IN ('correct','withdraw') AND recorded<=?
              AND NOT blocked(json_extract(payload,'$.turn_ref'))''', (event_id, now)).fetchone()
        if event is None:
            return None, None
        claim = Claim(**json.loads(event['claim']))
        if claim.branch and claim.branch != branch:
            return None, None
        # An excluded source, including a shared source with a private turn,
        # must not be exposed through the existence of a correction receipt.
        source = event['source']
        if db.execute('''SELECT 1 FROM events WHERE json_extract(payload,'$.source')=?
            AND (blocked(json_extract(payload,'$.turn_ref')) OR action='remove_source')
            UNION SELECT 1 FROM source_holds WHERE source=? LIMIT 1''', (source, source)).fetchone():
            return None, None
        # Revocation barriers apply even if the replacement later becomes
        # unavailable. Never show the superseded event in that case.
        if db.execute('''SELECT 1 FROM events WHERE claim=? AND rev>? AND recorded<=? AND effective<=?
            AND action IN ('correct','withdraw') LIMIT 1''', (claim.key, event['rev'], now, now)).fetchone():
            return None, None

        affected = db.execute('''SELECT b.page, j.rev AS job_revision, j.state, j.reason,
                p.rev AS page_revision, p.evidence, p.status, p.stamp, p.digest
            FROM bindings b LEFT JOIN jobs j ON j.page=b.page AND j.rev=(
                SELECT max(rev) FROM jobs WHERE page=b.page)
            LEFT JOIN pages p ON p.page=b.page
            WHERE b.claim=? AND NOT EXISTS (SELECT 1 FROM bindings other WHERE other.page=b.page
                AND json_extract(other.claim,'$.branch') NOT IN ('', ?))''', (claim.key, branch)).fetchall()

        head = ledger._revision(db)
        disabled = event['effective'] <= now
        fact = ledger._resolve(db, claim, now, now)
        reasons = set()
        if not disabled:
            reasons.add('not_effective')
        elif fact['status'] == 'withdrawn':
            reasons.add('withdrawn')
        elif fact['status'] == 'conflict':
            reasons.add('evidence_conflict')
        elif fact['status'] != 'verified':
            reasons.add('missing_evidence')
        elif any(ref.startswith('hs-') for ref in fact['evidence']):
            reasons.add('live_readback_required')
        if not affected:
            reasons.add('no_bound_pages')
        root_reasons=set(reasons)
        inventory=[]
        verified = 0
        for page in affected:
            if not disabled:
                inventory.append(dict(page=dict(page),canonical_verified=False,reasons=['not_effective'],external=False,projection=None))
                continue
            # Match Pages' evidence fingerprint at the time of this *read*,
            # without calling reconcile or rewriting an out-of-date job.
            projection = [ledger._resolve(db, Claim(**json.loads(key)), now, now) for key, in db.execute(
                'SELECT claim FROM bindings WHERE page=? ORDER BY claim', (page['page'],))]
            external = any(ref.startswith('hs-') for item in projection for ref in item['evidence'])
            missing = any(item['status'] != 'verified' for item in projection)
            page_reasons=set();canonical_verified=False
            if external:
                page_reasons.add('live_readback_required')
            if missing:
                page_reasons.add('missing_evidence')
            if page['state'] != 'verified' or page['status'] != 'verified':
                reason = page['reason']
                page_reasons.add(reason if reason in _KNOWN_FAILURES else 'readback_pending')
            elif (not page['evidence'] or not page['stamp'] or not page['digest']
                    or page['job_revision'] < event['rev']
                    or page['page_revision'] is None or page['page_revision'] < page['job_revision']
                    or page['page_revision'] > head or page['evidence'] != fingerprint(projection)):
                page_reasons.add('evidence_changed')
            elif not (external or missing):
                verified += 1
                canonical_verified=True
            reasons.update(page_reasons)
            inventory.append(dict(page=dict(page),canonical_verified=canonical_verified,reasons=sorted(page_reasons),external=external,projection=fingerprint(projection)))

        next_step = next((text for flag, text in _NEXT_STEPS if flag in reasons), None)
        if next_step is None:
            next_step = ('请核对其他读取入口是否仍会采用旧结论。' if verified == len(affected)
                         else '请核对受影响页面的失败原因，定向刷新后独立回读。')
        return (dict(saved=True, old_disabled=disabled, affected_pages=len(affected),
                    verified_pages=verified, reasons=sorted(reasons), next_step=next_step),
                dict(claim=claim.key,event_revision=event['rev'],head=head,root_reasons=sorted(root_reasons),pages=inventory))


def correction_progress(ledger, event_id, branch=''):
    """Return the unchanged redacted local/canonical receipt without writes."""
    return _correction_snapshot(ledger,event_id,branch)[0]
