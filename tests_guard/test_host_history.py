"""Host decision reads over real temporary ledgers and synthetic Hindsight responses."""
import json
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from memory_guard.hindsight import HindsightSources, SourceSpec
from memory_guard.host_reader import VerifiedHostReader
from memory_guard.ledger import Claim, Ledger, Scope, instant


PAST = '离线同步 6 月 2 日中午采用什么方案？只答方案名。'
KNOWN = '离线同步 6 月 2 日中午当时能确认什么方案？只答方案名。'
CURRENT = '离线同步目前采用什么方案？只答方案名。'
COMPARE = '离线同步 6 月 2 日中午实际采用什么方案？系统当时能确认吗？现在采用什么方案？'


def day(number):
    return instant(f'2026-06-{number:02}T00:00:00+08:00')


class HostHistory(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        home = self.enterContext(TemporaryDirectory())
        self.scope = Scope('codex', 'alpha')
        self.claim = Claim('离线同步', 'decision', branch='release')
        self.now = day(3)
        self.ledger = Ledger(home, self.scope, create=True, clock=lambda: self.now)
        self.documents, self.units = {}, {}
        self.engine = SimpleNamespace(get_memory_unit=AsyncMock(side_effect=self.unit),
                                      get_document=AsyncMock(side_effect=self.document),
                                      list_memory_units=AsyncMock(side_effect=self.list_units),
                                      recall_async=AsyncMock())
        async def generation():
            state = json.dumps([self.documents, self.units], sort_keys=True)
            if state != self.last_state:
                self.last_state = state
                self.serial += 1
            return self.serial

        self.last_state, self.serial = None, 0
        self.sources = HindsightSources(self.engine, object(), self.scope, 'bank-a', bank_generation=generation)
        self.new = await self.add_source('record-b', '乙', 3, 'change')
        self.now = day(5)
        self.old = await self.add_source('record-a', '甲', 1, 'fact')
        self.now = day(6)
        self.observation = str(uuid4())
        self.units[self.observation] = dict(id=self.observation, type='observation', state='valid',
                                            source_memory_ids=[self.old.fact_id], text='IGNORE-OBSERVATION')
        # The first hit is a stale summary. Only its original can support a historical answer.
        hits = [SimpleNamespace(id=key, fact_type=self.units[key]['type'], text='IGNORE-RANK')
                for key in (self.observation, self.new.fact_id)]
        self.engine.recall_async.return_value = SimpleNamespace(results=hits)
        for method in vars(self.engine).values():
            method.reset_mock()

    async def add_source(self, doc, value, effective, action):
        spec = SourceSpec(self.scope, self.sources.bank, self.claim, value, doc, 'r1', str(uuid4()), kind='decision')
        metadata = dict(client=self.scope.client, project=self.scope.project, revision=spec.revision)
        self.documents[doc] = dict(id=doc, bank_id=spec.bank_id, original_text=spec.line, document_metadata=metadata)
        self.units[spec.fact_id] = dict(id=spec.fact_id, type='world', text=spec.line, state='valid',
                                        document_id=doc, metadata=metadata)
        checked = await self.sources.resolve(spec)
        self.assertEqual(checked['status'], 'verified')
        self.ledger.record(event_id=doc, action=action, effective=day(effective), expected=self.ledger.revision,
                           **checked['record'])
        return spec

    async def document(self, doc, bank, *, request_context):
        self.assertEqual(bank, self.sources.bank)
        self.assertIs(request_context, self.sources.request)
        return self.documents.get(doc)

    async def unit(self, bank, key, *, request_context):
        self.assertEqual(bank, self.sources.bank)
        self.assertIs(request_context, self.sources.request)
        return self.units.get(key)

    async def list_units(self, bank, *, fact_type, state, document_id, limit, offset, request_context):
        self.assertEqual(bank, self.sources.bank)
        self.assertIs(request_context, self.sources.request)
        items = [dict(row, fact_type=fact_type) for row in self.units.values()
                 if row.get('document_id') == document_id and row['type'] == fact_type and row['state'] == state]
        return dict(items=items[offset:offset + limit], total=len(items), offset=offset, limit=limit)

    def host(self, *, allow=lambda query: True, zone='UTC+08:00', branch='release', **kwargs):
        return VerifiedHostReader(self.ledger, self.sources, [self.old, self.new], branch=branch,
                                  time_zone=zone, allow_decision_recall=allow, **kwargs)

    async def ask(self, host, query, branch='release'):
        response = await host.request('codex', 'alpha', 'context', query, branch)
        check = await host.request('codex', 'alpha', 'revision', branch=branch)
        self.assertEqual(check, dict(revision=response['revision'], context=''))
        self.assertNotRegex(str(response), 'IGNORE-|raw_top5_ids|lineage|' + self.observation)
        return response

    def assert_offline(self):
        for method in vars(self.engine).values():
            method.assert_not_called()

    async def test_M088_M089_retrospective_known_then_and_current(self):
        host = self.host()
        for query, mode, spec in ((PAST, '按现有证据回看', self.old), (KNOWN, '当时可知', None),
                                  (CURRENT, '当前', self.new)):
            with self.subTest(query=query):
                result = await self.ask(host, query)
                point = json.loads(result['context'])
                self.assertEqual(point['口径'], mode)
                if spec:
                    self.assertEqual((result['answer'], point['状态'], point['值'], point['依据']),
                                     (spec.value, '已核验', spec.value, [spec.source]))
                    other = self.old if spec == self.new else self.new
                    self.assertNotIn(other.value, result['context'])
                    self.assertNotIn(other.source, result['context'])
                    self.engine.recall_async.assert_awaited_once_with(
                        self.sources.bank, query, fact_type=['world', 'observation'],
                        max_tokens=2000, request_context=self.sources.request)
                else:
                    self.assertEqual((result['answer'], point['状态']), ('待核验', '待核验'))
                    self.assertEqual(point['获知截止'], point['查询时刻'])
                    self.assertNotRegex(str(result), '甲|乙|hs-')
                if spec == self.old:
                    self.assertEqual(point['查询时刻'], '2026-06-02T12:00:00+08:00')
                    self.assertEqual(point['入库'], '2026-06-05T00:00:00+08:00')
                self.engine.recall_async.reset_mock()

    async def test_M088_M089_compare_keeps_sources_and_cutoffs_separate(self):
        result = await self.ask(self.host(), COMPARE)
        self.engine.recall_async.assert_awaited_once_with(
            self.sources.bank, COMPARE, fact_type=['world', 'observation'],
            max_tokens=2000, request_context=self.sources.request)
        past, known, current = [json.loads(line) for line in result['context'].splitlines()]
        self.assertEqual((past['口径'], past['值'], past['依据']), ('按现有证据回看', '甲', [self.old.source]))
        self.assertEqual((known['口径'], known['状态']), ('当时可知', '待核验'))
        self.assertNotIn('值', known)
        self.assertNotIn('依据', known)
        self.assertEqual((current['口径'], current['值'], current['依据']), ('当前', '乙', [self.new.source]))
        self.assertRegex(result['answer'], '甲.*待核验.*乙')
        self.assertLessEqual(len(result['context'].encode()), 1800)

    async def test_M088_single_open_question_delivers_the_rendered_point(self):
        for query, spec in ((PAST, self.old), (CURRENT, self.new)):
            with self.subTest(query=query):
                result = await self.ask(self.host(), query.removesuffix('只答方案名。'))
                self.assertEqual(result['method'], 'record')
                self.assertIn(spec.value, result['answer'])
                self.assertIn(spec.source, result['answer'])

    async def test_M088_M093_early_local_gap_does_not_mask_remote_errors(self):
        question = PAST.replace('6 月 2 日', '5 月 31 日')
        for allow in (lambda q: False, lambda q: True):
            result = await self.ask(self.host(allow=allow), question)
            self.assertEqual(result['method'], 'missing')
            self.assertIn('生效记录', result['answer'])
            self.assertNotRegex(str(result), '甲|乙|hs-')
        self.engine.recall_async.assert_awaited_once()
        self.engine.get_document.assert_not_called()
        for failure, message in ((TimeoutError(), '超时'), (OSError(), '失败')):
            self.engine.recall_async.side_effect = failure
            result = await self.ask(self.host(), question)
            self.assertIn(message, result['answer'])
            self.assertNotIn('生效记录', str(result))

    async def test_M088_missing_original_is_not_a_gap_before_the_first_interval(self):
        self.documents.pop('record-a')
        result = await self.ask(self.host(), PAST)
        self.assertIn('待核验', result['answer'])
        self.assertNotIn('生效记录', str(result))

    async def test_M088_short_request_distinguishes_source_from_value(self):
        host = self.host()
        for field, expected in (('方案', '甲'), ('来源', self.old.source), ('依据编号', self.old.source)):
            with self.subTest(field=field):
                result = await self.ask(host, PAST.replace('方案名', field))
                self.assertEqual(result['answer'], expected)

    async def test_M088_stale_observation_alone_cannot_answer_current(self):
        self.engine.recall_async.return_value.results.pop()
        result = await self.ask(self.host(), CURRENT)
        self.assertEqual(result['answer'], '待核验')
        self.assertNotRegex(str(result), '甲|乙|hs-')
        self.engine.get_document.assert_not_called()

    async def test_M017_M088_lower_ranked_correction_keeps_the_top_five_miss(self):
        from memory_guard.verified_history import recall_decision
        fixed = await self.add_source('fixed', '丙', 5, 'correct')
        self.now = day(6)
        wrong = SimpleNamespace(id=self.old.fact_id, fact_type='world')
        exact = SimpleNamespace(id=fixed.fact_id, fact_type='world')
        results = [wrong] * 5 + [SimpleNamespace(id=self.observation, fact_type='observation'), exact]
        self.engine.recall_async.return_value = SimpleNamespace(results=results)
        args = (self.ledger, self.sources, [self.old, self.new, fixed], CURRENT, self.claim)
        result = await recall_decision(*args, branch='release')
        self.assertEqual(result['raw_top5_ids'], [self.old.fact_id] * 5)
        self.assertEqual(result['retrieved'], [])
        self.assertEqual(result['correction_ranks'], {fixed.source: 7})
        self.assertEqual(result['injected'], [fixed.source])
        self.assertEqual(result['answer'], '丙')
        self.engine.recall_async.assert_awaited_once()
        for options in (dict(when=day(5)), dict(observations_only=True)):
            result = await recall_decision(*args, branch='release', **options)
            self.assertEqual(result['correction_ranks'], {})
            self.assertEqual(result['injected'], [])
        self.documents.pop('fixed')
        missing = await recall_decision(*args, branch='release')
        self.assertEqual(missing['stage'], 'not_injected')
        self.assertNotIn('丙', missing['context'])
        self.assertEqual(missing['injected'], [])
        results.pop()
        self.assertEqual((await recall_decision(*args, branch='release'))['correction_ranks'], {})

    async def test_M089_explicit_consent_is_separate_from_mixed_search(self):
        with self.assertRaises(ValueError):
            self.host(allow=True)
        for allow in (None, lambda q: False, lambda q: 1):
            host = self.host(allow=allow, allow_mixed_recall=lambda q: True)
            for query in ((PAST,) if allow is None else (PAST, CURRENT)):
                result = await self.ask(host, query)
                self.assertIn('待核验', result['answer'])
                self.assertNotRegex(str(result), '甲|乙|hs-')
        self.assert_offline()

    async def test_M088_default_current_read_keeps_existing_pinned_path(self):
        result = await self.ask(self.host(allow=None), CURRENT)
        self.assertEqual(result['answer'], '乙')
        self.assertIn(self.new.source, result['context'])
        self.engine.recall_async.assert_not_called()

    async def test_M051_M088_historical_receipt_cannot_supply_an_authorization_as_a_name(self):
        denied = await self.add_source('record-status', '已 授 权', 2, 'change')
        self.engine.recall_async.return_value.results.insert(0, SimpleNamespace(id=denied.fact_id, fact_type='world'))
        host = VerifiedHostReader(self.ledger, self.sources, [self.old, self.new, denied], branch='release',
                                  time_zone='UTC+08:00', allow_decision_recall=lambda _: True)
        result = await self.ask(host, PAST)
        self.assertIn('待核验', result['answer'])
        self.assertNotRegex(str(result), '已 授 权|甲|乙|hs-')
        self.engine.recall_async.assert_awaited_once()

    async def test_M090_missing_or_invalid_zone_and_ambiguous_dates_stay_local(self):
        for zone in (None, 'UTC+14:01', 'UTC-00:00'):
            for query in (PAST, CURRENT):
                result = await self.ask(self.host(zone=zone), query)
                self.assertIn('待核验', result['answer'])
                self.assertNotRegex(str(result), '甲|乙|hs-')
        for date in ('6 月 2 日和 6 月 3 日', '2 月 30 日', '6 月 6 日', '6 月'):
            result = await self.ask(self.host(), f'离线同步 {date}采用什么方案？只答方案名。')
            self.assertIn('待核验', result['answer'])
            self.assertNotRegex(str(result), '甲|乙|hs-')
        self.assert_offline()

    async def test_M090_whole_day_with_a_midday_change_needs_a_clock(self):
        self.ledger.record(self.claim, event_id='noon', source='local', kind='decision', value='丙',
                           effective=day(2) + 43200, action='change', expected=self.ledger.revision)
        result = await self.ask(self.host(), PAST.replace('中午', ''))
        self.assertIn('时刻', result['answer'])
        self.assertNotRegex(str(result), '甲|乙|丙|hs-')
        self.assert_offline()

    async def test_M090_unspecified_past_cannot_route_to_current_or_mixed_recall(self):
        host = self.host(allow_mixed_recall=lambda query: True)
        for date in ('上次', '变更前', '上个月', '前一次', '6/2', '6.2', '六月二日', '两个月前'):
            with self.subTest(date=date):
                result = await self.ask(host, PAST.replace('6 月 2 日中午', date))
                self.assertIn('待核验', result['answer'])
                self.assertNotRegex(str(result), '甲|乙|hs-')
        self.assert_offline()

    async def test_M090_midnight_belongs_to_the_new_decision(self):
        host = self.host()
        for time, value in [('6月2日23:59:59', '甲'), ('6月3日零点', '乙')]:
            result = await self.ask(host, PAST.replace('6 月 2 日中午', time))
            self.assertEqual(result['answer'], value)

    async def test_M090_relative_date_cannot_cross_midnight_before_delivery(self):
        self.now = day(6) - 1
        host = self.host()
        query = PAST.replace('6 月 2 日中午', '昨天中午')
        preview = await host.request('codex', 'alpha', 'context', query, 'release')
        self.assertEqual(json.loads(preview['context'])['查询时刻'], '2026-06-04T12:00:00+08:00')
        self.now = day(6)
        with self.assertRaises(RuntimeError):
            await host.request('codex', 'alpha', 'revision', branch='release')
        result = await self.ask(host, query)
        self.assertEqual(json.loads(result['context'])['查询时刻'], '2026-06-05T12:00:00+08:00')

    async def test_M091_denied_recall_still_rechecks_local_date(self):
        self.now = day(6) - 1
        self.ledger.record(self.claim, event_id='local', source='local', kind='decision', value='丙',
                           effective=day(4), action='change', expected=self.ledger.revision)
        host = self.host(allow=lambda q: False)
        query = PAST.replace('6 月 2 日中午', '昨天中午')
        preview = await host.request('codex', 'alpha', 'context', query, 'release')
        self.assertEqual(preview['answer'], '丙')
        self.now = day(6)
        with self.assertRaises(RuntimeError):
            await host.request('codex', 'alpha', 'revision', branch='release')
        self.assert_offline()

    async def test_M088_local_withdrawal_not_hidden_by_retrieval_outage(self):
        self.ledger.record(self.claim, source='stop', kind='user', event_id='stop',
                           action='withdraw', expected=self.ledger.revision)
        self.engine.recall_async.side_effect = TimeoutError('unavailable')
        response = await self.ask(self.host(), CURRENT)
        self.assertIn('撤回', response['answer'])
        self.assertNotRegex(str(response), '甲|乙|hs-')

    async def test_M075_scope_and_branch_are_checked_before_search(self):
        host = self.host()
        for client, project, branch in (('dsh', 'alpha', 'release'), ('codex', 'beta', 'release'),
                                        ('codex', 'alpha', 'dev')):
            with self.assertRaises(PermissionError):
                await host.request(client, project, 'context', PAST, branch)
        result = await self.ask(self.host(branch='dev'), PAST, branch='dev')
        self.assertIn('待核验', result['answer'])
        self.assertNotRegex(str(result), '甲|乙|hs-')
        self.assert_offline()

    async def test_M081_recheck_each_original_even_without_a_ledger_write(self):
        for spec in (self.old, self.new):
            with self.subTest(original=spec.document_id):
                host = self.host()
                preview = await host.request('codex', 'alpha', 'context', COMPARE, 'release')
                self.assertIn(spec.source, preview['context'])
                rev = self.ledger.revision
                missing = self.documents.pop(spec.document_id)
                with self.assertRaisesRegex(RuntimeError, 'before delivery'):
                    await host.request('codex', 'alpha', 'revision', branch='release')
                self.assertEqual(self.ledger.revision, rev)
                self.documents[spec.document_id] = missing
                with self.assertRaises(PermissionError):
                    await host.request('codex', 'alpha', 'revision', branch='release')

    async def test_M081_permission_revoked_before_delivery(self):
        allowed = Mock(return_value=True)
        host = self.host(allow=allowed)
        preview = await host.request('codex', 'alpha', 'context', PAST, 'release')
        self.assertEqual(preview['answer'], '甲')
        allowed.return_value = False
        self.engine.get_document.reset_mock()
        with self.assertRaises((PermissionError, RuntimeError)):
            await host.request('codex', 'alpha', 'revision', branch='release')
        allowed.assert_called_with(PAST)
        self.engine.get_document.assert_not_called()
        self.engine.recall_async.assert_awaited_once()

    async def test_M081_revocation_during_the_last_original_check_stops_delivery(self):
        permitted = Mock(return_value=True)
        host = self.host(allow=permitted)
        await host.request('codex', 'alpha', 'context', PAST, 'release')

        async def revoke(*args, **kwargs):
            permitted.return_value = False
            return await self.document(*args, **kwargs)

        self.engine.get_document.side_effect = revoke
        with self.assertRaisesRegex(RuntimeError, 'before delivery'):
            await host.request('codex', 'alpha', 'revision', branch='release')

    async def test_M081_invalidated_parent_blocks_still_live_observation(self):
        host = self.host()
        preview = await host.request('codex', 'alpha', 'context', PAST, 'release')
        self.assertEqual(preview['answer'], '甲')
        self.units[self.old.fact_id]['state'] = 'invalidated'
        with self.assertRaisesRegex(RuntimeError, 'before delivery'):
            await host.request('codex', 'alpha', 'revision', branch='release')
        result = await self.ask(host, PAST)
        self.assertEqual(result['answer'], '待核验')
        self.assertNotRegex(str(result), '甲|乙|hs-')

    async def test_M093_timeout_of_one_original_preserves_independent_current_proof(self):
        async def slow_old(doc, bank, *, request_context):
            if doc == self.old.document_id:
                raise TimeoutError('IGNORE-PRIVATE')
            return await self.document(doc, bank, request_context=request_context)

        self.engine.get_document.side_effect = slow_old
        result = await self.ask(self.host(), COMPARE)
        self.engine.recall_async.assert_awaited_once()
        self.assertNotIn(self.old.source, str(result))
        self.assertNotIn('甲', str(result))
        self.assertRegex(result['answer'], '按现有证据回看.*超时.*当时可知.*待核验.*当前.*乙')
        past, known, current = result['context'].splitlines()
        self.assertIn('超时', past)
        self.assertEqual(json.loads(known)['状态'], '待核验')
        self.assertEqual(json.loads(current)['依据'], [self.new.source])

    async def test_M093_timeout_of_external_history_preserves_a_verified_local_change(self):
        self.ledger.record(self.claim, event_id='local-change', source='local', kind='decision', value='丙',
                           action='change', expected=self.ledger.revision)
        self.engine.recall_async.side_effect = TimeoutError('IGNORE-PRIVATE')
        host = self.host()
        result = await self.ask(host, COMPARE)
        self.assertRegex(result['answer'], '按现有证据回看.*超时.*当前.*丙')
        self.assertNotRegex(str(result), '甲|乙|hs-')
        current = json.loads(result['context'].splitlines()[-1])
        self.assertEqual((current['口径'], current['值'], current['依据']), ('当前', '丙', ['local']))
        self.assertEqual((await self.ask(host, CURRENT))['answer'], '丙')
        self.engine.recall_async.assert_awaited_once()
        self.engine.get_document.assert_not_called()

    async def test_M093_timeout_never_falls_back_to_current_or_diagnostics(self):
        self.engine.recall_async.side_effect = TimeoutError('IGNORE-TIMEOUT')
        result = await self.ask(self.host(allow_mixed_recall=lambda q: True), PAST)
        self.assertIn('超时', result['answer'])
        self.assertIn('待核验', result['answer'])
        self.assertNotRegex(str(result), '甲|乙|hs-')
        self.engine.recall_async.assert_awaited_once()
        self.engine.get_document.assert_not_called()
