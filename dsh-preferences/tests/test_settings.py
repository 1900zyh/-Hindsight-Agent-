"""Transport must never guess a port when a release is damaged."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from dsh_prefs import bank, history, settings


class SettingsTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.runtime = folder / 'runtime.json'
        self.enterContext(patch.object(settings, 'RUNTIME', self.runtime))

    def test_missing_or_invalid_runtime_never_contacts_default_service(self):
        with patch.object(bank.http.client, 'HTTPConnection') as http:
            for raw in (None, '{', '{}', '{"apiPort":0}', '{"apiPort":true}',
                        '{"apiPort":"8888"}', '{"apiPort":65536}'):
                if raw is not None:
                    self.runtime.write_text(raw, encoding='utf8')
                with self.subTest(raw=raw):
                    for call in (bank.ensure, lambda: history._get('')):
                        with self.assertRaises((ValueError, KeyError)):
                            call()
                    http.assert_not_called()

    def test_custom_port_is_used_for_history_and_mirror(self):
        self.runtime.write_text('{"apiPort":18080}', encoding='utf8')
        self.assertEqual(bank.api_port(), 18080)
        self.assertEqual(history.api_port(), 18080)
