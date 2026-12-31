"""Build bounded evidence projections. Never emit cached page text."""
import asyncio
import inspect
import json
import re
import sqlite3
import time
import unicodedata
from contextlib import AsyncExitStack, aclosing, closing
from dataclasses import asdict

from .ledger import Claim, encode, fingerprint
from .answers import diagnostic_lead, present
from .decision_intent import parse_request, select_request

LABELS = {'initiative': '立项', 'deployment': '部署', 'acceptance': '验收',
          'decision': '决定', 'configuration': '配置', 'code': '代码', 'risk': '风险',
          'version': '版本', 'build': '构建号'}
VERSION_FIELDS = frozenset(('version', '版本', '版本号'))
BUILD_FIELDS = frozenset(('build', '构建号', '发布构建号'))
RELEASE_FIELDS = VERSION_FIELDS | BUILD_FIELDS | {'deployment', 'acceptance', 'code'}
_TICKET = re.compile(r'(?<![a-z0-9])[a-z][a-z0-9]*-[0-9]+(?![a-z0-9])', re.I)
# Scan in reading order so that 预生产 is a single staging mention.
_ENVIRONMENT = re.compile(
    r'(?P<staging>预(?:发布|生产)(?:环境)?|\bstaging\b)|'
    r'(?P<production>(?:线上|生产(?!力))(?:环境)?|正式(?:环境|部署|客户端|版)|\bprod(?:uction)?\b)|'
    r'(?P<testing>测试(?:环境|服)|\b(?:testing|test|qa)\b)|'
    r'(?P<new>新的?环境)|(?P<old>[旧原]的?环境)', re.I)

ENVIRONMENT_LABELS = {'production': '生产环境', 'staging': '预发布环境', 'testing': '测试环境',
                      'new': '新环境', 'old': '旧环境'}


def _environment_mentions(text):
    # In "正式部署到新环境", 正式 modifies the action and the named target
    # takes precedence. An unqualified 正式部署 retains its production meaning.
    for match in _ENVIRONMENT.finditer(text):
        if match[0] == '正式部署':
            tail = re.match(r'\s*(?:了\s*)?(?:到|至|在)\s*', text[match.end():])
            if tail and _ENVIRONMENT.match(text, match.end() + tail.end()):
                continue
        yield match


def _environment(text):
    return {m.lastgroup for m in _environment_mentions(text)}


def _runtime_version(query):
    """Only a deployment receipt can establish a version running in an environment."""
    return bool((_environment(query) or re.search(r'上线|部署|运行|已投产|在跑|\b(?:running|deployed)\b', query, re.I))
                and re.search(r'版本|构建号|哪(?:一)?版|(?:正式|生产|线上)版|\b(?:version|build)\b', query, re.I))


# Strip only vocabulary that can belong to an unqualified release question.
# A component can come after the attribute as well as before it. Unrecognized
# qualifiers require a matching subject or an explicit alias, even in a suffix.
_RELEASE_WORDS = re.compile(
    r'请问|请查(?:询)?|请|告诉我|现在|目前|最新|当前|刚刚|刚|已|的|正式(?:环境)?|生产(?:环境)?|'
    r'预发布|测试环境|线上|运行|发布|这个项目|本项目|这次|版本号?|构建号?|部署|代码|验收|'
    r'是|为|多少|什么|哪一?个|哪一?版|吗|呢|(?:只|仅)(?:答|填|给出|输出|返回|写)|'
    r'\b(?:what|is|the|current|latest|version|build|only|return|output|production|deployed|running)\b|'
    r'[，,。？?！!：:\s]', re.I)

_ORDINAL = r'([0-9一二三四五六七八九十百零两]+)'
_ATTEMPT = re.compile(r'第\s*' + _ORDINAL + r'\s*(?:轮|次|回|遍)|'
                      r'(?:重试轮次|重试|轮次|尝试号|尝试|attempt)\s*[:=#]?\s*' + _ORDINAL, re.I)
_BUILD = re.compile(r'(?<![a-z0-9_.-])(?=[a-z0-9_.-]*[0-9])[a-z0-9][a-z0-9_.-]*(?![a-z0-9_.-])', re.I)
_BUILD_LABEL = re.compile(r'(?:构建(?:号|编号)?|build|版本号?)\s*[:=#]?\s*([a-z0-9][a-z0-9_.-]*)', re.I)
_VERDICT = re.compile(r'(?:只|仅)(?:答|写|填|给出|返回|输出)(?:验收|测试)?(?:结果|结论)[。！!？?\s]*$')
_MISSING_FORMAT = re.compile(r'[，,。；;\s]*(?:若|如|如果)?(?:缺少(?:充分)?(?:依据|证据)|(?:依据|证据|资料)不足)'
                             r'时?[，,\s]*(?:只|仅)(?:填|答|输出|写|返回|给出)[“‘「"\s]*待核验[”’」"。！!\s]*$')
TEST_RECEIPT_MISSING = '缺少相符的测试回执，请核对组件、环境、构建和重试轮次，勿凭旧记录执行。'
DEPLOYMENT_MISSING = '缺少相符的运行回执，请核对组件、环境、构建和部署轮次，部署状态待核验。'


def _deployment_query(query):
    return bool(_runtime_version(query) or re.search(r'部署|上线|投产|运行回执|在跑', query))


def _environment_summary(query):
    """Explicit multi-environment or registration-to-deployment review, never a scalar lookup."""
    if (_short(query) or not _deployment_query(query) or _asks_test(query)
            or re.search(r'当时|昨天|上周|历史|以前|变更前|\d+月|授权|许可|发布指令', query)):
        return ()
    matches = tuple(dict.fromkeys(m.lastgroup for m in _environment_mentions(query)))
    if len(matches) < 2 and not (matches and '立项' in query and '代码' in query):
        return ()
    return matches


_JOIN = re.compile(r'[、，,；;。！？?!/]|以及|和|与|及')
_QUESTION_PREFIX = re.compile(r'^(?:请问|请|帮我|麻烦|查询|查|核对|确认|检查|对比|比较|分别|\s)+')
_PAIR_DELIMITER = re.compile(r'^\s*(?:[、，,；;]|以及|和|与|及)\s*')
_PAIR_SCOPE = re.compile(r'([\w.-]+?)\s*(?:位于|在|于|的)')
_REQUEST = re.compile(r'^(?:(?:是否|也|都|还|已经?|尚未|未|有无|有没有|能否|能证明|可以证明|'
                      r'最近|当前|现在|各自|各|分别|里|中|的|也在|首[次轮回遍]|第' + _ORDINAL + r'[次轮回遍])\s*)*'
                      r'(?:立项|代码|有(?:运行|部署)回执|运行|部署|上线|投产|在跑|缺|回执|'
                      r'版本|构建|结果|状态|是|成功|失败|[吗呢])')
