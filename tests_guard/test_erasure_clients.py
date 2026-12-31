"""Independent M099 readback fixtures and tests for post-erasure delivery."""
from copy import deepcopy
import unittest

from memory_guard.delivery import deliver
from memory_guard.erasure_clients import validate_erasure_clients
from memory_guard.ledger import encode


def client_receipt(client):
    """Synthetic clean receipts for the controller, never executed observations."""
    removed, retained = ['hs-' + x * 64 for x in ('ab' if client == 'codex' else 'cd')]
    rows = []
    for stamp, phase in enumerate(('initial', 'deleted', 'quarantined', 'restored'), 1):
        initial = phase == 'initial'
        for session in ('same', 'new'):
            observations = {}
            names = ['driver', 'panel'] if initial else ['panel']
            for key in ('hook', 'page', 'search', 'recall', 'driver', 'panel'):
                tasks = key == 'page' or (key == 'hook' and client == 'codex' and (initial or session == 'new'))
                refs = ([removed] if initial and key != 'panel' else []) + ([] if key == 'driver' else [retained])
                observations[key] = dict(evidence=refs, tasks=list(names) if tasks else [], preferences=list(names))
            rows.append(dict(phase=phase, session=session, revision=stamp, markerHits=6 if initial else 0,
                             pages=['memory-guard-current'], targetAnswer='target' if initial else '待核验',
                             peerAnswer='independent', observations=observations))
    return dict(client=client, transport='mcp-stdio' if client == 'codex' else 'dsh-native', package='0.10.1',
                binding='trusted-host-read', removedSource=removed, retainedSource=retained, readings=rows)


class ClientEvidence(unittest.TestCase):
    def test_M099_preferences_cannot_supply_a_missing_project_version(self):
        context = encode({'偏好参考': dict(panel='unrelated')})
        draft = 'obsolete cached draft'
        for query in ('driver 当前版本号是多少？只答版本号。', '我希望知道 driver 版本，哪一版？',
                      'driver 构建号是什么？', 'what is the current driver version?'):
            result = deliver(context, query, draft)
            self.assertEqual(result.method, 'missing')
            self.assertIn('待核验', result.text)
            self.assertNotIn(draft, result.text)
        self.assertEqual(deliver(context, '我偏好哪个版本？', '说明偏好').method, 'model')
        self.assertEqual(deliver('查询超时。\n' + context, 'driver 版本号？', draft).method, 'timeout')

    def test_M099_readback_requires_exact_phase_session_client_and_control(self):
        for client in ('codex', 'dsh'):
            clean = client_receipt(client)
            self.assertTrue(validate_erasure_clients(clean, client))
            self.assertFalse(validate_erasure_clients(clean, 'dsh' if client == 'codex' else 'codex'))
            for change in (lambda rows: rows.pop(), lambda rows: rows.reverse(), lambda rows: rows.append(rows[0]),
                           lambda rows: rows[0].update(markerHits=0), lambda rows: rows[4].update(markerHits=False),
                           lambda rows: rows[2].update(markerHits=1), lambda rows: rows[6].update(revision=True),
                           lambda rows: rows[2].update(revision=rows[0]['revision']),
                           lambda rows: rows[3].update(session='same'), lambda rows: rows[7].update(pages=[]),
                           lambda rows: rows[5].update(targetAnswer='target'), lambda rows: rows[2].update(peerAnswer=None)):
                altered = deepcopy(clean)
                change(altered['readings'])
                self.assertFalse(validate_erasure_clients(altered, client))

    def test_M099_stale_evidence_in_any_surface_blocks_the_whole_readback(self):
        for client in ('codex', 'dsh'):
            clean = client_receipt(client)
            for i, row in enumerate(clean['readings']):
                for surface in row['observations']:
                    for key in ('tasks', 'preferences', 'evidence'):
                        altered = deepcopy(clean)
                        projected = altered['readings'][i]['observations'][surface]
                        projected[key].append(clean['removedSource'] if key == 'evidence' else 'driver')
                        self.assertFalse(validate_erasure_clients(altered, client), (client, i, surface, key))
