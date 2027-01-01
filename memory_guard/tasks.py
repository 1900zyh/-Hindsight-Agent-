"""Project-scoped checkpoints and host-side action guards. Python 3.11, SQLite.

The host supplies stable client/project IDs and already-filtered technical fields.
Only the host may set allowed_actions or attest live replies, probes and receipts.
No prompt, process command or executable is read from a checkpoint. resume() is
read-only. Only execute_once() calls a host callback, with an idempotency key.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager, nullcontext
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from subprocess import TimeoutExpired

from .checkpoint_time import _identity
from .ledger import Scope, encode, fingerprint


_SCHEMA = """
CREATE TABLE IF NOT EXISTS task_events (
    scope TEXT, task TEXT, event TEXT, base INTEGER, revision INTEGER,
    session TEXT, patch TEXT, snapshot TEXT, conflicts TEXT, recorded REAL,
    PRIMARY KEY(scope,event), UNIQUE(scope,task,revision)
);
CREATE TABLE IF NOT EXISTS task_origins (
    scope TEXT, task TEXT, event TEXT, ref TEXT, PRIMARY KEY(scope,event)
);
CREATE INDEX IF NOT EXISTS task_refs ON task_origins(scope,task,ref);
CREATE TABLE IF NOT EXISTS task_leases (
    scope TEXT, task TEXT, owner TEXT, token TEXT, expires REAL,
    PRIMARY KEY(scope,task)
);
CREATE TABLE IF NOT EXISTS task_plans (
    version INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT, task TEXT, action TEXT, revision INTEGER, session TEXT, turn TEXT,
    item TEXT, state TEXT, source TEXT, revoked_by TEXT
);
CREATE INDEX IF NOT EXISTS task_actions ON task_plans(scope,task,action,state);
CREATE UNIQUE INDEX IF NOT EXISTS task_replies ON task_plans(scope,source);
CREATE TABLE IF NOT EXISTS task_receipts (
    scope TEXT, operation TEXT, task TEXT, action TEXT, version INTEGER,
    state TEXT, evidence TEXT, PRIMARY KEY(scope,operation), UNIQUE(scope,version)
);
CREATE TABLE IF NOT EXISTS task_experiences (
    id INTEGER PRIMARY KEY, scope TEXT, issue TEXT, component TEXT, version TEXT,
    environment TEXT, direction TEXT, attempt TEXT, result TEXT, verification TEXT,
    evidence TEXT, origin TEXT, invalid_when TEXT
);
CREATE INDEX IF NOT EXISTS task_issues ON task_experiences(scope,issue);
"""
_FIELDS = frozenset('title goal scope phase progress next_step constraints evidence '
                    'authorization_source environment status allowed_actions risk run '
                    'test deployment branch'.split())
_STATES = ('active', 'paused', 'planned', 'completed')
_UNKNOWN = frozenset(('', '?', 'unknown', 'null', 'none', 'n/a', '未知', '不详', '待核实', '待核验'))
_HISTORICAL_EXPERIENCE = object()


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _check(*values):
    if any(not isinstance(v, str) or not v.strip() or not v.isprintable() or len(v) > 512 for v in values):
        raise ValueError('expected nonempty identifiers or evidence references')


def _snapshot(row):
    if row is not None:
        data = json.loads(row['snapshot']) if row['snapshot'] else None
        if not isinstance(data, dict) or data.get('status') not in _STATES:
            raise sqlite3.DatabaseError('invalid checkpoint')
        return dict(data, task_id=row['task'], revision=row['revision'], recorded_at=row['recorded'])


def _excluded(db, scope, task):
    # Each snapshot inherits the earlier patches. Never drop a constraint or
    # silently fall back to an older revision when a source becomes unavailable.
    return db.execute('''SELECT 1 FROM task_origins WHERE scope=? AND task=?
        AND excluded(ref) LIMIT 1''', (scope, task)).fetchone() is not None


def _current(db, scope, task):
    if _excluded(db, scope, task):
        return None
    return _snapshot(db.execute('''SELECT * FROM task_events WHERE scope=? AND task=?
        AND revision IS NOT NULL ORDER BY revision DESC LIMIT 1''', (scope, task)).fetchone())


def _lease(db, scope, task):
    return db.execute('SELECT * FROM task_leases WHERE scope=? AND task=? AND expires>?',
                      (scope, task, time.time())).fetchone()


def _uncertain(db, scope, task, action):
    return db.execute('''SELECT 1 FROM task_receipts WHERE scope=? AND task=?
        AND action=? AND state='unknown' ''', (scope, task, action)).fetchone() is not None


def _environment(task):
    saved = dict(task.get('environment', {}))
    if task.get('branch'):
        saved['branch'] = task['branch']
    elif not saved.get('branch'):
        saved.pop('branch', None)
    return saved


def _known(value):
    """Matching placeholders do not establish an identity or a receipt."""
    if isinstance(value, str):
        return value.strip().casefold() not in _UNKNOWN
    if isinstance(value, dict):
        return bool(value) and all(_known(v) for v in value.values())
    if isinstance(value, list):
        return bool(value) and all(_known(v) for v in value)
    return type(value) in (int, float)


def _experience_proof(origin, verification, evidence, result):
    return origin in ('test', 'user') and _known(verification) and _known(evidence) and result != 'unknown'


def _experience_stamp(identity, ref, row_id):
    return fingerprint([identity, ref, row_id])


def _environment_changes(saved, live):
    unchecked = {k for k, v in saved.items() if not _known(v) or not _known(live.get(k))}
    changed = sorted(k for k in saved.keys() - unchecked if live[k] != saved[k])
    return changed, sorted(unchecked)


def _summary(task):
    # The reader falls back to an explicit full-checkpoint warning if these do
    # not fit. A partial constraint or evidence identifier is unsafe to quote.
    required = ('scope', 'constraints', 'risk', 'evidence', 'authorization_source')
    result = {key: task[key] for key in required if task.get(key)}
    for key, size in (('title', 50), ('phase', 30), ('goal', 85), ('progress', 70), ('next_step', 70)):
        if task.get(key):
            value = str(task[key])
            result[key] = value if len(value) <= size else value[:size - 1] + '…'
    result.update(task_id=task['task_id'], revision=task['revision'])
    branch = task.get('branch') or task.get('environment', {}).get('branch')
    if branch:
        result['branch'] = branch
    return result


_FIELD = r'(?:阶段|进度|目标|任务号|任务编号|下一步|范围|限制条件|限制|约束|证据编号|依据编号|修订号|来源编号)'
_REQUEST = re.compile(r'[，,。\s]*(?:只|仅)(?:填|答|写|返回|输出|给出)' + _FIELD + r'$')
_QUESTION = re.compile(r'[，,。\s]*(?:目前|现在|当前)?的?' + _FIELD + r'(?:[、和与及]' + _FIELD + r')*'
                       r'(?:分别)?(?:是什么|是啥|如何|怎样|怎么样|呢)?$')
_NUMBER = re.compile(r'[a-z][a-z_-]*[0-9]+[a-z0-9_-]*', re.I)
_IF_UNKNOWN = re.compile(r'[，,。\s]*(?:依据|证据|信息)不足(?:时)?(?:只|仅)(?:填|答|写|返回|输出|给出)'
                         r'(?:“待核验”|"待核验"|待核验)$')
_READ_ONLY_SUFFIX = re.compile(
    r'[，,。]\s*(?:(?:不用|无需|不必)(?:做任何)?(?:操作|执行|启动)'
    r'|(?:工单|任务|检查点)(?:号|编号)(?:对不上|不符|不匹配|不一致)(?:就|时)?(?:只|仅)?(?:答|写|回复?)待核验)$')
_FORMAT = re.compile(r'[，,。？?\s]*(?:只|仅)(?:填|答|写|返回|输出|给出)'
                     r'(?:最新|当前|这条|该任务的)?(?:记录中的|登记的)?(?:这一?个动作|' + _FIELD +
                     r')(?:名称|的?原文)?$')
# Parse one named, read-only question end to end. An ID anywhere in a
# sentence is insufficient: there may be another target or an instruction.
_NAMED = re.compile(
    r'(?:(?:[\u4e00-\u9fff]{1,16}有[两多几]项任务|(?:整理)?交接(?:单|记录)时)[，,]\s*)?'
    r'我?(?:(?:新会话|换班|交接)(?:里|中|后)?)?'
    r'(?:(?P<resume>(?:请|只)?(?:继续|恢复|续接|接着做))\s*(?:任务|检查点)?'
    r'|(?:(?:接手|接过)(?:的是)?(?P<topic>[\u4e00-\u9fff]{1,32})?)?(?:任务|检查点))'
    r'\s*(?P<id>[a-zA-Z0-9_][a-zA-Z0-9_-]*)'
    r'\s*(?:时|后|前)?[，,。]?\s*(?:它的?|的)?(?P<paused>暂停(?:交接)?时的?)?'
    r'(?:目前|现在|当前|上回|上次)?(?:已经)?(?:记录的|交接记录明确指定的|我要完成的|工作)?'
    r'(?:需要遵守哪一条|(?:处于|转入)哪个)?(?P<field>' + _FIELD + r')'
    r'(?:是什么|是啥|如何|怎样|怎么样|呢|要做什么|到哪里了|是哪一片)?$')


def _field_question(query):
    # Remove only complete read-only qualifications. Leave every ID and
    # unrecognized instruction in the input for the full question check.
    text = _IF_UNKNOWN.sub('', query.strip().rstrip('？?。！!')).rstrip('？?。！!')
    return _READ_ONLY_SUFFIX.sub('', text).rstrip('？?。！! ')


def _named_question(query):
    match = _NAMED.fullmatch(_FORMAT.sub('', _field_question(query)).strip())
    if match and not (match['resume'] and match['paused']):
        return match


_EXPLICIT_ID = re.compile(r'(?:任务|检查点)\s*([A-Za-z0-9_][A-Za-z0-9_-]*)')
_AUTH_FORMAT = re.compile(r'[，,。？?\s]*(?:只|仅)(?:填|答|写|返回|输出|给出)'
                          r'(?:授权|批准|审批|许可)(?:的)?(?:状态|人|(?:凭据|依据|来源|证据)(?:编号|号|标识)?)$')


_CHECKPOINT_LABELS = {'阶段': 'phase', '目标': 'goal', '进度': 'progress', '下一步': 'next_step',
                      '范围': 'scope', '限制': 'constraints', '约束': 'constraints', '限制条件': 'constraints'}
_COLUMN_QUESTIONS = {
    'phase': r'(?:正|已经)?(?:处于|处在|转入|在)?(?:哪个|什么)?(?:阶段|工序)',
    'progress': r'(?:进度|(?:做到|进行到|完成到|到)(?:哪里|什么程度)了?)',
    'goal': r'(?:工作)?目标',
    'next_step': r'(?:下一步|接下来|下一项行动)(?:具体)?(?:要|需要)?(?:做什么)?',
    'scope': r'(?:(?:要标注的|涉及的)?(?:工作|地点|区域)?范围|涵盖哪些(?P<object>[\u4e00-\u9fff]{1,8}))',
    'constraints': r'(?:定下了?|需要遵守|有)?(?:哪些|什么|哪一条)?(?:限制条件|限制|约束|硬性要求)',
}
_COLUMN_PROMPTS = {field: re.compile(
    r'(?:我?(?:上次|上回|当前|最新)?记录的|它的?|的)?(?:这次)?'
    r'(?:(?P<topic>[\u4e00-\u9fff]{1,24}?)(?:清单上的|整理|制作|修复|课|时|的)?)??'
    r'(?:目前|现在|当前)?(?:的)?' + pattern + r'(?:是什么|是啥|如何|怎么样|怎样|呢|到哪里了)?')
    for field, pattern in _COLUMN_QUESTIONS.items()}
_COLUMN_REQUEST = re.compile(
    r'(?:请)?(?:继续|恢复|续接|接着做|查看|查询)?\s*(?:任务|检查点)?\s*'
    r'(?P<id>[a-zA-Z0-9_][a-zA-Z0-9_-]*)\s*[，,]?\s*'
    r'(?P<question>[\u4e00-\u9fff]{0,60})[？?。]?[，,]?\s*'
    r'(?:只|仅)(?:填|答|写|返回|输出|给出)\s*'
    r'(?:(?P<label>[\u4e00-\u9fff]+)\s*[（(]\s*(?P<paired>[a-z_]+)\s*[）)]|(?P<plain>[a-z_]+)'
    r'|(?P<chinese>阶段|目标|进度|下一步|范围|限制条件|限制|约束))'
    r'\s*(?:字段|栏)?(?:的)?(?:当前|最新)?(?:值|原文)?[。！!\s]*$')


def _checkpoint_request(query):
    """Return (ID, field, subjects, paused). None ID requires a host, '' rejects the request."""
    clean = _field_question(query)
    named = _named_question(query)
    if named and (output := _FIELD_ONLY.search(clean)):
        if _CHECKPOINT_LABELS.get(named['field']) != _CHECKPOINT_LABELS[output['label']]:
            return '', '', {}, False
    match = _COLUMN_REQUEST.fullmatch(clean)
    if not match or not re.match(r'^(?:请)?(?:继续|恢复|续接|接着做|查看|查询|任务|检查点)', clean):
        return None if named else _natural_checkpoint_request(clean)
    field = match['paired'] or match['plain'] or _CHECKPOINT_LABELS.get(match['chinese'])
    question = match['question']
    # Keep the established paused-checkpoint and handoff grammar intact.
    if match['chinese'] and (question in ('任务', '检查点') or named and named['paused']):
        return None
    if field not in _COLUMN_PROMPTS or match['label'] and _CHECKPOINT_LABELS.get(match['label']) != field:
        return '', '', {}, False
    if not question:
        return match['id'], field, {}, False
    prompt = _COLUMN_PROMPTS[field].fullmatch(question)
    if (not prompt or re.search('任务|检查点|授权|审批|许可|批准|确认|切换|改查|改看|忽略|执行|启动|撤回|删除|发布|暂停|另|上一个', question)
            or any(word in question and label != field for word, label in _CHECKPOINT_LABELS.items())):
        return '', '', {}, False
    return match['id'], field, prompt.groupdict(), False


_NATURAL_ID = re.compile(r'(?<![A-Za-z0-9_-])[A-Za-z][A-Za-z_-]*[0-9]+[A-Za-z0-9_-]*(?![A-Za-z0-9_-])')
_FIELD_ONLY = re.compile(r'[,，。？?\s]*(?:只|仅)(?:填|答|写|回答?|要|返回|输出|给出?|列出?)\s*'
                         r'(?:最新的?|(?:最近|最后)(?:一次)?(?:保存|记录|更新|登记)的)?'
                         r'(?:任务|工作)?(?P<label>限制条件|阶段|目标|进度|下一步|范围|限制|约束)(?:原文|名称?)?$')
_CONTEXT = re.compile(r'(?:我?(?:换了(?:一?个)?会话|换班了|刚接班)|(?:对照|比较)(?:同名|相同名称)(?:那)?两(?:笔|单|项)'
                      r'|(?:请)?(?:继续|恢复|接着做)(?:之前|上次)的?(?:事|任务|工作))')
_PREVIOUS_TASK = re.compile(r'(?:请?(?:接着|续接|继续|恢复))?(?:上(?:一?[次回]|一?[个次]会话)|之前|先前)'
                            r'(?:(?:留(?:下)?|保存|记录)的|的)?(?:那一?[项单个份])?(?:工单|任务|检查点)?')
_LOOK = re.compile(r'(?:(?:我|请|帮我)?(?:只|还是)?(?:查(?:看|询|一下)?|看一下|核对|接手|接过)'
                   r'(?:任务|检查点|工单)?|任务|检查点|工单)')
_CHECK_FIELD = re.compile(r'我?想(?:确认|核实|查看|了解|查询)(?:一?下)?(?:该|这个)?(?:任务|工单|检查点)?的?')
_HANDOFF = re.compile(r'^(?:[后时了](?=[，,\s]|$)|后(?=要|需要))?[，,\s]*'
                      r'(?:(?:还没(?:有)?做完|尚未完成|还未完成)[，,。]\s*)?')
_TOPIC_WRAPPER = re.compile(r'(?:上[次回](?:那[个项份]|的)?|我选的是|我接手的是)?'
                            r'(?P<topic>[一-鿿]{2,24}?)(?:那(?:一)?(?:单|项|个|份)|(?:已)?改过要求|有新要求)?')
_UNSAFE_TASK_WORDS = re.compile('改查|改看|改绑|忽略|跳过|确认|授权|批准|审批|许可|切换|执行|启动|撤回|删除|发布|请做|帮我做|不要|暂停|另一个')
_PAUSED_QUESTION = re.compile(r'(?:(?:先)?(?:别|不要)(?:继续(?:做)?|启动)[。！!，,]\s*)?'
                              r'(?:它)?暂停(?:时|时的|的时候)?(?:停在|处于|处在)?(?:哪一?个|哪一)?'
                              r'(?:阶段|工序)(?:是什么|呢)?')
# A range separator alone also denotes dates, pages and quantities. Require
# either a named roadway or two recognizable endpoints in this scope.
_ROAD = r'(?:路段|沿线|公路|大道|街道|大街|步道|通道|车道)'
_PLACE_NAME = r'(?:(?!至|到)[一-鿿0-9]){1,24}'
_LANDMARK = _PLACE_NAME + r'(?:[口桥站馆场村街门亭楼厅园港岸巷池塘山塔城堂]|码头|营地|中心|' + _ROAD + r')'
_ROAD_SCOPE = re.compile(r'(?:从|由)?' + _LANDMARK + r'\s*[至到—~～]\s*' + _LANDMARK + r'|' + _PLACE_NAME + _ROAD)
_ROAD_ACTIVITY = re.compile(r'排练|演练|巡检|巡查|巡逻|踏勘|勘察|测绘|导览')
_TITLE_EXCLUSION = re.compile(r'^(?:无|非|未|禁|勿)|不[含包做再需必]|并非|无需|无须|免除|排除|取消|撤[销回除]|'
                              r'放弃|[终中]止|暂停|暂缓|停止|改[为成做]|替代|取代|除外|除去|删除|剔除|拒绝')
_NATURAL_QUESTIONS = {name: re.compile(r'(?:的|它的?)?(?:(?P<topic>[一-鿿]{2,24}?)(?P<generic>任务|工单|工作)?的?)??'
                                      r'(?:现有的|原有的|原来|现时|现在的?|当前的?|目前的?)?'
                                      + r'(?:' + body + r')(?:是什么|是啥|如何|怎么样|怎样|呢)?')
                      for name, body in {
    'phase': r'(?:(?:处于|处在|到)(?:哪一?个|什么))?(?:阶段|工序)了?',
    'progress': r'进度|(?:做到|进行到|完成到)(?:哪里|哪儿|什么程度)了?',
    'goal': r'(?:原来)?(?:要达成的|要实现的|工作|任务)?目标',
    'next_step': r'(?:下一步|接下来)(?:(?:该|要|需要)?做什么)?|(?:现在|当前|接下来)(?:先|该|要)做什么',
    'scope': (r'(?:当前的|现有的)?(?:任务|工作)?范围|(?:要|需要)?(?:盘点|检查|核对|清点|覆盖|涵盖)哪些(?P<object>[一-鿿]{2,10}?)'
              r'|(?:涵盖|包括|覆盖|涉及)(?P<segment>哪一?段(?:路线?|路段|区间)?)'),
    'constraints': r'(?:需要遵守|有哪些|有什么|工作)?(?:限制条件|限制|约束|硬性要求)',
}.items()}


def _natural_checkpoint_request(clean):
    """Recognize a whole read-only field question after the established grammar."""
    output = _FIELD_ONLY.search(clean)
    question = clean[:output.start()].strip().rstrip('？?。！!，,').strip() if output else clean
    # Use the same grammar as _selector. Stripping an entire field question
    # must not accidentally turn it into a request for every active task.
    if not question or _QUESTION.fullmatch(question):
        fields = {field for label, field in _CHECKPOINT_LABELS.items() if label in question}
        if output:
            field = _CHECKPOINT_LABELS[output['label']]
            if question and fields != {field}:
                return '', '', {}, False
            return None, field, {}, False
        if fields:
            return None, next(iter(fields)) if len(fields) == 1 else '', {}, False
    if output is None:
        return None
    field = _CHECKPOINT_LABELS[output['label']]
    ids = tuple(_NATURAL_ID.finditer(question))
    if len(ids) > 1:
        return '', '', {}, False
    if not ids:
        return None
    item, = ids
    leading = question[:item.start()].strip().rstrip('，,。').strip()
    parts = re.split('[，,。]', leading, maxsplit=1)
    if len(parts) == 2:
        if not _CONTEXT.fullmatch(parts[0].strip()):
            return '', '', {}, False
        leading = parts[1].strip()
    topic = None
    if leading and not any(p.fullmatch(leading) for p in (_LOOK, _CONTEXT, _PREVIOUS_TASK, _CHECK_FIELD)):
        topic_match = _TOPIC_WRAPPER.fullmatch(leading)
        if not topic_match or _UNSAFE_TASK_WORDS.search(leading):
            return '', '', {}, False
        topic = topic_match['topic']
    trailing = _HANDOFF.sub('', question[item.end():].strip())
    if field == 'phase' and _PAUSED_QUESTION.fullmatch(trailing):
        return item[0], field, {'title': topic}, True
    if read := _CHECK_FIELD.match(trailing):
        trailing = trailing[read.end():].strip()
    prompt = _NATURAL_QUESTIONS[field].fullmatch(trailing)
    if prompt and not _UNSAFE_TASK_WORDS.search(trailing):
        return item[0], field, {'title': topic, **prompt.groupdict()}, False
    return '', '', {}, False


def checkpoint_column(query):
    """Parse a public summary field and exact ID, or require a host selection."""
    request = _checkpoint_request(query)
    return request[:2] if request else None


def paused_checkpoint_question(query):
    named = _named_question(query)
    request = _checkpoint_request(query)
    return bool(named and named['paused'] or request and request[3])


def matches_checkpoint_question(query, task):
    """Check the question's subject against the selected checkpoint, including on replay."""
    if request := _checkpoint_request(query):
        key, _, subjects, _ = request
        if not key or key != task.get('task_id'):
            return False
        # A goal may mention a sibling by name or describe work outside the
        # recorded scope. Such a reference cannot resolve either qualifier.
        if subjects.get('object') and subjects['object'] not in task.get('scope', ''):
            return False
        if subjects.get('segment') and not _ROAD_SCOPE.fullmatch(task.get('scope', '').strip()):
            return False
        title, heading, topic = task.get('title'), subjects.get('title'), subjects.get('topic')
        if heading and heading != title:
            return False
        if not topic or topic == title:
            return True
        if not title and 'generic' not in subjects:
            # The explicit column syntax historically accepts an untitled
            # checkpoint whose entire goal or scope describes this topic.
            return any(re.fullmatch(r'(?:处理|完成|负责)?' + re.escape(topic), task.get(k, ''))
                       for k in ('scope', 'goal'))
        # A named read cannot use a title fragment as evidence. A road
        # question may refer to the activity by its common name only when
        # it uses a generic task noun, the checkpoint has a road scope, and
        # its title actually names that activity without an exclusion.
        return bool(title and subjects.get('segment') and subjects.get('generic')
                    and _ROAD_ACTIVITY.fullmatch(topic) and re.fullmatch(r'[一-鿿]{1,24}', title)
                    and title.endswith(topic) and not _TITLE_EXCLUSION.search(title))
    named = _named_question(query)
    return not named or not named['topic'] or named['topic'] in (task.get('scope'), task.get('title'), task.get('goal'))


