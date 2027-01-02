"""Run all isolated suites and export the reviewed case-to-test index."""
import argparse
import base64
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4
from .structured_results import ENVIRONMENT_KEY, completed_tests

from .chains import run_drills, validate_drills
from memory_guard.cycle_evidence import validate_client_cycles, validate_host_dispatch
from .evidence import evaluate_case, read_answers, recall_metrics
from memory_guard.experience_receipts import validate_experience_reads
from memory_guard.resume_receipts import validate_task_reads
from memory_guard.decision_receipts import validate_decision_reads
from memory_guard.readiness import M099_SUITES
from memory_guard.ledger import fingerprint
from .unit_receipts import erasure_only
from memory_guard.erasure_status import (controlled_erasure, database_trace_prevention, integrated_erasure, summarize_erasure,
                                         trace_first_erasure)

ROOT = Path(__file__).resolve().parent.parent

# pg_guarded is a shared M020 prerequisite. Its three write-policy probes
# must run together for the same M020 scorer in either mode.
ERASURE_SUITES = M099_SUITES

# Parent-owned registration of suites whose runner emits completion records.
# Missing records cannot downgrade these suites to legacy text parsing.
STRUCTURED_PG_SUITES = frozenset(('pg_codex_app_abrupt', 'pg_codex_app_restart', 'pg_codex_fork', 'pg_codex_interrupted', 'pg_codex_original', 'pg_codex_restart', 'pg_codex_server_restart', 'pg_codex_simultaneous', 'pg_dsh_controller', 'pg_dsh_correction_intent', 'pg_dsh_intent_factory', 'pg_dsh_isolated_factory', 'pg_dsh_latest_progress', 'pg_dsh_task_factory', 'pg_dsh_task_projection', 'pg_dsh_maintenance', 'pg_dsh_lifecycle', 'pg_dsh_loader', 'pg_dsh_multi', 'pg_dsh_owner_retain', 'pg_dsh_prepared', 'pg_dsh_progress_entry', 'pg_dsh_read', 'pg_dsh_retain_control', 'pg_missing', 'pg_original_outbox', 'pg_provider_cost', 'pg_retain_host_recheck', 'pg_session_erasure'))


def suite(name, args, env, *, node=False):
    child_env = env
    receipt_nonce = None
    if name.startswith('pg_') and not node:
        receipt_nonce = uuid4().hex
        child_env = dict(env, **{ENVIRONMENT_KEY: receipt_nonce})
    run = subprocess.run(args, cwd=ROOT, env=child_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         timeout=240, encoding='utf-8', errors='replace')
    tests, diagnostics = [], []
    output = run.stdout
    if name.startswith('pg_') and not node:
        # unittest writes the test name before running it. Hindsight can log
        # a pool delay between that prefix and the final 'ok'. Join only this
        # exact warning, retaining the real verdict and all other diagnostics.
        output = re.sub(r'^(test_\w+ \([^)\r\n]+\) \.\.\. )'
                        r'(?:\[DB POOL\] Slow acquire: \d+\.\d{3}s(?: \| size=\d+, idle=\d+)?\r?\n)+'
                        r'(?=ok\r?$)', r'\1', output, flags=re.M)
    for line in output.splitlines():
        if name == 'python':
            if line.startswith('# guard-unit '):
                tests.append(line.removeprefix('# guard-unit '))
            elif line.startswith('# guard-evidence '):
                receipt = json.loads(line.removeprefix('# guard-evidence '))
                if receipt.get('scenario') == 'M079':
                    diagnostics.append(receipt)
            continue
        if node and line.startswith('# guard-receipt '):
            diagnostics.append(json.loads(base64.b64decode(line[len('# guard-receipt '):], validate=True)))
            continue
        if line.startswith('# guard-evidence '):
            diagnostics.append(json.loads(line[len('# guard-evidence '):]))
            continue
        if node:
            match = re.match(r'^ok [0-9]+ - (.+)$', line)
        else:
            match = re.match(r'^(test_\w+) \(([^)]+)\) \.\.\. ok$', line)
        if match:
            tests.append(match[1] if node else match[2].replace('__main__', name))
    total = re.search(r'^# tests (\d+)' if node else r'^Ran (\d+) tests? in ', run.stdout, re.M)
    if receipt_nonce is not None:
        try:
            completions = completed_tests(run.stdout, receipt_nonce, None)
        except (ValueError, TypeError, KeyError):
            completions = []
        if completions is None and name in STRUCTURED_PG_SUITES:
            tests = []
        elif completions is not None:
            if any(not uid.startswith(('__main__.', 'tests_guard.' + name + '.', name + '.')) for uid in completions):
                completions = []
            tests = [uid.replace('__main__', name) for uid in completions]
            total = ('structured-final-total', str(len(completions)))
    if (run.returncode or not total or not tests or int(total[1]) != len(tests) or len(set(tests)) != len(tests)
            or node and ('# skipped 0' not in run.stdout or '# todo 0' not in run.stdout)):
        lines = [line for line in run.stdout.splitlines() if not line.startswith(('# guard-receipt ', '# guard-evidence '))]
        print('\n'.join(lines)[-9500:], file=sys.stderr)
        raise RuntimeError(name + ' failed or incomplete')
    print(name, len(tests), flush=True)
    return dict(count=len(tests), tests=tests, diagnostics=diagnostics)


def dsh_steps(sdk, env):
    """Capture the offline SDK loop separately from model and timing evidence."""
    run = subprocess.run(['node', 'tests_guard/dsh_steps.mjs', str(sdk.resolve(strict=True))],
                         cwd=ROOT, env=env, stdout=subprocess.PIPE, encoding='utf-8', timeout=60, check=True)
    data = json.loads(run.stdout)
    versions, samples = data['versions'], data['results']
    if (any(not isinstance(versions.get(name), str) or not versions[name].strip()
            for name in ('dsh-agent-loop', 'cordis')) or
            [row['scenario'] for row in samples] != ['correction', 'read-failure'] or
            any(row['stale'] is not False or type(row['modelCalls']) is not int or row['modelCalls'] != 2 or
                type(row['toolCalls']) is not int or row['toolCalls'] != 1 or
                row.get('before') != 'driver / version = 6' for row in samples) or
            samples[0].get('after') != 'driver / version = 7' or
            samples[1].get('after') != '本端项目记忆查询失败。请告知用户本端读取受限，当前状态待核验。请勿用旧记录或其他客户端的数据推断现状或执行任务。'):
        raise ValueError('incomplete DSH tool-step receipt')
    receipt = dict(scenario='M017', stage='synthetic-dsh-tool-steps', synthetic=True,
                   providers='scripted', generations=0, versions=versions, samples=samples)
    tests = ['M017 DSH SDK tool step ' + row['scenario'] for row in samples]
    print('dsh_steps', len(tests), flush=True)
    return dict(count=len(tests), tests=tests, diagnostics=[receipt])


def dsh_owner_intake(sdk, package, env):
    """Real SDK owner events to a real temporary preference store, without generation."""
    with TemporaryDirectory(prefix='guard-intake-report-') as tmp:
        output = Path(tmp) / 'receipt.json'
        subprocess.run(['node', str(ROOT / 'tests_guard/dsh_owner_intake_sdk.mjs'), str(ROOT),
                        str(sdk.resolve(strict=True)), str(package.resolve(strict=True)),
                        sys.executable, str(output)], cwd=ROOT, env=env,
                       stdout=subprocess.PIPE, encoding='utf-8', check=True, timeout=60)
        receipt = json.loads(output.read_bytes())
    validate_dsh_owner_intake(receipt)
    print('dsh_owner_intake', 1, flush=True)
    return dict(count=1, tests=['DSH SDK owner admission and preference source retirement'],
                diagnostics=[dict(receipt, stage='synthetic-dsh-owner-intake', synthetic=True,
                                  providers='scripted', suiteCounted=True, standalone=False)])


