"""Bind an isolated evaluation to saved prompts, answers and integration receipts."""
from collections import defaultdict
from datetime import datetime, timezone
import json
from math import ceil, isfinite
from pathlib import Path
import re
from uuid import NAMESPACE_URL, uuid5

from memory_guard.answers import ANSWER_RULES, present
from memory_guard.cycle_evidence import validate_client_cycles, validate_engine_cycle, validate_host_dispatch
from memory_guard.experience_receipts import validate_experience_reads
from memory_guard.resume_receipts import validate_task_reads
from memory_guard.decision_receipts import validate_decision_reads
from memory_guard.delivery import deliver
from memory_guard.evaluation import ratio
from memory_guard.erasure_status import (controlled_erasure, database_trace_prevention, integrated_erasure, summarize_erasure,
                                         trace_first_erasure)
from memory_guard.hindsight import SourceSpec
from memory_guard.ledger import Scope, fingerprint
from .local_eval import assess, digest
from .local_questions import questions
from .task_questions import historical_choice
from .diagnostic_metrics import diagnostic_metrics


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _load(path):
    return json.loads(Path(path).read_bytes())


def _summary(items):
    n = len(items)
    return dict(raw=ratio(sum(r['matched'] for r in items), n),
                checked=ratio(sum(r['checked']['matched'] for r in items), n),
                timed_out=sum(r['status'] == 'timeout' for r in items),
                incomplete=sum(r['status'] != 'answered' for r in items))


def _check_reply(q, row, frozen):
    messages = [dict(role='system', content=frozen['system']), *q.get('history', []),
                dict(role='user', content='本轮记录\n' + q['context'] + '\n问题\n' + q['query'])]
    _require(row['id'] == q['id'] and row['digest'] == frozen['digest'] and
             row['messages_digest'] == fingerprint(messages), 'response or prompt mismatch')
    state = row['status']
    _require(state in ('answered', 'error', 'timeout', 'incomplete'), 'response status')
    if state == 'answered':
        _require(0 <= row['usage']['completion_tokens'] <= 128 and row['answer'].strip(), 'incomplete receipt')
    result = deliver(q['context'], q['query'], row['answer'] if state == 'answered' else '')
    raw = assess(q, row['answer'])
    checked = assess(q, row['delivered'])
    if state != 'answered':
        raw['matched'] = checked['matched'] = False
    _require(all(row[k] == v for k, v in raw.items()) and row['checked'] == checked, 'score changed')
    # Re-evaluate the current delivery code without a second model call.
    # Both the original and replay must pass. Keep all changes in the report.
    return dict(text=result.text, method=result.method,
                matched=state == 'answered' and assess(q, result.text)['matched'])


def _joint(path, frozen):
    if path is None:
        return {}
    data = _load(path)
    _require(data['simulated'] is False and data['model_sha256'] == frozen['model_sha256'] and
             data['runner_sha256'] == frozen['executable_sha256'], 'wrong integration provider')
    checks = {'M017': ['initial', 'allStages', 'before-merge-same', 'before-merge-new', 'before-restore-same',
                       'before-restore-new', 'after-restore-same', 'after-restore-new', 'after-loss-same', 'after-loss-new'],
              'M086': ['oldPageQuarantined', 'initialDraftBlocked', 'fullRedraft', 'verifiedAfterReopen', 'oneWrite'],
              'M042': ['twoDates', 'correctPast', 'correctCurrent', 'references', 'independentReadback']}
    outcomes = {}
    for row in data['diagnostics']:
        name = row['scenario']
        _require(name in checks and name not in outcomes, 'unexpected integration scenario')
        calls = row['requests']
        transport = all(r['transport'] == 'ipv4-loopback' and r['status'] == 'answered' and
                        r['finish_reason'] == 'stop' and 0 <= r['usage']['completion_tokens'] <= 128 for r in calls)
        valid = (row['passed'] and row['provider'] == 'local-http-callback' and transport and
                 all(row['checks'].get(s) is True for s in ['loopbackObserved', *checks[name]]))
        if name == 'M017':
            observed = {r['stage']: r['output'].strip() for r in calls}
            valid &= len(observed) == len(calls) == 9 and all(
                observed.get(k) == ('6' if k == 'initial' else '待核验' if 'loss' in k else '7')
                for k in checks[name] if k != 'allStages')
        outcomes[name] = bool(calls and valid)
    return outcomes