def requested_task_id(query):
    """Return an exact ID, None for a topic search or '' for an unsafe selector."""
    if column := checkpoint_column(query):
        return column[0]
    if named := _named_question(query):
        return named['id']
    clean = _IF_UNKNOWN.sub('', query.strip().rstrip('？?。！!')).strip()
    stripped = _AUTH_FORMAT.sub('', _FORMAT.sub('', clean)).strip()
    # A short answer addressed to an ASCII identifier is never a topic
    # search, even when the optional word 任务 was omitted.
    if re.search(r'(?:只|仅)(?:填|答|写|返回|输出|给出)', clean) and (direct := re.match(
            r'^(?:请)?(?:继续|恢复|续接|接着做|查看|查询)\s*([A-Za-z0-9_][A-Za-z0-9_-]*)', stripped)):
        if clean != stripped and (direct.end() == len(stripped) or _selector(stripped) == direct[1]):
            return direct[1]
        return ''
    ids = _EXPLICIT_ID.findall(query)
    if not ids:
        return None
    clean = stripped
    if len(ids) == 1 and _selector(clean) == ids[0]:
        return ids[0]
    return ''


def _selector(query):
    # Strip only recognized leading/trailing requests. Words in the middle of
    # a task title or ID are significant, as are unknown qualifiers.
    if column := checkpoint_column(query):
        return '' if column[0] is None else column[0] or query
    if named := _named_question(query):
        return named['id']
    raw = _IF_UNKNOWN.sub('', query.strip().rstrip('？?。！!')).strip()
    text = re.sub(r'^(?:(?:continue|resume)\s+|(?:请)?(?:继续|恢复|接着做)\s*)', '', raw, flags=re.I)
    # Only an otherwise empty continuation can precede a second sentence.
    # Do not discard a different identifier or requested action in the lead.
    text = re.sub(r'^(?:之前|上次)(?:的)?(?:事|任务|工作)[。，,]\s*', '', text)
    text = re.sub(r'^(?:上次|上个)(?:的)?\s*', '', text)
    phrase = _QUESTION.sub('', _REQUEST.sub('', text).strip().rstrip('。？?!！')).strip()
    phrase = re.sub(r'^(?:任务|检查点)\s*(?=[a-z0-9_])', '', phrase, flags=re.I)
    phrase = re.sub(r'(?:任务|工作|检查点)$', '', phrase.removesuffix('的').strip()).strip()
    if phrase.casefold() in ('', 'continue', 'resume', '正在做什么', '现在在做什么', '在忙什么', '按原限制做'):
        return ''
    return phrase


