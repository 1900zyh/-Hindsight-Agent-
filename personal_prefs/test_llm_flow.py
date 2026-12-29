"""Primary-mode hooks, service and model response integration, always isolated."""
import base64
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hook, learning, llm, prefs, service


class PrimaryFlowTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(prefs, 'DB', self.root / 'prefs.sqlite3'))
        self.enterContext(patch.object(learning, '_seal', lambda s: base64.b64encode(s.encode('utf8'))))
        self.enterContext(patch.object(learning, '_unseal', lambda b: base64.b64decode(b).decode('utf8')))
        self.enterContext(patch.object(hook.project, 'is_user_thread', return_value=True))
        self.enterContext(patch.object(hook.project, 'key', return_value='a' * 64))
        self.wake = self.enterContext(patch.object(service, 'start', return_value=True))
        self.enterContext(patch('socket.socket', side_effect=AssertionError('network disabled')))
        self.enterContext(patch.object(llm,'compare',side_effect=lambda rows,_:[dict(id=r['id'],match='',relation='distinct') for r in rows]))
        self.legacy = self.enterContext(patch.object(hook, '_candidates', side_effect=AssertionError('legacy recognizer called')))
        learning.configure(True)
        self.event = dict(hook_event_name='UserPromptSubmit', session_id='session', turn_id='one',
                          cwd=str(self.root), transcript_path=str(self.root / 'synthetic.jsonl'))

    def send(self, text, **kwargs):
        return hook.handle(dict(self.event, prompt=text, **kwargs), prefs)

    def stop(self, **kwargs):
        return hook.handle(dict(self.event, hook_event_name='Stop', **kwargs), prefs)

    def test_primary_mode_queues_long_prompt_without_loading_rule_recognizer(self):
        self.send('进度说明。\n' * 100 + '以后所有项目交付时附上复现步骤。')
        self.assertEqual(learning.status()['counts'], {'waiting': 1})
        self.stop()
        self.assertEqual(learning.status()['counts'], {'ready': 1})
        self.legacy.assert_not_called()

    def test_existing_local_preference_remains_available_while_queue_waits(self):
        prefs.save('默认用简体中文回答。', '通用')
        output = self.send('请解释队列的含义。')
        self.assertIn('简体中文', output['hookSpecificOutput']['additionalContext'])
        self.assertEqual(learning.status()['counts'], {'waiting': 1})

    def test_optout_cancels_entire_turn_including_earlier_message(self):
        self.send('以后交付附上步骤。')
        self.assertIsNone(self.send('本轮不要记录。'))
        self.send('以后附上示意图。')
        self.stop()
        self.assertEqual(learning.status()['counts'], {'cancelled': 1})

    def test_untrusted_client_cannot_enqueue_or_read(self):
        self.assertIsNone(self.send('以后交付附上步骤。', source='dsh'))
        self.assertEqual(learning.status()['counts'], {})

    def test_stop_cancellation_does_not_release_work(self):
        self.send('以后交付附上步骤。')
        self.stop(stop_reason='cancelled')
        self.assertEqual(learning.status()['counts'], {'cancelled': 1})

    def test_paused_prompt_still_honors_privacy_optout(self):
        self.send('以后交付附上步骤。')
        prefs.set_enabled(False)
        self.send('本轮不要记录。')
        prefs.set_enabled(True)
        self.stop()
        self.assertEqual(learning.status()['counts'],{'cancelled':1})

    def test_paused_stop_still_honors_cancellation(self):
        self.send('以后交付附上步骤。')
        prefs.set_enabled(False)
        self.stop(stop_reason='cancelled')
        prefs.set_enabled(True)
        self.assertEqual(learning.status()['counts'],{'cancelled':1})

    def test_mode_disabled_stop_still_honors_cancellation(self):
        self.send('以后交付附上步骤。')
        learning.configure(False)
        self.stop(stop_reason='cancelled')
        learning.configure(True)
        self.assertEqual(learning.status()['counts'],{'cancelled':1})

    def test_worker_uses_fixed_model_and_preserves_exception_through_db(self):
        source = '今后交付附上复现步骤，除非我明确要求省略。'
        self.send(source)
        self.stop()
        requests = []
        def transport(payload):
            requests.append(payload)
            message = json.loads(payload['messages'][1]['content'])['messages'][-1]
            row = dict(source_id=message['id'], topic='delivery_reproduction_steps', scope_type='global',
                       scope='通用', duration='long_term', text='交付时附上复现步骤，除非我明确要求省略。',
                       evidence=message['text'], explicit=True, action='upsert')
            return {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps({'preferences': [row]})}}]}
        with patch.object(llm, '_post', side_effect=transport):
            self.assertEqual(learning.drain_once(), 1)
        item, = prefs.list_items()
        self.assertEqual(requests[0]['model'], 'glm-4.7-flash')
        self.assertIn('除非我明确要求省略', item['text'])
        self.assertIn(item['text'], prefs.context('检查交付物。'))
        proof, = learning.evidence(item['id'])
        self.assertEqual(proof['text'], llm.prepare(source))

    def test_worker_status_includes_project_progress_without_source_text(self):
        self.send('以后交付附上复现步骤。')
        value = service.status()
        self.assertEqual(value['model'], 'glm-4.7-flash')
        self.assertEqual(value['projects'][0]['pending'], 1)
        self.assertNotIn('复现步骤', json.dumps(value, ensure_ascii=False))

    def test_question_cannot_be_forced_into_active_preference(self):
        source = '以后都用简短回答吗？'
        row = dict(source_id='a'*64, topic='response_length', scope_type='global', scope='通用',
                   duration='long_term', text='回答尽量简洁。', evidence=source, explicit=True, action='upsert')
        self.assertEqual(llm.validate({'preferences': [row]}, [{'id':'a'*64, 'text':source}]), [])

    def test_normal_taste_and_directive_with_exception_are_different(self):
        source = '今后交付附步骤，除非我明确说这次不要。'
        row = dict(source_id='a'*64, topic='delivery_reproduction_steps', scope_type='global', scope='通用',
                   duration='long_term', text='交付附步骤，除非我明确说这次不要。', evidence=source, explicit=True, action='upsert')
        rows = llm.validate({'preferences': [row]}, [{'id':'a'*64,'text':source}])
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]['explicit'])


if __name__ == '__main__':
    unittest.main()