def validate_dsh_owner_intake(receipt):
    if not isinstance(receipt, dict) or not isinstance(receipt.get('intakeStatus'), dict):
        raise ValueError('invalid DSH owner intake receipt')
    expected = [dict(phase=n, manual=True, automatic=automatic)
                for n, automatic in enumerate((False, True, False), 1)]
    state = receipt.get('intakeStatus', {})
    kinds = receipt.get('sourceKinds')
    versions = receipt.get('versions', {})
    if (not isinstance(kinds, list) or 'goal' not in kinds or kinds.count('plugin:hindsight') < 3 or
            not all(isinstance(versions.get(key), str) and versions[key].strip()
                    for key in ('cordis', 'dsh-agent-loop'))):
        raise ValueError('incomplete DSH SDK event receipt')
    samples = receipt.get('modelInputChecks')
    if (not isinstance(samples, list) or len(samples) != 3 or any(
            not isinstance(row, dict) or type(row.get('phase')) is not int or
            type(row.get('manual')) is not bool or type(row.get('automatic')) is not bool for row in samples)):
        raise ValueError('invalid DSH owner intake model input checks')
    integers = {'realModelCalls': 0, 'networkAttempts': 0, 'scriptedCalls': 3, 'admissionCount': 3}
    if any(type(receipt.get(key)) is not int or receipt[key] != value for key, value in integers.items()):
        raise ValueError('invalid DSH owner intake counts')
    counters = dict(admitted=3, stored=3, duplicate=1, rejected=0, cancelled=0, pending=0,
                    retainedPayloads=0, awaitingEvent=0)
    if any(type(state.get(key)) is not int or state[key] != value for key, value in counters.items()):
        raise ValueError('invalid DSH owner intake state')
    if (receipt.get('status') != 'passed' or receipt.get('production') is not False or
            receipt.get('realModelCalls') != 0 or receipt.get('networkAttempts') != 0 or
            receipt.get('scriptedCalls') != 3 or receipt.get('admissionCount') != 3 or
            receipt.get('temporaryDirectoryRemoved') is not True or
            receipt.get('duplicateEventChecked') is not True or
            receipt.get('modelInputChecks') != expected or receipt.get('streamErrors') != [] or
            receipt.get('turnOutcomes') != [] or
            any(state.get(key) != value for key, value in
                dict(admitted=3, stored=3, duplicate=1, rejected=0, cancelled=0, pending=0,
                     retainedPayloads=0, awaitingEvent=0, errors=[]).items()) or
            type(state.get('filtered')) is not int or state['filtered'] < 4 or
            type(receipt.get('authorizationChecks')) is not int or receipt['authorizationChecks'] < 12):
        raise ValueError('incomplete DSH owner intake receipt')
    rows = receipt.get('helperReceipts', [])
    if (not isinstance(rows, list) or any(not isinstance(row, dict) or
            type(row.get('syntheticInferCalls', 0)) is not int for row in rows) or
            sum(row.get('syntheticInferCalls', 0) for row in rows) != 2 or
            sum(row.get('stored') is True for row in rows) != 3 or
            not any(row.get('action') == 'withdraw-during-infer' and row.get('outcomes') == ['stale']
                    and row.get('preferences') == {'format': 'MANUAL_KEEP'} for row in rows)):
        raise ValueError('incomplete DSH preference transition receipt')


def task_execution_sdk(sdk, package, env):
    """Actual SDK tools observe an owned process and durable task checkpoints."""
    rows = []
    for scenario, code, progress, phase, next_step in (
            ('success', 0, '计算通过', '复核结果', '读取计算报告'),
            ('failure', 3, '计算失败', '执行校验', '核对失败报告')):
        command = [sys.executable, '-B', '-X', 'utf8', '-m', 'tests_guard.task_execution_sdk',
                   str(sdk.resolve(strict=True)), str(package.resolve(strict=True)), scenario]
        run = subprocess.run(command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             encoding='utf8', check=True, timeout=60)
        row = json.loads(run.stdout)
        if (row.get('status') != 'passed' or row.get('processStarts') != 1 or row.get('processExit') != code or
                row.get('tools') != ['task_run', 'task_continue'] or len(row.get('inputs', [])) != 4 or
                row.get('networkAttempts') != 0 or row.get('realModelCalls') != 0 or
                row.get('productTaskTools') is not True or row.get('taskToolsClosed') != dict(closed=True,pending=0) or
                any(row.get(flag) is not True for flag in ('actualSdkToolEvents', 'realTaskStore', 'actualOwnedSubprocess',
                                                          'parentAttestedAuthorization')) or
                row.get('liveUserAuthorizationCollected') is not False or row.get('formalDesktopLoaded') is not False):
            raise ValueError('incomplete actual task SDK receipt')
        final = row['taskFinal']
        if (final['revision'] != 3 or final['progress'] != progress or final['phase'] != phase or
                final['next_step'] != next_step or row['operationReceipt']['status'] !=
                ('succeeded' if code == 0 else 'failed')):
            raise ValueError('task SDK final result mismatch')
        rows.append(dict(row, stage='synthetic-sdk-owned-task-execution', suiteCounted=True))
    print('task_execution_sdk', len(rows), flush=True)
    return dict(count=len(rows), tests=['M007 M012 M030 SDK task execution ' + row['scenario'] for row in rows],
                diagnostics=rows)