_MODIFIER = re.compile(r'^(?:[到至在]|能证明|能否|能不能|是否|有无|也|已经?|又|仍然?|尚未|未|不|没(?:有)?|'
                       r'正在|当前|现在|仅|只|部署[到至在]|上线[到至在])+$')


def _review_components(query):
    """Bind explicit components before looking at the available evidence.

    'A 在预发布、B 在生产' identifies two pairs. 'A 和 B 在预发布和生产'
    doesn't, even if only one of the components has any records.
    """
    if not _environment_summary(query):
        return (), False
    names, pairs = set(), []
    environments = list(_environment_mentions(query))
    end = 0
    for index, env in enumerate(environments):
        before = query[end:env.start()]
        end = env.end()
        # For a definite pair, every component must be directly attached to
        # its environment and no text from an earlier slot may be reused.
        lead = before
        if index:
            delimiter = _PAIR_DELIMITER.match(before)
            lead = before[delimiter.end():] if delimiter else ''
        if ((scope := _PAIR_SCOPE.fullmatch(_QUESTION_PREFIX.sub('', lead.strip())))
                and not _JOIN.search(scope[1]) and not _MODIFIER.fullmatch(scope[1])):
            pairs.append((scope[1], env.lastgroup))
        fragments = _JOIN.split(before)
        for part_index, fragment in enumerate(fragments):
            part = _QUESTION_PREFIX.sub('', fragment.strip())
            if not part:
                continue
            scope = _PAIR_SCOPE.fullmatch(part)
            if _REQUEST.match(part) and not (scope and part_index == len(fragments) - 1):
                continue
            name = scope[1] if scope else part.removesuffix('分别在')
            if name not in ('在', '于', '的', '以及') and not _MODIFIER.fullmatch(name):
                names.add(name)
    rest = query[end:]
    tail = rest.lstrip('，,；;。 ')
    if not _REQUEST.match(tail) and (rest.startswith(('的', '中', '里')) or
                                     re.match(r'[^。？！?!，,；;]+?(?:部署|运行|上线)', tail)):
        # An environment-first clause can specify another component. Treat
        # the comparison as unresolved since this form doesn't bind both pairs.
        names.add(tail.split('，')[0])
    if len(names) < 2:
        return (), False
    # Never distribute an unbound build, attempt or registration across
    # components. These require a narrower question before injecting facts.
    if ({name for name, _ in pairs} != names or len(pairs) != len(environments) or not _REQUEST.match(tail)
            or re.search(r'立项|代码|首[次轮回遍]', query) or _ATTEMPT.search(query) or _BUILD.search(query)):
        return (), True
    return tuple(dict.fromkeys(pairs)), False


def _component_pairs(query):
    return _review_components(query)[0]


def _ambiguous_components(query):
    return _review_components(query)[1]


def _deployment_field(query):
    if not _deployment_query(query):
        return False
    request = _MISSING_FORMAT.sub('', query)
    return bool(re.search(r'(?:只|仅)(?:填|答|输出|写|返回|给出)[^。，,？！?!]{0,18}?(?:结果|结论|状态)[。！!？?\s]*$', request)
                and not re.search('测试结果|验收|来源|证据|理由|原因|权限|依据|下一步|修订', request))


def _deployment_only(query):
    """A deployment outcome cannot be sourced from a plan or a build artifact."""
    return (_deployment_query(query) and not _test_only(query)
            and not re.search('代码|验收|测试结果|测试和|发布结果|部署(?:路径|目录|手册|命令|备注|任务|计划)', query)
            and bool(_runtime_version(query) or re.search('部署|上线|投产|运行回执', query)))


def _attempt_number(number):
    digits = '零一二三四五六七八九'
    number = number.replace('两', '二')
    if number in digits and len(number) == 1:
        return str(digits.index(number))
    tens = re.fullmatch(r'([一二三四五六七八九]?)十([一二三四五六七八九]?)', number)
    if tens:
        return str(10 * digits.index(tens[1] or '一') + digits.index(tens[2] or '零'))
    return number


def _test_only(query):
    # A test for a named environment is not a request to prove deployment.
    return _asks_test(query) and not re.search('在跑|部署|运行|上线|投产|代码|下一步', query)


def _verdict_only(query):
    return bool(_VERDICT.search(_MISSING_FORMAT.sub('', query)) and _test_only(query))


def _matches_receipt(query, subject, build, attempt, environment='', *, deployment=False):
    """Explicit qualifiers on a test or deployment must agree with one receipt."""
    if wanted := _environment(query):
        if deployment or environment or _test_only(query):
            review = _environment_summary(query) if deployment else ()
            if deployment and (review or wanted & {'old', 'new'}):
                actual = _ENVIRONMENT.fullmatch(environment)
                if not actual or actual.lastgroup not in wanted:
                    return False
                if review:
                    pairs, ambiguous = _review_components(query)
                    if ambiguous or pairs and (subject, actual.lastgroup) not in pairs:
                        return False
                elif len(wanted) != 1:
                    return False
            elif len(wanted) != 1 or wanted != _environment(environment):
                return False
    text = unicodedata.normalize('NFKC', query).casefold()
    subject = unicodedata.normalize('NFKC', subject).casefold()
    text = re.sub(r'(?<![a-z0-9])' + re.escape(subject) + r'(?![a-z0-9])', ' ', text)
    text = re.sub(r'首(?:次|轮|回|遍)', '第1次', text)
    attempts = {_attempt_number(a or b) for a, b in _ATTEMPT.findall(text)}
    rest = _ATTEMPT.sub(' ', text)
    builds = {value.rstrip('.') for value in _BUILD_LABEL.findall(rest)}
    builds.update(value.rstrip('.') for value in _BUILD.findall(_BUILD_LABEL.sub(' ', rest)))
    return (not builds or builds == {unicodedata.normalize('NFKC', build).casefold()}) and (
        not attempts or attempts == {_attempt_number(unicodedata.normalize('NFKC', attempt))})


