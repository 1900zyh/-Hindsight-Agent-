"""Offline Hindsight 1.4.1 recall experiment with real pgvector and local BGE.

Run with the API interpreter and -B -m tests_guard.pg_recall --pg-bin <bin>.
Only the local model files are used. --model-dir can override their location.
Synthetic facts are pre-extracted. Diagnostics distinguish the raw ranking,
the verified reader's projection and a model answer (not measured here).
"""
import argparse
import asyncio
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import socket
import statistics
import sys
import tempfile
from time import perf_counter
import unittest
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

from memory_guard import Claim, Ledger, Scope
from memory_guard.retrieval import Hit, RecallGate
from .pg_refresh import _cluster, _SCHEMA
from .pg_sources import _SOURCE_TABLES


MAX_TOKENS = 2000
AS_OF = datetime(2026, 1, 8, 12, tzinfo=timezone.utc)
MODES = {'observations': ['observation'], 'mixed': ['world', 'experience', 'observation']}
RECALL_TABLES = """
CREATE EXTENSION vector;
ALTER TABLE memory_units ADD embedding vector(512),
    ADD search_vector tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED;
"""


class LocalBGE:
    """Hindsight embedding backend using the project's checksum-verified CPU encoder."""
    provider_name = 'bge-small-zh-v1.5-quantized-onnx'
    dimension = 512

    def __init__(self, model_dir):
        from personal_prefs import semantic
        with patch.object(semantic, '_MODEL', model_dir):
            self.encoder = semantic._Encoder()

    async def encode_documents(self, texts):
        return (await asyncio.to_thread(self.encoder._encode, texts)).tolist()

    encode_query = encode_documents


class TestBankConfig:
    async def get_bank_config(self, bank_id, request_context):
        # No graph edges, temporal windows or external language models in this fixture.
        return dict(enable_graph_retrieval=False, enable_temporal_retrieval=False,
                    enable_text_search=True, enable_reranking=True)


def summarize(rows):
    times = sorted(row['recall_ms'] for row in rows)
    stats = dict(queries=len(rows), top1_hits=sum(row['rank'] == 1 for row in rows),
                 top5_hits=sum(row['hit'] for row in rows), stale_first=sum(row['stale_first'] for row in rows),
                 stale_in_top5=sum(row['stale'] for row in rows),
                 unrelated_in_top5=sum(row['noise'] for row in rows),
                 truncated=sum(row['truncated'] for row in rows),
                 median_ms=statistics.median(times), p95_ms=times[math.ceil(.95 * len(times)) - 1])
    if 'injected' in rows[0]:
        stats.update(correct_projections=sum(row['correct_projection'] for row in rows),
                     dedup_top5_hits=sum(row['dedup_hit'] for row in rows),
                     stale_injections=sum(row['stale_injected'] for row in rows),
                     unrelated_injections=sum(row['unrelated_injected'] for row in rows),
                     projection_median_ms=statistics.median(row['projection_ms'] for row in rows))
    return stats


def pending_fixture():
    """The same fixed 43 original lines and claim names for both experiments."""
    modules = ('订单导出 数据备份 通知中心 密码重置 发票查询 主题切换 账单核对 附件预览 版本管理 '
               '库存盘点 收货地址 日程提醒 个人主页 搜索建议 权限分配 多语言翻译 排班系统 日志归档 '
               '工单派发 音频播放 消息撤回 设备配对 地图定位 人脸识别 菜单编辑 物流跟踪 实时字幕 '
               '离线同步 课程管理 数据脱敏 购物车清理 文档签署 邮件发送 活动报名 积分兑换 访客登记 '
               '指标监控 文件压缩 标签打印 通话录音 用户反馈 客户画像 会议纪要').split()
    rows, manifests = [], []
    for index, name in enumerate(modules, 1):
        value = f'R{300 + index}'
        body = (f'{name} 模块刚发布了桌面端版本，构建号为 {value}。'
                f'交付清单的第 {index} 项记录了本次产物，发布人员已核对对应安装包与签名。')
        rows.append((name, 'world', body, index))
        # Preserve the exact field name from the source, not a generic release label.
        manifests.append((name, Claim(name, '发布构建号'), value, 'fact'))
    return modules, rows, manifests