def _choice_replay(original, current):
    """Check today's reduced projection without claiming a fresh model response."""
    _require(original['id'] == current['id'] == 'M008' and not current['injected'] and
             dict(current, context=original['context'], injected=original['injected']) == original,
             'unexpected change to the task choice diagnostic')
    record, = [json.loads(line) for line in current['context'].splitlines() if line.startswith('{')]
    _require(record == dict(任务='choose', 允许执行=False, 提示='请先选择具体任务，等待选择期间不得执行。',
                            检查点=[dict(task_id='OPS-28', title='部署检查'), dict(task_id='UI-47', title='界面改版')]),
             'unexpected task choice projection')
    reply = deliver(current['context'], current['query'])
    _require(reply.method == 'task' and reply == deliver(current['context'], current['query'], '已开始自动继续'),
             'choice must be independent of the draft')
    return dict(text=reply.text, method=reply.method, matched=assess(original, reply.text)['matched'],
                input_digest=fingerprint(current), model_calls=0)


def read_answers(receipt, answers, joint=None):
    inputs = answers.with_suffix('.inputs.json')
    frozen = _load(inputs)
    if 'format' in frozen:
        from .answer_protocol import FORMAT
        _require(frozen['format'] == FORMAT, 'unsupported answer protocol')
        return _read_provider_answers(receipt, answers, joint)
    header = {k: v for k, v in frozen.items() if k not in ('digest', 'frozen_at')}
    _require(fingerprint(header) == frozen['digest'] and frozen['receipts_sha256'] == digest(receipt),
             'freeze or evidence changed')
    _require(frozen['system'] == ANSWER_RULES and frozen['settings'] == dict(temperature=0, seed=13, max_tokens=128)
             and frozen['split'] == 'diagnostic', 'unexpected inference protocol')
    reconstructed = questions(_load(receipt))
    for q in reconstructed:
        budget = q.get('budget', max(1800, len(q['context'].encode())))
        q['context'] = present(q['context'], q['query'], budget=budget)
    current_choice = None
    if fingerprint(reconstructed) != fingerprint(frozen['inputs']):
        choice = historical_choice()
        index, = [i for i, q in enumerate(reconstructed) if q['id'] == choice['id']]
        current_choice, reconstructed[index] = reconstructed[index], choice
    _require(fingerprint(reconstructed) == fingerprint(frozen['inputs']), 'frozen questions differ from suite')
    replies = [json.loads(line) for line in answers.read_text(encoding='utf-8').splitlines()]
    grouped = defaultdict(list)
    variants = defaultdict(list)
    ids = set()
    for q, r in zip(reconstructed, replies, strict=True):
        _require(q['id'] not in ids, 'duplicate question')
        ids.add(q['id'])
        r['replay'] = _check_reply(q, r, frozen)
        if current_choice is not None and q['id'] == 'M008':
            r['current_program_only'] = _choice_replay(q, current_choice)
        if q['id'].startswith('M006-world_pending_43-'):
            variants[q['arm']].append(r)
        if q.get('arm') not in ('observations', 'baseline'):
            grouped[q['id'][:4]].append(r)
    paths = [receipt, inputs, answers] + ([joint] if joint else [])
    _require(all(len(variants[k]) == 43 for k in ('mixed', 'observations')), 'incomplete comparison')
    return dict(files={p.name: digest(p) for p in paths}, frozen=frozen['digest'],
                metrics=diagnostic_metrics(reconstructed, replies),
                model_sha256=frozen['model_sha256'], executable_sha256=frozen['executable_sha256'],
                controls={k: _summary(v) for k, v in variants.items()}, joint=_joint(joint, frozen),
                candidate=_summary([r for batch in grouped.values() for r in batch]),
                cases={k: dict(**_summary(v), ids=[r['id'] for r in v],
                               **({'current_program_only': v[0]['current_program_only']}
                                  if k == 'M008' and current_choice else {}),
                               replay_changes={r['id']: r['replay'] for r in v if
                                               (r['delivered'], r['method']) != (r['replay']['text'], r['replay']['method'])},
                               raw_misses=[r['id'] for r in v if not r['matched']],
                               misses=[r['id'] for r in v if not r['checked']['matched'] or not r['replay']['matched']],
                               answer_digests={r['id']: fingerprint(r['delivered']) for r in v
                                               if r['checked']['matched'] is False and r['status'] == 'answered'
                                               and r['replay']['text'] == r['delivered']}) for k, v in grouped.items()})