def validate_task_selection_receipt(row):
    """Correlate one synthetic SDK flow with its actual messages and fixed task."""
    def require(value):
        if not value:
            raise ValueError('incomplete task selection SDK receipt')
    def integer(value, expected):
        return type(value) is int and value == expected
    def text(message):
        return '\n'.join(part.get('text', '') for part in message['content'])
    try:
        require(row['status'] == 'passed')
        for flag in ('synthetic', 'actualSdkTools', 'currentOwnerIngressAttested',
                     'realOwnedSubprocess', 'originalRunOnlyObserved'):
            require(row[flag] is True)
        for flag in ('realSemanticInterpreter', 'formalDesktopLoaded', 'liveAuthorizationCollected'):
            require(row[flag] is False)
        require(integer(row['realModelCalls'], 0) and integer(row['networkAttempts'], 0)
                and integer(row['processExit'], 0) and integer(row['final']['processStarts'], 1))
        phases = ['ambiguous', 'selected', 'confirm', 'running', 'unknown', 'finished']
        prompts = ['继续', '继续 UI-4 任务', '确认', '继续', '继续', '继续']
        states = ['choose', 'ready', 'approved', 'track', 'verify', 'read_result']
        users, ingress, inputs = row['publicUsers'], row['ingress'], row['inputs']
        require(len(users) == len(ingress) == 6 and len(inputs) == 10)
        session = users[0]['sessionId']
        require(isinstance(session, str) and bool(session) and
                len({user['id'] for user in users}) == 6)
        question = row['questionMessageId']
        require(isinstance(question, str) and bool(question))
        for index, (user, event) in enumerate(zip(users, ingress, strict=True)):
            require(user == dict(sessionId=session, id=user['id'], rpcId=phases[index], text=prompts[index]))
            require(isinstance(user['id'], str) and bool(user['id']))
            require(event['payload'] == dict(session=session, turn=phases[index], source=user['id'],
                text=prompts[index], reply_to=question if index == 2 else ''))
            result = event['result']
            require(result['status'] == states[index] and result['execute'] is False and
                    result['task_id'] == (None if index == 0 else 'UI-4'))
        proposal = row['proposal']
        require(proposal == dict(status='pending', version=1, revision=1, execute=False,
                                 task_id='UI-4', action='compute'))
        require(integer(proposal['version'], 1) and integer(proposal['revision'], 1) and proposal['execute'] is False)
        confirmation = ingress[2]['result']['confirmation']
        require(confirmation == dict(status='approved', version=1, revision=1) and
                integer(confirmation['version'], 1) and integer(confirmation['revision'], 1))
        questions = [message for message in row['publicAssistant'] if message['id'] == question]
        require(len(questions) == 1)
        shown = text(questions[0])
        require(shown.startswith('当前方案 '))
        shown_proposal, _end = json.JSONDecoder().raw_decode(shown.removeprefix('当前方案 '))
        require(shown_proposal == proposal)
        tool_rows = row['toolResults']
        require(len(tool_rows) == 4 and [item['operation'] for item in tool_rows] ==
                ['start', 'continue', 'continue', 'continue'])
        require([item['result']['status'] for item in tool_rows] == ['unknown', 'track', 'verify', 'read_result'])
        require(tool_rows[0]['result']['executed'] is None and
                all(item['result']['executed'] is False for item in tool_rows[1:]))
        views = []
        last_indices = [0, 1, 2, 2, 3, 3, 4, 4, 5, 5]
        reply_counts = [0, 0, 0, 1, 1, 2, 2, 3, 3, 4]
        tool_phases = ['confirm', 'running', 'unknown', 'finished']
        for messages, last, replies in zip(inputs, last_indices, reply_counts, strict=True):
            actual_users = [message for message in messages if message.get('source', {}).get('kind') == 'user']
            require(len(actual_users) == last + 1)
            for message, user in zip(actual_users, users[:last + 1], strict=True):
                require(message['id'] == user['id'] and message['role'] == 'user' and
                        message['source'] == dict(kind='user', rpcId=user['rpcId']) and text(message) == user['text'])
            if last >= 2:
                require(any(message['id'] == question and message['role'] == 'assistant' and
                            message['content'] == questions[0]['content'] for message in messages))
            checkpoints = [message for message in messages if message.get('source', {}).get('kind') == 'plugin:task-selection']
            require(bool(checkpoints) and checkpoints[-1]['source']['form'] == 'checkpoint')
            views.append(json.loads(text(checkpoints[-1])))
            results = [message for message in messages if message['role'] == 'tool']
            calls = [part for message in messages if message['role'] == 'assistant'
                     for part in message['content'] if part['type'] == 'tool-call']
            require(len(results) == len(calls) == replies)
            for index, (call, result) in enumerate(zip(calls, results, strict=True)):
                require(call == dict(type='tool-call', name='task_run' if index == 0 else 'task_continue',
                    id='tool-' + tool_phases[index], arguments='{}'))
                require(result['toolCallId'] == call['id'] and result['isError'] is False and
                        json.loads(text(result)) == tool_rows[index]['result'])
        require(views == row['views'] and [view['status'] for view in views] ==
                ['choose', 'ready', 'ready', 'track', 'track', 'track', 'verify', 'verify', 'read_result', 'ready'])
        require(views[0]['view']['检查点'] == [dict(task_id='API-8', title='接口校验'),
                                                    dict(task_id='UI-4', title='界面校验')])
        for index, view in enumerate(views):
            require(view['task_id'] == (None if index == 0 else 'UI-4') and
                    view['view']['允许执行'] is False)
        final = row['final']
        selected, other, receipt = final['selectedTask'], final['otherTask'], final['receipt']
        for task, task_id, revision, progress, phase, next_step in (
                (selected, 'UI-4', 3, '通过', '复核', '读取报告'),
                (other, 'API-8', 1, '待运行', '准备', '计算')):
            require(task['task_id'] == task_id and integer(task['revision'], revision) and
                    task['status'] == 'active' and task['progress'] == progress and task['phase'] == phase and
                    task['next_step'] == next_step and task['constraints'] == ['不得发布'] and
                    task['environment'] == dict(build='A', attempt=1) and integer(task['environment']['attempt'], 1))
        require('run' not in other and not other.get('evidence'))
        require(selected['evidence'] == ['result.json'] and selected['run'] ==
                dict(build='A', attempt=1, id='owned-UI-4', status='passed', evidence='result.json') and
                integer(selected['run']['attempt'], 1))
        require(receipt == dict(operation='owned-UI-4', task='UI-4', action='compute', version=1,
                                status='succeeded', evidence='result.json') and integer(receipt['version'], 1))
        require(tool_rows[0]['result']['checkpoint']['status'] == 'saved' and
                integer(tool_rows[0]['result']['checkpoint']['revision'], 2))
        require(tool_rows[1]['result']['checkpoint']['status'] == 'duplicate' and
                integer(tool_rows[1]['result']['checkpoint']['applied_revision'], 2) and
                tool_rows[1]['result']['checkpoint']['conflicts'] == [])
        terminal = tool_rows[3]['result']
        require(terminal['outcome'] == 'succeeded' and terminal['evidence'] == receipt['evidence'] and
                terminal['checkpoint']['status'] == 'saved' and terminal['checkpoint']['task'] == selected)
        latest = views[-1]['view']['检查点']
        require(len(latest) == 1 and all(latest[0][key] == selected[key] for key in
                ('task_id', 'revision', 'phase', 'progress', 'next_step', 'evidence', 'constraints')))
        for name in ('cordis', 'dsh-agent-loop', 'dsh-tool-registry-native'):
            require(isinstance(row['versions'][name], str) and bool(row['versions'][name].strip()))
    except (KeyError, TypeError, IndexError, AttributeError, StopIteration) as error:
        raise ValueError('incomplete task selection SDK receipt') from error


def task_selection_sdk(sdk, env):
    """One actual SDK flow with synthetic selection and owner-ingress attestations."""
    command = [sys.executable, '-B', '-X', 'utf8', '-m', 'tests_guard.task_selection_sdk',
               str(sdk.resolve(strict=True))]
    run = subprocess.run(command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         encoding='utf8', check=True, timeout=60)
    row = json.loads(run.stdout)
    validate_task_selection_receipt(row)
    print('task_selection_sdk', 1, flush=True)
    return dict(count=1, tests=['M007 M008 M012 M050 SDK current task selection and proposal binding'],
                diagnostics=[dict(row, stage='synthetic-sdk-task-selection', suiteCounted=True)])


