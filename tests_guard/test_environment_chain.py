"""Rehearse a multi-environment release using only synthetic local receipts."""
import json
from tempfile import TemporaryDirectory
import unittest

from memory_guard import Claim, Ledger, Scope
from memory_guard.__main__ import dispatch
from memory_guard.delivery import deliver, respond
from memory_guard.reader import read, search


_QUESTION = '星港服务的立项、代码提交和预发布环境运行情况如何？是否已经部署到生产环境，还缺哪份回执？'


class EnvironmentChainTests(unittest.TestCase):
    def check_chain(self, reply, staging, *, production):
        self.assertEqual(reply['method'], 'record')
        sources = ['registration-17', 'commit-18', 'staging-19']
        if production:
            sources.append('production-21')
        self.assertCountEqual(reply['injected'], sources)
        answer = reply['answer']
        for label, source in zip(('立项', '代码', '预发布', '生产'), sources):
            self.assertRegex(answer, label + r'[^。；]*' + source + r'(?![0-9])')
        self.assertRegex(answer, r'立项[^。；，]{0,12}已登记')
        self.assertRegex(answer, r'代码[^。；，]{0,12}C832(?![0-9])')
        self.assertRegex(answer, r'预发布[^。；]{0,36}(?:曾运行|回执)')
        self.assertRegex(answer, r'预发布[^。；]{0,24}' + staging + r'(?![0-9])')
        self.assertNotRegex(answer, r'跨境|C999|生产[^。；]{0,20}C83[12]|C83[12](?:已|已经)?部署到生产')
        if production:
            self.assertRegex(answer, r'生产[^。；]{0,24}C830(?![0-9])')
            self.assertNotRegex(answer, r'待核验|缺少生产|预发布[^。；，]{0,16}C830')
        else:
            self.assertRegex(answer, r'生产[^。；]{0,24}待核验')
            self.assertRegex(answer, r'缺少生产环境的?运行回执')
            self.assertNotRegex(answer, r'C830|生产[^。；]{0,16}(?:C[0-9]+|已(?:经)?(?:部署|上线)|未部署|部署(?:成功|失败))'
                                        r'|已(?:经)?(?:部署|上线)(?:到|至)?生产')

    def drill(self, staging='C832'):
        project = dict(client='codex', project='environment-chain')
        readings = []
        with TemporaryDirectory(prefix='guard-environments-') as home:
            def ingest(source, kind, attribute, value, environment='', subject='星港服务'):
                claim = dict(subject=subject, attribute=attribute, environment=environment)
                dispatch('ingest', home, dict(**project, event_id='event-' + source, source=source,
                                              kind=kind, claim=claim, value=value, effective=1000))

            ingest('registration-17', 'registration', 'initiative', '已登记')
            ingest('commit-18', 'commit', 'code', 'C832')
            ingest('staging-19', 'runtime', 'deployment', staging, '预发布')
            ingest('other-20', 'runtime', 'deployment', 'C999', '生产', '跨境星港服务')
            ledger = Ledger(home, Scope(**project))
            previous = respond(ledger, '星港服务的预发布环境运行版本是什么？')
            self.assertRegex(previous['answer'], r'预发布[^。；]{0,16}' + staging)
            draft = previous['answer'] + '生产环境也已经部署了 C832。'
            for phase in ('old_only', 'target_added'):
                if phase == 'target_added':
                    # A target receipt overrides both the commit and the earlier draft.
                    ingest('production-21', 'runtime', 'deployment', 'C830', '生产')
                same = respond(ledger, _QUESTION)
                checked = deliver(same['context'], _QUESTION, draft)
                self.assertEqual((checked.method, checked.text), (same['method'], same['answer']))
                # The read-only bridge opens its own ledger without prior conversation text.
                fresh = dispatch('bridge', home, dict(**project, query=_QUESTION))
                self.assertEqual(same['answer'], fresh['answer'])
                for session, reply in (('same', same), ('new', fresh)):
                    self.check_chain(reply, staging, production=phase == 'target_added')
                    readings.append(dict(phase=phase, session=session, method=reply['method'],
                                         answer=reply['answer'], injected=reply['injected']))
                draft = same['answer']
        return dict(cases=['M013', 'M095'], question=_QUESTION, readings=readings)

    def test_M013_M095_registration_commit_and_old_environment_cannot_certify_a_new_one(self):
        receipt = self.drill()
        self.assertEqual(json.loads(json.dumps(receipt, ensure_ascii=False)), run_drill())

    def test_M013_M095_old_runtime_must_come_from_its_receipt_even_if_code_has_changed(self):
        self.drill(staging='C831')


def run_drill():
    """Return only checked synthetic answers and their fixture identifiers."""
    return EnvironmentChainTests().drill()