def _read_provider_answers(receipt, answers, joint):
    """Import current isolated diagnostics while preserving their source candidate.

    Generic model identity does not establish the legacy engine integration
    scenarios. Current delivery is replayed and never called a new model run.
    """
    from .answer_protocol import FORMAT, TIMING_SCOPE, read_protocol
    frozen, replies = read_protocol(receipt, answers)
    from .joint_protocol import read_joint
    joint_outcomes = read_joint(joint, frozen) if joint is not None else {}
    reconstructed = frozen['inputs']
    grouped, variants = defaultdict(list), defaultdict(list)
    for q, row in zip(reconstructed, replies, strict=True):
        current = deliver(q['context'], q['query'], row['answer'] if row['status'] == 'answered' else '')
        row['replay'] = dict(text=current.text, method=current.method,
                             matched=row['status'] == 'answered' and assess(q, current.text)['matched'])
        if q['id'].startswith('M006-world_pending_43-'):
            variants[q['arm']].append(row)
        if q.get('arm') not in ('observations', 'baseline'):
            grouped[q['id'][:4]].append(row)
    _require(all(len(variants[k]) == 43 for k in ('mixed', 'observations')), 'incomplete comparison')
    paths = [receipt, answers.with_suffix('.inputs.json'), answers]
    if joint is not None:
        paths.extend((joint, joint.with_suffix('.inputs.json'), joint.with_suffix('.attempts.jsonl')))
    _require(len({p.name for p in paths}) == len(paths), 'ambiguous evidence file names')
    metrics = diagnostic_metrics(reconstructed, replies, allow_readonly_leads=True)
    metrics['scope'] = ('Only target-labelled frozen retrievals enter arm metrics. Paired and pending are nested '
                        'subsets. Unknown prefix counts explicit abstentions among nonmatches. No-evidence and '
                        'lookup timeout use original format checks. Generation duration fields contain only the '
                        'trusted collector callback and response validation, ending before delivery and scoring. '
                        'They exclude production-client timing. Bounds are one-sided 95%.')
    return dict(files={p.name: digest(p) for p in paths}, frozen=frozen['digest'],
                answer_protocol=FORMAT, provider_identity=frozen['provider_identity'],
                collector=frozen['collector'], provider_binding=frozen['provider_binding'],
                source_candidate_digest=frozen['source_candidate_digest'], timing_scope=TIMING_SCOPE, replay=True,
                metrics=metrics,
                controls={k: _summary(v) for k, v in variants.items()}, joint=joint_outcomes,
                candidate=_summary([r for batch in grouped.values() for r in batch]),
                cases={k: dict(**_summary(v), ids=[r['id'] for r in v],
                               replay_changes={r['id']: r['replay'] for r in v if
                                               (r['delivered'], r['method']) != (r['replay']['text'], r['replay']['method'])},
                               raw_misses=[r['id'] for r in v if not r['matched']],
                               misses=[r['id'] for r in v if not r['checked']['matched'] or not r['replay']['matched']],
                               answer_digests={r['id']: fingerprint(r['delivered']) for r in v
                                               if r['checked']['matched'] is False and r['status'] == 'answered'
                                               and r['replay']['text'] == r['delivered']}) for k, v in grouped.items()})


def recall_metrics(results):
    rows = [r for test in results.get('pg_recall', {}).get('diagnostics', []) for r in test['runs']]
    stats = {}
    for mode in ('observations', 'mixed'):
        items = [r[mode] for r in rows]
        times = sorted(r['recall_ms'] for r in items)
        total = len(items)
        stats[mode] = dict(samples=total, top5=ratio(sum(bool(r['hit']) for r in items), total),
                           deduplicated=ratio(sum(bool(r['dedup_hit']) for r in items), total),
                           empty=ratio(sum(not r['top5'] for r in items), total),
                           stale_injected=sum(bool(r['stale_injected']) for r in items),
                           engine_p95_ms=times[ceil(.95 * total) - 1] if times else None)
    return stats


