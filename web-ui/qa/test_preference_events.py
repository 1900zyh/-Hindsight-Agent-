"""Event compatibility and transactional asset updates with synthetic state."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import preference_events as fix


class PreferenceEventTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = {'version': '1.4.1', 'scripts': {}, 'zh_ui': {'outputs': {}},
                      'refresh_all': {'base': 'keep-base.js'}, 'memory_dates': {'base': 'keep-dates.js'}}
        for index, name in enumerate(fix.ASSETS):
            data = (fix.OLD + '\nfunction hsValidSummary(raw){return raw.recent.every(row=>Object.hasOwn(hsEventNames,row.event));}\n' + str(index)).encode()
            sha = fix.digest(data)
            rel = fix.CHUNKS / (sha[:13] + '.js')
            self.put(rel, data)
            self.state['scripts'][name] = {'file': rel.name, 'sha256': sha}
            self.state['zh_ui']['outputs'][rel.as_posix()] = sha
            ref = fix.PACKAGE / 'standalone/.next/server/app' / (str(index) + '.rsc')
            content = (rel.name + ' ' + rel.name).encode()
            self.put(ref, content)
            self.state['zh_ui']['outputs'][ref.as_posix()] = fix.digest(content)
        self.put(fix.STATE, json.dumps(self.state).encode())

    def put(self, rel, data):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def test_learn_is_accepted_and_unknown_event_is_rejected(self):
        for name in fix.ASSETS:
            data = (self.root / fix.CHUNKS / self.state['scripts'][name]['file']).read_bytes()
            for source, expected in [(data, False), (fix.render(data), True)]:
                js = source + ("\nif(hsValidSummary({recent:[{event:'learn'}]})!==" + str(expected).lower() + ")throw Error('learn');"
                    "if(hsValidSummary({recent:[{event:'toString'}]}))throw Error('unsafe event');"
                    "if(!hsValidSummary({recent:[{event:'prompt'}]}))throw Error('legacy');").encode()
                subprocess.run(['node', '-'], input=js, check=True, capture_output=True)

    def test_atomic_publication_cache_names_and_idempotence(self):
        edits = fix.plan(self.root)
        self.assertEqual(len(edits), 5)
        fix.install(self.root, edits)
        self.assertEqual(fix.plan(self.root), {})
        state = json.loads((self.root / fix.STATE).read_bytes())
        for key in ('memory_dates', 'refresh_all'):
            self.assertEqual(state[key], self.state[key])
        for filename, sha in state['zh_ui']['outputs'].items():
            self.assertEqual(fix.digest((self.root / filename).read_bytes()), sha)

    def test_changed_assets_are_not_overwritten(self):
        rel = fix.CHUNKS / self.state['scripts'][fix.ASSETS[0]]['file']
        self.put(rel, b'user changes')
        with self.assertRaises(ValueError):
            fix.plan(self.root)
        self.assertEqual((self.root / rel).read_bytes(), b'user changes')

    def test_interrupted_publication_preserves_concurrent_change(self):
        edits = fix.plan(self.root)
        self.put(fix.STATE, b'concurrent change')
        with self.assertRaises(ValueError):
            fix.install(self.root, edits)
        self.assertEqual((self.root / fix.STATE).read_bytes(), b'concurrent change')

    def test_renderer_rejects_unknown_validator(self):
        with self.assertRaises(ValueError):
            fix.render(b'not a supported preferences view')


if __name__ == '__main__':
    unittest.main()