def _asks_test(query):
    return bool(re.search(r'验收(?!范围)|测试(?:结果|结论|通过|失败|过了|是否|如何|了吗)|'
                          r'(?:通过|执行|进行)(?:了)?测试|第\s*[0-9一二三四五六七八九十]+\s*(?:轮|次).*?通过|'
                          r'(?:build|构建|版本).*?通过|\b(?:acceptance|test result)\b', query, re.I))


def _eligible(query, claim):
    mentioned = {s.casefold() for s in _TICKET.findall(query)}
    subject = {s.casefold() for s in _TICKET.findall(claim.subject)}
    if mentioned and subject and mentioned.isdisjoint(subject):
        return False
    if _deployment_only(query) and claim.attribute == 'decision':
        return False
    if claim.attribute == 'acceptance' and not _matches_receipt(
            query, claim.subject, claim.build, claim.attempt, claim.environment):
        return False
    if claim.attribute == 'deployment' and _deployment_query(query) and not _matches_receipt(
            query, claim.subject, claim.build, claim.attempt, claim.environment, deployment=True):
        return False
    if claim.attribute in VERSION_FIELDS | BUILD_FIELDS and _runtime_version(query):
        # Keep generic package numbers out of the injection as well as the
        # checked answer. Even a tagged package is not a runtime receipt.
        return False
    if claim.environment and (targets := _environment(query)):
        if _environment(claim.environment) & targets or claim.environment.casefold() in targets:
            return True
        # Production and test receipts are not interchangeable. A bare test
        # label in a feature name must not authorize a production answer.
        return False
    return True


def _score(query, claim, answer):
    if not query:
        return 1
    review = _environment_summary(query)
    if review:
        pairs, ambiguous = _review_components(query)
        if ambiguous:
            return 0
        if pairs:
            # _matches_receipt has already checked the exact environment.
            return int(claim.attribute == 'deployment' and any(claim.subject == n for n, _ in pairs))
    q = query.casefold()
    words = list(dict.fromkeys([claim.subject, claim.attribute, LABELS.get(claim.attribute),
                                 *answer.get('aliases', [])]))
    best = 0
    subject_hit = False
    names = {claim.subject, *answer.get('aliases', [])}
    for word in filter(None, words):
        term = word.casefold()
        if term in q:
            if (word in names and (claim.attribute in ('deployment', 'acceptance') or
                                  claim.attribute in ('initiative', 'code') and review)
                    and re.search(r'[\u4e00-\u9fff]', term)
                    and not _component_mentioned(q, term)):
                continue
            if re.search(r'[a-z0-9]', term) and not re.search(
                    r'(?<![a-z0-9])' + re.escape(term) + r'(?![a-z0-9])', q):
                continue
            if (word in names and claim.attribute in RELEASE_FIELDS and re.search(
                    re.escape(term) + r'(?:服务|模块|引擎|插件|客户端|组件|控制台|面板|工具|接口|项目)(?!器)', q)
                    and not any(n.casefold().startswith(term) and len(n) > len(term) and n.casefold() in q
                                for n in names)):
                continue
            best += 10 + len(term)
            subject_hit |= word in names
        elif len(q) >= 2 and q in term and not any(c.isdigit() for c in q):
            best = max(best, 5)
    if review and not subject_hit:
        return 0
    if claim.attribute in RELEASE_FIELDS:
        if not subject_hit and _RELEASE_WORDS.sub('', q):
            return 0
        if not best and claim.attribute == 'deployment' and _runtime_version(query):
            best += 20
    return best


def _component_mentioned(query, name):
    # A contained component name is not a match. Accept a phrase boundary or
    # a known request prefix, never an arbitrary modifier of the target noun.
    prefix = (r'(?:请|帮我|麻烦|问|看|查|查询|核对|确认|据|根据|关于|检查|的是|指|把|我|'
              r'在|从|中|下|的|提取|当前|目前|现在|最新|正式|线上|生产|预发布|环境|组件|模块|服务名|项目|是|和|与){0,10}')
    for match in re.finditer(re.escape(name), query):
        lead = re.search(r'[\u4e00-\u9fff]+$', query[:match.start()])
        if lead and not re.fullmatch(prefix, lead[0]):
            continue
        if re.match(r'(?:端|平台|中心|网关|系统|后台|前端|后端|详情页|适配器|代理|节点|管理器|扩展)', query[match.end():]):
            continue
        return True
    return False


def _matches_scope(query, claim):
    if claim.attribute == 'deployment':
        if _environment_summary(query):
            return 0
        # A numeric build must never boost an unrelated attempt number.
        return int(bool(claim.environment) and claim.environment.casefold() in query.casefold())
    if claim.attribute == 'acceptance':
        # Numeric labels in a build must not silently select a retry number.
        # Explicit qualifiers have already been checked in _matches_receipt.
        return 0
    return sum(1 for value in (claim.environment, claim.build, claim.attempt)
               if value and re.search(r'(?<![a-z0-9])' + re.escape(value.casefold()) + r'(?![a-z0-9])',
                                      query.casefold()))


def _decision_mention(query, name):
    """Match a complete name, excluding larger identifiers and modified nouns."""
    if not name or name != name.strip():
        return False
    for match in re.finditer(re.escape(name), query, re.I):
        before, after = query[:match.start()], query[match.end():]
        if ((re.match(r'[a-z0-9]', name, re.I) and re.search(r'[a-z0-9_.-]$', before, re.I)) or
                (re.search(r'[a-z0-9]$', name, re.I) and re.match(r'[a-z0-9_.-]', after, re.I))):
            continue
        if (re.search(r'[\u4e00-\u9fff]$', before) and not re.search(
                r'(?:的|请问|查询|查看|核对|确认|关于|现在|当前|目前|现行|今天|与|和|按|跟|为|查|是)$', before)):
            continue
        if (re.match(r'[\u4e00-\u9fff]', after) and not re.match(
                r'的|现在|目前|当前|现行|今天|最终|该|应|要|改走|走|用|选|采用|改用|定为|是|怎么|如何|哪|'
                r'方案|决定|配套|依赖|关联|搭配|(?:牌|图|示意图)[，,]', after)):
            continue
        return True
    return False


_CHOICE_TOPIC = re.compile('路线|线路|动线|通道|路径|引导|走哪|哪一?条|配套|搭配|关联|依赖')


