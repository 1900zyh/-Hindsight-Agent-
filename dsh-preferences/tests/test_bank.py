"""Offline tests, including transport failures and inconsistent server replies."""

import json
import unittest
from unittest.mock import Mock, patch

from dsh_prefs import bank



ITEM = {"id": "a" * 32, "scope": "写作", "text": "用简明的句子。", "status": "active",
        "projects": 3, "topic": "unused", "reason": "unused", "project_name": "unused"}
DOC_ID = "pref-" + ITEM["id"]
CONTENT = "【写作】用简明的句子。"
ROOT = "/v1/default/banks/personal-preferences-dsh"
CONFIG = {"bank_id": bank.BANK_ID, "config": bank._SETTINGS, "overrides": bank._SETTINGS}
DOC = {"bank_id": bank.BANK_ID, "id": DOC_ID, "tags": ["dsh-personal-preference"], "memory_unit_count": 1,
       "document_metadata": {"source": "dsh-personal-prefs-v1", "harness": "dsh"}, "original_text": CONTENT}
FACT = {"document_id": DOC_ID, "tags": DOC["tags"], "state": "valid", "fact_type": "world", "text": CONTENT}
UNITS = {"items": [FACT], "total": 1}
EMPTY = {"items": [], "total": 0}
RETAIN = {"bank_id": bank.BANK_ID, "items_count": 1, "async": False, "success": True}
DELETED = {"success": True, "document_id": DOC_ID, "memory_units_deleted": 1}
NO_BANK = (404, {"detail": "Bank 'personal-preferences-dsh' not found"})
NO_DOC = (404, {"detail": "Document not found"})


class BankTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(bank, 'api_port', return_value=8888))
        self.http = self.enterContext(patch.object(bank.http.client, "HTTPConnection"))
        self.socket = self.http.return_value
        self.enterContext(patch.object(bank.time, "sleep"))

    def reply(self, *steps):
        def response(step):
            if isinstance(step, Exception):
                return step
            status, data = step if isinstance(step, tuple) else (200, step)
            result = Mock(status=status)
            result.read.return_value = data if isinstance(data, bytes) else json.dumps(data).encode()
            return result

        self.socket.getresponse.side_effect = [response(step) for step in steps]
        self.socket.request.reset_mock()

    def requests(self, method):
        return [(path, json.loads(body) if body else None)
                for call in self.socket.request.call_args_list
                for verb, path, body, _ in [call.args] if verb == method]

    def test_create_configure_and_check_effective_settings(self):
        first = {"bank_id": bank.BANK_ID, "config": bank._CREATE, "overrides": bank._CREATE}
        self.reply(NO_BANK, {"name": "DSH 个人偏好", "bank_id": bank.BANK_ID}, first, CONFIG, CONFIG)
        self.assertTrue(bank.ensure(timeout=7.5))
        self.http.assert_called_with("127.0.0.1", 8888, timeout=7.5)
        [(path, body)] = self.requests("PUT")
        self.assertEqual(path, ROOT)
        self.assertEqual(body["name"], "DSH 个人偏好")
        self.assertEqual(body["retain_extraction_mode"], "chunks")
        self.assertIs(body["enable_observations"], False)
        [(path, body)] = self.requests("PATCH")
        self.assertEqual(path, ROOT + "/config")
        self.assertEqual(body["updates"]["mcp_enabled_tools"], [])
        self.assertIs(body["updates"]["enable_auto_consolidation"], False)
        self.reply(CONFIG)
        self.assertTrue(bank.ensure())
        self.assertEqual(self.socket.request.call_count, 1)
        self.reply(first, CONFIG, first)
        with self.assertRaises(bank.BankError):
            bank.ensure()

    def test_requires_explicit_empty_bank_tool_list(self):
        inherited = dict(CONFIG, overrides={k:v for k,v in bank._SETTINGS.items() if k != 'mcp_enabled_tools'})
        self.reply(inherited)
        with self.assertRaises(bank.BankError):
            bank.verify(ITEM)
        self.assertFalse(self.requests('PATCH'))
        self.reply(inherited, CONFIG, CONFIG)
        self.assertTrue(bank.ensure())
        self.assertEqual(self.requests('PATCH'), [(ROOT + '/config', {'updates': {'mcp_enabled_tools': []}})])
        self.reply(inherited, CONFIG, inherited)
        with self.assertRaises(bank.BankError):
            bank.ensure()

    def test_reject_other_bank_alias_foreign_owner_and_bad_404(self):
        for response in (dict(CONFIG, bank_id="unrelated"), dict(CONFIG, overrides={}),
                         dict(CONFIG, config=dict(bank._SETTINGS, retain_default_strategy="other")),
                         dict(CONFIG, overrides=dict(bank._SETTINGS, retain_mission="[personal-prefs-v1]")),
                         (404, {"detail": "Not Found"}), (302, {}), (500, {}), b"invalid", []):
            self.reply(response)
            with self.assertRaises(bank.BankError):
                bank.upsert(ITEM)
            self.assertEqual(self.socket.request.call_count, 1)

    def test_reads_and_removes_do_not_create_missing_bank(self):
        self.reply(NO_BANK, NO_BANK, NO_BANK)
        self.assertFalse(bank.verify(ITEM))
        self.assertEqual(bank.list_ids(), set())
        self.assertTrue(bank.remove(ITEM["id"]))
        self.assertEqual(len(self.requests("GET")), 3)

    def test_reject_invalid_ids_and_inactive_or_oversize_data_before_connecting(self):
        for item_id in ("../../other", "a" * 31, "A" * 32, "a" * 32 + "?all", None, "a" * 32 + "\n"):
            with self.assertRaises(bank.BankError):
                bank.remove(item_id)
        for change in ({"status": "inactive"}, {"text": " "}, {"text": "x" * 3000}, {"scope": None}):
            with self.assertRaises(bank.BankError):
                bank.upsert(dict(ITEM, **change))
        self.http.assert_not_called()

    def test_new_and_edited_content_replace_only_one_document(self):
        for old in (NO_DOC, dict(DOC, original_text="old")):
            self.reply(CONFIG, old, RETAIN, DOC, UNITS)
            self.assertTrue(bank.upsert(ITEM))
            [(path, body)] = self.requests("POST")
            self.assertEqual(path, ROOT + "/memories")
            self.assertIs(body["async"], False)
            [entry] = body["items"]
            self.assertEqual(entry, {"content": CONTENT, "document_id": DOC_ID, "update_mode": "replace",
                                     "tags": DOC["tags"], "metadata": DOC["document_metadata"], "timestamp": "unset"})
            self.assertFalse(self.requests("DELETE"))
            self.assertEqual(self.requests("GET")[-1][0], ROOT + f"/memories/list?document_id={DOC_ID}&limit=2")
        self.reply(CONFIG, DOC, UNITS)
        self.assertTrue(bank.upsert(ITEM))
        self.assertFalse(self.requests("POST"))

    def test_wrong_receipt_or_stale_fact_fails_closed(self):
        for change in ({"success": False}, {"async": True}, {"bank_id": "unrelated"}, {"items_count": True}):
            self.reply(CONFIG, NO_DOC, dict(RETAIN, **change))
            with self.assertRaises(bank.BankError):
                bank.upsert(ITEM)
        for units in (EMPTY, {"items": [FACT, FACT], "total": 2},
                      {"items": [dict(FACT, text="old")], "total": 1}):
            self.reply(CONFIG, NO_DOC, RETAIN, DOC, units)
            with self.assertRaises(bank.BankError):
                bank.upsert(ITEM)
        self.reply(CONFIG, dict(DOC, original_text=None), UNITS)
        self.assertTrue(bank.verify(ITEM))

    def test_unmanaged_document_is_never_replaced_or_deleted(self):
        for foreign in (dict(DOC, bank_id="other"), dict(DOC, id="other"), dict(DOC, tags=[]),
                        dict(DOC, document_metadata=None),
                        dict(DOC, document_metadata={"source": bank._SOURCE, "harness": "codex"}),
                        dict(DOC, document_metadata={"source": "personal-prefs-v1"})):
            for fn, arg in ((bank.upsert, ITEM), (bank.remove, ITEM["id"])):
                self.reply(CONFIG, foreign)
                with self.assertRaises(bank.BankError):
                    fn(arg)
                self.assertFalse(self.requests("POST") + self.requests("DELETE"))

    def test_deletion_scoped_and_verified_even_on_retry(self):
        self.reply(CONFIG, DOC, DELETED, NO_DOC, EMPTY)
        self.assertTrue(bank.remove(ITEM["id"]))
        self.assertEqual(self.requests("DELETE"), [(ROOT + "/documents/" + DOC_ID, None)])
        self.reply(CONFIG, NO_DOC, EMPTY)
        self.assertTrue(bank.remove(ITEM["id"]))
        self.assertFalse(self.requests("DELETE"))
        for tail in ((dict(DELETED, memory_units_deleted=0),), (dict(DELETED, document_id="other"),),
                     (DELETED, DOC), (DELETED, NO_DOC, UNITS)):
            self.reply(CONFIG, DOC, *tail)
            with self.assertRaises(bank.BankError):
                bank.remove(ITEM["id"])

    def test_read_retries_and_never_replays_uncertain_mutations(self):
        self.reply(TimeoutError(), CONFIG)
        self.assertTrue(bank.ensure(retries=1))
        self.reply(CONFIG, NO_DOC, TimeoutError("private"))
        with self.assertRaises(bank.BankError) as raised:
            bank.upsert(ITEM, retries=3)
        self.assertNotIn("private", str(raised.exception))
        self.assertEqual(len(self.requests("POST")), 1)

    def test_list_ids_with_pagination_and_duplicate_protection(self):
        first = {"items": [DOC], "total": 2, "offset": 0}
        other = "b" * 32
        self.reply(CONFIG, first, dict(first, offset=1, items=[dict(DOC, id="pref-" + other)]))
        self.assertEqual(bank.list_ids(), {ITEM["id"], other})
        self.reply(CONFIG, first, dict(first, offset=1))
        with self.assertRaises(bank.BankError):
            bank.list_ids()


if __name__ == "__main__":
    unittest.main()