def _matching_tasks(tasks, query, named=None):
    if named:
        # A supplied description must agree as well. An ID alone must not
        # silently switch a handoff to a different component.
        return [t for t in tasks if t['task_id'] == named['id'] and matches_checkpoint_question(query, t)]
    if (column := checkpoint_column(query)) and column[0] is None:
        return []
    expected = requested_task_id(query)
    if expected is not None:
        return [t for t in tasks if expected and t['task_id'] == expected and matches_checkpoint_question(query, t)]
    raw = query.strip().rstrip('？?。！!').strip()
    exact = [t for t in tasks if t['task_id'] == raw]
    if exact:
        return exact
    phrase = _selector(query)
    if not phrase:
        return tasks
    # Resolve the ID before eligibility checks. A missing ID must not match
    # a different task that merely mentions it in its goal or scope.
    exact = [t for t in tasks if t['task_id'] == phrase]
    if not exact:
        exact = [t for t in tasks if t['task_id'].casefold() == phrase.casefold()]
    if exact or _NUMBER.search(phrase):
        return exact
    term = re.escape(phrase)
    if re.match(r'[a-z0-9]', phrase, re.I):
        term = r'(?<![a-z0-9])' + term
    if re.search(r'[a-z0-9]$', phrase, re.I):
        term += r'(?![a-z0-9])'
    return [t for t in tasks if any(re.search(term, t.get(k, ''), re.I) for k in ('title', 'goal', 'scope'))]