def _decision_projection(ledger, db, now, query, items, selected, diagnostics):
    """Bind one verified alias or edge and flag unseen competing decisions."""
    relation = re.search('配套|依赖|关联|搭配', query)
    single = _short(query) and _CHOICE_TOPIC.search(query)
    if not query or not any(r.get('kind') == 'decision' and (single or r['aliases'] or relation and r['links'])
                            for r in selected.values()):
        return
    matches, revisions = {}, {}
    for key, (_, claim, item) in items.items():
        if claim.attribute != 'decision':
            continue
        # Unchecked pointers can disqualify an ambiguous name, never supply
        # an alias, link, value or evidence to the answer.
        current = ledger._for_delivery(db, claim, now, now, now)
        revisions[key] = current.get('revision')
        names = {claim.subject, *current.get('aliases', ()), *item.get('aliases', ())}
        hits = {name.casefold() for name in names if name.casefold() in query.casefold()
                and _decision_mention(query, name)}
        if hits:
            matches[key] = hits
    if single and len(matches) > 1 and matches.keys() - selected.keys():
        return True
    if len(set().union(*matches.values())) != sum(map(len, matches.values())):
        return
    if not matches or len(matches) > (2 if relation else 1) or _environment(query):
        return

    def ready(key):
        if key not in selected:
            return False
        _, claim, row = items[key]
        return (claim.attribute == 'decision' and not (claim.environment or claim.build or claim.attempt)
                and row.get('kind') == 'decision' and row['status'] == 'verified' and row['evidence']
                and not any(ref in diagnostics for ref in row['evidence'])
                and row['revision'] == revisions[key])

    metadata = {}
    for key, hits in matches.items():
        if not ready(key):
            return
        _, claim, item = items[key]
        if claim.subject.casefold() not in hits:
            aliases = {a for a in item['aliases'] if a.casefold() in hits}
            if len(aliases) != 1:
                return
            metadata[key] = {'匹配别名': list(aliases)}
    if relation:
        # Both endpoints may be named. Only one direction may account for
        # the full query, even if an omitted second link would fit the budget.
        edges = [(key, dest) for key in matches for dest in selected[key]['links']
                 if len(selected[key]['links']) == 1 and dest != key and matches.keys() <= {key, dest}]
        if len(edges) != 1:
            return
        key, dest = edges[0]
        if not ready(dest):
            return
        _, target, evidence = items[dest]
        source = items[key][1]
        if target.branch != source.branch or target.subject == source.subject:
            return
        metadata.setdefault(key, {})['直接关联'] = dict(对象=target.label(), 修订=evidence['authority'],
                                                  依据=evidence['evidence'])
    for key, fields in metadata.items():
        selected[key] = dict(selected[key], decision_projection=fields)


def search(ledger, query='', *, branch='', limit=5, kinds=None, timeout=False, _checked=None,
           at=None, known=None, _related=None, _diagnostics=None):
    if timeout:
        return dict(status='timeout', results=[], evidence=[])
    from .ledger import instant
    if not isinstance(query, str) or type(limit) is not int or limit < 1:
        raise ValueError('invalid query or result limit')
    with ledger.connect() as db:
        now = ledger.clock()
        when = now if at is None else instant(at)
        as_known = now if known is None else instant(known)
        rev = ledger._revision(db)
        items = {}
        review = _environment_summary(query)
        pairs, ambiguous = _review_components(query) if review else ((), False)
        for key, in db.execute('''SELECT claim FROM events WHERE NOT blocked(json_extract(payload,'$.turn_ref'))
                UNION SELECT claim FROM bindings b WHERE NOT EXISTS
                (SELECT 1 FROM events e WHERE e.claim=b.claim)'''):
            claim = Claim(**json.loads(key))
            if ambiguous or pairs and claim.attribute != 'deployment':
                continue
            if review and (claim.attribute not in ('initiative', 'code', 'deployment') or
                           claim.attribute == 'initiative' and '立项' not in query or
                           claim.attribute == 'code' and '代码' not in query):
                continue
            if (claim.branch and claim.branch != branch) or not _eligible(query, claim):
                continue
            # Filter unsupported sources before ranking, including their aliases,
            # links and reasons. Independent evidence remains usable.
            answer = ledger._for_delivery(db, claim, when, as_known, now, checked=_checked or {})
            if kinds is not None and answer.get('kind') not in kinds:
                continue
            items[key] = (_score(query, claim, answer), claim, answer)
        # An elliptical follow-up can use the latest amendments in this bank.
        # An unrelated question must not be treated as an implicit match.
        if not any(score for score, _, _ in items.values()) and re.fullmatch(
                r'(?:那|所以|那么)?(?:现在|当前|目前|最新|后来|更正后)(?:的)?(?:是|用)?'
                r'(?:多少|什么|哪个|哪一版|哪个版本|怎样|呢)?[？?。!！]*', query.strip()):
            items = {key: (int(a.get('action') in ('correct', 'change') or a['status'] == 'withdrawn'), c, a)
                     for key, (_, c, a) in items.items()}
        # A semantic match can express the same symptom without repeating
        # its name. It remains a diagnostic lead, never an instruction.
        if _related and not any(score for score, _, _ in items.values()) and not _TICKET.search(query):
            for key, (_, claim, answer) in items.items():
                if answer.get('kind') != 'experience' or answer['status'] != 'verified':
                    continue
                for rank, source in enumerate(_related):
                    if source in answer['evidence']:
                        items[key] = (len(_related) - rank, claim, {**answer, 'related': True})
                        break
        ranked = sorted(items.values(), key=lambda x: (x[0] > 0, _matches_scope(query, x[1]), x[0],
                        x[2].get('action') == 'correct',
                        x[1].attribute == 'risk', x[2].get('revision', 0)), reverse=True)
        selected = {}
        scoped = {}
        for score, claim, _ in ranked:
            if score:
                scoped.setdefault((claim.subject, claim.attribute), _matches_scope(query, claim))
        for score, claim, item in ranked:
            if not score or _matches_scope(query, claim) < scoped[claim.subject, claim.attribute]:
                continue
            selected[claim.key] = item
            for link in item.get('links', []):
                if link in items and (not review or items[link][0]):
                    selected[link] = items[link][2]
        projection = None
        if at is None and known is None and _short(query) and not _environment(query):
            request = parse_request(_MISSING_FORMAT.sub('', query))
            if request:
                projection = select_request(request, items, lambda c: ledger._for_delivery(db, c, now, now, now),
                                            _diagnostics or {})
                selected = projection
        # A result limit or byte cap must never make an ambiguous version or
        # acceptance look unique. Resolve ambiguity before either truncation.
        attributes = [r['claim']['attribute'] for r in selected.values()]
        groups = []
        if _deployment_query(query):
            groups.append({'deployment'})
        elif re.search(r'版本|哪一?版|\bversion\b', query, re.I):
            groups.append({'code'} if '代码' in query else VERSION_FIELDS)
        elif re.search(r'构建号|\bbuild\b', query, re.I):
            groups.append(BUILD_FIELDS)
        if _asks_test(query) or '测试和' in query:
            groups.append({'acceptance'})
        if projection is not None or _short(query) and _CHOICE_TOPIC.search(query):
            groups.append({'decision'})
        ambiguous = any(sum(attr in g for attr in attributes) > 1 for g in groups)
        if review:
            # Do not present a truncated view as a complete environment comparison.
            ambiguous = True
        limited = len(selected) > limit
        if at is None and known is None and not limited and projection is None:
            if _decision_projection(ledger, db, now, query, items, selected, _diagnostics or {}):
                ambiguous = limited = True
        results = [] if limited and projection is not None else list(selected.values())[:limit]
        evidence = list(dict.fromkeys(s for r in results for s in r['evidence']))
        return dict(status='ok' if results else 'empty', results=results, evidence=evidence,
                    ambiguous=ambiguous, limited=limited,
                    revision=rev, cache_key=fingerprint([asdict(ledger.scope), branch, query, rev, at, known, results]))