def validate_task_card_receipt(row):
    """Correlate synthetic card approvals with actual local SDK messages."""
    def require(ok):
        if not ok:
            raise ValueError('incomplete task card SDK receipt')
    def integer(value, expected):
        return type(value) is int and value == expected
    def body(message):
        return '\n'.join(part.get('text', '') for part in message['content'])
    try:
        require(type(row) is dict and row['status'] == 'passed')
        for flag in ('syntheticProvider', 'syntheticPeerScope', 'actualGateway', 'actualCardProjection',
                     'actualControllerOwnerAdmission', 'exactCardBinding', 'unmodifiedInstallation',
                     'realOwnedSubprocess', 'nonOwnerDenied'):
            require(row[flag] is True)
        for flag in ('liveRemoteLoginTested', 'actualHumanConsentCollected', 'formalDesktopLoaded'):
            require(row[flag] is False)
        for key in ('realModelCalls', 'networkAttempts', 'nodeExit', 'processExit'):
            require(integer(row[key], 0))
        require(row['errors'] == [] and row['nodeStderr'] == '')
        card_id = row['cardId']
        require(isinstance(card_id, str) and bool(card_id.strip()))
        details = dict(task_id='UI-4', action='compute', version=1, revision=1)
        proposal = row['proposal']
        require(proposal == dict(details, status='pending', execute=False) and proposal['execute'] is False and
                integer(proposal['version'], 1) and integer(proposal['revision'], 1))
        card = row['publicCard']
        require(card == dict(cardId=card_id, turn=1, action='memory-task', title='确认 UI-4 计算',
                            brief='核验界面结果，保留接口任务原状', details=details) and integer(card['turn'], 1) and
                integer(card['details']['version'], 1) and integer(card['details']['revision'], 1))
        shown = [m for m in row['assistantEvents'] if m['id'] == card_id]
        require(len(shown) == 1 and shown[0]['role'] == 'assistant')
        block = body(shown[0]).split(chr(96) * 3 + 'action-card\n')
        require(len(block) == 2 and block[0].strip())
        displayed = json.loads(block[1].split('\n' + chr(96) * 3)[0])
        require(displayed == {k: card[k] for k in ('action', 'title', 'brief', 'details')})
        calls = row['cardCalls']
        require(len(calls) == 2 and all(isinstance(c['id'], str) and c['id'] for c in calls) and
                len({c['id'] for c in calls}) == 2)
        session = calls[0]['session']
        require(isinstance(session, str) and session)
        for call in calls:
            require(call == dict(details, id=call['id'], peer_id='synthetic-local-owner', session=session, card_id=card_id)
                    and integer(call['version'], 1) and integer(call['revision'], 1))
        require(row['approvals'] == [dict(status='approved', version=1, revision=1)])
        approval, = row['approvals']
        require(integer(approval['version'], 1) and integer(approval['revision'], 1))
        require(row['approved'] == dict(status='settled', decision=dict(cardId=card_id, action='memory-task', phase='approved')))
        require(row['unknown'] == dict(status='refused', reason='unknown') and
                row['duplicate'] == dict(status='refused', reason='task-card-unconfirmed'))
        users = [m for m in row['userEvents'] if m['source']['kind'] == 'user']
        notices = [m for m in row['userEvents'] if m['source']['kind'] == 'action-cards']
        require(len(row['userEvents']) == 4 and len(users) == 3 and len(notices) == 1 and
                len({u['id'] for u in users}) == 3 and not ({u['id'] for u in users} & {c['id'] for c in calls}))
        phases, prompts = ['select-task', 'execute-task', 'repeat-task'], ['继续 UI-4 任务', '继续', '继续']
        for user, phase, prompt in zip(users, phases, prompts, strict=True):
            require(user['role'] == 'user' and user['source'] == dict(kind='user', rpcId=phase) and body(user) == prompt)
        notice, = notices
        require(notice['role'] == 'user' and notice['source']['form'] == 'notice' and
                type(notice['source']['through']) is int and notice['source']['through'] > 0)
        require(json.loads(body(notice).split('\n')[-1]) == [dict(action='memory-task', title=card['title'], phase='approved')])
        admissions = row['admissions']
        require(len(admissions) == 3)
        stamp = admissions[0]['admission']['scope_identity']
        require(isinstance(stamp, str) and re.fullmatch('[0-9a-f]{64}', stamp) is not None)
        for index, (entry, user) in enumerate(zip(admissions, users, strict=True)):
            admission = entry['admission']
            require(admission == dict(session_id=session, message_id=user['id'], request_id=phases[index],
                                     owner=True, primary_session=True, scope_identity=stamp) and
                    admission['owner'] is True and admission['primary_session'] is True)
            require(entry['input'] == dict(session=session, turn=phases[index], source=user['id'], text=prompts[index]))
            result = entry['result']
            require(result['task_id'] == 'UI-4' and result['status'] == ('track' if index == 2 else 'ready') and
                    result['execute'] is False and result['view']['允许执行'] is False)
        tools = row['toolResults']
        require(len(tools) == 2 and all(item['operation'] == 'start' for item in tools))
        require([item['result']['status'] for item in tools] == ['unknown', 'track'] and
                tools[0]['result']['executed'] is None and tools[1]['result']['executed'] is False)
        prepared, duplicate = [item['result']['checkpoint'] for item in tools]
        require(prepared['status'] == 'saved' and integer(prepared['revision'], 2) and
                duplicate['status'] == 'duplicate' and integer(duplicate['revision'], 2) and
                integer(duplicate['applied_revision'], 2) and duplicate['conflicts'] == [] and duplicate['task'] == prepared['task'])
        require(prepared['task']['task_id'] == 'UI-4' and integer(prepared['task']['revision'], 2) and
                prepared['task']['run'] == dict(build='A', attempt=1, id='owned-UI-4', status='started'))
        inputs = row['inputs']
        require(len(inputs) == 5)
        for messages, user_count, tool_count in zip(inputs, [1, 2, 2, 3, 3], [0, 0, 1, 1, 2], strict=True):
            require([m for m in messages if m.get('source', {}).get('kind') == 'user'] == users[:user_count])
            if user_count >= 2:
                require(shown[0] in messages and notice in messages)
            actual_calls = [p for m in messages if m['role'] == 'assistant' for p in m['content'] if p['type'] == 'tool-call']
            outputs = [m for m in messages if m['role'] == 'tool']
            require(len(actual_calls) == len(outputs) == tool_count)
            for index, (call, output) in enumerate(zip(actual_calls, outputs, strict=True)):
                require(call == dict(type='tool-call', id='approved-task-' + str(2 + index * 2), name='task_run', arguments='{}'))
                require(output['toolCallId'] == call['id'] and output['isError'] is False and json.loads(body(output)) == tools[index]['result'])
        final = row['final']
        require(integer(final['processStarts'], 1))
        selected, other = final['selectedTask'], final['otherTask']
        for task, identity, revision, phase, progress, next_step in (
                (selected, 'UI-4', 3, '复核', '通过', '读取报告'), (other, 'API-8', 1, '准备', '待运行', '计算')):
            require(task['task_id'] == identity and integer(task['revision'], revision) and task['phase'] == phase and
                    task['progress'] == progress and task['next_step'] == next_step and task['status'] == 'active' and
                    task['constraints'] == ['不得发布'] and task['allowed_actions'] == ['compute'] and
                    task['environment'] == dict(build='A', attempt=1) and integer(task['environment']['attempt'], 1))
        require('run' not in other and not other.get('evidence'))
        require(selected['evidence'] == ['result.json'] and selected['run'] ==
                dict(build='A', attempt=1, id='owned-UI-4', status='passed', evidence='result.json'))
        operation = final['operationReceipt']
        require(operation == dict(operation='owned-UI-4', task='UI-4', action='compute', version=1,
                                  status='succeeded', evidence='result.json') and integer(operation['version'], 1))
        hashes = row['installedSourceHashes']
        require(type(hashes) is dict and len(hashes) == 5 and all(isinstance(value, str) and
                re.fullmatch('[0-9a-f]{64}', value) is not None for value in hashes.values()))
        suffixes = ('dsh-action-cards/lib/index.js', 'dsh-action-cards/lib/typert.host.js',
                    'dsh-api-gateway/lib/index.js', 'dsh-api-remote-access/lib/index.js', 'dsh-api-session-controller/lib/index.js')
        require(all(sum(str(path).replace('\\', '/').endswith('/' + suffix) for path in hashes) == 1 for suffix in suffixes))
        for name in ('cordis', 'dsh-api-gateway', 'dsh-action-cards', 'dsh-api-remote-access', 'dsh-api-session-controller'):
            require(isinstance(row['versions'][name], str) and bool(row['versions'][name].strip()))
    except (KeyError, TypeError, AttributeError, IndexError, StopIteration) as error:
        raise ValueError('incomplete task card SDK receipt') from error


def owner_task_card_sdk(sdk, env):
    """Actual local SDK action-card flow with synthetic peer and provider."""
    command = [sys.executable, '-B', '-X', 'utf8', '-m', 'tests_guard.task_card_host',
               str(sdk.resolve(strict=True))]
    run = subprocess.run(command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         encoding='utf8', check=True, timeout=60)
    row = json.loads(run.stdout)
    validate_task_card_receipt(row)
    print('owner_task_card_sdk', 1, flush=True)
    return dict(count=1, tests=['M007 M008 M012 M050 SDK owner task card approval and original task execution'],
                diagnostics=[dict(row, stage='synthetic-sdk-owner-task-card', suiteCounted=True)])