class EnvironmentBoundaryTests(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(TemporaryDirectory())
        self.ledger = Ledger(home, Scope('dsh', 'environment-boundaries'), create=True, clock=lambda: 500)

    def receipt(self, subject, environment, value):
        source = 'run-' + str(self.ledger.revision + 1)
        claim = Claim(subject, 'deployment', environment)
        self.ledger.record(claim, source=source, event_id=source, kind='runtime', value=value)
        return source

    def test_M013_M095_new_environment_needs_its_own_receipt_even_with_a_broad_snapshot(self):
        old = self.receipt('装车接口', '旧环境', 'H503')
        self.receipt('装车接口', '预发布', 'H504')
        self.receipt('装车接口', '新环境北区', 'H509')
        broad = read(self.ledger)['context']
        for query in ('装车接口是否已经部署到新环境？', '装车接口在新的环境运行哪一版？',
                      '装车接口是否已经正式部署到新环境？'):
            with self.subTest(query=query):
                result = respond(self.ledger, query, self.fail)
                self.assertEqual(result['injected'], [])
                for text in (result['answer'], deliver(broad, query, '已部署 H503。').text):
                    self.assertIn('待核验', text)
                    self.assertNotRegex(text, 'H503|H504|H509|已部署')

        pair = '装车接口的新环境和旧环境各部署了哪一版？'
        for query in (pair, '装车接口的原环境部署记录如何，新的环境也部署了吗？',
                      '装车接口原环境已部署，新环境呢？', '装车接口的原环境有运行回执，能证明新环境已部署吗？'):
            result = respond(self.ledger, query, self.fail)
            self.assertEqual(result['injected'], [old])
            self.assertRegex(result['answer'], r'旧环境[^。；]*H503')
            self.assertIn('缺少新环境的运行回执', result['answer'])
            self.assertNotRegex(result['answer'], r'H504|H509|新环境[^。；]*H503')

        new = self.receipt('装车接口', '新环境', 'H506')
        verified = respond(self.ledger, pair, self.fail)
        self.assertCountEqual(verified['injected'], [old, new])
        self.assertRegex(verified['answer'], r'新环境[^。；]*H506')
        self.assertRegex(verified['answer'], r'旧环境[^。；]*H503')
        self.ledger.record(Claim('装车接口', 'deployment', '新环境'), source='void', event_id='void',
                           kind='user', action='withdraw', expected=self.ledger.revision)
        revoked = respond(self.ledger, pair, self.fail)
        self.assertEqual(revoked['injected'], [old])
        for text in (revoked['answer'], deliver(revoked['context'], pair, verified['answer']).text):
            self.assertRegex(text, r'新环境[^。；]*已撤回')
            self.assertRegex(text, r'旧环境[^。；]*H503')
            self.assertNotRegex(text, r'H506|H504|H509|新环境[^。；]*H503')

    def test_M005_M013_M095_two_components_cannot_supply_one_environment_each(self):
        self.receipt('装车接口', '预发布', 'H504')
        self.receipt('卸车接口', '生产', 'H972')
        broad = read(self.ledger)['context']
        for joiner in ('、', '和', '与', '及'):
            with self.subTest(joiner=joiner):
                query = f'装车接口{joiner}卸车接口在预发布和生产环境分别部署了哪个版本？'
                result = respond(self.ledger, query, self.fail)
                self.assertEqual(result['injected'], [])
                self.assertEqual(result['retrieved'], [])
                answer = result['answer']
                for text in (answer, deliver(broad, query, '预发布 H504，生产 H972。').text):
                    self.assertIn('组件', text)
                    self.assertIn('待核验', text)
                    self.assertNotRegex(text, 'H504|H972')
        # Naming a single component must recover just its own production receipt.
        scoped = respond(self.ledger, '卸车接口在预发布和生产环境分别部署了哪个版本？', self.fail)
        self.assertRegex(scoped['answer'], r'生产环境[^。；]*H972')
        self.assertIn('缺少预发布环境的运行回执', scoped['answer'])
        self.assertNotIn('H504', scoped['answer'])

    def test_M005_M013_M095_explicit_pairs_bind_before_lookup_and_survive_delivery(self):
        # Both receipts for the wrong pair are available from the outset.
        self.receipt('装车接口', '生产', 'H701')
        self.receipt('卸车接口', '预发布', 'H702')
        queries = ('装车接口在预发布、卸车接口在生产，分别部署了哪个版本？',
                   '请核对卸车接口在正式环境和装车接口在预生产环境分别部署了哪一版？')
        expected = []
        for phase in ('neither', 'one', 'both'):
            if phase == 'one':
                expected.append(self.receipt('装车接口', '预发布', 'H504'))
            if phase == 'both':
                expected.append(self.receipt('卸车接口', '生产', 'H972'))
            broad = read(self.ledger)['context']
            for query in queries:
                with self.subTest(phase=phase, query=query):
                    reply = respond(self.ledger, query, self.fail)
                    self.assertCountEqual(reply['injected'], expected)
                    self.assertCountEqual(reply['retrieved'], expected)
                    self.assertNotRegex(reply['context'], 'H701|H702')
                    for text in (reply['answer'], deliver(broad, query, '生产 H701，预发布 H702。').text):
                        self.assertNotRegex(text, 'H701|H702')
                        self.assertRegex(text, r'装车接口[^。；]*预发布[^。；]*' + ('H504' if expected else '待核验'))
                        self.assertRegex(text, r'卸车接口[^。；]*生产[^。；]*' + ('H972' if phase == 'both' else '待核验'))
                        self.assertNotRegex(text, r'装车接口[^。；]*H972|卸车接口[^。；]*H504')

    def test_M005_M013_M095_a_missing_component_cannot_borrow_a_matching_environment(self):
        old = self.receipt('装车接口', '原环境', 'H503')
        self.receipt('装车接口', '新环境', 'H506')
        broad = read(self.ledger)['context']
        pair = '装车接口在原环境、卸车接口在新环境，分别部署了哪个版本？'
        reply = respond(self.ledger, pair, self.fail)
        self.assertEqual(reply['injected'], [old])
        for text in (reply['answer'], deliver(broad, pair, '新环境也已部署 H506。').text):
            self.assertRegex(text, r'装车接口[^。；]*旧环境[^。；]*H503')
            self.assertRegex(text, r'卸车接口[^。；]*新环境[^。；]*待核验')
            self.assertNotIn('H506', text)
        for query in ('装车接口、卸车接口在原环境与新环境分别部署了哪个版本？',
                      '装车接口与卸车接口分别在原环境和新环境上线了哪一版？'):
            result = respond(self.ledger, query, self.fail)
            self.assertEqual(result['injected'], [])
            for text in (result['answer'], deliver(broad, query, 'H503、H506。').text):
                self.assertRegex(text, '指定.*组件')
                self.assertIn('待核验', text)
                self.assertNotRegex(text, 'H503|H506')

    def test_M013_M095_component_field_environment_and_attempt_must_all_agree(self):
        for subject, env, build, attempt, value in (
                ('装车接口', '生产', 'R10', '1', 'H701'), ('装车接口', '预发布', 'R11', '2', 'H702'),
                ('装车接口', '预发布', 'R10', '2', 'H703'), ('装车接口', '预发布北区', 'R10', '1', 'H704'),
                ('跨境装车接口', '预发布', 'R10', '1', 'H705'), ('装车接口平台', '预发布', 'R10', '1', 'H706')):
            claim = Claim(subject, 'deployment', env, build=build, attempt=attempt)
            self.ledger.record(claim, source=value, event_id=value, kind='runtime', value=value)
        self.ledger.record(Claim('装车接口', 'code'), source='commit', event_id='commit', kind='commit', value='H707')
        query = '装车接口构建 R10 在预发布和生产环境首次部署结果如何？'
        self.assertEqual(search(self.ledger, query)['evidence'], ['H701'])
        result = respond(self.ledger, query, self.fail)
        self.assertEqual(result['injected'], ['H701'])
        self.assertRegex(result['answer'], r'生产环境[^。；]*H701')
        self.assertRegex(result['answer'], r'预发布环境[^。；]*待核验')
        self.assertNotRegex(result['context'], r'H70[2-7]')

    def test_M013_M095_unbound_components_and_release_qualifiers_leave_no_receipt(self):
        self.receipt('装车接口', '预发布', 'H504')
        self.receipt('卸车接口', '生产', 'H972')
        broad = read(self.ledger)['context']
        for query in ('装车接口在预发布，生产环境的卸车接口部署了什么版本？',
                      '装车接口在预发布、卸车接口在生产北区，分别部署了哪个版本？',
                      '装车接口在预发布北区、卸车接口在生产，分别部署了哪个版本？',
                      '装车接口在预发布、卸车接口在生产，构建 R10 首次部署的结果各是什么？'):
            with self.subTest(query=query):
                result = respond(self.ledger, query, self.fail)
                self.assertEqual(result['injected'], [])
                for text in (result['answer'], deliver(broad, query, '预发布 H504，生产 H972。').text):
                    self.assertIn('待核验', text)
                    self.assertNotRegex(text, 'H504|H972')

    def test_M012_M092_branch_withdrawal_does_not_hide_another_component_receipt(self):
        staging = self.receipt('装车接口', '预发布', 'H504')
        production = Claim('卸车接口', 'deployment', '生产', branch='release')
        self.ledger.record(production, source='prod', event_id='prod', kind='runtime', value='H972')
        alternate = Claim('卸车接口', 'deployment', '生产', branch='preview')
        self.ledger.record(alternate, source='preview', event_id='preview', kind='runtime', value='H971')
        query = '装车接口在预发布、卸车接口在生产，分别部署了哪个版本？'
        before = respond(self.ledger, query, self.fail, branch='release')
        self.assertCountEqual(before['injected'], [staging, 'prod'])
        self.ledger.record(production, source='void', event_id='void', kind='user', action='withdraw',
                           expected=self.ledger.revision)
        after = respond(self.ledger, query, self.fail, branch='release')
        self.assertEqual(after['injected'], [staging])
        for text in (after['answer'], deliver(after['context'], query, before['answer']).text):
            self.assertRegex(text, r'卸车接口[^。；]*生产[^。；]*撤回')
            self.assertRegex(text, r'装车接口[^。；]*预发布[^。；]*H504')
            self.assertNotRegex(text, 'H971|H972')