def _state(ledger, *, deadlines=None, pending_holds=()):
    # Time boundaries may change eligibility without any write.
    with ledger.connect() as db:
        now = ledger.clock()
        row = db.execute('''SELECT max(rev),max(CASE WHEN effective<=? THEN effective END),
          max(CASE WHEN recorded<=? THEN recorded END),
          max(CASE WHEN json_extract(payload,'$.until')<=? THEN json_extract(payload,'$.until') END)
          FROM events''', (now, now, now)).fetchone()
        if deadlines is not None:
            future = db.execute('''SELECT min(CASE WHEN effective>? THEN effective END),
              min(CASE WHEN recorded>? THEN recorded END),
              min(CASE WHEN json_extract(payload,'$.until')>? THEN json_extract(payload,'$.until') END)
              FROM events''', (now, now, now)).fetchone()
            deadlines.append((ledger.clock, now, min((t for t in future if t is not None), default=None)))
        stamps = [tuple(r) for r in db.execute('SELECT source FROM source_holds ORDER BY source')]
        if pending_holds:
            # Predict only additions. Every other part of this snapshot must
            # still match after failed originals have been quarantined.
            stamps = sorted(set(stamps).union((source,) for source in pending_holds))
        # Two copies can share the head, last event and clock, yet differ on
        # the fact being read. Recheck the whole ordered history, including
        # assigned times, event identities and redactions that keep the same ID.
        stamps.append(fingerprint([tuple(r) for r in db.execute(
            'SELECT rev,id,request,effective,recorded,json_extract(payload,\'$.until\') FROM events ORDER BY rev')]))
        stamps.append([r[0] for r in db.execute('SELECT DISTINCT claim FROM bindings ORDER BY claim')])
        from .checkpoint_time import receipts
        health = [tuple(r) for r in receipts(db)]
        if health:
            stamps.append(fingerprint(health))
    for path in (ledger.directory / 'tasks.sqlite3', ledger.directory.parent / 'privacy.sqlite3'):
        for filename in (path, path.with_name(path.name + '-wal')):
            if filename.exists():
                stat = filename.stat()
                # A first read-only connection may materialize an empty WAL.
                # No frame has been written and the checkpoint is unchanged.
                if filename != path and stat.st_size == 0:
                    continue
                stamps.append([filename.name, stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size])
    tasks = ledger.directory / 'tasks.sqlite3'
    if tasks.is_file():
        try:
            with closing(sqlite3.connect(tasks.as_uri() + '?mode=ro', uri=True, timeout=.2)) as db:
                wall = time.time()
                leases = db.execute('SELECT task,expires FROM task_leases WHERE expires>? ORDER BY task',
                                    (wall,)).fetchall()
                stamps.extend(leases)
                if deadlines is not None:
                    deadlines.append((time.time, wall, min((t for _, t in leases), default=None)))
        except sqlite3.Error:
            if deadlines is not None:
                raise
            stamps.append('checkpoints_unavailable')
    return int(fingerprint([asdict(ledger.scope), list(row), stamps])[:13], 16)


def _short(query):
    if re.search(r'(?:只|仅)(?:填|答|输出|写|返回|给出|回(?:答)?(?:路线|线路|通道|线)名)|only (?:return|output)', query, re.I):
        return True
    if re.search(r'(?:只|仅)(?:回|要|给|列)', query):
        from .tasks import checkpoint_column
        column = checkpoint_column(query)
        return bool(column and column[1])
    return False


_TASK_FIELDS = {
    'task_id': '任务号|任务编号|任务标识', 'phase': '阶段', 'progress': '进度|完成项',
    'goal': '目标', 'next_step': '下一步|先做什么', 'scope': '范围', 'constraints': '限制|约束',
    'evidence': '(凭据|证据|依据|来源)(编号|标识|号)', 'revision': '修订号|修订编号',
}
_AUTH_REF = r'(?:授权|批准|审批|许可)(?:的)?(?:凭据|证据|依据|来源)(?:编号|标识|号)?'
_AUTH_STATUS = r'(?:授权|批准|审批|许可)状态'
_OUTPUT_FIELD = re.compile(r'(?:只|仅)(?:填|答|输出|写|返回|给出)\s*(?:检查点的|原始)?'
                           r'(?P<field>[^，,。！？?!\s]{1,16}?)(?:栏原文|原文)?[。！!？?\s]*$')