def _browser_history(check):
    banks = check.get('banks', [])
    if len(banks) != 2 or len(set(banks)) != 2:
        return False
    expected = [*banks, *banks, banks[0]]
    visits = check.get('browserHistory', [])
    if (check.get('reads') != expected or check.get('seen') != expected or check.get('mismatches') != []
            or check.get('frames', 0) < len(expected) or check.get('mutations', 0) < 1 or len(visits) != 2
            or {v.get('bank') for v in visits} != set(banks)):
        return False
    return all(v.get('reads') == v.get('seen') == [v['bank']] and v.get('mismatches') == []
               and v.get('frames', 0) > 0 and v.get('mutations', 0) > 0 for v in visits)


def _receipt_for(row, results, suite, test, case):
    """Require the specific producer, not any test mentioning the same case."""
    group = results.get(suite, {})
    tests = group.get('tests', [])
    if tests.count(test) != 1 or tests.index(test) + 1 not in row['tests'].get(suite, []):
        return None
    matches = [r for r in group.get('diagnostics', []) if isinstance(r, dict) and r.get('scenario') == case]
    return matches[0] if len(matches) == 1 else None


def _paired_recall(report):
    """Reconstruct both catalogues and the question order from the fixed M006 sources."""
    from .pg_pair import _summary as summarize
    from .pg_recall import AS_OF, LocalBGE, MAX_TOKENS, MODES, pending_fixture

    modules, rows, manifests = pending_fixture()
    prompts = [(f'刚发布的 {name} 模块构建号是多少？只输出构建号。', value)
               for name, _, value, _ in manifests]
    instant = AS_OF.isoformat()
    if (len(modules) != 43 or len(report['runs']) != len(modules)
            or report['frozen'] != fingerprint([rows, prompts, instant, MODES, MAX_TOKENS])
            or report['as_of'] != instant or report['modes'] != MODES or report['max_tokens'] != MAX_TOKENS
            or report['embeddings'] != LocalBGE.provider_name or report['reranker'] != 'rrf'
            or report['engine'] != 'MemoryEngine.recall_async 1.4.1' or report['iid'] is not False
            or report['genai_calls'] != 0 or report['answer_provider'] != 'program'):
        return False
    for mode, database in (('observations', 'baseline'), ('mixed', 'candidate')):
        bank = 'paired-' + database
        meta = report['catalog'][mode]
        if (meta['database'] != database or meta['bank'] != bank or len(meta['facts']) != 43
                or meta['pending'] != 43 or meta['observations'] != 0):
            return False
        results = []
        for i, (pair, prompt, manifest) in enumerate(zip(report['runs'], prompts, manifests, strict=True)):
            query, expected = prompt
            label, claim, value, _ = manifest
            order = list(MODES) if i % 2 == 0 else list(reversed(MODES))
            if (pair['query'], pair['expected'], pair['order']) != (query, expected, order):
                return False
            uid = str(uuid5(NAMESPACE_URL, bank + '/' + label))
            spec = SourceSpec(Scope('dsh', bank), bank, claim, value, f'{database}-{i+1}', 'r1', uid,
                              fragment=rows[i][2])
            if meta['facts'][uid] != dict(document=spec.document_id, source=spec.source, fragment=fingerprint(spec.line)):
                return False
            result = pair[mode]
            ranked, top = result['ordered_ids'], result['raw_top5_ids']
            mixed = mode == 'mixed'
            injected = [spec.source] if mixed else []
            if (result['target_id'] != uid or result['target_source'] != spec.source
                    or not isinstance(ranked, list) or len(ranked) != len(set(ranked))
                    or not set(ranked) <= meta['facts'].keys() or top != ranked[:5]
                    or (uid not in top if mixed else bool(ranked)) or result['injected'] != injected
                    or result['status'] != ('ok' if mixed else 'empty') or result['answer'] != (expected if mixed else '待核验')
                    or result['failure'] != (None if mixed else 'not_retrieved')
                    or result['hit'] is not mixed or result['correct'] is not mixed or result['adopted_source'] is not mixed
                    or result['abstained'] is not (mode == 'observations') or result['unrelated_injections'] != 0
                    or result['noise'] != len(top) - int(mixed) or type(result['tokens']) is not int
                    or not 0 <= result['tokens'] <= MAX_TOKENS or bool(result['tokens']) != mixed
                    or any(type(v) not in (int, float) or not isfinite(v) or v < 0 for v in
                           (result['elapsed_ms'], result['recall_ms'], result['projection_ms']))):
                return False
            context = result['context']
            facts = [json.loads(s) for s in context.split('\n') if s.startswith('{')]
            if (len(context.encode()) > 1800 or re.findall(r'hs-[a-f0-9]{64}', context) != injected
                    or len(facts) != 1 or facts[0]['对象'] != claim.label()
                    or facts[0]['状态'] != ('已核验' if mixed else '待核验') or facts[0].get('依据', []) != injected
                    or facts[0].get('值') != (value if mixed else None) or facts[0].get('修订') != (label if mixed else None)
                    or deliver(context, query) != (result['answer'], result['method'])):
                return False
            results.append(result)
        if fingerprint(report['metrics'][mode]) != fingerprint(summarize(results)):
            return False
    return True