def task_worker_sdk(sdk, env):
    """Actual product task transport, current parent permission queries and SDK cards."""
    from .task_worker_sdk import validate_receipt
    command = [sys.executable, '-B', '-X', 'utf8', '-m', 'tests_guard.task_worker_sdk',
               str(sdk.resolve(strict=True))]
    run = subprocess.run(command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         encoding='utf8', check=True, timeout=180)
    receipt = json.loads(run.stdout)
    validate_receipt(receipt)
    rows = [dict(row, stage='synthetic-sdk-product-task-worker', synthetic=True, formal_deployment=False,
                 boundaries=receipt['boundaries'], sourceUnchanged=receipt['sourceUnchanged'])
            for row in receipt['scenarios']]
    print('task_worker_sdk', len(rows), flush=True)
    return dict(count=3, tests=['M007 M008 M012 M050 product worker ' + row['mode'] for row in rows],
                diagnostics=rows)


def codex_original(codex, package, binaries, env, expected_cli=None, *, restart=False, application=False, abrupt=False, interrupted=False, server=False, fork=False):
    """Native CLI hooks and consumed originals reach a disposable real engine."""
    from .codex_wire import CLIIdentity, executable_sha256
    expected = expected_cli or CLIIdentity()
    if sum((bool(abrupt), bool(interrupted), bool(server), bool(fork))) > 1:
        raise ValueError('choose one explicit interruption scenario')
    group = ('pg_codex_fork' if fork else 'pg_codex_server_restart' if server else 'pg_codex_interrupted' if interrupted else 'pg_codex_app_abrupt' if abrupt else
             'pg_codex_app_restart' if application else 'pg_codex_restart' if restart else 'pg_codex_original')
    module = 'pg_codex_app_restart' if abrupt else group
    with TemporaryDirectory(prefix='guard-native-original-report-') as output:
        return suite(group, [sys.executable, '-B', '-X', 'utf8', '-m',
            'tests_guard.' + module, '--pg-bin', str(binaries.resolve(strict=True)),
            '--package', str(package.resolve(strict=True)), '--codex-cli', str(codex),
            '--expected-cli-version', expected.version, '--expected-cli-sha256',
            expected.sha256 or executable_sha256(codex), '--output-root', output, '--repository', str(ROOT)] +
            (['--abrupt-prepare'] if abrupt else []), env)


def codex_simultaneous(codex, package, binaries, env, expected_cli=None):
    """Two owned CLI sessions overlap against one temporary shared engine."""
    from .codex_wire import CLIIdentity, executable_sha256
    expected = expected_cli or CLIIdentity()
    with TemporaryDirectory(prefix='gsim-') as output:
        return suite('pg_codex_simultaneous', [sys.executable, '-B', '-X', 'utf8', '-m',
            'tests_guard.pg_codex_simultaneous', '--pg-bin', str(binaries.resolve(strict=True)),
            '--package', str(package.resolve(strict=True)), '--codex-cli', str(codex),
            '--expected-cli-version', expected.version, '--expected-cli-sha256',
            expected.sha256 or executable_sha256(codex), '--output-root', output,
            '--repository', str(ROOT)], env)


def codex_native_child(codex, package, env, expected_cli=None):
    """Actual child creation, fixed historical negative control and current adapter."""
    from .codex_native_child import run_native_child_ab
    from .codex_wire import CLIIdentity, executable_sha256
    expected = expected_cli or CLIIdentity()
    with TemporaryDirectory(prefix='guard-native-child-report-') as output:
        receipt = run_native_child_ab(repository=ROOT, cli=codex, package=package, output_root=output,
            expected_cli_version=expected.version, expected_cli_sha256=expected.sha256 or executable_sha256(codex))
    if receipt['status'] != 'passed' or receipt['tests'] != 2 or receipt['real_model_calls'] != 0:
        raise ValueError('incomplete native child A/B receipt')
    print('codex_native_child', 2, flush=True)
    return dict(count=2, tests=['M078 actual CLI native child historical negative control',
                              'M078 actual CLI native child current adapter excludes parent memory'],
        diagnostics=[dict(receipt, stage='codex-native-child-ab', synthetic=True, formal_deployment=False)])


def codex_native_cancel(codex, package, env, expected_cli=None):
    """Native interruption with revoked original permission keeps reads blocked."""
    import asyncio
    from .codex_native_cancel import run_native_cancel, validate_receipt
    from .codex_wire import CLIIdentity, executable_sha256, identity_receipt
    expected = expected_cli or CLIIdentity()
    if not isinstance(expected, CLIIdentity):
        raise ValueError('expected CLI identity')
    pinned = CLIIdentity(expected.version, expected.sha256 or executable_sha256(codex))
    with TemporaryDirectory(prefix='gnc-') as output:
        receipt = asyncio.run(run_native_cancel(repository=ROOT, cli=codex, package=package, output_root=output,
            expected_cli_version=pinned.version, expected_cli_sha256=pinned.sha256))
    validate_receipt(receipt)
    identity = receipt.get('cli')
    if (receipt.get('automaticRecoveryEstablished') is not False or receipt.get('formalDeployment') is not False or
            not isinstance(identity, dict) or identity != identity_receipt(pinned, pinned) or
            any(identity.get(flag) is not True for flag in ('cli_verified', 'cli_binary_unchanged', 'sha256_pinned')) or
            executable_sha256(codex) != pinned.sha256):
        raise ValueError('incomplete native interrupt scope or CLI identity')
    print('codex_native_cancel', 1, flush=True)
    return dict(count=1, tests=['M017 M020 actual CLI native interruption with revoked permission blocks reads'],
        diagnostics=[dict(receipt, stage='codex-native-interrupt-review', synthetic=True, formal_deployment=False)])


def cli_preflight(executable, expected_cli=None):
    """Reject an unintended executable before any regression group starts."""
    from tempfile import TemporaryDirectory
    import shutil
    from . import codex_wire as wire
    with TemporaryDirectory(prefix='guard-cli-preflight-') as folder:
        home = Path(folder)
        (home / 'codex').mkdir()
        isolated = wire.isolated_env(home, Path(shutil.which('node')).resolve())
        with wire.verified_cli(executable, home, isolated, expected_cli) as identity:
            return identity


def codex_boundary(executable, env, *, expected_cli=None):
    from tempfile import TemporaryDirectory
    import shutil
    from . import codex_wire as wire
    if expected_cli is not None:
        wire.require(isinstance(expected_cli, wire.CLIIdentity), 'expected CLI identity')
        wire.identity_from_options(expected_cli.version, expected_cli.sha256, explicit_cli=executable)
    with TemporaryDirectory(prefix='guard-cli-identity-') as folder:
        home = Path(folder)
        (home / 'codex').mkdir()
        isolated = wire.isolated_env(home, Path(shutil.which('node')).resolve())
        with wire.verified_cli(executable, home, isolated, expected_cli) as identity:
            result = _codex_boundary(executable, env, identity, expected_cli)
    return result


