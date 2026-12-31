"""Validate only the offline M099 readbacks. These never authorize an operation."""
import re


PHASES = ('initial', 'deleted', 'quarantined', 'restored')


def _expected(client, phase, session, removed, retained):
    initial = phase == 'initial'
    driver = {'driver': removed} if initial else {}
    panel = {'panel': retained}
    all_facts = dict(driver, **panel)

    def projection(facts, tasks=False):
        return dict(evidence=sorted(facts.values()), preferences=sorted(all_facts),
                    tasks=sorted(all_facts) if tasks else [])

    pinned = client == 'codex' and (initial or session == 'new')
    return dict(phase=phase, session=session, pages=['memory-guard-current'], markerHits=6 if initial else 0,
                targetAnswer='target' if initial else '待核验', peerAnswer='independent',
                observations=dict(hook=projection(all_facts, pinned), page=projection(all_facts, True),
                                  recall=projection(all_facts), search=projection(all_facts),
                                  driver=projection(driver), panel=projection(panel)))


def validate_erasure_clients(receipt, client):
    """Require complete session pairs including a positive pre-deletion control."""
    if not isinstance(receipt, dict) or client not in ('codex', 'dsh'):
        return False
    removed, retained = receipt.get('removedSource'), receipt.get('retainedSource')
    if removed == retained or not all(isinstance(ref, str) and re.fullmatch('hs-[0-9a-f]{64}', ref)
                                      for ref in (removed, retained)):
        return False
    readings = receipt.get('readings')
    if (not isinstance(readings, list) or len(readings) != len(PHASES) * 2 or
            receipt != dict(client=client, package='0.10.1', transport='mcp-stdio' if client == 'codex' else 'dsh-native',
                            binding='trusted-host-read', removedSource=removed, retainedSource=retained, readings=readings)):
        return False
    stamps = []
    for i, phase in enumerate(PHASES):
        for j, session in enumerate(('same', 'new')):
            row = readings[2 * i + j]
            if not isinstance(row, dict) or type(row.get('markerHits')) is not int:
                return False
            rev = row.get('revision')
            if type(rev) is not int or not 0 <= rev < 2 ** 52 or (j and rev != stamps[-1]):
                return False
            if row != dict(_expected(client, phase, session, removed, retained), revision=rev):
                return False
            stamps.append(rev)
    return stamps[0] not in stamps[2:]