def _requested_field(query):
    query = _MISSING_FORMAT.sub('', query)
    if _short(query):
        from .tasks import checkpoint_column
        if column := checkpoint_column(query):
            return column[1] or None
        # The result field may refer to the source of a different field, as
        # in a request for the evidence ID of an earlier progress update.
        output = _OUTPUT_FIELD.search(query)
        if output:
            name = output['field']
            if re.fullmatch(_AUTH_REF, name):
                return 'authorization_source'
            if re.fullmatch(_AUTH_STATUS, name):
                return 'authorization_status'
            if name in ('批准人', '审批人', '授权人', '许可人'):
                return 'authorizer'
            if name in ('理由', '原因', '变更理由', '改动理由'):
                return 'reason'
            for field, pattern in _TASK_FIELDS.items():
                if re.fullmatch(pattern, name):
                    if field == 'evidence' and re.search('授权|批准|审批|许可', query[:output.start()]):
                        return 'authorization_source'
                    return field
        if re.search(_AUTH_REF, query):
            return 'authorization_source'
        if re.search(_AUTH_STATUS, query):
            return 'authorization_status'
        fields = [k for k, pattern in _TASK_FIELDS.items() if re.search(pattern, query)]
        if len(fields) == 1:
            return fields[0]
    return None


def _extras(ledger, query, branch, *, _include_tasks=True):
    from .tasks import TaskStore, _named_question, _selector, checkpoint_column, requested_task_id
    selector = _MISSING_FORMAT.sub('', query)
    column = checkpoint_column(selector)
    resume = re.search('继续|接着做|进度|阶段|检查点|下一步|恢复|正在做什么|现在在做什么|在忙什么|按原限制做|resume|continue', query, re.I)
    if _include_tasks and (not query or resume or '任务' in query or column):
        from .checkpoint_time import notice
        task_store = TaskStore(ledger.directory / 'tasks.sqlite3', ledger.scope.client, ledger.scope.project)
        # A progress request should have enough time left for a separate,
        # read-only check of the project receipt before the bridge deadline.
        wait = .3 if resume else 3
        field = _requested_field(query)
        if field in ('authorization_source', 'authorization_status', 'authorizer') and requested_task_id(selector) is None:
            # Preserve every identifier in the task selector. Only a known
            # formatting suffix may be removed from the lookup.
            selector = re.sub(r'[，,。\s]*(?:只|仅)(?:填|答|输出|写|返回|给出)(?:' + _AUTH_REF + '|' +
                              _AUTH_STATUS + r')[。！!？?\s]*$', '', selector)
        result = task_store.resume(selector, environment={'branch': branch or ''}, _timeout=wait)
        fields = ('task_id', 'title', 'phase', 'goal', 'scope', 'progress', 'next_step', 'constraints', 'evidence', 'revision',
                  'risk', 'authorization_source')
        if field and field != 'authorization_source':
            fields = tuple(k for k in fields if k != 'authorization_source')
        if (column and column[0]) or field in ('authorization_source', 'authorization_status', 'authorizer'):
            # Preserve identity, attribution and safety constraints for the
            # delivery check without exposing other work or its approvals.
            fields = ('task_id', 'title', 'goal', 'scope', 'constraints', 'risk', 'evidence', 'revision', field)
        if result['status'] == 'choose':
            # A requested field cannot expose each sibling's checkpoint or
            # approvals while the user is still choosing a task.
            fields = ('task_id', 'title')
        tasks = [result['summary']] if result.get('summary') else result['candidates']
        # A shortened task summary is fine for context but not for a verbatim
        # field. Use the full field from this same authenticated snapshot.
        if field and result.get('summary') and result.get('task') and (
                isinstance(result['task'].get(field), str) and field in result['summary']):
            tasks = [{**result['summary'], field: result['task'][field]}]
        safe = []
        if task_store.path.is_file():
            try:
                with task_store._db(timeout=wait) as db, ledger.connect() as facts:
                    blocked = {row['task'] for row in db.execute('SELECT task,ref FROM task_origins WHERE scope=?',
                                                                 (task_store.scope,))
                               if facts.execute('SELECT blocked(?)', (row['ref'],)).fetchone()[0]}
                safe = [task for task in tasks if task['task_id'] not in blocked]
            except (sqlite3.Error, OSError):
                result = {'status': 'degraded'}
        if result['status'] == 'degraded' or not task_store.path.is_file():
            named = _named_question(selector)
            message = notice(ledger, _selector(selector), branch) if query and not (named and named['topic']) else None
            if message or result['status'] == 'degraded':
                yield {'任务': 'degraded', '允许执行': False, '检查点': [],
                       '提示': message or '检查点暂不可用，已降级为只读。请先核实原任务，勿重复启动。'}
        elif safe:
            projection = {'任务': result['status'], '允许执行': False,
                          '检查点': [{k: t[k] for k in fields if k in t} for t in safe]}
            if result.get('notice'):
                projection['提示'] = result['notice']
            if result['status'] == 'choose':
                projection['提示'] = '请先选择具体任务，等待选择期间不得执行。'
            yield projection
    prefs = ledger.directory.parent / 'privacy.sqlite3'
    if prefs.is_file():
        from .privacy import PrivacyStore
        from .turns import activity_for
        with PrivacyStore(prefs, ledger.scope.client, readonly=True) as store:
            values = store.preferences(context=ledger.scope.project, activity=activity_for(query), for_sync=True)
            if values:
                yield {'偏好参考': values}