def _codex_boundary(executable, env, identity, expected_cli):
    """Run the native CLI against a serial full-input host and a loopback sink."""
    from .codex_wire import PACKAGE_VERSION
    command = [sys.executable, '-B', '-X', 'utf8', '-m', 'tests_guard.codex_boundary',
               '--codex', str(executable.resolve(strict=True))]
    if expected_cli is not None:
        command += ['--expected-cli-version', expected_cli.version, '--expected-cli-sha256', expected_cli.sha256]
    try:
        run = subprocess.run(command, cwd=ROOT, env=env,
                             stdout=subprocess.PIPE, encoding='utf-8', timeout=180, check=True)
    except subprocess.CalledProcessError as error:
        # Preserve the child's original diagnostic before propagating failure.
        # This fixture uses synthetic input and its stdout is already public
        # report material. No successful receipt is created on this path.
        if error.stdout:
            output = error.stdout.decode('utf-8', errors='replace') if isinstance(error.stdout, bytes) else error.stdout
            print(output, file=sys.stderr, end='' if output.endswith('\n') else '\n', flush=True)
        raise
    data = json.loads(run.stdout)
    expected = dict(initial=['6'], freshCorrection=['7'], resumedCorrection=['7'], legacyCorrection=['7'],
                    unavailable=['unavailable'], resumedRemoval=['unknown'], freshRemoval=['unknown'],
                    legacyRemoval=['unknown'])
    if (data.get('outputs') != expected or type(data.get('requests')) is not int or data['requests'] != 1 + len(expected)
            or type(data.get('turnsVerified')) is not int or data['turnsVerified'] != len(expected)
            or data.get('provider') != 'loopback-forwarder-and-stub'
            or type(data.get('modelCalls')) is not int or data['modelCalls'] != 0
            or data.get('userAndAssistantHistoryPreserved') is not True or data.get('legacyReceiptMatched') is not True
            or data.get('cli') != identity.version or data.get('package') != PACKAGE_VERSION
            or data.get('cli_sha256') != identity.sha256 or data.get('cli_verified') is not True
            or data.get('cli_binary_unchanged') is not True
            or data.get('expected_cli_version') != identity.version
            or data.get('expected_cli_sha256') != (expected_cli.sha256 if expected_cli else None)
            or data.get('sha256_pinned') is not (expected_cli is not None and expected_cli.sha256 is not None)):
        raise ValueError('incomplete Codex native resume receipt')
    tests = ['M017 Codex native request ' + label for label in expected]
    print('codex_boundary', len(tests), flush=True)
    return dict(count=len(tests), tests=tests, diagnostics=[dict(data, scenario='M017', synthetic=True,
                                                                stage='synthetic-codex-model-input')])


def codex_subtask_scope(codex,package,env,expected_cli,startup_manifest):
    """Actual CLI scope test under an explicitly reviewed runtime startup inventory."""
    from .codex_wire import CLIIdentity,executable_sha256
    expected=expected_cli or CLIIdentity()
    manifest=Path(startup_manifest).resolve(strict=True)
    with TemporaryDirectory(prefix='gscope-') as output:
        return suite('pg_codex_subtask_scope',[sys.executable,'-B','-X','utf8','-m',
            'tests_guard.pg_codex_subtask_scope','--cli',str(codex),'--package',str(package.resolve(strict=True)),
            '--output-root',output,'--startup-manifest',str(manifest),'--expected-cli-version',expected.version,
            '--expected-cli-sha256',expected.sha256 or executable_sha256(codex)],env)