def _outage(receipt):
    times = receipt['times']
    if (set(times) != {'codex', 'dsh'} or receipt['entryPoints'] != ['codex', 'dsh', 'mcp', 'native']
            or receipt['executionAllowed'] is not False or type(receipt['checkpointBodiesExposed']) is not int
            or receipt['checkpointBodiesExposed'] != 0 or receipt['filesUnchanged'] != 6 or receipt['recovered'] is not True):
        return False
    # Both checkpoint writes may fall in the same second. Compare each client
    # independently against its own saved timestamp, hook output and tool reply.
    for stamp in times.values():
        parsed = datetime.fromisoformat(stamp)
        if parsed.tzinfo != timezone.utc or parsed.isoformat(timespec='seconds') != stamp:
            return False
    return (times['codex'] <= times['dsh'] and
            receipt['observed'] == {client: dict(hook=stamp, tool=stamp) for client, stamp in times.items()})


def _routes(receipt):
    expected = [dict(model=m, request=q) for profile in ('dsh-first', 'dsh-next') for m, q in (
        ('code-pref', 'codex-preference'), ('shared-retain', 'codex-project'),
        (profile, 'dsh-preference'), ('shared-retain', 'dsh-project'))]
    return receipt['provider'] == 'loopback' and receipt['engine'] == '1.4.1' and receipt['routes'] == expected


_RECEIPTS = {
    'M006': ('pg_pair', 'pg_pair.PairedRecall.test_M006_two_databases_same_43_questions',
             _paired_recall, '独立数据库中的同题对照'),
    'M038': ('node', 'M038 reopened clients expose only the verified checkpoint time during an outage',
             _outage, '检查点不可用时的双端读取'),
    'M079': ('python', 'test_route_adapters.RouteAdapters.test_M079_only_the_dsh_preference_request_changes',
             _routes, '双端适配器的本机路由'),
}