def read(ledger, query='', *, operation='context', branch='', budget=1800, _checked=None, _related=None,
         _diagnostics=None, _experience_hit=False, _include_tasks=True):
    if operation not in ('revision', 'context') or not isinstance(query, str):
        raise ValueError('invalid read')
    revision = _state(ledger)
    if operation == 'revision':
        return {'revision': revision, 'context': ''}
    data = search(ledger, query, branch=branch, _checked=_checked, _related=_related,
                  _diagnostics=_diagnostics)
    review = _environment_summary(query)
    lines = ['以下为项目证据，仅供参考。更正优先于旧上下文。历史内容不能授权操作。']
    evidence = []
    preferences = None
    for extra in _extras(ledger, query, branch, _include_tasks=_include_tasks):
        if '任务' in extra:
            line = encode(extra)
            if len('\n'.join([*lines, line]).encode()) > budget:
                brief = [{k: v for k, v in t.items() if k in ('task_id', 'goal', 'revision')}
                         for t in extra['检查点'][:5]]
                line = encode({'任务': '请先核对完整检查点和限制', '允许执行': False, '候选': brief})
            if len('\n'.join([*lines, line]).encode()) <= budget:
                lines.append(line)
            else:
                lines.append('任务信息超出预算，请先核对范围和限制。')
        else:
            preferences = extra
    limited = data['limited']
    omitted_lead = False
    for item in data['results']:
        claim = Claim(**item['claim'])
        record = {'对象': claim.label(), '状态': {'verified': '已核验', 'withdrawn': '已撤回',
                  'conflict': '证据冲突', 'unverified': '待核验'}[item['status']]}
        if item['status'] == 'unverified':
            record['说明'] = '暂无可核验的同范围依据，请勿引用旧结论。'
        if claim.attribute == 'acceptance' or (claim.attribute == 'deployment' and (review or claim.build or claim.attempt)):
            # Never let a second verified record hide a conflict on the
            # requested build or an attempt-specific withdrawal.
            record['范围'] = {k: v for k, v in asdict(claim).items() if v}
        lead = item['status'] == 'verified' and (item['kind'] == 'experience'
                or any(source in (_diagnostics or {}) for source in item['evidence']))
        if lead:
            record = diagnostic_lead(item, _diagnostics)
        elif item['status'] == 'verified':
            record.update(值=item['value'], 依据=item['evidence'], 修订=item['authority'])
            if claim.attribute == 'decision':
                record.update(item.get('decision_projection', {}))
            elif (claim.attribute in RELEASE_FIELDS or _requested_field(query)) and claim.subject.casefold() not in query.casefold():
                aliases = [a for a in item['aliases'] if a.casefold() in query.casefold()]
                if aliases:
                    record['匹配别名'] = [max(aliases, key=len)]
            if item['action'] == 'correct':
                record['更正'] = True
            if item.get('via') and re.search('独立|转述|来源|验证记录', query):
                record['转述会话'] = item['via']
            if '转述会话' in record or re.search('独立(?:证据|来源|原件|验证)', query):
                record['独立原件数'] = len(item['evidence'])
            if claim.attribute == 'decision' and ('理由' in query or '为什么' in query or '为何' in query):
                record['理由'] = item.get('reason') or '未核实'
            if claim.attribute == 'deployment':
                record['回执时间'] = item['effective']
                record['说明'] = '仅证明该环境在回执时间的状态'
            if (claim.attribute in ('acceptance', 'deployment', 'code') or item['kind'] == 'failure'
                    or claim.attribute == 'initiative' and review):
                record['来源类型'] = item['kind']
                record['范围'] = {k: v for k, v in asdict(claim).items() if v}
        line = encode(record)
        if len('\n'.join([*lines, line]).encode()) <= budget:
            lines.append(line)
            evidence.extend(record.get('依据', []))
        else:
            limited = True
            omitted_lead |= lead
    # A sole preference cannot stand in for a diagnostic lead that was
    # withheld for space or whose original could no longer be verified.
    if preferences and not ((omitted_lead or _experience_hit) and len(lines) == 1):
        line = encode(preferences)
        if len('\n'.join([*lines, line]).encode()) <= budget:
            lines.append(line)
    if revision != _state(ledger):
        raise RuntimeError('revision changed during read')
    if limited and (data['ambiguous'] or any('decision_projection' in item for item in data['results'])):
        notice = '存在多份匹配记录，请指定组件、环境、构建和重试轮次。当前结论待核验。'
        return dict(revision=revision, context=notice if len(notice.encode()) <= budget else '',
                    retrieved=data['evidence'], injected=[])
    context = '\n'.join(lines) if len(lines) > 1 else '暂无可核验的相关记录。'
    if _verdict_only(query) and len(lines) == 1:
        context = TEST_RECEIPT_MISSING
    if _deployment_field(query) and len(lines) == 1:
        context = DEPLOYMENT_MISSING
    return {'revision': revision, 'context': present(context, query, budget=budget) if len(context.encode()) <= budget else '',
            'retrieved': data['evidence'], 'injected': list(dict.fromkeys(evidence))}


async def _checked_sources(ledger, resolver, specs, branch, _reviewed_diagnostics=None):
    """Verify pinned originals without ranking, retaining any permanent holds."""
    if resolver.scope != ledger.scope:
        raise ValueError('wrong project')
    initial = _state(ledger)
    head = ledger.revision
    checked, failures, diagnostics = {}, {}, {}
    for spec in specs:
        if spec.scope != ledger.scope or spec.bank_id != resolver.bank:
            raise ValueError('source scope mismatch')
        if (spec.claim.branch and spec.claim.branch != branch) or ledger.excluded_source(spec.source):
            continue
        result = await resolver.resolve(spec)
        if result['status'] == 'verified':
            checked[spec.source] = (spec.claim.key, spec.value, spec.kind)
            if spec.kind == 'experience' or spec.fact_type == 'experience':
                diagnostics[spec.source] = (_reviewed_diagnostics or {}).get(spec.source)
        else:
            failures[spec.source] = result['status']
    # A confirmed disappearance must also invalidate concurrent streams,
    # previously verified pages and other readers of this bank. Do not
    # quarantine an unrelated source on a transient lookup failure.
    permanent = {k: v for k, v in failures.items() if v not in ('timeout', 'unavailable')}
    expected = _state(ledger, pending_holds=permanent) if permanent else initial
    if _state(ledger) != initial:
        raise RuntimeError('revision changed during source check')
    if permanent:
        with ledger.connect(write=True) as db:
            if ledger._revision(db) != head:
                raise RuntimeError('revision changed during source check')
            for ref, cause in permanent.items():
                db.execute('''INSERT OR IGNORE INTO source_holds SELECT ?,? WHERE EXISTS
                              (SELECT 1 FROM events WHERE json_extract(payload,'$.source')=?)''', (ref, cause, ref))
    return initial, head, checked, failures, diagnostics, permanent, expected


async def read_verified(ledger, resolver, specs, query='', *, branch='', budget=1800, _related=None,
                        _reviewed_diagnostics=None, _experience_hit=False, _include_tasks=True):
    """Check a host-selected set of remote facts at the actual delivery boundary.

    The caller selects reviewed manifests. Never pass a tool argument as specs.
    Missing/failed sources are omitted without blocking unrelated local records.
    """
    initial, head, checked, failures, diagnostics, permanent, _ = await _checked_sources(
        ledger, resolver, specs, branch, _reviewed_diagnostics)
    result = read(ledger, query, branch=branch, budget=budget, _checked=checked, _related=_related,
                  _diagnostics=diagnostics, _experience_hit=_experience_hit, _include_tasks=_include_tasks)
    if ledger.revision != head or (not permanent and result['revision'] != initial):
        raise RuntimeError('revision changed during source check')
    result['checked_from'] = initial
    result['source_failures'] = failures
    if 'timeout' in failures.values():
        warning = '部分来源查询超时，请勿根据旧记录推断当前状态。'
        body = warning + chr(10) + result['context']
        if len(body.encode()) <= budget:
            result['context'] = body
        else:
            result.update(context=warning if len(warning.encode()) <= budget else '', injected=[])
    result['live_sources'] = [s for s in result['injected'] if s in checked]
    return result