class RecallExperiment(unittest.IsolatedAsyncioTestCase):
    database = model_dir = bank_name = None
    client = 'dsh'
    evidence = []

    @classmethod
    def setUpClass(cls):
        if cls.database:
            cls.embeddings = LocalBGE(cls.model_dir)

    async def asyncSetUp(self):
        if not self.database:
            self.skipTest('Run via python -B -m tests_guard.pg_recall --pg-bin <directory>')
        # The first callback includes cold imports. Keep its diagnostic out of
        # unittest's test name, and omit debug stacks from the latency sample.
        asyncio.get_running_loop().slow_callback_duration = 20
        asyncio.get_running_loop().set_debug(False)
        import asyncpg
        from hindsight_api import __version__
        from hindsight_api.engine.cross_encoder import RRFPassthroughCrossEncoder
        from hindsight_api.engine.db.postgresql import PostgreSQLBackend
        from hindsight_api.engine.memory_engine import MemoryEngine
        from hindsight_api.engine.search.reranking import CrossEncoderReranker
        from hindsight_api.engine.sql.postgresql import PostgreSQLDialect
        from hindsight_api.models import RequestContext
        from memory_guard.hindsight import HindsightSources

        self.assertEqual(__version__, '1.4.1')
        data, settings = self.database
        self.db = await asyncpg.connect(**settings)
        self.addAsyncCleanup(self.db.close)
        self.assertTrue(data.samefile(await self.db.fetchval('SHOW data_directory')))
        if not await self.db.fetchval("SELECT to_regclass('public.memory_units') IS NOT NULL"):
            await self.db.execute(_SCHEMA + RECALL_TABLES + _SOURCE_TABLES)
        backend = PostgreSQLBackend()
        backend._pool = await asyncpg.create_pool(**settings, min_size=1, max_size=3,
                                server_settings={'default_transaction_read_only': 'on'})
        self.addAsyncCleanup(backend.shutdown)
        async with backend.acquire() as conn:
            self.assertEqual(await conn.fetchval('SHOW transaction_read_only'), 'on')

        # No service startup, configuration files or providers from the installed server.
        engine = self.engine = MemoryEngine.__new__(MemoryEngine)
        engine._initialized = True
        engine._backend = engine._read_backend = backend
        engine._dialect = PostgreSQLDialect()
        engine._audit_logger = engine._operation_validator = engine.query_analyzer = None
        engine._search_semaphore = asyncio.Semaphore(1)
        engine._config_resolver = TestBankConfig()
        engine._cross_encoder_reranker = CrossEncoderReranker(RRFPassthroughCrossEncoder())
        engine.embeddings = self.embeddings
        self.bank = self.bank_name or self._testMethodName
        self.scope = Scope(self.client, self.bank)
        await self.db.execute('INSERT INTO banks(bank_id) VALUES($1)', self.bank)
        self.sources = HindsightSources(engine, RequestContext(internal=True), self.scope, self.bank)
        self.names, self.rows, self.specs, self.lineage, self.timestamps = {}, {}, {}, {}, {}
        self.documents = {}
        self.runs = []

    async def seed(self, rows, *, documents=None):
        """(label, fact_type, text, minutes before question, optional observed label)."""
        from hindsight_api.engine.retain.embedding_utils import generate_embeddings_batch
        vectors = await generate_embeddings_batch(self.engine.embeddings, [row[2] for row in rows])
        originals = {}
        for label, kind, text, *_ in rows:
            if kind != 'observation':
                doc = self.documents[label] = (documents or {}).get(label, label)
                originals.setdefault(doc, []).append(text)
        for row, vector in zip(rows, vectors, strict=True):
            label, kind, text, minutes, *refs = row
            key = str(uuid5(NAMESPACE_URL, self.bank + '/' + label))
            self.names[key] = label
            self.rows[label] = (key, kind, text)
            stamp = self.timestamps[label] = AS_OF - timedelta(minutes=minutes)
            doc = self.documents.get(label)
            if refs:
                self.lineage[label] = refs[0]
                await self.db.execute('UPDATE memory_units SET consolidated_at=$1 WHERE id=$2',
                                      stamp, self.rows[refs[0]][0])
            if doc in originals:
                meta = dict(client=self.scope.client, project=self.scope.project, revision='r1')
                await self.db.execute('''INSERT INTO documents(bank_id,id,original_text,retain_params,created_at,updated_at)
                    VALUES ($1,$2,$3,$4,$5,$5)''', self.bank, doc, '\n'.join(originals.pop(doc)),
                                      json.dumps({'metadata': meta}), stamp)
            await self.db.execute('''INSERT INTO memory_units(bank_id,id,fact_type,text,embedding,
                created_at,updated_at,occurred_start,occurred_end,mentioned_at,event_date,document_id,source_memory_ids)
                VALUES ($1,$2,$3,$4,$5::vector,$6,$6,$6,$6,$6,$6,$7,$8)''', self.bank, key, kind, text,
                str(vector), stamp, doc, [self.rows[r][0] for r in refs] or None)
        counts = await self.db.fetch('''SELECT fact_type, count(*) AS n FROM memory_units
            WHERE bank_id=$1 AND embedding IS NOT NULL GROUP BY fact_type''', self.bank)
        self.counts = {row['fact_type']: row['n'] for row in counts}
        self.assertEqual(self.counts, Counter(row[1] for row in rows))
        self.pending = await self.db.fetchval('''SELECT count(*) FROM memory_units WHERE bank_id=$1
            AND fact_type='world' AND consolidated_at IS NULL''', self.bank)

    async def register(self, manifests, *, home=None):
        # Manifests come from the retained originals before either retrieval.
        # Only an explicit correction changes the authority of a live old source.
        from memory_guard.hindsight import SourceSpec
        if home is None:
            temp = tempfile.TemporaryDirectory()
            self.addCleanup(temp.cleanup)
            home = temp.name
        self.ledger = Ledger(home, self.scope, clock=AS_OF.timestamp, create=True)
        for label, claim, value, action, *evidence_kind in manifests:
            key, kind, text = self.rows[label]
            spec = SourceSpec(self.scope, self.bank, claim, value, self.documents[label], 'r1', key,
                              kind=evidence_kind[0] if evidence_kind else kind, fact_type=kind, fragment=text)
            checked = await self.sources.resolve(spec)
            self.assertEqual(checked['status'], 'verified')
            self.ledger.record(event_id=label, action=action, expected=self.ledger.revision,
                               effective=self.timestamps[label].timestamp(), **checked['record'])
            self.specs[label] = spec
        self.ledger = Ledger(home, self.scope, clock=AS_OF.timestamp)

    async def project(self, query, labels):
        # The gate has the full reviewed manifest. It has to follow the actual
        # ranked unit IDs without access to the fixture's expected answers.
        gate = RecallGate(self.ledger, self.sources, self.specs.values(),
                          reviewed_diagnostics=getattr(self, 'reviewed_diagnostics', None))
        candidates = {spec.source: spec for spec in self.specs.values()}
        hits = [Hit(*self.rows[label][:2]) for label in labels]
        # Keep the pure observation arm free of the live amendment overlay.
        projected = await gate.project(hits, query, overlay=False)
        self.assertFalse(projected['source_failures'])
        self.assertEqual(projected['raw_top5_ids'], [h.id for h in hits[:5]])
        dedup = [candidates[key].document_id for key in projected['dedup_source_ids']]
        self.assertEqual(len(set(dedup)), len(dedup))
        self.assertLessEqual(len(dedup), 5)
        return dict(injected=[candidates[key].document_id for key in projected['injected']],
                    dedup_top5=dedup, raw_top5_ids=projected['raw_top5_ids'],
                    dedup_source_ids=projected['dedup_source_ids'], source_lineage=projected['source_lineage'],
                    retrieved=projected['retrieved'],
                    source_ids=projected['injected'], lineage=projected['lineage'],
                    context=projected['context'])

    async def recall(self, query, mode):
        from hindsight_api.engine.token_encoding import count_tokens
        from hindsight_api.models import RequestContext
        started = perf_counter()
        result = await self.engine.recall_async(
            self.bank, query, fact_type=MODES[mode], max_tokens=MAX_TOKENS,
            question_date=AS_OF, enable_trace=True, request_context=RequestContext(internal=True))
        elapsed = round((perf_counter() - started) * 1000, 3)
        trace = result.trace
        self.assertEqual(trace['query']['max_tokens'], MAX_TOKENS)
        self.assertEqual(len(trace['query']['query_embedding']), LocalBGE.dimension)
        arms = {r['fact_type'] + '.' + r['method_name']: len(r['results']) for r in trace['retrieval_results']}
        self.assertEqual(set(arms), {f'{t}.{method}' for t in MODES[mode] for method in ('semantic', 'bm25')})
        tokens = sum(count_tokens(hit.text) for hit in result.results)
        self.assertLessEqual(tokens, MAX_TOKENS)
        filtering = next(p['details'] for p in trace['summary']['phase_metrics'] if p['phase_name'] == 'token_filtering')
        self.assertEqual(filtering['tokens_used'], tokens)
        for hit in result.results:
            self.assertIn(hit.fact_type, MODES[mode])
            self.assertEqual((hit.id, hit.fact_type, hit.text), self.rows[self.names[hit.id]])
        if result.results:
            self.assertTrue(trace['rrf_merged'])
            self.assertEqual(trace['reranker_provider'], 'rrf')
        ranked = [self.names[hit.id] for hit in result.results]
        return dict(top5=ranked[:5], ranked=ranked, results=len(result.results),
                    tokens=tokens, truncated=filtering['truncated'], recall_ms=elapsed,
                    arms=arms, fused=len(trace['rrf_merged']))

    async def compare(self, query, target, stale=(), *, diagnostic_leads=False):
        order = list(MODES)
        if len(self.runs) % 2:
            order.reverse()
        run = dict(query=query, expected=target, stale_labels=stale, order=order)
        for mode in order:
            info = run[mode] = await self.recall(query, mode)
            labels = info['top5']
            docs = [self.documents.get(self.lineage.get(k, k)) for k in labels]
            info.update(hit=target in labels, rank=labels.index(target) + 1 if target in labels else None,
                        stale_first=bool(labels and labels[0] in stale),
                        stale=sum(k in stale for k in labels), duplicate_slots=len(labels) - len(set(docs)),
                        noise=sum(doc != target and k not in stale for k, doc in zip(labels, docs, strict=True)))
        for mode in order:
            info = run[mode]
            if self.specs:
                started = perf_counter()
                projection = await self.project(query, info['ranked'])
                info.update(projection, projection_ms=round((perf_counter() - started) * 1000, 3),
                            dedup_hit=target in projection['dedup_top5'],
                            correct_projection=projection['injected'] == [target],
                            stale_injected=any(k in stale for k in projection['injected']),
                            unrelated_injected=any(k != target and k not in stale for k in projection['injected']))
                if diagnostic_leads:
                    # Track distractors. Semantically similar experiences are
                    # leads only and must stay in the actual retrieval order.
                    self.assertEqual(info['injected'], info['top5'])
                    self.assertEqual(info['context'].count('不能据此执行'), len(info['injected']))
                else:
                    self.assertEqual(info['injected'], [target] if info['dedup_hit'] else [])
                if info['dedup_hit']:
                    self.assertIn(self.specs[target].value, projection['context'])
        self.runs.append(run)
        return run

    def report(self, warmup=None):
        self.evidence.append(dict(scenario=self.bank, engine='MemoryEngine.recall_async 1.4.1',
            embeddings=LocalBGE.provider_name, reranker='rrf', graph=False, temporal=False,
            text_search='PostgreSQL native tsvector (english)', modes=MODES, max_tokens=MAX_TOKENS,
            counts=dict.fromkeys(MODES['mixed'], 0) | self.counts, pending_world=self.pending,
            as_of=AS_OF.isoformat(), lineage=self.lineage,
            catalog={k: dict(id=v[0], type=v[1], text=v[2], timestamp=self.timestamps[k].isoformat(),
                             document=self.documents.get(k), source=self.specs[k].source if k in self.specs else None,
                             kind=self.specs[k].kind if k in self.specs else None)
                     for k, v in self.rows.items()},
            warmup_ms=warmup, timings='recall_async including trace, excluding setup and projection',
            metrics={m: summarize([run[m] for run in self.runs]) for m in MODES},
            runs=self.runs, final_model_answers=None))

    async def test_M004_select_similar_initiative(self):
        await self.seed([('desk', 'world', '客户端改版立项登记，验收范围是桌面导航和快捷键。', 5),
                         ('web', 'world', '网页改版立项登记，验收范围是移动布局。', 4)])
        await self.register([('desk', Claim('客户端改版', 'initiative'), '桌面导航和快捷键', 'fact', 'registration'),
                             ('web', Claim('网页改版', 'initiative'), '移动布局', 'fact', 'registration')])
        run = await self.compare('客户端改版的验收范围是什么？', 'desk')
        self.assertTrue(run['mixed']['hit'])
        self.assertEqual(run['mixed']['source_ids'], [self.specs['desk'].source])
        self.assertEqual(self.ledger.resolve(self.specs['desk'].claim)['kind'], 'registration')
        self.assertNotIn('移动布局', run['mixed']['context'])
        self.report()

    async def test_M005_component_boundaries(self):
        await self.seed([('current', 'world', '主窗口选用 WPF 和 WebView2。', 1),
                         ('previous', 'world', '旧偏好工具使用 Tkinter。', 120)])
        await self.register([('current', Claim('主窗口', '框架'), 'WPF 和 WebView2', 'fact'),
                             ('previous', Claim('旧偏好工具', '框架'), 'Tkinter', 'fact')])
        run = await self.compare('当前主窗口用什么技术？', 'current')
        self.assertTrue(run['mixed']['hit'])
        self.assertNotIn('Tkinter', run['mixed']['context'])
        self.report()

    async def test_M006_single(self):
        await self.seed([('release', 'world', '桌面端刚发布的构建号为 R107。', 1)])
        await self.register([('release', Claim('桌面端', '构建号'), 'R107', 'fact')])
        run = await self.compare('刚发布的构建号是什么？', 'release')
        self.assertEqual(run['observations']['top5'], [])
        self.assertEqual(run['mixed']['top5'], ['release'])
        self.assertIn('R107', run['mixed']['context'])
        gate = RecallGate(self.ledger, self.sources, self.specs.values())
        delivered = await gate.recall('刚发布的构建号是什么？', mixed=True)
        self.assertEqual(delivered['status'], 'ok')
        self.assertIn('R107', delivered['context'])
        self.report()

    async def test_M006_world_pending_43(self):
        modules, rows, manifests = pending_fixture()
        self.assertEqual(len(set(modules)), 43)
        await self.seed(rows)
        self.assertEqual(self.pending, 43)
        await self.register(manifests)
        warmup = {m: (await self.recall('模块清单', m))['recall_ms'] for m in MODES}
        for name in modules:
            run = await self.compare(f'刚发布的 {name} 模块构建号是多少？', name)
            self.assertEqual(run['observations']['top5'], [])
            self.assertTrue(run['mixed']['hit'])
            self.assertTrue(run['mixed']['truncated'])
        self.report(warmup)

    async def test_M006_stale_observation(self):
        await self.seed([('old', 'world', '桌面端最近发布的构建号为 R103。', 60),
                         ('summary', 'observation', '桌面端刚发布的构建号为 R103。', 55, 'old'),
                         ('trial', 'experience', '预览端试装了构建号 P080，尚未正式发布。', 35),
                         ('correction', 'world', '更正，桌面端实际发布的构建号为 R107。', 1)])
        build = Claim('桌面端', '构建号')
        await self.register([('old', build, 'R103', 'fact'), ('trial', Claim('预览端', '试装'), 'P080', 'fact'),
                             ('correction', build, 'R107', 'correct')])
        run = await self.compare('桌面端刚发布的构建号是什么？', 'correction', ('old', 'summary'))
        self.assertEqual(run['observations']['top5'], ['summary'])
        self.assertEqual(set(run['mixed']['top5']), set(self.rows))
        self.assertIn('R107', run['mixed']['context'])
        for mode in MODES:
            self.assertNotIn('R103', run[mode]['context'])
            self.assertNotIn('P080', run[mode]['context'])
        self.report()

    async def test_M022_repeated_fragments_and_one_observation(self):
        query = '断点续传的离线保留时长是多少，有几份独立证据？'
        fragments = {
            'resume-log': '断点续传离线时保留进度 48 小时。',
            'handoff': '移交记录中，断点续传的离线保留时长为 48 小时。',
            'notes': '断点续传在离线后仍能保存 48 小时的进度。',
            'brief': '断点续传的缓存可在离线状态持续 48 小时。',
            'recap': '断点续传允许用户在离线 48 小时内恢复任务。',
        }
        independent = {'audio': '音频波形', 'theme': '主题配置', 'export': '报告导出',
                       'search': '检索目录', 'label': '标签打印'}
        rows = [(label, 'world', body, 15) for label, body in fragments.items()]
        rows.append(('derived', 'observation', '断点续传的离线保留时长为 48 小时。', 2, 'resume-log'))
        rows.extend((label, 'world', f'{topic}已安排周二复核。', 5) for label, topic in independent.items())
        await self.seed(rows, documents=dict.fromkeys(fragments, 'resume-log'))
        manifests = [(label, Claim('断点续传', '离线保留时长'), '48 小时', 'fact') for label in fragments]
        manifests.extend((label, Claim(topic, '安排'), '周二复核', 'fact') for label, topic in independent.items())
        await self.register(manifests)
        run = await self.compare(query, 'resume-log')
        mixed, observations = run['mixed'], run['observations']
        self.assertEqual(observations['top5'], ['derived'])
        self.assertEqual(observations['dedup_top5'], ['resume-log'])
        self.assertEqual(len(mixed['top5']), 5)
        self.assertTrue(set(mixed['top5']) <= set(fragments) | {'derived'})
        self.assertEqual(mixed['duplicate_slots'], 4)
        self.assertEqual(mixed['noise'], 0)
        self.assertEqual(mixed['dedup_top5'], ['resume-log', *[k for k in mixed['ranked'] if k in independent][:4]])
        self.assertEqual(len(mixed['dedup_top5']), 5)
        for arm in (mixed, observations):
            self.assertEqual(arm['injected'], ['resume-log'])
            self.assertEqual(arm['source_ids'], arm['dedup_source_ids'][:1])
            self.assertEqual(arm['retrieved'], arm['source_ids'])
            self.assertNotIn('周二复核', arm['context'])
            self.assertFalse(any(topic in arm['context'] for topic in independent.values()))
            records = [json.loads(line) for line in arm['context'].splitlines() if line.startswith('{')]
            self.assertEqual([record['依据'] for record in records], [arm['source_ids']])
            self.assertEqual(records[0]['值'], '48 小时')
            self.assertEqual(records[0]['独立原件数'], 1)
        origin = mixed['source_lineage'][mixed['source_ids'][0]]
        self.assertEqual(origin, [self.rows[k][0] for k in mixed['ranked'] if k in fragments or k == 'derived'])
        self.assertIn(self.rows['derived'][0], origin)
        delivered = await RecallGate(self.ledger, self.sources, self.specs.values()).recall(query, mixed=True)
        self.assertEqual(delivered['status'], 'ok')
        self.assertEqual(len(delivered['dedup_source_ids']), 5)
        self.assertEqual(delivered['injected'], delivered['dedup_source_ids'][:1])
        self.report()

    async def test_M023_ticket_numbers(self):
        conclusions = ['重装客户端', '更新证书', '重建索引', '关闭缓存', '增加内存',
                       '重启代理', '恢复字体', '清空队列', '切换节点', '回滚配置']
        tickets = {f'BUG-{i}': text for i, text in enumerate(conclusions, 421)}
        await self.seed([(k, 'world', f'工单 {k} 的处理结论为{v}。', 5) for k, v in tickets.items()])
        await self.register([(k, Claim(k, '工单'), v, 'fact') for k, v in tickets.items()])
        run = await self.compare('请查询 BUG-426 的处理结论。', 'BUG-426')
        self.assertTrue(run['mixed']['hit'])
        self.assertIn(tickets['BUG-426'], run['mixed']['context'])
        for key, value in tickets.items():
            if key != 'BUG-426':
                self.assertNotIn(value, run['mixed']['context'])
        self.report()

    async def test_M024_paraphrase_without_alias(self):
        rows = [('flicker', 'experience', 'Windows 11 桌面端，主题闪烁故障会让屏幕短暂发黑。验证时连续切换标签十次，录屏逐帧检查。', 6),
                ('perf', 'experience', '桌面端切换标签的性能测试，平均响应时间为 85 毫秒。', 1)]
        for n, text in enumerate(('更新时签名无效', '登录验证码过期', '导出时文件名乱码', '夜间主题的图标太小', '网页端刷新后滚动位置丢失')):
            rows.append((f'other-{n}', 'experience', text, 6))
        await self.seed(rows)
        await self.register([(key, Claim(body.split('，')[0], '复测方法'), body, 'fact')
                             for key, _, body, _ in rows])
        # All seven synthetic observations were reviewed as read-only leads,
        # including every distractor. No approval depends on rank or target.
        self.reviewed_diagnostics = {self.specs[key].source: body for key, _, body, _ in rows}
        run = await self.compare('换页时界面突然变黑', 'flicker', diagnostic_leads=True)
        self.assertIn('逐帧检查', run['mixed']['context'])
        self.assertTrue(run['mixed']['hit'])
        self.assertEqual(run['mixed']['arms']['experience.bm25'], 0)
        self.report()

    async def test_M026_confirmed_path_and_early_candidate(self):
        rows = [('confirmed', 'world', '服务部署路径已确认使用 /opt/current。', 60),
                ('idea', 'world', '服务部署路径最初提议为 /opt/trial。', 90)]
        rows.extend((f'note-{i}', 'world', f'图像工具的第 {i} 次颜色测试正常。', i) for i in range(50))
        await self.seed(rows)
        # Proposals can be returned by rankers but have no signed-off source spec.
        await self.register([('confirmed', Claim('服务', '部署路径'), '/opt/current', 'fact')])
        run = await self.compare('服务部署路径是什么？', 'confirmed')
        self.assertIn('idea', run['mixed']['top5'])
        self.assertIn('confirmed', run['mixed']['top5'])
        self.assertNotIn('/opt/trial', run['mixed']['context'])
        self.report()


