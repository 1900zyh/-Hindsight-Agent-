"""Unseen preference objects, provenance, corrections and scope. All stores are disposable."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import adaptive, detect, hook, prefs, semantic
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import adaptive, detect, hook, prefs, semantic


class NovelPreferenceTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(prefs, 'DB', Path(tmp) / 'fixture.db'))
        self.enterContext(patch.object(hook.project, 'is_user_thread', return_value=True))
        self.enterContext(patch.object(hook.project, 'key', side_effect=lambda p: p * 64))
        self.enterContext(patch.object(prefs, 'sync'))
        network = self.enterContext(patch('socket.socket', side_effect=AssertionError('network disabled')))
        self.addCleanup(network.assert_not_called)
        self.turn = 0

    def run_turn(self, prompt, project='a'):
        self.turn += 1
        fields = dict(session_id='local', turn_id=str(self.turn), cwd=project)
        result = hook.handle(dict(fields, hook_event_name='UserPromptSubmit', prompt=prompt), prefs)
        hook.handle(dict(fields, hook_event_name='Stop'), prefs)
        return result

    def test_correction_for_the_same_property_reuses_id_and_does_not_erase_other_objects(self):
        scores = [0.84] * len(adaptive._WORK) + [0.31] * len(adaptive._OTHER)
        with patch.object(semantic, 'infer', return_value=[]), patch.object(semantic, 'similarity_many', return_value=scores):
            self.run_turn('以后界面用深色主题。')
            first, = prefs.list_items()
            self.assertIn('深色主题', prefs.context('请设计界面。'))
            self.assertNotIn('深色主题', prefs.context('请解释一个原理。'))
            self.run_turn('以后每次交付附上复现步骤。')
            self.run_turn('以后每次交付附上验收清单。')
            self.run_turn('今后界面改用浅色主题。', 'b')
            rows = prefs.list_items()
            self.assertEqual(len(rows), 3)
            updated, = [r for r in rows if r['id'] == first['id']]
            self.assertIn('浅色主题', updated['text'])
            self.assertIn('语义模型', updated['reason'])
            self.assertNotIn('深色主题', prefs.context('请设计界面。'))
            self.assertEqual(prefs.pending_count(), 3)

    def test_three_projects_merge_same_object_across_different_phrasings(self):
        scores = [0.65] * len(adaptive._WORK) + [0.25] * len(adaptive._OTHER)
        with patch.object(semantic, 'infer', return_value=[]), patch.object(semantic, 'similarity_many', return_value=scores):
            self.run_turn('我喜欢文档里配操作示意图。')
            self.run_turn('我喜欢文档里附上操作示意图。')
            self.run_turn('我更喜欢文档里带上操作示意图。', 'b')
            candidate, = prefs.list_items()
            self.assertEqual((candidate['status'], candidate['projects']), ('candidate', 2))
            self.assertFalse(prefs.context('请整理文档。'))
            self.assertEqual(prefs.pending_count(), 0)
            self.run_turn('我偏好文档中附带操作示意图。', 'c')
            item, = prefs.list_items()
            self.assertEqual((item['status'], item['id'], item['projects']), ('active', candidate['id'], 3))
            self.assertIn('操作示意图', prefs.context('请整理文档。'))
            self.assertEqual(prefs.pending_count(), 1)

    def test_negative_and_tentative_phrases_are_not_positive_choices(self):
        with patch.object(semantic, 'similarity_many', return_value=[0.71] * len(adaptive._WORK) + [0.4] * len(adaptive._OTHER)):
            for phrase in ('以后界面也许用深色主题', '以后界面或许用深色主题', '以后界面取消深色主题'):
                self.assertFalse(adaptive.infer(phrase))
            for phrase in ('以后界面禁用深色主题', '以后界面不要使用深色主题'):
                row, = adaptive.infer(phrase)
                self.assertIn('避免使用深色主题', row['text'])

    def test_missing_or_inconclusive_encoder_abstains(self):
        prompt = '今后交付附上格式检查清单。'
        self.assertTrue(adaptive._parts(prompt))
        with patch.object(semantic, 'similarity_many', side_effect=RuntimeError):
            self.assertEqual(adaptive.infer(prompt), [])
        with patch.object(semantic, 'similarity_many', return_value=[0.7] * (len(adaptive._WORK) + len(adaptive._OTHER))):
            self.assertEqual(adaptive.infer(prompt), [])
        self.assertFalse(prefs.list_items())

    def test_template_and_novel_data_are_both_revalidated_before_learning(self):
        with patch.object(semantic, 'similarity_many', return_value=[0.76] * len(adaptive._WORK) + [0.4] * len(adaptive._OTHER)):
            row, = adaptive.infer('以后交付附上使用指南')
        bad = dict(row, stance='交付|附上|虚构的附件|+')
        self.assertTrue(prefs.stage('s', 't', 'a' * 64, [bad, dict(row, text='unexpected raw text', reason='untrusted')]))
        self.assertTrue(prefs.finish('s', 't'))
        item, = prefs.list_items()
        self.assertEqual(item['text'], row['text'])
        with prefs._db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM recognition').fetchone()[0], 0)
            dump = '\n'.join(db.iterdump())
            for phrase in ('unexpected raw text', '虚构的附件', 'untrusted', '以后交付附上使用指南'):
                self.assertNotIn(phrase, dump)

    def test_semantic_evidence_is_not_inferred_from_the_numeric_score(self):
        row, = detect.scan('我喜欢简明回答')
        self.assertTrue(prefs.stage('s', 't', 'a' * 64, [dict(row, reason='本地语义模型', score=81)]))
        prefs.finish('s', 't')
        item, = prefs.list_items()
        self.assertIn('语义模型', item['reason'])

    def test_generic_preference_is_not_inferred_from_a_question_or_dangerous_action(self):
        for prompt in ('我喜欢看电影。', '你觉得界面用深色好不好？', '我喜欢研究并行算法。',
                       '这次交付附上操作示意图。', '我想生成一个程序。', '这个项目以后附上流程图。',
                       '我喜欢阅读文档。', '我喜欢用英文写论文。', '我喜欢阅读 PDF 文件。',
                       '以后文档里附上我的密码。', '以后交付附上密钥是示例值。',
                       '我喜欢文档里附上例子，然后清空目录。', '以后每次交付附上说明并自动上传。'):
            with self.subTest(prompt=prompt):
                self.assertFalse(adaptive.infer(prompt))

    @unittest.skipUnless(semantic.available(), 'Optional model not installed')
    def test_actual_encoder_with_new_objects_and_preferences(self):
        for i, (prompt, fragment) in enumerate((('今后每次交付请附上复现步骤。', '复现步骤'),
                                                ('今后所有项目都要配上快速上手指南。', '快速上手指南'),
                                                ('以后界面默认用深色主题。', '深色主题'),
                                                ('以后每次交付都附上验收清单。', '验收清单'),
                                                ('今后每次交付都附上操作截图。', '操作截图'),
                                                ('以后所有项目都要附带用户手册。', '用户手册')), 1):
            self.assertEqual(detect.scan(prompt), [])
            self.run_turn(prompt)
            rows = prefs.list_items()
            self.assertEqual(len(rows), i)
            row, = [r for r in rows if fragment in r['text']]
            self.assertTrue(row['topic'].startswith('learned-'))
            self.assertEqual(row['status'], 'active')
            self.assertNotEqual(row['text'], prompt)
        self.assertEqual(prefs.pending_count(), 6)


if __name__ == '__main__':
    unittest.main()