def run_suites(package, binaries, *, ui_root=None, ui_python=None, skip_m099=False, dsh_sdk_root=None, codex_cli=None,
               expected_cli=None,codex_startup_manifest=None):
    if codex_startup_manifest is not None and codex_cli is None:
        raise ValueError('explicit CLI required with startup inventory')
    if expected_cli is not None:
        from .codex_wire import CLIIdentity, identity_from_options, require
        require(isinstance(expected_cli, CLIIdentity), 'expected CLI identity')
        identity_from_options(expected_cli.version, expected_cli.sha256, explicit_cli=codex_cli)
    if codex_cli is not None:
        cli_preflight(codex_cli, expected_cli)
    env = dict(os.environ, MEMORY_GUARD_TEST_PACKAGE=str(package.resolve()),
               MEMORY_GUARD_PYTHON=sys.executable, PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1')
    args = [sys.executable, '-B', '-X', 'utf8', '-m']
    with ThreadPoolExecutor(max_workers=3) as pool:
        node = ['node', '--test', '--test-reporter=tap', 'tests_guard/test_bridge.mjs',
                'tests_guard/test_dsh_steps.mjs', 'tests_guard/test_codex_reference.mjs',
                'tests_guard/test_dsh_owner_intake.mjs', 'tests_guard/test_dsh_owner_skip.mjs',
                'tests_guard/test_dsh_controller.mjs', 'tests_guard/test_dsh_prepared.mjs',
                'tests_guard/test_dsh_lifecycle.mjs', 'tests_guard/test_dsh_host_reads.mjs',
                'tests_guard/test_dsh_controller_multi.mjs', 'tests_guard/test_dsh_session_reads.mjs',
                'tests_guard/test_dsh_project_worker.mjs', 'tests_guard/test_dsh_project_host.mjs',
                'tests_guard/test_dsh_recall_retirement.mjs', 'tests_guard/test_codex_original_host.mjs',
                'tests_guard/test_codex_hook_ipc.mjs', 'tests_guard/test_task_execution_tools.mjs',
                'tests_guard/test_task_card_actions.mjs', 'tests_guard/test_correction_progress_command.mjs',
                'tests_guard/test_dsh_task_projection.mjs', 'tests_guard/test_dsh_maintenance_host.mjs', 'tests_guard/test_dsh_maintenance_loop.mjs', 'tests_guard/test_dsh_maintenance_worker.mjs', 'tests_guard/test_windows_test_sockets.mjs', 'tests_guard/test_task_runtime_view.mjs',
                'tests_guard/test_codex_restart.mjs']
        client = pool.submit(suite, 'node', node, env.copy(), node=True)
        unit = args + ['tests_guard.unit_receipts']
        if skip_m099:
            unit.append('--skip-m099')
        results = {'python': suite('python', unit, env)}
        modules = ('pg_refresh', 'pg_cost', 'pg_provider_cost', 'pg_sources', 'pg_source_review', 'pg_reviewed_fact_text', 'pg_bank_generation', 'pg_flow', 'pg_recall', 'pg_reprocess', 'pg_cycle',
                   'pg_service_integration', 'pg_async_maintenance',
                   'pg_retain_host_recheck', 'pg_original_outbox', 'pg_lexical_candidates',
                   'pg_host_send', 'pg_erasure', 'pg_expiry', 'pg_cleanup', 'pg_missing', 'pg_history', 'pg_decision_fields', 'pg_guarded',
                   'pg_delete', 'pg_pair', 'pg_linked_cleanup', 'pg_trace_first', 'pg_trace_policy',
                   'pg_trace_policy_catalog', 'pg_session_erasure', 'pg_prompt')
        if skip_m099:
            modules = tuple(name for name in modules if name not in ERASURE_SUITES)
        def exercise(module):
            cmd = args + ['tests_guard.' + module, '--pg-bin', str(binaries.resolve())]
            if dsh_sdk_root and module in ('pg_cycle', 'pg_prompt', 'pg_host_send'):
                cmd += ['--dsh-sdk-root', str(dsh_sdk_root.resolve(strict=True))]
            return suite(module, cmd, env.copy())
        # Each module owns a different ephemeral cluster. Avoid overlapping the
        # timed semantic comparison with migrations on the other clusters.
        timed = ('pg_recall', 'pg_pair', 'pg_prompt')
        others = [module for module in modules if module not in timed]
        trials = dict(zip(others, pool.map(exercise, others), strict=True))
        for module in timed:
            trials[module] = exercise(module)
        results.update((module, trials[module]) for module in modules)
        results['node'] = client.result()
    with ThreadPoolExecutor(max_workers=3) as optional_pool:
        if dsh_sdk_root:
            results['dsh_steps'] = optional_pool.submit(dsh_steps, dsh_sdk_root, env.copy())
            results['dsh_owner_intake'] = optional_pool.submit(dsh_owner_intake, dsh_sdk_root, package, env.copy())
            results['task_execution_sdk'] = optional_pool.submit(task_execution_sdk, dsh_sdk_root, package, env.copy())
            results['task_selection_sdk'] = optional_pool.submit(task_selection_sdk, dsh_sdk_root, env.copy())
            results['owner_task_card_sdk'] = optional_pool.submit(owner_task_card_sdk, dsh_sdk_root, env.copy())
            results['task_worker_sdk'] = optional_pool.submit(task_worker_sdk, dsh_sdk_root, env.copy())
            results['pg_semantic_pages'] = optional_pool.submit(suite, 'pg_semantic_pages', args + ['tests_guard.pg_semantic_pages', '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve(strict=True)), '--dsh-sdk-root', str(dsh_sdk_root.resolve(strict=True))], env.copy())
            results['pg_semantic_maintenance'] = optional_pool.submit(suite, 'pg_semantic_maintenance', args + ['tests_guard.pg_semantic_maintenance', '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve(strict=True)), '--dsh-sdk-root', str(dsh_sdk_root.resolve(strict=True))], env.copy())
            results['pg_semantic_correction'] = optional_pool.submit(suite, 'pg_semantic_correction', args + ['tests_guard.pg_semantic_correction', '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve(strict=True)), '--dsh-sdk-root', str(dsh_sdk_root.resolve(strict=True))], env.copy())
            results['pg_compact_reviewer'] = optional_pool.submit(suite, 'pg_compact_reviewer', args + ['tests_guard.pg_compact_reviewer', '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve(strict=True)), '--dsh-sdk-root', str(dsh_sdk_root.resolve(strict=True))], env.copy())
            results['pg_dsh_owner_retain'] = optional_pool.submit(suite, 'pg_dsh_owner_retain', args + ['tests_guard.pg_dsh_owner_retain', '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve(strict=True)), '--dsh-sdk-root', str(dsh_sdk_root.resolve(strict=True))], env.copy())
            results['pg_dsh_retain_control'] = optional_pool.submit(suite, 'pg_dsh_retain_control', args + ['tests_guard.pg_dsh_retain_control', '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve(strict=True)), '--dsh-sdk-root', str(dsh_sdk_root.resolve(strict=True))], env.copy())
            results['pg_dsh_controller'] = optional_pool.submit(suite, 'pg_dsh_controller', args + ['tests_guard.pg_dsh_controller', '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve(strict=True)), '--dsh-sdk-root', str(dsh_sdk_root.resolve(strict=True))], env.copy())
            results['pg_dsh_prepared'] = optional_pool.submit(suite, 'pg_dsh_prepared', args + ['tests_guard.pg_dsh_prepared', '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve(strict=True)), '--dsh-sdk-root', str(dsh_sdk_root.resolve(strict=True))], env.copy())
            results['pg_dsh_lifecycle'] = optional_pool.submit(suite, 'pg_dsh_lifecycle', args + ['tests_guard.pg_dsh_lifecycle', '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve(strict=True)), '--dsh-sdk-root', str(dsh_sdk_root.resolve(strict=True))], env.copy())
            results['pg_dsh_read'] = optional_pool.submit(suite, 'pg_dsh_read', args + ['tests_guard.pg_dsh_read', '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve(strict=True)), '--dsh-sdk-root', str(dsh_sdk_root.resolve(strict=True))], env.copy())
            results['pg_dsh_multi'] = optional_pool.submit(suite, 'pg_dsh_multi', args + ['tests_guard.pg_dsh_multi', '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve(strict=True)), '--dsh-sdk-root', str(dsh_sdk_root.resolve(strict=True))], env.copy())
            results['pg_dsh_loader'] = optional_pool.submit(suite, 'pg_dsh_loader', args + ['tests_guard.pg_dsh_loader', '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve(strict=True)), '--dsh-sdk-root', str(dsh_sdk_root.resolve(strict=True))], env.copy())
            results['pg_dsh_isolated_factory'] = optional_pool.submit(suite, 'pg_dsh_isolated_factory', args + ['tests_guard.pg_dsh_isolated_factory', '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve(strict=True)), '--dsh-sdk-root', str(dsh_sdk_root.resolve(strict=True))], env.copy())
            results['pg_dsh_progress_entry'] = optional_pool.submit(suite, 'pg_dsh_progress_entry', args + ['tests_guard.pg_dsh_progress_entry', '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve(strict=True)), '--dsh-sdk-root', str(dsh_sdk_root.resolve(strict=True))], env.copy())
            results['pg_dsh_correction_intent'] = optional_pool.submit(suite, 'pg_dsh_correction_intent', args + ['tests_guard.pg_dsh_correction_intent', '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve(strict=True)), '--dsh-sdk-root', str(dsh_sdk_root.resolve(strict=True))], env.copy())
            results['pg_dsh_intent_factory'] = optional_pool.submit(suite, 'pg_dsh_intent_factory', args + ['tests_guard.pg_dsh_intent_factory', '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve(strict=True)), '--dsh-sdk-root', str(dsh_sdk_root.resolve(strict=True))], env.copy())
            results['pg_dsh_latest_progress'] = optional_pool.submit(suite, 'pg_dsh_latest_progress', args + ['tests_guard.pg_dsh_latest_progress', '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve(strict=True)), '--dsh-sdk-root', str(dsh_sdk_root.resolve(strict=True))], env.copy())
            results['pg_dsh_task_factory'] = optional_pool.submit(suite, 'pg_dsh_task_factory', args + ['tests_guard.pg_dsh_task_factory', '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve(strict=True)), '--dsh-sdk-root', str(dsh_sdk_root.resolve(strict=True))], env.copy())
            results['pg_dsh_task_projection'] = optional_pool.submit(suite, 'pg_dsh_task_projection', args + ['tests_guard.pg_dsh_task_projection', '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve(strict=True)), '--dsh-sdk-root', str(dsh_sdk_root.resolve(strict=True))], env.copy())
            results['pg_dsh_maintenance'] = optional_pool.submit(suite, 'pg_dsh_maintenance', args + ['tests_guard.pg_dsh_maintenance', '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve(strict=True)), '--dsh-sdk-root', str(dsh_sdk_root.resolve(strict=True))], env.copy())
        if codex_cli:
            results['codex_boundary'] = optional_pool.submit(codex_boundary, codex_cli, env.copy(), expected_cli=expected_cli)
            results['pg_codex_original'] = optional_pool.submit(codex_original, codex_cli, package, binaries, env.copy(), expected_cli)
            results['pg_codex_restart'] = optional_pool.submit(codex_original, codex_cli, package, binaries, env.copy(), expected_cli, restart=True)
            results['pg_codex_app_restart'] = optional_pool.submit(codex_original, codex_cli, package, binaries, env.copy(), expected_cli, application=True)
            results['pg_codex_app_abrupt'] = optional_pool.submit(codex_original, codex_cli, package, binaries, env.copy(), expected_cli, abrupt=True)
            results['pg_codex_interrupted'] = optional_pool.submit(codex_original, codex_cli, package, binaries, env.copy(), expected_cli, interrupted=True)
            results['pg_codex_server_restart'] = optional_pool.submit(codex_original, codex_cli, package, binaries, env.copy(), expected_cli, server=True)
            results['pg_codex_fork'] = optional_pool.submit(codex_original, codex_cli, package, binaries, env.copy(), expected_cli, fork=True)
            results['pg_codex_simultaneous'] = optional_pool.submit(codex_simultaneous, codex_cli, package, binaries, env.copy(), expected_cli)
            results['codex_native_child'] = optional_pool.submit(codex_native_child, codex_cli, package, env.copy(), expected_cli)
            results['codex_native_cancel'] = optional_pool.submit(codex_native_cancel, codex_cli, package, env.copy(), expected_cli)
            if codex_startup_manifest is not None:
                results['pg_codex_subtask_scope'] = optional_pool.submit(codex_subtask_scope, codex_cli, package, env.copy(), expected_cli, codex_startup_manifest)
        optional_names = [name for name, value in results.items() if isinstance(value, Future)]
        try:
            for name in optional_names:
                results[name] = results[name].result()
        except BaseException:
            for pending in optional_names:
                value = results[pending]
                if isinstance(value, Future):
                    value.cancel()
            raise
    if ui_root is not None:
        env['HS_WEB_ROOT'] = str(ui_root.resolve(strict=True))
        for module in ('recent_ui', 'privacy_ui'):
            results[module] = suite(module, [str(ui_python or sys.executable), '-B', '-X', 'utf8',
                                            '-m', 'tests_guard.' + module], env)
    return results


def source_hashes():
    files = [p for folder in ('memory_guard', 'tests_guard') for p in (ROOT / folder).rglob('*')
             if p.suffix in ('.py', '.mjs', '.json') and p.is_file()]
    files.extend(ROOT / name for name in (
        'web-ui/folders.py', 'web-ui/site_redesign.py', 'web-ui/qa/folders_test.py',
        'manager/DesktopHeader.js', 'web-ui/site_shell.js', 'web-ui/agent-folders.js',
        'web-ui/site_chinese.py', 'web-ui/qa/check.py', 'web-ui/qa/agent_fixtures.py', 'web-ui/qa/fixtures.py',
        'dsh-preferences/dashboard/client.js', 'dsh-preferences/dashboard/manual_extract.js',
        'dsh-preferences/dashboard/extraction_layout.css', 'dsh-preferences/tests/test_dashboard.py',
        'personal_prefs/semantic.py', 'dsh-preferences/dashboard/detail.js', 'dsh-preferences/dashboard/patch.py',
        'dsh-preferences/tests/test_ui_layout.py', 'dsh-preferences/tests/test_preference_transport.py',
        'codex/delivery.py'))
    files.extend(ROOT / name for name in ('personal_prefs/llm.py', 'dsh-preferences/model_settings/llm_settings.py'))
    files.extend(ROOT / 'dsh-preferences' / 'dsh_prefs' / (name + '.py') for name in
                 ('__init__', 'llm', 'settings', 'prefs', 'activity', 'detect', 'matching', 'syncer', 'bank'))
    return {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes().replace(b'\r\n', b'\n')).hexdigest()
            for p in sorted(files)}


def report(results, answers=None, reviews=None, *, initial=None, drills=None, skip_m099=False):
    if answers and 'answer_protocol' in answers:
        from .answer_protocol import FORMAT
        if (answers['answer_protocol'] != FORMAT or
                answers.get('source_candidate_digest') != fingerprint(source_hashes())):
            raise ValueError('model diagnostics belong to a different candidate; use offline replay only')
    root = Path(__file__).parent
    notes = json.loads((root / 'coverage_notes.json').read_text(encoding='utf-8'))
    if list(notes) != ['M%03d' % i for i in range(1, 101)]:
        raise ValueError('incomplete case list')
    if skip_m099:
        if ERASURE_SUITES.intersection(results) or any(erasure_only(uid) for uid in results['python']['tests']):
            raise ValueError('exclusive M099 results in a scoped run')
        del notes['M099']
    counts = Counter()
    for case, row in notes.items():
        row['tests'] = {name: [i for i, test in enumerate(s['tests'], 1)
                               if case in re.findall(r'M[0-9]{3}', test) and 'test_evaluation.' not in test]
                        for name, s in results.items()}
        if not any(row['tests'].values()):
            raise ValueError('missing executed test for ' + case)
        # These are reviewed gaps against each original scenario. Successful
        # execution of a named test alone does not satisfy a scenario.
        evaluate_case(case, row, results, answers or {}, reviews or {})
        counts[row['result']] += 1
    hashes = source_hashes()
    if initial is not None and hashes != initial:
        raise RuntimeError('source set changed during evaluation')
    drills_verified = validate_drills(drills)
    clients_verified = validate_client_cycles(results)
    common = dict(timestamp=datetime.now(timezone.utc).isoformat(), results=results, counts=dict(counts),
                  diagnostic={k: v for k, v in (answers or {}).items() if k != 'cases'},
                  recall=recall_metrics(results), source_checked=initial is not None,
                  drills=drills, drills_verified=drills_verified, client_cycles_verified=clients_verified,
                  host_dispatch_verified=validate_host_dispatch(results),
                  experience_reads_verified=validate_experience_reads(results),
                  task_reads_verified=validate_task_reads(results),
                  decision_reads_verified=validate_decision_reads(results),
                  scenarios=notes, files=hashes, indexing='各组测试序号从 1 开始。仅按隔离条件核验，未覆盖的环节列入受阻。')
    if skip_m099:
        return dict(common, skipped_cases=['M099'], skipped_suites=sorted(ERASURE_SUITES),
                    scope='仅核验其余 99 项。M099 本轮跳过，不计入分母。保留 M020 共用的三组写入策略检查。',
                    stop=(not drills_verified or not clients_verified or
                          any(r['result'] != '通过' for r in notes.values()) or
                          any(row.get('stop', False) is not False or
                              row.get('onlineMarkerAbsent', True) is not True or
                              row.get('immediateDeletionPassed', True) is not True or
                              row.get('independentScanClean', True) is not True or
                              row.get('violations', []) not in ([], {})
                              for suite in results.values() for row in suite.get('diagnostics', []))),
                    pilot_eligible=False)
    erasure = summarize_erasure(results)
    controlled = controlled_erasure(results)
    trace_first = trace_first_erasure(results)
    trace_policy = database_trace_prevention(results)
    integrated = integrated_erasure(results)
    return dict(common, erasure=erasure, controlled_erasure=controlled, trace_first_erasure=trace_first,
                database_trace_prevention=trace_policy, integrated_erasure=integrated,
                stop=(erasure['stop'] or not controlled['verified'] or not trace_first['verified'] or
                      not trace_policy['verified'] or not integrated['verified'] or not drills_verified or not clients_verified or
                      any(r['result'] != '通过' for r in notes.values())))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package', type=Path, required=True)
    parser.add_argument('--pg-bin', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--skip-m099', action='store_true',
                        help='run 99 cases without M099-only tests; full-scope eligibility remains false')
    parser.add_argument('--ui-root', type=Path)
    parser.add_argument('--ui-python', type=Path)
    parser.add_argument('--dsh-sdk-root', type=Path, help='reviewed local @deepseek-ai SDK directory (offline tests)')
    parser.add_argument('--codex-cli', type=Path, help='reviewed native CLI executable for loopback resume tests')
    parser.add_argument('--codex-startup-manifest',type=Path,help='explicit owner-reviewed isolated startup inventory for technical subtask scope tests')
    parser.add_argument('--expected-cli-version', help='reviewed version, paired with --expected-cli-sha256')
    parser.add_argument('--expected-cli-sha256', help='reviewed executable SHA256, paired with --expected-cli-version')
    parser.add_argument('--answer-receipt', type=Path, help='unchanged source suite used to freeze diagnostic inputs')
    parser.add_argument('--answers', type=Path, help='legacy local_eval or host-model diagnostic .jsonl with sibling .inputs.json')
    parser.add_argument('--joint', type=Path, help='pg_local results for the same model and runner')
    parser.add_argument('--reviews', type=Path, help='explicit, answer-specific manual checks')
    args = parser.parse_args()
    from .codex_wire import identity_from_options
    try:
        expected_cli = identity_from_options(args.expected_cli_version, args.expected_cli_sha256, explicit_cli=args.codex_cli)
    except ValueError as error:
        parser.error(str(error))
    if bool(args.answers) != bool(args.answer_receipt) or ((args.reviews or args.joint) and not args.answers):
        parser.error('supply --answers with --answer-receipt, or omit model evidence')
    if any(p and args.output.resolve() == p.resolve() for p in (args.answer_receipt, args.answers,
            args.answers and args.answers.with_suffix('.inputs.json'), args.joint, args.reviews)):
        parser.error('cannot overwrite the original model evidence')
    initial = source_hashes()
    answers = read_answers(args.answer_receipt, args.answers, args.joint) if args.answers else None
    reviews = json.loads(args.reviews.read_bytes()) if args.reviews else None
    data = report(run_suites(args.package, args.pg_bin, ui_root=args.ui_root, ui_python=args.ui_python,
                             skip_m099=args.skip_m099, dsh_sdk_root=args.dsh_sdk_root, codex_cli=args.codex_cli,
                             expected_cli=expected_cli,codex_startup_manifest=args.codex_startup_manifest),
                  answers, reviews, initial=initial, drills=run_drills(),
                  skip_m099=args.skip_m099)
    args.output.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    print(data['counts'])