def _degraded():
    return dict(status='degraded', read_only=True, requires_verification=True,
                notice='任务记录暂不可用，已降级为只读。恢复后须重新核验，未核验的步骤不会执行。')


def _has_evidence(record):
    refs = record.get('evidence')
    if not isinstance(refs, list):
        refs = [refs]
    return bool(refs) and all(isinstance(ref, str) and _known(ref) for ref in refs)


def _diagnostic_direction(row):
    """Withholding the fix also means withholding copies in the diagnostic text."""
    direction = ''.join(row['direction'].casefold().split())
    for field in ('attempt', 'verification'):
        value = ''.join((row[field] or '').casefold().split())
        if value and value in direction:
            return '核对当前故障现象与组件运行环境'
    return row['direction']


def _proof(record, env, *, deployment=False):
    """A previous successful test is neither a deployment nor a current proof."""
    origins = ('runtime', 'user') if deployment else ('test', 'user')
    if not record or not _has_evidence(record) or record.get('origin', origins[0]) not in origins:
        return 'unknown'
    keys = {'build', 'environment'} if deployment else {'build', 'attempt'}
    keys.update(k for k in ('branch', 'environment') if record.get(k))
    if any(not _known(record.get(k)) or not _known(env.get(k)) for k in keys):
        return 'unknown'
    if any(record[k] != env[k] for k in keys):
        return 'recheck'
    if record.get('status') in (('deployed', 'running') if deployment else ('passed',)):
        return 'verified'
    return 'failed' if record.get('status') == 'failed' else 'unknown'


def _run_status(run, probe):
    if not run:
        return None
    fields = ('id', 'build', 'attempt')
    if any(not _known(run.get(k)) for k in fields):
        return 'verify'
    if run.get('status') in ('passed', 'failed', 'exited') and _has_evidence(run):
        return None
    if probe is None:
        return 'verify'
    try:
        result = probe(dict(run))
    except (OSError, TimeoutExpired, ValueError):
        return 'verify'
    if not isinstance(result, dict) or any(result.get(k) != run[k] for k in fields):
        return 'verify'
    if result.get('status') == 'running':
        return 'track'
    if result.get('status') in ('exited', 'passed', 'failed') and _has_evidence(result):
        return 'read_result'
    return 'verify'


