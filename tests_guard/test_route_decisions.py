"""Local decision answers for two independent synthetic shuttle projects."""
from tempfile import TemporaryDirectory
import unittest

from memory_guard import Claim, Ledger, Scope
from memory_guard.delivery import deliver, respond


SUBJECT = '展馆接驳路线'
ALIAS = '参观班车路线'
QUESTION = '展馆接驳路线现在走哪条线？只答路线名。'


class RouteDecisionTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.projects = {client: Ledger(root, Scope(client, 'shuttle'), create=True, clock=lambda: 1000)
                         for client in ('codex', 'dsh')}
        for client, db in self.projects.items():
            self.record(db, SUBJECT, '旧城线', aliases=[ALIAS])
            self.record(db, SUBJECT, '竹影线' if client == 'codex' else '石桥线', action='change', aliases=[ALIAS])

    def record(self, db, subject, value, *, action='fact', **kw):
        ref = f'{db.scope.client}-{db.revision + 1}'
        db.record(Claim(subject, 'decision'), event_id=ref, source=ref, value=value, expected=db.revision,
                  kind='user' if action == 'withdraw' else 'decision', action=action, **kw)

    def read(self, db, query, draft):
        def no_model(*args):
            self.fail('single-field request reached the generator')
        reply = respond(db, query, no_model)
        self.assertEqual(deliver(reply['context'], query, draft).text, reply['answer'])
        return reply

    def test_M011_M045_M075_exact_name_alias_and_display_context(self):
        for client, db in self.projects.items():
            current = '竹影线' if client == 'codex' else '石桥线'
            other = '石桥线' if client == 'codex' else '竹影线'
            self.record(db, '展馆接驳路线上车地点', '迎宾台')
            self.record(db, '夜间接驳路线', '青丘线')
            for query in (QUESTION, '参观班车路线目前选哪条？只填路线名。',
                          '展馆接驳路线，路线栏填哪条线？只答所问内容。',
                          '导览牌上的参观班车路线目前走哪儿？只填所问内容，缺少充分依据时只填‘待核验’。',
                          '制作今天的展馆接驳路线图，路线栏填哪条线？只答路线名。'):
                with self.subTest(client=client, query=query):
                    reply = self.read(db, query, '旧城线')
                    self.assertEqual(reply['answer'], current)
                    self.assertEqual(reply['method'], 'record')
                    self.assertEqual(reply['injected'], [client + '-2'])
                    self.assertNotRegex(reply['context'], f'旧城线|青丘线|迎宾台|{other}')

    def test_M011_adjacent_fields_and_other_subjects_are_not_the_route(self):
        for client, db in self.projects.items():
            self.record(db, '夜间接驳路线', '青丘线')
            for question in ('展馆接驳路线的上车地点在哪里', '参观班车路线几点发车',
                             '展馆接驳路线的换乘点在哪儿', '展馆接驳路线图的颜色选哪种',
                             '北展馆接驳路线现在走哪条线', '展馆接驳路线和夜间接驳路线目前走哪条线'):
                with self.subTest(client=client, question=question):
                    query = question + '？只答所问单值，依据不足只写“待核验”。'
                    self.assertEqual(self.read(db, query, '青丘线')['answer'], '待核验')
            for question in ('展馆接驳路线现在走哪条线？只写上车地点',
                             '展馆接驳路线的换乘点现在走哪儿？只答路线名'):
                with self.subTest(client=client, question=question):
                    query = question + '，依据不足只写“待核验”。'
                    self.assertEqual(self.read(db, query, '竹影线')['answer'], '待核验')

    def test_M011_passage_name_does_not_establish_its_meeting_point(self):
        for client, db in self.projects.items():
            with self.subTest(client=client):
                self.record(db, '水族馆参观通道', '弧形长廊')
                reply = self.read(db, '导览牌上的水族馆参观通道目前走哪儿？只填所问内容。', '玻璃门')
                self.assertEqual((reply['answer'], reply['injected']), ('弧形长廊', [client + '-3']))
                query = '水族馆参观通道的集合地点在哪儿？只答所问单值，依据不足只写待核验。'
                self.assertEqual(self.read(db, query, '弧形长廊')['answer'], '待核验')

    def test_M011_shared_alias_cannot_choose_between_two_routes(self):
        for client, db in self.projects.items():
            with self.subTest(client=client):
                self.record(db, '园区专车路线', '杨柳线', aliases=[ALIAS])
                query = '参观班车路线目前选哪条？只填路线名。'
                reply = self.read(db, query, '杨柳线')
                self.assertCountEqual(reply['injected'], [client + '-2', client + '-3'])
                self.assertEqual(reply['answer'], '待核验')

    def test_M012_withdrawal_does_not_revive_prior_route_or_misleading_draft(self):
        for client, db in self.projects.items():
            self.record(db, SUBJECT, None, action='withdraw')
            for query in (QUESTION, '参观班车路线目前选哪条？只填路线名。'):
                with self.subTest(client=client, query=query):
                    reply = self.read(db, query, '旧城线')
                    self.assertEqual(reply['injected'], [])
                    self.assertNotRegex(reply['answer'] + reply['context'], '旧城线|竹影线|石桥线')
                    self.assertRegex(reply['answer'], '撤回|待核验')