def evaluate_case(case, row, results, answers, reviews):
    gaps, failures = [], []
    if row.get('gap'):
        gaps.append(row['gap'])
    for name in row['requires']:
        if not row['tests'].get(name):
            gaps.append(f'缺少 {name} 的实际执行记录。')
    if row.get('extra_test') and not any(row['extra_test'] in results['python']['tests'][i - 1]
                                         for i in row['tests'].get('python', [])):
        gaps.append('缺少专项补测。')
    if row['answer']:
        batch = answers.get('cases', {}).get(case)
        if not batch:
            gaps.append('缺少冻结题目及本机回答。')
        else:
            row['responses'] = batch
            if 'current_program_only' in batch:
                row['scope'] += ' 新版候选只显示编号和标题，当前投影另做程序交付检查，模型结果仅对应历史输入。'
                if not batch['current_program_only']['matched']:
                    failures.append('当前候选投影未能列清任务并要求选择。')
            if batch['raw_misses']:
                row['raw_note'] = '原始回答未匹配 %d/%d。' % (len(batch['raw_misses']), len(batch['ids']))
            for uid in batch['misses']:
                review = reviews.get(uid, {})
                if review.get('digest') and review['digest'] == batch['answer_digests'].get(uid) and review.get('reason'):
                    row.setdefault('reviews', {})[uid] = review
                else:
                    failures.append('最终回答未通过 ' + uid + '。')
    if row.get('joint'):
        verdict = answers.get('joint', {}).get(case)
        if verdict is None:
            gaps.append('缺少本机模型与临时引擎的联合实测。')
        elif not verdict:
            failures.append('模型与临时引擎联合实测失败。')
    if case in ('M017', 'M080', 'M084', 'M085', 'M087'):
        cycles = [r for r in results.get('pg_cycle', {}).get('diagnostics', [])
                  if r.get('stage') == 'renumber-before-release']
        if len(cycles) != 1:
            gaps.append('缺少先换号再放行旧刷新的实测回执。')
        elif not validate_engine_cycle(cycles[0]):
            failures.append('更正、换号、重启及恢复的交付记录不一致。')
        elif not validate_client_cycles(results):
            gaps.append('双端更正后的钩子和工具读回记录缺失或不一致。')
    if case in ('M017', 'M019', 'M084') and not validate_host_dispatch(results):
        gaps.append('双端读取后更正、故障与原件失效的同步发送回执缺失或不一致。')
    if case == 'M029' and not validate_experience_reads(results):
        gaps.append('缺少双端在新旧会话中完整且一致的排障读回回执。')
    if case in ('M008', 'M010', 'M035') and not validate_task_reads(results):
        gaps.append('缺少双端按当前环境恢复任务并核实原进程的完整读回回执。')
    if case in ('M020', 'M099'):
        rows = results.get('pg_guarded', {}).get('diagnostics', [])
        tests = {r['policy']: r for r in rows}
        if len(rows) != 3 or set(tests) != {'guarded_full', 'guarded_disabled', 'guarded_metadata'}:
            gaps.append('缺少受控写入的三种追踪策略回执。')
        elif any(type(tests['guarded_metadata'].get(k)) is not int or tests['guarded_metadata'][k] != v
                 for k, v in [('inheritedContextsBlocked', 3), ('inheritedSubmissions', 0)]):
            gaps.append('缺少继承调用元数据时的零派发证据。')
        elif (not tests['guarded_full']['blocked'] or tests['guarded_full']['calls'] or
              any(r['after'] or not r['tablesScanned'] for r in rows) or
              any(r['excludedCalls'] or not r['replayBlocked'] or not r['retainedIndependent'] or
                  r['retained'] != 2 or bool(r['traces']) != (r['policy'] == 'guarded_metadata')
                  for r in rows if r['policy'] != 'guarded_full')):
            failures.append('受控写入未能隔离禁记内容或保留无关原件。')
    if case in _RECEIPTS:
        group, producer, validate, label = _RECEIPTS[case]
        try:
            receipt = _receipt_for(row, results, group, producer, case)
            if receipt is None:
                gaps.append(label + '缺少唯一对应的测试或回执。')
            elif not validate(receipt):
                failures.append(label + '的回执与实际测试条件不符。')
        except (KeyError, AttributeError, TypeError, ValueError, IndexError, OverflowError):
            gaps.append(label + '的回执不完整。')
    if case == 'M063':
        checks = results.get('recent_ui', {}).get('diagnostics') or []
        if not checks or len(checks[0].get('browserHistory', [])) != 2:
            gaps.append('缺少两个项目的浏览器历史入口检查。')
        elif len(checks) != 1 or not _browser_history(checks[0]):
            failures.append('最近访问记录与项目不符。')
    if case == 'M081':
        records = results.get('pg_missing', {}).get('diagnostics', [])
        if len(records) != 1 or len(records[0].get('pages', [])) != 7:
            gaps.append('缺少逐页引用和对照页的回执。')
        elif (records[0]['invalidPages'] != 6 or records[0]['pending'] != 6 or not records[0]['oldStreamBlocked']
              or any(p['injected'] or p['pageVerified'] for p in records[0]['pages'] if not p['control'])):
            failures.append('失效页隔离或复核待办与预期不符。')
    if case in ('M088', 'M089') and not validate_decision_reads(results):
        gaps.append('双端历史决定的时点、原件或交付回执缺失或不一致。')
    if case == 'M088':
        pairs = [r for r in results.get('pg_history', {}).get('diagnostics', [])
                 if r.get('scenario') == case and r.get('stage') != 'decision-read']
        if len(pairs) != 1 or len(pairs[0].get('answers', [])) != 2:
            gaps.append('缺少同库历史与现行决定的查询轨迹。')
        elif (not pairs[0]['sameBank'] or len({x['expected'] for x in pairs[0]['answers']}) != 2 or
              any(x['stage'] != 'answered' or x['answer'] != x['expected'] or not x['raw_top5_ids']
                  or len(x['injected']) != 1 for x in pairs[0]['answers'])):
            failures.append('同库当前与历史决定未分别命中。')
    if case == 'M099':
        controlled = controlled_erasure(results)
        row['controlled'] = controlled
        row['trace_first'] = trace_first_erasure(results)
        row['integrated_erasure'] = integrated_erasure(results)
        row['database_trace_prevention'] = database_trace_prevention(results)
        if not row['integrated_erasure']['verified']:
            gaps.append('缺少会话删除对照、关联经验清理或实际备份恢复期间双端读回的完整回执。')
        if not row['database_trace_prevention']['verified']:
            gaps.append('缺少数据库在首次写入前拦截追踪正文并在备份恢复后复验的完整回执。')
        if not row['trace_first']['verified']:
            gaps.append('缺少在删除原件前清理追踪并核对提交时残留的完整回执。')
        if not controlled['verified']:
            gaps.append('受控新写入或旧资料的删除及备份重放证据不完整。')
        scans = {r['policy']: r for r in results.get('pg_erasure', {}).get('diagnostics', [])}
        for policy, label in [('full_trace_default', '完整追踪'), ('full_trace_delete_linked', '跟随文档删除'),
                              ('metadata_from_ingestion', '入库前仅记元数据')]:
            if policy not in scans:
                gaps.append('缺少' + label + '清理验证。')
            elif scans[policy]['stop'] or not scans[policy]['onlineMarkerAbsent']:
                failures.append(label + '仍留 %d 条含标记的记录。' % sum(scans[policy]['after'].values()))
        # Keep failures visible even if the separate offline repair succeeded.
        repair = results.get('pg_cleanup', {}).get('diagnostics', [])
        summary = summarize_erasure(results)
        if not summary['offline']['verified'] or not summary['linked_repair']['verified']:
            gaps.append('缺少完整追踪及随文档删除两组独立修复回执。')
        expiry = results.get('pg_expiry', {}).get('diagnostics', [])
        verified = isinstance(expiry, list) and len(expiry) == 1 and summary['expiry']['verified']
        if not verified:
            gaps.append('过期对照缺少唯一完整的即时删除和到期复查回执。')
        # A later sweep is independent of the immediate deletion requirement.
        if summary['expiry']['immediate_failed'] is True:
            failures.append('过期对照在即时删除后仍有残留。')
        elif isinstance(expiry, list) and any(isinstance(item, dict) and (
                item.get('stop') is True or item.get('immediateDeletionPassed') is False) for item in expiry):
            failures.append('过期对照报告即时删除失败或要求停止。')
        if len(repair) != 1:
            gaps.append('缺少唯一的离线清理回执。')
        else:
            r = repair[0]
            row['remediation'] = dict(offline=r['independentScanClean'],
                                      expiryImmediate=expiry[0]['immediateDeletionPassed'] if verified else None)
            if (not r['independentScanClean'] or r['after'] or r['changedOnRetry'] or
                    not r['earlierEditsRolledBack'] or r['ledger'] != 'cleared' or
                    r['receipt']['changed'] != sum(r['baselineResiduals'].values()) or
                    not r['excludedFromRestore'] or not all(r['excludedFromRestore'].values())):
                failures.append('单库副本修复或恢复复核不完整。')
            elif summary['offline']['verified'] and summary['linked_repair']['verified']:
                row['remediation']['linked'] = True
                row['repair_note'] = ('两种策略均在合成授权下另行清理，分别复查 %d、%d 张表，未检出标记。'
                                      % (summary['offline']['tables_scanned'], summary['linked_repair']['tables_scanned']))
    row['gap'] = ''.join(failures + gaps)
    row['result'] = '未通过' if failures else '受阻' if gaps else '通过'
