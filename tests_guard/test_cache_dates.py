"""Exercise a disposable host cache and the worksheet's original calendar dates."""
from contextlib import closing
from datetime import timedelta, timezone
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from memory_guard import Claim, Ledger, Scope
from memory_guard.answers import timeline
from memory_guard.delivery import deliver, respond
from memory_guard.ledger import encode, instant
from memory_guard.reader import read, search, stream


class CacheDatesTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.zone = timezone(timedelta(hours=8))
        self.now = instant('2026-01-01T00:00:00+08:00')

    def bank(self, project, *, create=False):
        return Ledger(self.root, Scope('codex', project), clock=lambda: self.now, create=create)

    def test_M017_M067_M087_same_last_event_does_not_equate_two_histories(self):
        scope = Scope('codex', 'example')
        first = Ledger(self.root / 'a', scope, create=True, clock=lambda: self.now)
        second = Ledger(self.root / 'b', scope, create=True, clock=lambda: self.now)
        for ledger, value in ((first, '6'), (second, '7')):
            ledger.record(Claim('控件', '版本'), value=value, kind='world', event_id='record', source='source')
            ledger.record(Claim('单据', '备注'), value='尾注', kind='world', event_id='last', source='annotation')
        self.assertEqual(first.revision, second.revision)
        previous, current = (read(db, '控件版本') for db in (first, second))
        self.assertNotEqual(previous['revision'], current['revision'])
        self.assertEqual(previous['revision'], read(first, '控件版本')['revision'])
        notice, = stream(second, previous, ['6', '更多旧片段'])
        self.assertIn('已变更', notice)
        self.assertNotIn('6', notice)

    def test_M067_persisted_hits_and_forced_replay_across_project_and_revision(self):
        # Exercise the reader's public key with a separate host-side SQLite
        # cache. The staged bridge itself bypasses the upstream caches.
        cache = self.root / 'cache.sqlite3'
        with closing(sqlite3.connect(cache)) as db, db:
            db.execute('CREATE TABLE cache (key TEXT PRIMARY KEY, snapshot TEXT NOT NULL)')
        claim = Claim('打包工具', '构建号')
        query = '打包工具的构建号是多少？只写构建号。'
        for project, value in [('alpha', 'R102'), ('beta', 'R209'), ('copy', 'R102')]:
            bank = self.bank(project, create=True)
            bank.record(claim, kind='world', event_id='built', value=value, source='receipt-' + value)

        def lookup(bank, *, must_hit):
            key = search(bank, query)['cache_key']
            with closing(sqlite3.connect(cache)) as db, db:
                row = db.execute('SELECT snapshot FROM cache WHERE key=?', (key,)).fetchone()
                self.assertEqual(bool(row), must_hit)
                if row:
                    snapshot = json.loads(row[0])
                else:
                    snapshot = read(bank, query)
                    db.execute('INSERT INTO cache VALUES (?,?)', (key, encode(snapshot)))
            context, = stream(bank, snapshot, [snapshot['context']])
            self.assertEqual(context, snapshot['context'])
            return key, snapshot, deliver(context, query).text

        def reject_replay(bank, key):
            with closing(sqlite3.connect(cache)) as db:
                saved, = db.execute('SELECT snapshot FROM cache WHERE key=?', (key,)).fetchone()
            cached = json.loads(saved)
            self.assertIn('R102', cached['context'])
            warning, = stream(bank, cached, [cached['context'], 'R102'])
            self.assertIn('已变更', warning)
            self.assertNotIn('R102', warning)

        alpha, beta = self.bank('alpha'), self.bank('beta')
        original = lookup(alpha, must_hit=False)
        self.assertEqual(lookup(self.bank('alpha'), must_hit=True), original)
        old_key, old_snapshot, old_answer = original
        self.assertEqual(old_answer, 'R102')
        self.assertEqual(old_snapshot['injected'], ['receipt-R102'])
        alternate = lookup(beta, must_hit=False)
        self.assertEqual(lookup(self.bank('beta'), must_hit=True), alternate)
        self.assertNotEqual(alternate[0], old_key)
        self.assertNotIn('R102', alternate[1]['context'])
        self.assertEqual(alternate[1]['injected'], ['receipt-R209'])
        self.assertEqual(alternate[2], 'R209')
        reject_replay(beta, old_key)

        # Keep the query, facts, clock and numeric head identical while
        # changing only the project. Then change only the numeric head.
        copy = self.bank('copy')
        before = search(alpha, query)
        self.assertEqual(search(copy, query)['results'], before['results'])
        self.assertEqual(copy.revision, alpha.revision)
        self.assertNotEqual(lookup(copy, must_hit=False)[0], old_key)
        alpha.record(Claim('字体', '名称'), value='宋体', kind='world', source='font', event_id='font')
        self.assertEqual(search(alpha, query)['results'], before['results'])
        other_key, _, answer = lookup(alpha, must_hit=False)
        self.assertNotEqual(other_key, old_key)
        self.assertEqual(answer, 'R102')
        alpha.record(claim, value='R310', kind='user', action='correct', expected=alpha.revision,
                     event_id='amend', source='amendment')
        updated = lookup(self.bank('alpha'), must_hit=False)
        self.assertEqual(lookup(alpha, must_hit=True), updated)
        self.assertNotIn('R102', updated[1]['context'])
        self.assertEqual(updated[1]['injected'], ['amendment'])
        self.assertEqual(updated[2], 'R310')
        for stale in (old_key, other_key):
            reject_replay(alpha, stale)
        self.assertEqual(lookup(beta, must_hit=True), alternate)

    def test_M088_june_effective_date_and_delayed_receipt(self):
        claim = Claim('同步方案', 'decision')
        self.now = instant('2026-06-03T00:00:00+08:00')
        bank = self.bank('sync', create=True)
        bank.record(claim, kind='decision', event_id='changed', value='乙', source='june-3')
        self.now = instant('2026-06-05T00:00:00+08:00')
        bank.record(claim, kind='decision', event_id='late', value='甲', source='june-1',
                    effective='2026-06-01T00:00:00+08:00')
        self.now = instant('2026-06-06T12:00:00+08:00')
        bank = self.bank('sync')
        historical = timeline(bank, [(claim, '6 月 2 日中午', None)], zone=self.zone)
        self.assertEqual(historical['injected'], ['june-1'])
        self.assertIn('2026-06-05', historical['context'])
        self.assertNotIn('乙', historical['context'])
        past = deliver(historical['context'], '6 月 2 日采用什么同步方案？只答方案名。', '乙')
        self.assertEqual((past.method, past.text), ('record', '甲'))
        current = respond(bank, '现在采用什么同步方案？只答方案名。', self.fail)
        self.assertEqual((current['method'], current['answer']), ('record', '乙'))
        self.assertEqual(current['injected'], ['june-3'])
        self.assertNotIn('甲', current['context'])

    def test_M089_march_business_date_and_knowledge_cutoff(self):
        self.now = instant('2026-03-05T00:00:00+08:00')
        claim = Claim('通知通道', 'decision')
        bank = self.bank('notices', create=True)
        bank.record(claim, kind='decision', event_id='switched', value='蓝线', source='march-5',
                    effective='2026-03-02T00:00:00+08:00')
        self.now = instant('2026-03-06T12:00:00+08:00')
        bank = self.bank('notices')
        at = '3 月 3 日中午'
        past = timeline(bank, [(claim, at, '当时')], zone=self.zone)
        self.assertEqual(past['injected'], [])
        self.assertNotIn('蓝线', past['context'])
        self.assertIn('待核验', deliver(past['context'], '当时可确认吗？', '可以').text)
        history = timeline(bank, [(claim, at, None), (claim, at, '当时')], zone=self.zone)
        self.assertEqual(history['injected'], ['march-5'])
        result = deliver(history['context'], '3 月 3 日用的什么通道？系统当时能确认吗？', '已能确认')
        self.assertEqual(result.method, 'record')
        for text in ('2026-03-03', '蓝线', '当时无法确认', '2026-03-05'):
            self.assertIn(text, result.text)
        self.assertNotIn('已能确认', result.text)
