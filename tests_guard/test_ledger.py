import json
import os
from dataclasses import replace
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from memory_guard import Claim, Ledger, Scope
from memory_guard.ledger import instant
from memory_guard.pages import Pages
from memory_guard.reader import read, search, stream


class LedgerTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.now = 100
        self.scope = Scope('codex', 'alpha')
        self.db = self.open(create=True)
        self.pages = Pages(self.db)
        self.version = Claim('测试', '版本')
        self.counter = 0

    def open(self, client='codex', project='alpha', create=False):
        return Ledger(self.home, Scope(client, project), create=create, clock=lambda: self.now)

    def add(self, claim, value, kind='world', **kw):
        self.counter += 1
        kw.setdefault('event_id', f'event-{self.counter}')
        kw.setdefault('source', f'src-{self.counter}')
        if kw.get('action', 'fact') != 'fact':
            kw.setdefault('expected', self.db.revision)
        return self.db.record(claim, value=value, kind=kind, **kw)

    def value(self, claim, **kw):
        return self.db.resolve(claim, **kw).get('value')

    def publish(self, page='guide'):
        draft = replace(self.pages.draft(page, '项目状态'), refreshed=str(self.now))
        self.assertEqual(self.pages.verify(draft, draft), 'verified')
        return draft

    def test_M001_registration_is_required_across_sessions(self):
        claim = Claim('桌面专项', 'initiative')
        self.pages.register('desktop', [claim])
        self.assertIsNone(self.pages.draft('desktop', '桌面'))
        self.now += 8.5
        self.add(claim, '已立项', 'registration')
        self.assertEqual(self.open().resolve(claim)['evidence'], ['src-1'])
        self.assertIn('已立项', read(self.open(), '桌面专项')['context'])

    def test_M002_M084_late_refresh(self):
        claim = Claim('网页专项', 'initiative')
        self.pages.register('web', [claim])
        self.now += 11.3
        self.add(claim, '已立项', 'registration')
        valid = self.publish('web')
        late = replace(valid, revision=0, content='待核验')
        self.assertEqual(self.pages.verify(late, late), 'superseded')
        self.assertTrue(self.pages.current(valid)['verified'])

    def test_M003_M019_empty_is_not_negative(self):
        claim = Claim('缺文档', 'initiative')
        self.pages.register('no-doc', [claim])
        self.assertEqual(self.db.resolve(claim)['status'], 'unverified')
        self.assertEqual(search(self.db, '上次正式部署日期')['status'], 'empty')
        self.assertIn('暂无可核验', read(self.db, '缺文档')['context'])

    def test_M004_M005_subject_specific(self):
        self.add(Claim('网页改版', 'initiative'), '页面', 'registration')
        self.add(Claim('客户端改版', 'initiative'), '导航', 'registration')
        self.add(Claim('旧工具', '框架'), 'Tkinter')
        self.add(Claim('主窗口', '框架'), 'WPF + WebView2')
        for q, source, expected, excluded in [('客户端改版的验收范围', 'src-2', '导航', '页面'),
                                             ('当前主窗口用什么技术', 'src-4', 'WPF', 'Tkinter')]:
            output = read(self.db, q)
            self.assertIn(source, output['retrieved'][:5])
            self.assertIn(expected, output['context'])
            self.assertNotIn(excluded, output['context'])

    def test_M006_recent_without_observations(self):
        self.db = self.open('dsh', create=True)
        self.add(Claim('应用', '构建号'), 'R107')
        self.assertFalse(search(self.db, '构建号', kinds={'observation'})['results'])
        result = read(self.open('dsh'), '刚发布的构建号')
        self.assertEqual(result['retrieved'], ['src-1'])
        self.assertIn('R107', result['context'])

    def test_M011_M045_M046_M047_M050_M051_decisions(self):
        a, b = Claim('桌面', 'decision'), Claim('服务端', 'decision')
        self.add(a, '甲', 'decision', effective=1)
        self.add(b, '乙', 'decision', effective=2)
        self.add(a, '乙', 'decision', effective=5, action='change')
        self.assertEqual(self.open().resolve(a)['value'], '乙')
        self.assertIsNone(self.open().resolve(a)['reason'])
        for kind in ('suggestion', 'quote', 'chat', 'world'):
            with self.assertRaises(ValueError):
                self.add(a, '丙', kind)
        self.assertEqual(self.value(a), '乙')
        self.add(a, '丙', 'decision', effective=10, action='change')
        self.assertEqual(self.value(a, at=4), '甲')
        mid = self.db.resolve(a, at=9)
        self.assertEqual((mid['value'], mid['effective'], mid['until']), ('乙', 5, 10))
        self.assertEqual((self.value(a), self.value(b)), ('丙', '乙'))
        self.assertIsNone(self.value(Claim('桌面第二项', 'decision')))

    def test_M012_withdraw_no_fallback(self):
        a = Claim('发布', 'decision')
        self.add(a, '手动', 'decision', effective=1)
        self.add(a, '自动', 'decision', effective=2, action='change')
        self.add(a, None, 'user', action='withdraw')
        self.assertEqual(self.open().resolve(a)['status'], 'withdrawn')
        self.assertNotIn('自动', read(self.db, '发布')['context'])
        self.assertEqual(self.value(a, at=3), '自动')

    def test_M013_M048_M049_M094_M095_release_receipts(self):
        code = Claim('应用', 'code')
        test = Claim('应用', 'acceptance', build='3', attempt='2')
        live = Claim('应用', 'deployment', '生产')
        self.add(code, '3', 'commit')
        self.add(test, '通过', 'test')
        self.add(Claim('应用', '发布失败', '生产'), '缺少生产回执', 'failure')
        for kind in ('commit', 'test', 'world', 'user', 'failure'):
            with self.assertRaises(ValueError):
                self.add(live, '3', kind)
        self.assertIsNone(self.value(live))
        self.assertIsNone(self.value(replace(test, attempt='1')))
        self.add(live, '2', 'runtime', effective=10)
        self.assertEqual([self.value(x) for x in (code, test, live)], ['3', '通过', '2'])
        self.add(live, '3', 'runtime', effective=50)
        self.add(live, '2', 'runtime', action='change', reason='回退')
        self.assertEqual(self.value(live, at=60), '3')
        self.assertEqual(self.db.resolve(live)['reason'], '回退')
        self.assertEqual((self.value(code), self.value(live)), ('3', '2'))
        self.assertIsNone(self.value(replace(live, environment='测试')))

    def test_M017_M080_M083_M084_M085_M087_full_correction_path(self):
        self.pages.register('guide', [self.version])
        self.add(self.version, '6', source='document', fragment='p2')
        old = self.publish()
        snapshot = read(self.db, '版本')
        self.assertIn('"值":"6"', snapshot['context'])
        chunks = stream(self.db, snapshot, ['版本 6', '仍是 6'])
        self.assertEqual(next(chunks), '版本 6')
        self.db.backup(self.home / 'old.sqlite')
        self.now += 1
        for _ in range(3):
            self.assertEqual(self.add(self.version, '7', 'user', action='correct', event_id='fix',
                                      source='errata', expected=1), 2)
        self.assertNotIn('6', next(chunks))
        with self.assertRaises(ValueError):
            self.add(self.version, '6', source='document', fragment='p2', event_id='renumbered')
        self.assertFalse(self.pages.current(old)['verified'])
        self.assertEqual(self.pages.current(old)['context'], '测试 / 版本 = 7')
        self.assertEqual(self.pages.verify(old, old), 'superseded')
        self.assertFalse(self.pages.progress('fix')['pages_verified'])
        self.assertTrue(self.pages.progress('fix')['old_disabled'])
        self.assertEqual(len(Pages(self.open()).pending()), 1)
        for bank in (self.db, self.open(), self.db.restore(self.home / 'old.sqlite',
                                                           self.home / 'recovered', expected=2)):
            answer = read(bank, '版本')
            self.assertNotEqual(answer['revision'], snapshot['revision'])
            self.assertIn('"值":"7"', answer['context'])
            self.assertEqual(answer['injected'], ['errata'])
        self.pages = Pages(self.open())
        current = self.publish()
        self.assertTrue(self.pages.current(current)['verified'])
        self.assertTrue(self.pages.progress('fix')['pages_verified'])
        self.assertEqual(self.pages.pending(), [])
        self.assertEqual(self.db.revision, 2)
        with self.assertRaises(ValueError):
            self.db.restore(self.home / 'old.sqlite', self.home / 'bad', expected=1)
        with self.assertRaisesRegex(ValueError, 'scope mismatch'):
            Ledger(self.home / 'bad', self.scope)

    def test_M081_M082_remove_sources(self):
        self.pages.register('guide', [self.version])
        self.add(self.version, '7', source='A', aliases=['独有细节'])
        self.now += 1
        self.add(self.version, '7', source='B')
        old = self.publish()
        self.add(self.version, None, 'user', action='remove_source', source='A')
        self.assertEqual(self.db.resolve(self.version)['evidence'], ['B'])
        self.assertFalse(self.pages.current(old)['verified'])
        self.assertNotIn('独有细节', read(self.db)['context'])
        current = self.publish()
        self.add(self.version, None, 'user', action='remove_source', source='B')
        self.assertFalse(self.pages.current(current)['context'])
        self.assertIsNone(self.value(self.version))
        self.assertEqual(len(self.pages.pending()), 1)

    def test_M086_readback_has_to_match(self):
        claim = Claim('专项', 'initiative')
        self.pages.register('guide', [claim])
        self.add(claim, '已立项', 'registration')
        old = self.publish()
        for change in [dict(name='专项未立项'), dict(refreshed='different'), dict(references=()),
                       dict(content='未立项')]:
            bad = replace(old, **change)
            self.assertEqual(self.pages.verify(old, bad), 'readback_mismatch')
            self.assertFalse(self.pages.current(bad)['verified'])
        bad = replace(old, name='专项未立项')
        self.assertEqual(self.pages.verify(bad, bad), 'contradiction')
        obs = replace(old, references=('obs',))
        self.assertEqual(self.pages.verify(obs, obs), 'invalid_reference')
        self.assertEqual(self.pages.verify(obs, obs, observations=lambda s, r: ['src-1']), 'verified')
        self.assertTrue(self.pages.current(obs)['verified'])

    def test_M022_M028_duplicate_sources(self):
        for n in range(10):
            self.add(self.version, '7', source='original', fragment='one', event_id=f'report-{n}')
        output = search(self.db, '版本')
        self.assertEqual(len(output['results']), 1)
        self.assertEqual(output['evidence'], ['original'])

    def test_M023_M024_M025_retrieval_alias_and_link(self):
        for n in range(10):
            self.add(Claim(f'BUG-{n}', '工单'), f'处理 {n}')
        self.add(Claim('BUG-12', '工单'), '主题闪烁，桌面端，切页复测', aliases=['换页时界面突然变黑'])
        self.assertEqual(search(self.db, '请查 BUG-12')['evidence'], ['src-11'])
        self.assertEqual(search(self.db, '换页时界面突然变黑')['evidence'], ['src-11'])
        dependency = Claim('工具', '依赖')
        self.add(dependency, '版本 1')
        self.add(Claim('工具', '限制升级'), '仅版本 1 经测试，其他版本待核验', links=[dependency])
        self.assertEqual(set(read(self.open(), '为何限制升级')['injected']), {'src-12', 'src-13'})

    def test_M026_M027_M039_M052_budget_and_topic(self):
        self.add(Claim('交付', '部署路径'), 'verified/location', 'configuration')
        with self.assertRaises(ValueError):
            self.add(Claim('交付', '部署路径'), 'suggested/location', 'suggestion')
        for n in range(50):
            self.add(Claim(f'其他{n}', '背景'), '低优先级' * 150)
        self.add(Claim('版本', 'risk'), '构建仍待核实')
        self.add(Claim('界面', 'configuration'), '动态选择', 'configuration')
        self.assertIn('动态选择', read(self.db, '界面')['context'])
        deployment = read(self.db, '部署路径')
        self.assertEqual(deployment['retrieved'], ['src-1'])
        self.assertNotIn('动态选择', deployment['context'])
        self.assertIsNone(self.value(Claim('界面', '实际模型')))
        compact = read(self.db, budget=350)
        self.assertLessEqual(len(compact['context'].encode()), 350)
        self.assertIn('构建仍待核实', compact['context'])
        self.assertIn('src-53', compact['injected'])

    def test_M062_M063_M064_M067_M069_M070_M071_M072_scope(self):
        self.add(self.version, '主项目')
        self.add(Claim('功能', '进度', branch='blue'), '待测试')
        self.add(Claim('功能', '进度', branch='red'), '已通过')
        for branch, expected in [('blue', '待测试'), ('red', '已通过')]:
            result = search(self.open(), branch=branch)['results']
            self.assertEqual({r['value'] for r in result}, {'主项目', expected})
        self.assertEqual(len(search(self.db)['results']), 1)
        for other in [self.open(project='beta', create=True), self.open('dsh', create=True)]:
            other.record(self.version, value='另一个库', kind='world', source='x', event_id='k')
            Pages(other).register('guide', [self.version])
            self.assertNotEqual(search(other)['cache_key'], search(self.db)['cache_key'])
            self.assertNotIn('主项目', read(other)['context'])
            self.assertNotIn('另一个库', read(self.db)['context'])
            with self.assertRaises(ValueError):
                other.record(self.version, value='错库', kind='world', source='a', event_id='b',
                             source_scope=self.scope)
        self.pages.register('guide', [self.version])
        untouched = self.open(project='beta')
        key = search(untouched)['cache_key']
        self.add(self.version, '更新', 'user', action='correct')
        self.assertEqual(key, search(untouched)['cache_key'])
        self.assertEqual(untouched.revision, 1)
        self.assertEqual(Pages(untouched).pending()[0]['rev'], 1)
        self.assertEqual(self.pages.pending()[0]['rev'], 4)
        self.db.path.rename(self.db.path.with_suffix('.unavailable'))
        with self.assertRaises(sqlite3.Error):
            read(self.db)
        self.assertIn('另一个库', read(self.open('dsh'))['context'])

    def test_M088_M089_M090_M091_bitemporal(self):
        self.add(self.version, '乙', effective=30)
        self.now = 105
        self.add(self.version, '甲', effective=10)
        self.assertEqual(self.value(self.version, at=20), '甲')
        self.assertEqual(self.value(self.version), '乙')
        self.assertIsNone(self.value(self.version, at=20, known=20))
        self.assertEqual(instant('2026-03-02T02:00:00+00:00') - instant('2026-03-02T09:00:00+08:00'), 3600)
        self.add(self.version, '丙', effective=120, action='change')
        self.now = 119
        snapshot = read(self.db)
        self.assertEqual(self.value(self.version), '乙')
        self.now = 120
        self.assertEqual(self.value(self.version), '丙')
        self.assertNotEqual(read(self.db)['revision'], snapshot['revision'])
        with self.assertRaises(ValueError):
            instant('2026-03-02T09:00:00')

    def test_M092_M093_conflict_and_timeout(self):
        for n, pair in enumerate([('甲', '乙'), ('乙', '甲')]):
            claim = Claim(f'项目{n}', '决定')
            for value in pair:
                self.add(claim, value)
            self.assertEqual(self.db.resolve(claim)['status'], 'conflict')
        self.assertEqual(search(self.db, '决定', timeout=True)['status'], 'timeout')
        self.assertNotIn('甲', read(self.db, '决定')['context'])

    def test_M016_M020_M097_cli_filters_and_provenance(self):
        from memory_guard.__main__ import dispatch
        from memory_guard.privacy import PrivacyStore
        scope = dict(project='alpha', client='codex')
        item = dict(scope, turn_id='t1', event_id='e', source='s', value='EXCLUDED',
                    claim=dict(subject='程序', attribute='状态'), kind='world')
        for extra in [dict(record=False), {}, dict(turn_id='replay', sources=['t1']),
                      dict(subagent=True, turn_id='child'), dict(turn_id='other', source_client='dsh')]:
            self.assertEqual(dispatch('ingest', self.home, dict(item, **extra)), {'status': 'excluded'})
        self.assertEqual(self.db.revision, 0)
        dispatch('ingest', self.home, dict(item, turn_id='ok', sensitive=['EXCLUDED']))
        self.assertNotIn('EXCLUDED', read(self.db)['context'])
        for client, value in [('codex', '公制'), ('dsh', '英制')]:
            db = self.open(client, create=True)
            with PrivacyStore(db.directory.parent / 'privacy.sqlite3', client) as prefs:
                prefs.manual('单位', value)
        for client, value, wrong in [('codex', '公制', '英制'), ('dsh', '英制', '公制')]:
            output = read(self.open(client), '距离单位')['context']
            self.assertIn(value, output)
            self.assertNotIn(wrong, output)

    def test_M007_bridge_reads_task(self):
        from memory_guard.__main__ import dispatch
        scope = dict(project='alpha', client='codex')
        for task_id, area in [('a', '界面'), ('b', '接口')]:
            dispatch('checkpoint', self.home, dict(scope, task_id=task_id, event_id=task_id,
                     expected_revision=0, changes=dict(goal=area, progress='已定位', next_step='复核')))
        answer = dispatch('bridge', self.home, dict(scope, query='继续上次的界面任务'))['context']
        self.assertIn('复核', answer)
        self.assertNotIn('接口', answer)
        self.assertIn('choose', read(self.db, '继续')['context'])

    def test_bridge_cannot_write_or_create_an_unknown_bank(self):
        env = dict(os.environ, MEMORY_GUARD_HOME=str(self.home))
        for request in [dict(project='unknown', client='codex'),
                        dict(project='alpha', client='codex', operation='ingest', value='secret')]:
            proc = subprocess.run([sys.executable, '-m', 'memory_guard', 'bridge'], input=json.dumps(request),
                                  env=env, text=True, capture_output=True, timeout=8)
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual(proc.stdout, '')
            self.assertNotIn('secret', proc.stderr)
        self.assertEqual(self.db.revision, 0)
        self.assertFalse(Scope('codex', 'unknown').directory(self.home).exists())

    def test_withdrawal_cancels_scheduled_plan(self):
        self.add(self.version, 'old', effective=10)
        self.add(self.version, 'canceled', effective=200, action='change')
        self.add(self.version, None, 'user', action='withdraw')
        self.assertEqual(self.value(self.version, at=90), 'old')
        self.assertEqual(self.db.resolve(self.version, at=201)['status'], 'withdrawn')
        with self.assertRaises(ValueError):
            self.add(self.version, 'future', effective=200, action='correct')
        self.add(self.version, '7', 'user', action='correct')
        self.add(self.version, '8', 'user', action='correct')
        self.now += 1
        self.add(self.version, '8')
        self.assertEqual(self.value(self.version), '8')

    def test_projection_expires_and_bad_readback_invalidates_success(self):
        self.pages.register('guide', [self.version])
        self.add(self.version, '7', until=110)
        old = self.publish()
        bad = replace(old, references=old.references + ('invalid',))
        self.assertEqual(self.pages.verify(bad, bad), 'invalid_reference')
        self.assertFalse(self.pages.current(old)['verified'])
        self.assertFalse(self.pages.progress('event-1')['pages_verified'])
        self.assertTrue(self.pages.pending())
        self.publish()
        self.now = 120
        self.assertFalse(self.pages.current(old)['verified'])
        self.assertFalse(self.pages.progress('event-1')['pages_verified'])
        self.assertTrue(self.pages.pending())

    def test_no_record_after_initial_submission_blocks_both_read_paths(self):
        from memory_guard.__main__ import dispatch
        scope = dict(client='codex', project='alpha', turn_id='t1')
        dispatch('ingest', self.home, dict(scope, claim=dict(subject='项目', attribute='现状'),
                 source='s', event_id='e', kind='world', value='excluded'))
        dispatch('checkpoint', self.home, dict(scope, changes=dict(goal='excluded-task'),
                 task_id='t', event_id='update', expected_revision=0))
        self.assertIn('excluded-task', read(self.db)['context'])
        dispatch('ingest', self.home, dict(scope, record=False))
        self.assertNotIn('excluded', read(self.db)['context'])

    def test_qualified_query_and_conflict_trace(self):
        for env in ['production'] + [f'dev{i}' for i in range(7)]:
            self.add(Claim('desktop', 'deployment', environment=env), env, 'runtime')
        result = read(self.db, 'desktop deployment production')
        self.assertEqual(result['injected'], ['src-1'])
        self.add(self.version, 'a')
        self.add(self.version, 'b')
        self.assertEqual(read(self.db, '版本')['injected'], [])

    def test_concurrent_initialization_and_duplicate_delivery(self):
        from concurrent.futures import ThreadPoolExecutor

        def write(_):
            db = self.open(project='new', create=True)
            return db.record(self.version, event_id='unique', kind='world', source='source', value='1')

        with ThreadPoolExecutor(6) as pool:
            self.assertEqual(list(pool.map(write, range(18))), [1] * 18)
        self.assertEqual(self.open(project='new').revision, 1)

    def test_M017_M020_private_subject_and_shared_progress(self):
        from memory_guard.__main__ import dispatch
        scope = dict(client='codex', project='alpha')
        self.db = Ledger(self.home, self.scope)
        self.pages = Pages(self.db)
        claim = dict(subject='ONLY-IN-PRIVATE', attribute='version')
        dispatch('ingest', self.home, dict(scope, event_id='t', claim=claim, source='doc', kind='world', value='6'))
        dispatch('ingest', self.home, dict(scope, turn_id='t', record=False))
        self.assertNotIn('ONLY-IN-PRIVATE', read(self.db)['context'])
        claim = dict(subject='release', attribute='version')
        dispatch('register', self.home, dict(scope, page='p', claims=[claim]))
        dispatch('ingest', self.home, dict(scope, event_id='e2', source='doc', claim=claim, kind='world', value='6'))
        dispatch('ingest', self.home, dict(scope, event_id='fix', source='user', claim=claim, kind='user', value='7',
                                         expected=2, action='correct'))
        self.assertIn('"值":"7"', read(self.db, '现在是多少？')['context'])
        self.assertTrue(dispatch('progress', self.home, dict(scope, event_id='fix'))['old_disabled'])
        self.publish('p')
        result = dispatch('progress', self.home, dict(scope, event_id='fix'))
        self.assertTrue(result['saved'] and result['old_disabled'] and result['pages_verified'])

    def test_M069_same_page_refresh_affects_only_target_bank(self):
        other = self.open(project='other', create=True)
        for ledger in (self.db, other):
            pages = Pages(ledger)
            pages.register('guide', [self.version])
            ledger.record(self.version, event_id='base', source='build', value='6', kind='world')
            old = replace(pages.draft('guide', 'Status'), refreshed='1')
            self.assertEqual(pages.verify(old, replace(old)), 'verified')
        stamp = search(other)['cache_key']
        self.add(self.version, '7', kind='user', action='correct')
        self.assertEqual([x['page'] for x in self.pages.pending()], ['guide'])
        self.publish()
        self.assertEqual(Pages(other).pending(), [])
        self.assertTrue(Pages(other).current(old)['verified'])
        self.assertEqual(search(other)['cache_key'], stamp)
        self.assertEqual(self.value(self.version), '7')
        self.assertEqual(other.resolve(self.version)['value'], '6')

    def test_M091_policy_month_boundary_and_clock_change(self):
        start = instant('2026-04-01T00:00:00+08:00')
        self.now = start - 10
        self.add(self.version, 'previous')
        self.add(self.version, 'current', action='change', effective='2026-04-01T00:00:00+08:00')
        self.now = start - 1
        old = read(self.db)
        self.assertIn('previous', old['context'])
        self.assertNotIn('current', old['context'])
        self.now = start
        live = read(self.open())
        self.assertIn('current', live['context'])
        self.assertNotIn('previous', live['context'])
        self.assertNotEqual(old['revision'], live['revision'])