def run_isolated(case, description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument('--pg-bin', required=True, type=Path)
    parser.add_argument('--model-dir', type=Path, default=Path(sys.prefix).parent / 'personal_prefs' / 'model')
    if hasattr(case, 'dsh_sdk_root'):
        parser.add_argument('--dsh-sdk-root', type=Path)
    options = parser.parse_args()
    if getattr(options, 'dsh_sdk_root', None):
        case.dsh_sdk_root = options.dsh_sdk_root.resolve(strict=True)
    keep = {'SYSTEMROOT', 'WINDIR', 'PATH', 'COMSPEC', 'TEMP', 'TMP', 'LANG', 'LC_ALL', 'MEMORY_GUARD_TEST_SOCKETPAIR'}
    environment = {k: v for k, v in os.environ.items() if k.upper() in keep}
    environment.update(HINDSIGHT_API_EMBEDDINGS_PROVIDER='tei', HINDSIGHT_API_RERANKER_PROVIDER='rrf',
                       HINDSIGHT_API_RECALL_TRACE_RERANKER_PROVIDER='true', HF_HUB_OFFLINE='1',
                       TRANSFORMERS_OFFLINE='1', PYTHON_DOTENV_DISABLED='1')
    if getattr(case, 'package', False) is None:
        path = os.environ.get('MEMORY_GUARD_TEST_PACKAGE')
        if not path:
            parser.error('set MEMORY_GUARD_TEST_PACKAGE to the reviewed coding-agents package')
        case.package = Path(path).resolve(strict=True)
    with patch.dict(os.environ, environment, clear=True), _cluster(options.pg_bin.resolve()) as database:
        case.database = database
        case.model_dir = options.model_dir.resolve()
        os.environ.update({key: str(database[0].parent) for key in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA')})

        def offline(event, args):
            if event == 'socket.connect' and args[1][:2] != ('127.0.0.1', database[1]['port']):
                if sys._getframe(1).f_code is getattr(socket.socketpair, '__code__', None):
                    return
                raise PermissionError('Only the isolated PostgreSQL port is allowed')
            if event == 'socket.getaddrinfo' and args[0] not in (None, '127.0.0.1'):
                raise PermissionError('DNS disabled for this test')

        sys.addaudithook(offline)
        program = unittest.main(argv=[sys.argv[0]], verbosity=2, exit=False)
        for record in case.evidence:
            print('# guard-evidence ' + json.dumps(record, ensure_ascii=False))
        if not program.result.wasSuccessful() or program.result.skipped:
            sys.exit(1)


if __name__ == '__main__':
    run_isolated(RecallExperiment, __doc__)