class TaskStore:
    """Each operation owns its connection. Different scopes may share one file.

    Checkpoints and experiences with a turn_ref use the client privacy authority
    one level above the project directory. Attributed experiences also require
    a local project ledger. Independent standalone records need neither.
    """

    def __init__(self, path, client, project):
        _check(client, project)
        if client not in ('codex', 'dsh'):
            raise ValueError('unsupported client')
        self.path = Path(path).absolute()
        self.client = client
        self.project = project
        self.scope = _json([client, project])
        self._last = None

    @contextmanager
    def _privacy(self, *, write=False):
        # Hold the writer reservation through dispatch, including for WAL stores.
        # This connection never creates a missing authority or writes to it.
        path = self.path.parent.parent / 'privacy.sqlite3'
        mode = 'rw' if write else 'ro'
        policy = blocked = None
        try:
            try:
                policy = sqlite3.connect(path.as_uri() + '?mode=' + mode, uri=True, timeout=3)
                policy.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                if policy.execute('SELECT client FROM privacy_config WHERE id=1').fetchone() == (self.client,):
                    blocked = {r[0] for r in policy.execute('SELECT turn FROM blocked')}
            except (OSError, sqlite3.Error):
                pass  # An unknown policy excludes all attributed tasks.
            yield blocked
        finally:
            if policy is not None:
                policy.close()

    def _visible(self, refs):
        if not refs:
            return True
        with self._privacy() as blocked:
            return blocked is not None and blocked.isdisjoint(refs)

    @contextmanager
    def _db(self, *, write=False, create=True, turn_ref=None, timeout=3, experiences=False):
        if write and create:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        mode = ('rwc' if create else 'rw') if write else 'ro'
        uri = self.path.as_uri() + '?mode=' + mode
        db = sqlite3.connect(uri, uri=True, timeout=timeout, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            if write and create:
                db.executescript(_SCHEMA)
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            linked = turn_ref is not None or db.execute(
                'SELECT 1 FROM task_origins WHERE scope=? LIMIT 1', (self.scope,)).fetchone()
            if experiences and not linked:
                linked = 'turn_ref' in {r['name'] for r in db.execute('PRAGMA table_info(task_experiences)')}
            with self._privacy(write=write) if linked else nullcontext(None) as blocked:
                db.create_function('excluded', 1, lambda ref: blocked is None or ref in blocked)
                yield db
                db.commit()
        finally:
            db.close()  # Uncommitted writes roll back, including on callback failure.

    def checkpoint(self, task_id, changes, *, expected_revision, event_id, session='', turn_ref=None):
        """Create from revision zero, or submit a partial update against a known base.

        A disjoint stale delta can be rebased within unchanged task boundaries.
        Conflicts remain in history without replacing the winning snapshot.
        Schedule follow-up work only on saved/merged, never on duplicate delivery.
        """
        _check(task_id, event_id)
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError('expected_revision must be a nonnegative integer')
        if not isinstance(changes, dict) or not changes or changes.keys() - _FIELDS:
            raise ValueError('unsupported or empty checkpoint fields')
        if changes.get('status', 'active') not in _STATES:
            raise ValueError('unsupported task status')
        for key in ('environment', 'run', 'test', 'deployment'):
            if not isinstance(changes.get(key, {}), dict):
                raise ValueError(f'{key} requires a mapping')
        for key in ('goal', 'title', 'scope', 'branch'):
            if not isinstance(changes.get(key, ''), str):
                raise ValueError(f'{key} requires text')
        if not isinstance(changes.get('environment', {}).get('branch', ''), str):
            raise ValueError('environment branch requires text')
        actions = changes.get('allowed_actions', [])
        if not isinstance(actions, list):
            raise ValueError('allowed_actions must be a list')
        _check(*actions)
        patch = _json(changes)
        if len(patch.encode()) > 16384:
            raise ValueError('checkpoint exceeds 16 KiB of text')
        if turn_ref is not None and (not isinstance(turn_ref, str) or not re.fullmatch('[a-f0-9]{64}', turn_ref)):
            raise ValueError('expected an opaque turn reference')
        with self._db(write=True, turn_ref=turn_ref) as db:
            key = self.scope, task_id
            if _excluded(db, *key) or (turn_ref and db.execute('SELECT excluded(?)', (turn_ref,)).fetchone()[0]):
                self._last = None
                return dict(status='excluded')
            prior = db.execute('SELECT * FROM task_events WHERE scope=? AND event=?',
                               (self.scope, event_id)).fetchone()
            latest = _current(db, *key)
            revision = latest['revision'] if latest else 0
            if prior:
                if (prior['task'], prior['patch'], prior['base']) != (task_id, patch, expected_revision):
                    raise ValueError('event ID reused for a different update')
                return dict(status='duplicate', revision=revision, task=latest,
                            applied_revision=prior['revision'], conflicts=json.loads(prior['conflicts']))
            lock = _lease(db, *key)
            if lock and lock['owner'] != session:
                return dict(status='track', revision=revision, task=latest)
            if expected_revision > revision:
                raise ValueError('unknown base revision')
            conflicts = []
            if expected_revision != revision:
                base = db.execute('SELECT snapshot FROM task_events WHERE scope=? AND task=? AND revision=?',
                                  (*key, expected_revision)).fetchone()
                initial = json.loads(base[0]) if base else {}
                # Changing the task boundary can make otherwise independent
                # stale deltas unsafe, e.g. a result for a superseded build.
                boundaries = ('goal', 'scope', 'status', 'constraints', 'risk', 'authorization_source',
                              'allowed_actions', 'branch', 'environment', 'run')
                conflicts = [k for k, v in changes.items() if not base or
                             (initial.get(k) != latest.get(k) and latest.get(k) != v)]
                if base:
                    conflicts.extend(k for k in boundaries if k not in conflicts and (
                        initial.get(k) != latest.get(k) or k in changes and changes[k] != latest.get(k)))
            data = {k: v for k, v in (latest or {'status': 'active'}).items() if k in _FIELDS}
            data.update(changes)
            if not conflicts:
                # Keep branch binding independent of replaceable build metadata.
                branch = data.get('environment', {}).get('branch', data.get('branch', ''))
                previous = _environment(latest or {}).get('branch')
                if data.get('branch', branch) != branch or (previous and previous != branch):
                    raise ValueError('inconsistent branch')
                if branch:
                    data['branch'] = branch
            now = time.time()
            db.execute('INSERT INTO task_events VALUES (?,?,?,?,?,?,?,?,?,?)',
                       (*key, event_id, expected_revision, None if conflicts else revision + 1,
                        session, patch, None if conflicts else _json(data), _json(conflicts), now))
            if turn_ref:
                db.execute('INSERT INTO task_origins VALUES (?,?,?,?)', (*key, event_id, turn_ref))
            saved = _current(db, *key)
            if not conflicts and (not saved or saved['revision'] != revision + 1 or
                                  {k: v for k, v in saved.items() if k in _FIELDS} != json.loads(_json(data))):
                raise sqlite3.DatabaseError('checkpoint readback failed')
            if saved and self.path.name == 'tasks.sqlite3' and (self.path.parent / 'ledger.sqlite3').is_file():
                from .checkpoint_time import save
                scope = Scope(self.client, self.project)
                if self.path.parent == scope.directory(self.path.parent.parent.parent):
                    origins = db.execute('SELECT event,ref FROM task_origins WHERE scope=? AND task=?', key).fetchall()
                    # A rejected delta may add an origin, but cannot advance
                    # the last verified time of the winning checkpoint.
                    save(db, self.path.parent, scope, saved, origins)
            if conflicts:
                return dict(status='conflict', revision=revision, task=latest, conflicts=conflicts)
            if data['status'] != 'active':
                db.execute('DELETE FROM task_leases WHERE scope=? AND task=?', key)
            db.execute("UPDATE task_plans SET state='stale' WHERE scope=? AND task=? AND state='pending'", key)
            self._last = None
            return dict(status='saved' if expected_revision == revision else 'merged',
                        revision=revision + 1, task=saved)

    def history(self, task_id):
        """Return original event deltas with conflicting entries left unapplied."""
        with self._db() as db:
            if _excluded(db, self.scope, task_id):
                return []
            rows = db.execute('''SELECT event,base,revision,session,patch,conflicts,recorded
                FROM task_events WHERE scope=? AND task=? ORDER BY rowid''', (self.scope, task_id))
            return [dict(r, patch=json.loads(r['patch']), conflicts=json.loads(r['conflicts'])) for r in rows]

    def resume(self, query='', *, task_id=None, session='', environment=None, probe=None, activity_window=None,
               _timeout=3):
        """Read candidates or one checkpoint. A probe only observes an existing run.

        environment is a live mapping with branch/build/attempt/environment.
        Use branch='' for a public-only projection. Explicit task_id selects a
        historical checkpoint directly and reports environment changes.
        A host-selected activity_window filters current tasks by the presence
        of a committed checkpoint in the half-open interval [start, end).
        probe(run) must echo id/build/attempt, with status and a result reference.
        No status grants permission to execute. Transient failure can return a
        stale copy for the same task with the last successful read time.
        """
        out = dict(status='missing', task=None, candidates=[], execute=False)
        live = environment if environment is not None else {}
        if not isinstance(live, dict):
            raise ValueError('environment requires a mapping')
        if activity_window is not None and (task_id is not None or not isinstance(activity_window, tuple)
                or len(activity_window) != 2 or not all(type(v) in (int, float) and math.isfinite(v)
                                                        for v in activity_window)
                or activity_window[0] >= activity_window[1]):
            raise ValueError('expected a finite activity interval for task selection')
        lookup = hashlib.sha256(_json([task_id, query, session, live, activity_window]).encode()).digest()
        try:
            if not self.path.exists() and self._last is None:
                return out
            with self._db(timeout=_timeout) as db:
                if task_id is not None:
                    task = _current(db, self.scope, task_id)
                else:
                    rows = db.execute('''SELECT * FROM task_events WHERE scope=? AND rowid IN (
                        SELECT MAX(rowid) FROM task_events WHERE scope=? AND revision IS NOT NULL
                        GROUP BY task) ORDER BY task''', (self.scope, self.scope))
                    # Resolve a named ID first. A paused or out-of-branch task
                    # must not redirect the request to a similarly named sibling.
                    named = _named_question(query)
                    matches = _matching_tasks([_snapshot(r) for r in rows], query, named)
                    # A question about a named paused checkpoint may inspect it
                    # without resuming it. Keep branch, origin and window checks.
                    state = 'paused' if paused_checkpoint_question(query) else 'active'
                    tasks = [t for t in matches if t['status'] == state
                             and not _excluded(db, self.scope, t['task_id'])]
                    if 'branch' in live:
                        tasks = [t for t in tasks if t.get('branch', t.get('environment', {}).get('branch', ''))
                                 in ('', live['branch'])]
                    if activity_window is not None:
                        changed = {r[0] for r in db.execute('''SELECT DISTINCT task FROM task_events
                            WHERE scope=? AND revision IS NOT NULL AND recorded>=? AND recorded<?''',
                                                           (self.scope, *activity_window))}
                        tasks = [t for t in tasks if t['task_id'] in changed]
                    if len(tasks) > 1:
                        self._last = None
                        return dict(out, status='choose', candidates=[_summary(t) for t in tasks])
                    task = tasks[0] if tasks else None
                if task is None:
                    self._last = None
                    return out
                lock = _lease(db, self.scope, task['task_id'])
                refs = tuple(r[0] for r in db.execute('SELECT ref FROM task_origins WHERE scope=? AND task=?',
                                                       (self.scope, task['task_id'])))
        except (sqlite3.Error, OSError, json.JSONDecodeError):
            out.update(_degraded(), test='unknown', deployment='unknown')
            cached = self._last
            if cached and lookup == cached[0] and self._visible(cached[3]):
                out.update(task=json.loads(cached[1]), last_verified_at=cached[2])
                stamp = datetime.fromtimestamp(cached[2], timezone.utc).isoformat(timespec='seconds')
                out['notice'] += f'仅供参考的副本最后核验于 {stamp}。'
            return out
        self._last = lookup, _json(task), time.time(), refs
        previous = _environment(task)
        changed, unchecked = _environment_changes(previous, live)
        status = task['status']
        if status == 'active':
            if changed or unchecked:
                status = 'verify'
            elif lock:
                status = 'track'
                out['lease'] = dict(mine=lock['owner'] == session, expires=lock['expires'])
            else:
                status = _run_status(task.get('run'), probe) or 'ready'
        test = _proof(task.get('test'), live)
        deployment = _proof(task.get('deployment'), live, deployment=True)
        if changed or unchecked:
            reason = '任务环境已变更' if changed else '任务环境尚未核实'
            out.update(changed_fields=changed, unchecked_fields=unchecked, requires_verification=True,
                       notice=reason + '，请重新核验当前版本和已有结果。')
            if task.get('test'):
                test = 'recheck'
            if task.get('deployment') and (set(changed + unchecked) - {'attempt'}):
                deployment = 'recheck'
        if probe is not None and not self._visible(refs):
            self._last = None
            return dict(status='missing', task=None, candidates=[], execute=False)
        return dict(out, task=task, status=status, summary=_summary(task), environment_changed=bool(changed),
                    environment_unchecked=bool(unchecked), test=test, deployment=deployment)

    def claim(self, task_id, session, ttl=60, *, lease_id=None):
        """Acquire a time-limited lease. Renew with the current owner's token."""
        _check(task_id, session)
        if not math.isfinite(ttl) or not 0 < ttl <= 86400:
            raise ValueError('invalid lease lifetime')
        with self._db(write=True) as db:
            key = self.scope, task_id
            task = _current(db, *key)
            if not task or task['status'] != 'active':
                return dict(status='blocked')
            lock = _lease(db, *key)
            if lock and (session, lease_id) != (lock['owner'], lock['token']):
                return dict(status='track', expires=lock['expires'])
            if lease_id and not lock:
                return dict(status='expired')
            if _run_status(task.get('run'), None) and not lock:
                return dict(status='verify')
            token, expires = lease_id or uuid.uuid4().hex, time.time() + ttl
            db.execute('INSERT OR REPLACE INTO task_leases VALUES (?,?,?,?,?)',
                       (*key, session, token, expires))
            return dict(status='claimed', lease_id=token, expires=expires)

    def release(self, task_id, session, lease_id):
        with self._db(write=True) as db:
            return bool(db.execute('''DELETE FROM task_leases WHERE scope=? AND task=?
                AND owner=? AND token=?''', (self.scope, task_id, session, lease_id)).rowcount)

    def propose(self, task_id, action, *, session, turn, expected_revision, item='1'):
        """Register a host proposal for an exact action/target within the task scope.

        The turn is the host's current reply-to identifier, never inferred from
        quoted text. The next round supersedes pending questions in this session.
        """
        _check(task_id, action, session, turn, item)
        if type(expected_revision) is not int or not re.fullmatch('[1-9][0-9]*', item):
            raise ValueError('invalid proposal revision or item')
        with self._db(write=True) as db:
            task = _current(db, self.scope, task_id)
            if not task or task['status'] != 'active' or task['revision'] != expected_revision:
                return dict(status='stale')
            if action not in task.get('allowed_actions', []):
                return dict(status='blocked')
            if _uncertain(db, self.scope, task_id, action):
                return dict(status='verify')
            db.execute('''UPDATE task_plans SET state='stale' WHERE scope=? AND state='pending'
                AND ((session=? AND turn<>?) OR (task=? AND action=?))''',
                       (self.scope, session, turn, task_id, action))
            plan = db.execute('''INSERT INTO task_plans
                (scope,task,action,revision,session,turn,item,state) VALUES (?,?,?,?,?,?,?,'pending')''',
                              (self.scope, task_id, action, expected_revision, session, turn, item))
            return dict(status='pending', version=plan.lastrowid, revision=expected_revision)

    def confirm(self, task_id, action, *, session, turn, version, reply, source, origin=''):
        """Bind a fresh, host-attested user reply to exactly one pending item.

        source is a unique user event reference. Archive text and summaries are
        never attestations. Caller must verify the live reply-to turn at ingress.
        """
        _check(session, turn, source)
        if origin != 'live_user' or type(version) is not int:
            return dict(status='blocked')
        match = re.fullmatch(r'(?:开始|确认)(?:第([1-9][0-9]*)项)?[。！!]?', reply.strip())
        if not match:
            return dict(status='blocked')
        with self._db(write=True) as db:
            if db.execute('SELECT 1 FROM task_plans WHERE scope=? AND source=?',
                          (self.scope, source)).fetchone():
                return dict(status='duplicate')
            # Use the choices the user was shown. A concurrent checkpoint can
            # invalidate an item, but cannot turn an ambiguous reply into consent.
            rows = db.execute('''SELECT * FROM task_plans WHERE scope=? AND session=? AND turn=?''',
                              (self.scope, session, turn)).fetchall()
            choices = [r for r in rows if not match[1] or r['item'] == match[1]]
            if not any(r['state'] == 'pending' for r in choices):
                return dict(status='stale')
            if len(choices) != 1:
                return dict(status='choose')
            selected = choices[0]
            task = _current(db, self.scope, task_id)
            if (selected['state'] != 'pending' or not task or task['status'] != 'active' or selected['task'] != task_id
                    or selected['action'] != action or selected['version'] != version
                    or selected['revision'] != task['revision']):
                return dict(status='stale')
            if _uncertain(db, self.scope, task_id, action):
                return dict(status='verify')
            db.execute('''UPDATE task_plans SET state='superseded' WHERE scope=? AND task=?
                AND action=? AND state='approved' ''', (self.scope, task_id, action))
            db.execute("UPDATE task_plans SET state='approved',source=? WHERE version=?", (source, version))
            return dict(status='approved', version=version, revision=task['revision'])

    def end_turn(self, session, turn):
        """Expire unanswered proposals when the host moves past this question."""
        _check(session, turn)
        with self._db(write=True) as db:
            return db.execute('''UPDATE task_plans SET state='stale' WHERE scope=? AND session=?
                AND turn=? AND state='pending' ''', (self.scope, session, turn)).rowcount

    def revoke(self, task_id, action, *, source):
        """Retire the approval and any pending proposal, with no older fallback."""
        _check(task_id, action, source)
        with self._db(write=True) as db:
            count = db.execute('''UPDATE task_plans SET state='revoked',revoked_by=? WHERE scope=?
                AND task=? AND action=? AND state IN ('pending','approved')''',
                               (source, self.scope, task_id, action)).rowcount
            return dict(status='revoked', count=count)

    def _grant(self, db, task_id, action):
        row = db.execute('''SELECT * FROM task_plans WHERE scope=? AND task=? AND action=?
            AND state='approved' ''', (self.scope, task_id, action)).fetchone()
        task = _current(db, self.scope, task_id)
        if not row or not task or task['status'] != 'active' or row['revision'] != task['revision']:
            return None
        return row

    def authorization(self, task_id, action):
        """Report a valid unused approval, never presume consent from a proposal."""
        if not self.path.exists():
            return dict(status='blocked')
        with self._db() as db:
            grant = self._grant(db, task_id, action)
            if not grant:
                return dict(status='blocked')
            used = db.execute('SELECT 1 FROM task_receipts WHERE scope=? AND version=?',
                              (self.scope, grant['version'])).fetchone()
            return dict(status='used' if used else 'approved', version=grant['version'],
                        source=grant['source'], revision=grant['revision'])

    def receipt(self, operation_id):
        if not self.path.exists():
            return None
        with self._db() as db:
            row = db.execute('''SELECT operation,task,action,version,state AS status,evidence
                FROM task_receipts WHERE scope=? AND operation=?''', (self.scope, operation_id)).fetchone()
            return dict(row) if row and not _excluded(db, self.scope, row['task']) else None

    def reconcile(self, operation_id, evidence, *, outcome='succeeded'):
        """Resolve one interrupted call from independently verified terminal evidence.

        The default preserves success-only callers. A failed terminal result
        consumes the old operation and allows a separately authorized attempt.
        Neither outcome starts or retries an operation.
        """
        if outcome not in ('succeeded', 'failed'):
            raise ValueError('expected a terminal operation outcome')
        _check(operation_id, evidence)
        if not _known(evidence):
            return False
        with self._db(write=True) as db:
            row = db.execute('SELECT task FROM task_receipts WHERE scope=? AND operation=?',
                             (self.scope, operation_id)).fetchone()
            if not row or _excluded(db, self.scope, row['task']):
                return False
            return bool(db.execute('''UPDATE task_receipts SET state=?,evidence=?
                WHERE scope=? AND operation=? AND state='unknown' ''',
                                   (outcome, evidence, self.scope, operation_id)).rowcount)

    def bind_execution(self, operation_id, binding):
        """Persist one trusted run description before dispatch, without granting it.

        An identical descriptor survives lost submit replies. A changed
        descriptor for an operation or approval version is never substituted.
        Existing execute_once performs its own final grant and lease checks.
        """
        _check(operation_id)
        if not isinstance(binding, dict):
            raise ValueError('expected a complete execution description')
        snapshot = json.loads(_json(binding))
        if snapshot.get('operation_id') != operation_id:
            raise ValueError('execution operation mismatch')
        task_id, action = snapshot.get('task_id'), snapshot.get('action')
        _check(task_id, action)
        version, revision = snapshot.get('version'), snapshot.get('revision')
        if type(version) is not int or version <= 0 or type(revision) is not int or revision <= 0:
            raise ValueError('invalid execution version')
        payload = _json(snapshot)
        if len(payload.encode()) > 16384:
            raise ValueError('execution description exceeds 16 KiB')
        with self._db(write=True, create=False) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS task_execution_bindings (
                scope TEXT, operation TEXT, version INTEGER, binding TEXT NOT NULL,
                PRIMARY KEY(scope,operation), UNIQUE(scope,version))""")
            previous = db.execute('SELECT binding FROM task_execution_bindings WHERE scope=? AND operation=?',
                                  (self.scope, operation_id)).fetchone()
            if previous is not None:
                return previous[0] == payload and not _excluded(db, self.scope, task_id)
            if db.execute('SELECT 1 FROM task_execution_bindings WHERE scope=? AND version=?',
                          (self.scope, version)).fetchone():
                return False
            grant = self._grant(db, task_id, action)
            task = _current(db, self.scope, task_id)
            if (not grant or grant['version'] != version or grant['revision'] != revision or
                    not task or task['revision'] != revision or
                    not isinstance(snapshot.get('environment'),dict) or
                    any(_environment_changes(_environment(task),snapshot['environment'])) or
                    db.execute('SELECT 1 FROM task_receipts WHERE scope=? AND (operation=? OR version=?)',
                               (self.scope,operation_id,version)).fetchone()):
                return False
            lock = _lease(db,self.scope,task_id)
            if (lock and (lock['owner'],lock['token']) != (snapshot.get('session'),snapshot.get('lease_id'))
                    or not lock and snapshot.get('lease_id')):
                return False
            db.execute('INSERT INTO task_execution_bindings VALUES (?,?,?,?)',
                       (self.scope,operation_id,version,payload))
            return True

    def execution_binding(self, operation_id):
        """Read the durable run description. This never restores authorization."""
        _check(operation_id)
        if not self.path.is_file():
            return None
        with self._db() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_execution_bindings'").fetchone():
                return None
            row = db.execute('SELECT binding FROM task_execution_bindings WHERE scope=? AND operation=?',
                             (self.scope,operation_id)).fetchone()
            value = json.loads(row[0]) if row else None
            return value if value and not _excluded(db,self.scope,value['task_id']) else None

    def execute_once(self, task_id, action, *, version, operation_id, run, session='', lease_id='',
                     environment=None):
        """Consume one approval for one action. run(operation_id) returns a receipt ID.

        Reserve durably before dispatch. A crash or lost response leaves an
        unknown receipt that must be reconciled, never retried blindly. Keep
        the trusted callback short and non-reentrant. The final write transaction
        serializes dispatch with revocation, checkpoint updates and lease handoff.
        For asynchronous operations submit once, return None, and later call
        reconcile with the same stable operation ID and verified evidence.
        Pass current environment values for every stored branch/build constraint.
        """
        _check(task_id, action, operation_id)
        if type(version) is not int or not callable(run) or inspect.iscoroutinefunction(run):
            raise ValueError('invalid approval version or callback')
        key = self.scope, task_id

        def permitted(db):
            grant = self._grant(db, task_id, action)
            if not grant or grant['version'] != version:
                return False
            task = _current(db, *key)
            saved = _environment(task)
            if saved and (not isinstance(environment, dict) or any(_environment_changes(saved, environment))):
                return False
            if _run_status(task.get('run'), None):
                return False
            lock = _lease(db, *key)
            if lock:
                return (lock['owner'], lock['token']) == (session, lease_id)
            return not lease_id

        dispatched = False
        try:
            # A missing or inaccessible store is not a new, empty operation log.
            with self._db(write=True, create=False) as db:
                if _excluded(db, *key):
                    return dict(status='blocked', executed=False)
                row = db.execute('''SELECT * FROM task_receipts WHERE scope=? AND
                    (operation=? OR version=?)''', (self.scope, operation_id, version)).fetchone()
                if row:
                    if (row['task'], row['action'], row['version'], row['operation']) != (
                            task_id, action, version, operation_id):
                        return dict(status='blocked', executed=False)
                    return dict(status=row['state'], evidence=row['evidence'], executed=False)
                if _uncertain(db, *key, action) or not permitted(db):
                    return dict(status='blocked', executed=False)
                db.execute("INSERT INTO task_receipts VALUES (?,?,?,?,?,'unknown',NULL)",
                           (self.scope, operation_id, task_id, action, version))
            with self._db(write=True, create=False) as db:
                op = self.scope, operation_id
                row = db.execute('SELECT * FROM task_receipts WHERE scope=? AND operation=?', op).fetchone()
                if not row or (row['state'], row['task'], row['action'], row['version']) != (
                        'unknown', task_id, action, version):
                    return dict(status='blocked', executed=False)
                if not permitted(db):
                    db.execute("UPDATE task_receipts SET state='blocked' WHERE scope=? AND operation=?", op)
                    return dict(status='blocked', executed=False)
                try:
                    dispatched = True
                    evidence = run(operation_id)
                    if not _known(evidence):
                        return dict(status='unknown', executed=None)
                    _check(evidence)
                except Exception:
                    return dict(status='unknown', executed=None)
                db.execute("UPDATE task_receipts SET state='succeeded',evidence=? WHERE scope=? AND operation=?",
                           (evidence, *op))
                return dict(status='succeeded', evidence=evidence, executed=True)
        except (sqlite3.Error, OSError, json.JSONDecodeError):
            if dispatched:
                # The callback may have succeeded but its evidence did not commit.
                return dict(status='unknown', executed=None, requires_verification=True,
                            notice='执行回执未能核验，请核对原操作后再继续。')
            return dict(_degraded(), executed=False)

    def _experience_authority(self, db, *, write=False):
        scope = Scope(self.client, self.project)
        directory = scope.directory(self.path.parent.parent.parent)
        if self.path != directory / 'tasks.sqlite3':
            raise ValueError('expected the project task store')
        identity = _identity(scope, directory, True, tasks=True)
        project = directory / 'ledger.sqlite3'
        db.execute('ATTACH DATABASE ? AS project', (project.as_uri() + ('?mode=rw' if write else '?mode=ro'),))
        if [r[0] for r in db.execute('SELECT scope FROM project.identity')] != [encode(asdict(scope))]:
            raise ValueError('experience scope mismatch')
        if write:
            if any(db.execute('PRAGMA ' + name + '.journal_mode').fetchone()[0] != 'delete'
                   for name in ('main', 'project')):
                raise ValueError('attributed experience requires rollback journals')
            db.execute('''CREATE TABLE IF NOT EXISTS project.experience_sources(
                ref TEXT NOT NULL, experience INTEGER PRIMARY KEY, stamp TEXT NOT NULL,
                erased INTEGER NOT NULL DEFAULT 0 CHECK(erased IN (0,1)))''')
            db.execute('CREATE INDEX IF NOT EXISTS project.experience_refs ON experience_sources(ref)')
        return identity

    def record_experience(self, issue, *, component, version, direction, attempt, result,
                          verification='', evidence='', origin='suggestion', environment=None, invalid_when='',
                          turn_ref=None):
        """Save a technical observation, returning its ID or None for an excluded source.

        For a turn or a derived result, pass the privacy authority's opaque
        reference after registering its parents. Only independently supplied
        technical records may omit it. Old unlinked observations stay unlinked.
        """
        _check(issue, component, version, direction, attempt)
        if turn_ref is not None and (not isinstance(turn_ref, str) or not re.fullmatch('[a-f0-9]{64}', turn_ref)):
            raise ValueError('expected an opaque turn reference')
        if environment is not None and not isinstance(environment, dict):
            raise ValueError('environment requires a mapping')
        if result not in ('success', 'failure', 'unknown'):
            raise ValueError('invalid result')
        env = _json(environment or {})
        with self._db(write=True, turn_ref=turn_ref) as db:
            if turn_ref is not None:
                if db.execute('SELECT excluded(?)', (turn_ref,)).fetchone()[0]:
                    return None
                identity = self._experience_authority(db, write=True)
                prior = db.execute('SELECT ref,experience,stamp FROM project.experience_sources LIMIT 1').fetchone()
                if prior and _experience_stamp(identity, prior['ref'], prior['experience']) != prior['stamp']:
                    return None  # Never silently adopt a replacement store or privacy authority.
                if db.execute('SELECT 1 FROM project.experience_sources WHERE ref=? AND erased=1',
                              (turn_ref,)).fetchone():
                    return None
                if 'turn_ref' not in {r['name'] for r in db.execute('PRAGMA table_info(task_experiences)')}:
                    db.execute('ALTER TABLE task_experiences ADD COLUMN turn_ref TEXT')
                    db.execute('ALTER TABLE task_experiences ADD COLUMN stamp TEXT')
                    db.execute('ALTER TABLE task_experiences ADD COLUMN superseded INTEGER NOT NULL DEFAULT 0')
                if _experience_proof(origin, verification, evidence, result):
                    # Retraction of this retest must not reactivate an older fix.
                    db.execute('''UPDATE task_experiences SET superseded=1 WHERE scope=? AND issue=?
                        AND component=? AND version=? AND environment=? AND attempt=?''',
                               (self.scope, issue, component, version, env, attempt))
            key = db.execute('''INSERT INTO task_experiences
                (scope,issue,component,version,environment,direction,attempt,result,
                 verification,evidence,origin,invalid_when) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
                             (self.scope, issue, component, version, env, direction,
                              attempt, result, verification, evidence, origin, invalid_when)).lastrowid
            if turn_ref is not None:
                stamp = _experience_stamp(identity, turn_ref, key)
                db.execute('UPDATE task_experiences SET turn_ref=?,stamp=? WHERE id=?', (turn_ref, stamp, key))
                db.execute('INSERT INTO project.experience_sources(ref,experience,stamp) VALUES (?,?,?)',
                           (turn_ref, key, stamp))
            return key

    def experiences(self, issue, *, component='', version='', environment=None, limit=5,
                    valid_conditions=_HISTORICAL_EXPERIENCE):
        """Match the recorded scope and any invalidation conditions.

        Omitting valid_conditions preserves the historical view of recorded
        results. For current recommendations the trusted host supplies a tuple
        of (experience ID, exact condition text) pairs it checked and found
        inactive. Pass an empty tuple when no conditions have been checked.
        """
        if environment is not None and not isinstance(environment, dict):
            raise ValueError('environment requires a mapping')
        confirmed = {}
        historical = valid_conditions is _HISTORICAL_EXPERIENCE
        if not historical:
            if type(valid_conditions) is not tuple:
                raise ValueError('valid_conditions requires a tuple of ID and condition pairs')
            for pair in valid_conditions:
                if (type(pair) is not tuple or len(pair) != 2 or type(pair[0]) is not int
                        or not 0 < pair[0] <= 2**63 - 1 or pair[0] in confirmed
                        or not isinstance(pair[1], str) or not pair[1].strip()):
                    raise ValueError('expected unique experience IDs and nonempty condition text')
                confirmed[pair[0]] = pair[1]
        if not self.path.exists():
            return []
        env = _json(environment or {})
        known = _known(component) and _known(version) and all(_known(v) for v in (environment or {}).values())
        with self._db(experiences=True) as db:
            rows = db.execute('''SELECT * FROM task_experiences WHERE scope=? AND issue=?
                ORDER BY id DESC''', (self.scope, issue))
            found, seen = [], set()
            identity = None
            for r in rows:
                if 'turn_ref' in r.keys() and (r['turn_ref'] is not None or r['stamp'] is not None):
                    ref = r['turn_ref']
                    if not ref or db.execute('SELECT excluded(?)', (ref,)).fetchone()[0]:
                        continue
                    try:
                        if identity is None:
                            identity = self._experience_authority(db)
                        stamp = _experience_stamp(identity, ref, r['id'])
                        if stamp != r['stamp'] or not db.execute('''SELECT 1 FROM project.experience_sources
                                WHERE ref=? AND experience=? AND stamp=? AND erased=0''', (ref, r['id'], stamp)).fetchone():
                            continue
                    except (ValueError, OSError, sqlite3.Error):
                        continue  # A missing or replaced authority cannot establish permission.
                exact = known and (component, version, env) == (r['component'], r['version'], r['environment'])
                proof = _experience_proof(r['origin'], r['verification'], r['evidence'], r['result'])
                key = (r['component'], r['version'], r['environment'], r['attempt'])
                latest = key not in seen and ('superseded' not in r.keys() or r['superseded'] == 0)
                if proof:
                    seen.add(key)
                condition = r['invalid_when']
                # An unconfirmed condition cannot make an older judgment the
                # latest one. Resolve supersession before checking the condition.
                in_scope = exact and proof and latest
                condition_cleared = historical or not condition or confirmed.get(r['id']) == condition
                applicable = in_scope and condition_cleared and r['result'] == 'success'
                direction = r['direction'] if applicable else _diagnostic_direction(r)
                item = dict(id=r['id'], issue=issue, direction=direction, component=r['component'],
                            version=r['version'], applicable=applicable, execute=False, requires_authorization=True,
                            result=r['result'] if proof else 'unverified', evidence=r['evidence'] if proof else '')
                if in_scope and condition_cleared:
                    item.update(attempt=r['attempt'], verification=r['verification'], invalid_when=condition)
                    item['复测结果'] = '成功' if r['result'] == 'success' else '失败'
                if not proof and r['origin'] == 'assistant':
                    item['说明'] = '仅有助手自述，缺少测试记录或用户确认，结果待核验。'
                found.append(((exact and proof and latest, proof, r['id']), item))
        return [item for _, item in sorted(found, reverse=True)[:max(0, limit)]]