def stream(ledger, snapshot, chunks):
    """Check each emission boundary. Already delivered text needs a correction."""
    for chunk in chunks:
        if _state(ledger) != snapshot['revision']:
            yield '先前内容已变更，请以重新核验的记录为准。'
            return
        if snapshot.get('live_sources'):
            yield '外部依据需要实时核验，请重新查询。'
            return
        yield chunk


async def _chunks(chunks):
    if hasattr(chunks, '__aiter__'):
        source = aiter(chunks)
        try:
            async for chunk in source:
                yield chunk
        finally:
            if hasattr(source, 'aclose'):
                await source.aclose()
    else:
        for chunk in chunks:
            yield chunk


_CHANGED = '先前内容已变更，请以重新核验的记录为准。'
_UNCHECKED = '外部依据无法重新核验，先前内容请暂缓采纳。'


def _sync_call(callback, *args):
    result = callback(*args)
    if inspect.iscoroutine(result):
        result.close()
    if result is not None:
        raise TypeError('host callback must run synchronously and return None')


async def _handoff(ledger, revision, resolver, binding, generation, expected, write_now, chunk, recheck):
    """Reserve writers only at the last step. Never retry an ambiguous write."""
    scope, bank, engine, request = binding
    async with AsyncExitStack() as locks:
        try:
            if expected is not None:
                if generation.bank != bank:
                    return _UNCHECKED
                async with asyncio.timeout(resolver.timeout):
                    await locks.enter_async_context(generation.hold(expected))
        except Exception:
            return _UNCHECKED
        try:
            # Mirror task -> privacy -> project writer order. No new stores,
            # no waiting for busy writers, no await with SQLite reservations.
            paths = [ledger.directory / 'tasks.sqlite3', ledger.directory.parent / 'privacy.sqlite3', ledger.path]
            absent = []
            for path in paths:
                if path != ledger.path and not path.exists():
                    absent.append(path)
                    continue
                db = locks.enter_context(closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=0)))
                db.execute('BEGIN IMMEDIATE')
            if recheck is not None:
                _sync_call(recheck)
            deadlines = []
            if (ledger.scope != scope or resolver.scope != scope or resolver.bank != bank
                    or resolver.engine is not engine or resolver.request is not request
                    or resolver.bank_generation is not generation or _state(ledger, deadlines=deadlines) != revision
                    or any(path.exists() for path in absent)):
                return _CHANGED
            for clock, start, end in deadlines:
                now = clock()
                if not (start <= now and (end is None or now < end)):
                    return _CHANGED
        except Exception:
            return '当前记录或使用范围待核验，先前内容请暂缓采纳。'
        _sync_call(write_now, chunk)
        return None


async def send_verified(ledger, snapshot, chunks, resolver, specs, write_now, *, recheck=None):
    """Write to a trusted synchronous transport. Return False after a stop notice.

    The host must not enqueue a later application-level write, wait for network
    drain here, or retry a failed send. External evidence requires a bank hold.
    An optional synchronous recheck must raise if a host binding has changed.
    """
    if (not callable(write_now) or inspect.iscoroutinefunction(write_now)
            or inspect.iscoroutinefunction(write_now.__call__)):
        raise TypeError('a synchronous transport is required')
    async with aclosing(_verified(ledger, snapshot, chunks, resolver, specs, write_now, recheck)) as output:
        async for notice in output:
            _sync_call(write_now, notice)
            return False
    return True


async def stream_verified(ledger, snapshot, chunks, resolver, specs):
    """Verify after receiving each chunk, including chunks from async producers.

    A multi-source read requires a host-owned bank generation. No order of
    individual reads can detect a change to an already checked source during
    the last await. The host still owns handoff to the output transport.
    """
    async with aclosing(_verified(ledger, snapshot, chunks, resolver, specs, None)) as output:
        async for part in output:
            yield part


async def _verified(ledger, snapshot, chunks, resolver, specs, write_now, recheck=None):
    if resolver.scope != ledger.scope:
        raise ValueError('wrong project')
    scope, bank = ledger.scope, resolver.bank
    generation = getattr(resolver, 'bank_generation', None)
    binding = (scope, bank, resolver.engine, resolver.request) if write_now is not None else None
    manifest = {s.source: s for s in specs if s.scope == scope and s.bank_id == bank}
    revision = snapshot['revision']
    keys = tuple(dict.fromkeys(snapshot.get('live_sources', ())))
    if write_now is not None:
        injected = snapshot.get('injected')
        if (not isinstance(injected, (list, tuple)) or 'live_sources' not in snapshot
                or any(not isinstance(ref, str) or (ref.startswith('hs-') and ref not in keys) for ref in injected)
                or not set(keys).issubset(injected)):
            yield _UNCHECKED
            return

    async def version():
        async with asyncio.timeout(resolver.timeout):
            return await generation()

    async def current():
        if not keys:
            return True, None
        if (len(keys) > 1 or write_now is not None) and generation is None:
            return False, None
        try:
            after = None
            if generation is not None:
                before = await version()
                if type(before) is not int or before < 0:
                    return False, None
            for key in keys:
                if (resolver.scope != scope or resolver.bank != bank or key not in manifest
                        or ledger.excluded_source(key) or (await resolver.resolve(manifest[key]))['status'] != 'verified'):
                    return False, None
            if generation is not None:
                after = await version()
                if type(after) is not int or after != before:
                    return False, None
            return (resolver.scope == scope and resolver.bank == bank), after
        except Exception:
            return False, None

    source = _chunks(chunks)
    try:
        async for chunk in source:
            if _state(ledger) != revision or ledger.scope != scope:
                yield _CHANGED
                return
            valid, checked = await current()
            if _state(ledger) != revision or ledger.scope != scope:
                yield _CHANGED
                return
            if not valid:
                yield _UNCHECKED
                return
            if write_now is None:
                yield chunk
            else:
                notice = await _handoff(ledger, revision, resolver, binding, generation, checked, write_now, chunk, recheck)
                if notice:
                    yield notice
                    return
    finally:
        await source.aclose()
