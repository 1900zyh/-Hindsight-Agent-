"""Run with python -I -B -X utf8 test_manager.py. Never import the real prefs module."""

import importlib.util
import runpy
import sys
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch


MANAGER = Path(__file__).resolve().with_name('manager.py')


def record(key, text, status='active'):
    return dict(id=key, text=text, topic='delivery_format', scope='通用', status=status, score=84, projects=3,
                reason='示例依据', updated='2026-01-01T12:33:42+08:00', sync='local', manual=False)


class EditorTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('codex_prefs.manager', MANAGER)
        module = importlib.util.module_from_spec(spec)
        self.db = Mock(spec_set=['enabled', 'set_enabled', 'list_items', 'ignored_count', 'pending_count',
                                 'save', 'remove', 'sync'])
        package = ModuleType('codex_prefs')
        package.__path__ = []
        package.prefs = self.db
        self.activity = package.activity = Mock(spec_set=['recent', 'describe'])
        self.activity.recent.return_value = []
        self.activity.describe.side_effect = lambda row: {'candidate': '候选已更新', 'active': '偏好已生效',
            'database_error': '本地读取失败', 'skipped': '本轮跳过', 'no_match': '未发现新偏好',
            'loaded': '插件已加载', 'synced': '已同步'}[row['reason']]
        self.modules = {'codex_prefs': package, 'codex_prefs.prefs': self.db, 'codex_prefs.activity': self.activity}
        self.db.enabled.return_value = True
        self.db.ignored_count.return_value = 2
        self.db.pending_count.return_value = 0
        self.db.sync.return_value = 0
        self.records = [record('a', '模拟简短回答'), record('b', '模拟代码缩进', 'candidate')]
        self.db.list_items.side_effect = lambda: [item.copy() for item in self.records]
        with patch.dict(sys.modules, self.modules):
            spec.loader.exec_module(module)
            self.assertIs(module._activity_source(), self.activity)
        # The GUI and its worker threads outlive the package stub above.
        module._activity_source = Mock(return_value=self.activity)
        self.assertIs(module.prefs, self.db)
        self.prompts = module.messagebox = Mock()
        profile = patch.object(tk.Tk, 'readprofile', return_value=None)
        profile.start()
        self.addCleanup(profile.stop)
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            if 'display' in str(error).lower():
                self.skipTest('Desktop tests require a display')
            raise
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.ui = module.Manager(self.root)
        self.root.update_idletasks()
        self.prompts.askyesno.assert_not_called()
        self.db.sync.assert_not_called()
        self.assertFalse(self.root.winfo_ismapped())

    def wait_sync(self):
        timeout = time.monotonic() + 3
        while self.ui.syncing and time.monotonic() < timeout:
            self.root.update()
            time.sleep(.01)
        self.assertFalse(self.ui.syncing)

    def test_learning_status_uses_local_counts_and_project_progress(self):
        service = ModuleType('codex_prefs.service')
        service.status = Mock(return_value=dict(enabled=True, model='glm-4.7-flash',
            counts={'ready': 4, 'done': 8,'paused':2}, projects=[dict(project_name='模拟项目', total=12, pending=4)],
            input_source='project_facts',diagnostics=[dict(stage='origin_missing',outcome='candidate',total=2)],
            meta={'last_error': 'rate_limited'}, worker={'recent': True}))
        package = self.modules['codex_prefs']
        package.service = service
        with patch.dict(sys.modules, {**self.modules, 'codex_prefs.service': service}):
            self.ui.learning_btn.invoke()
        service.status.assert_called_once_with()
        windows = [w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)
                   and w.title() == 'Codex 个人偏好学习状态']
        self.assertEqual(len(windows), 1)
        window = windows[0]
        body = next(w for w in window.winfo_children() if isinstance(w, tk.Text))
        text = body.get('1.0', 'end')
        self.assertIn('glm-4.7-flash', text)
        self.assertIn('模拟项目', text)
        self.assertIn('等待识别  4', text)
        self.assertIn('rate_limited', text)
        self.assertIn('已暂停，保留任务  2',text)
        self.assertIn('未找到可核验的用户原话',text)
        window.destroy()

    def test_reason_dialog_includes_local_redacted_evidence(self):
        learning = ModuleType('codex_prefs.learning')
        learning.evidence = Mock(return_value=[dict(project='模拟项目', at=1700000000,
            text='以后交付附上示意图。', action='upsert')])
        self.modules['codex_prefs'].learning = learning
        self.ui.select(self.records[0])
        with patch.dict(sys.modules, {**self.modules, 'codex_prefs.learning': learning}):
            self.ui._show_reason()
        learning.evidence.assert_called_once_with('a')
        self.assertIn('以后交付附上示意图', self.prompts.showinfo.call_args.args[1])

    def wait_activity(self):
        timeout = time.monotonic() + 3
        while self.ui.activity_busy and time.monotonic() < timeout:
            self.root.update()
            time.sleep(.01)
        self.assertFalse(self.ui.activity_busy)

    def test_recent_activity_distinguishes_conversation_and_sync(self):
        self.wait_activity()
        self.assertIn('没有对话', self.ui.last_event['text'])
        self.activity.recent.return_value = [
            dict(at=1700000010000, event='sync', result='ok', reason='synced', ms=201),
            dict(at=1700000009000, event='stop', result='ok', reason='candidate', ms=36),
            dict(at=1700000005000, event='prompt', result='error', reason='database_error', ms=15),
            dict(at=1700000003000, event='prompt', result='skipped', reason='skipped', ms=9),
            dict(at=1700000001000, event='load', result='ok', reason='loaded', ms=5),
        ]
        self.ui.activity_btn.invoke()
        self.wait_activity()
        self.activity.recent.assert_called_with(limit=20)
        stamp = time.strftime('%m-%d %H:%M:%S', time.localtime(1700000009))
        for fragment in ('候选已更新', stamp, '36 毫秒'):
            self.assertIn(fragment, self.ui.last_event['text'])
        table = self.ui.activity_table
        rows = [table.item(key, 'values') for key in table.get_children()]
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[0][1:], ('同步', '成功', '已同步', '201 毫秒'))
        self.assertEqual(rows[1][0], stamp)
        self.assertEqual(rows[2][2:4], ('失败', '本地读取失败'))
        self.assertEqual(rows[3][2], '跳过')
        self.assertEqual(rows[4][1], '插件加载')
        window = self.ui.activity_window
        self.ui.activity_btn.invoke()
        self.assertIs(self.ui.activity_window, window)
        window.destroy()
        self.wait_activity()
        self.db.sync.assert_not_called()

    def test_only_load_record_and_unavailable_reader_are_distinct(self):
        self.wait_activity()
        self.activity.recent.return_value = [dict(at=1700000001000, event='load', result='ok', reason='loaded', ms=5)]
        self.ui.refresh()
        self.wait_activity()
        self.assertIn('最近事件', self.ui.last_event['text'])
        self.assertNotIn('最近处理', self.ui.last_event['text'])
        self.assertIn('插件已加载', self.ui.last_event['text'])
        with patch.object(threading.Thread, 'start', side_effect=RuntimeError('private-fixture')):
            self.ui.refresh()
        self.wait_activity()
        self.assertIn('暂不可用', self.ui.last_event['text'])
        self.assertNotIn('private-fixture', self.ui.last_event['text'])
        self.assertTrue(self.ui.ready)

    def test_activity_summary_shows_real_result(self):
        self.wait_activity()
        for result, reason, detail in (('ok', 'no_match', '未发现新偏好'), ('ok', 'active', '偏好已生效'),
                                       ('skipped', 'skipped', '本轮跳过'), ('error', 'database_error', '本地读取失败')):
            self.activity.recent.return_value = [dict(at=1700000009000, event='stop', result=result,
                                                      reason=reason, ms=3)]
            self.ui._refresh_activity()
            self.wait_activity()
            self.assertIn(detail, self.ui.last_event['text'])

    def test_failed_activity_does_not_block_edits_or_expose_diagnostics(self):
        self.wait_activity()
        release = threading.Event()
        self.addCleanup(release.set)

        def fail(limit):
            if threading.current_thread() is threading.main_thread():
                raise AssertionError('running on GUI thread')
            release.wait(2)
            raise OSError('private-fixture')

        self.activity.recent.side_effect = fail
        self.ui.activity_btn.invoke()
        self.ui.scope.set('编辑中')
        self.assertTrue(self.ui.ready and self.ui.dirty())
        release.set()
        self.wait_activity()
        self.assertIn('暂不可用', self.ui.last_event['text'])
        self.assertNotIn('private-fixture', self.ui.activity_note['text'])
        self.assertEqual(self.ui.values()[0], '编辑中')
        self.assertEqual(self.ui.save_btn['state'], 'normal')
        self.assertEqual(self.ui.activity_table.get_children(), ())
        self.assertEqual(self.ui.queued['text'], '待同步 0 项')
        self.db.sync.assert_not_called()

    def test_local_only_technical_preference_and_scope_aliases(self):
        self.ui.new_btn.invoke()
        hints = [w['text'] for w in self.ui.topic.master.winfo_children() if isinstance(w, tk.Label)]
        self.assertTrue(any('别名用 | 分隔' in label for label in hints))
        value, aliases = r'日志目录用 D:\example', '摄影|拍照|相机'
        self.ui.text.insert('1.0', value)
        self.ui.scope.set(aliases)
        self.assertIn('建议选仅本机', self.ui.privacy_note['text'])
        self.assertTrue(self.ui.dirty())
        self.ui.local_check.invoke()
        self.assertIn('Codex 模型上下文', self.ui.privacy_note['text'])
        self.records.append(dict(record('c', value), manual=True, local_only=True, scope=aliases))
        self.db.save.side_effect = None
        self.db.save.return_value = 'c'
        self.ui.save_btn.invoke()
        self.db.save.assert_called_with(value, aliases, item_id=None, local_only=True)
        self.db.sync.assert_not_called()
        self.assertFalse(self.ui.dirty())
        self.assertTrue(self.ui.local_only.get())
        self.assertIn('仅本机', self.ui.cloud['text'])
        self.ui.local_check.invoke()
        self.assertTrue(self.ui.dirty())
        self.ui.reset_btn.invoke()
        self.assertTrue(self.ui.local_only.get())
        self.assertFalse(self.ui.dirty())
        self.ui.new_btn.invoke()
        self.assertFalse(self.ui.local_only.get())

    def test_manual_path_is_allowed_without_forcing_local_only(self):
        self.ui.new_btn.invoke()
        text = r'日志目录用 D:\example'
        self.ui.text.insert('1.0', text)
        self.ui.scope.set('日志')
        self.records.append(dict(record('c', text), manual=True, scope='日志'))
        self.db.save.return_value = 'c'
        self.assertFalse(self.ui.local_only.get())
        self.ui.save_btn.invoke()
        self.db.save.assert_called_once_with(text, '日志', item_id=None)
        self.wait_sync()
        self.db.sync.assert_called_once_with()
        self.prompts.showwarning.assert_not_called()

    def test_existing_preference_can_switch_storage_without_retyping(self):
        self.ui.local_check.invoke()
        self.assertTrue(self.ui.dirty())
        self.assertIn('移除', self.ui.privacy_note['text'])
        self.records[0].update(local_only=True, manual=True)
        self.db.pending_count.return_value = 1
        self.db.save.return_value = 'a'
        self.ui.save_btn.invoke()
        self.db.save.assert_called_once_with('模拟简短回答', '通用', item_id='a', local_only=True)
        self.wait_sync()
        self.db.sync.assert_called_once_with()  # Withdraw the old mirror by ID.
        self.assertEqual(self.ui.queued['text'], '待同步 1 项')
        self.assertTrue(self.ui.local_only.get())
        self.ui.local_check.invoke()
        self.assertIn('会使用外部向量化服务', self.ui.privacy_note['text'])
        self.records[0].update(local_only=False, sync='synced')
        self.db.pending_count.return_value = 0
        self.ui.save_btn.invoke()
        self.db.save.assert_called_with('模拟简短回答', '通用', item_id='a')
        self.wait_sync()
        self.assertFalse(self.ui.local_only.get())
        self.assertEqual(self.ui.cloud['text'], '已同步')

    def test_layout(self):
        self.check_layout([(1000, 680), (880, 625), (1270, 850)])

    def test_compact_layout(self):
        with patch.object(tk.Tk, 'winfo_fpixels', return_value=96 * .8):
            self.check_layout([(880, 625)])

    def check_layout(self, dimensions):
        # Simulate layout events on a withdrawn window, without displaying it.
        def layout(root, widget):
            for child in widget.winfo_children():
                if child.winfo_manager() == 'pack':
                    child.pack_configure()
                elif child.winfo_manager() == 'grid':
                    child.grid_configure()
            widget.event_generate('<Configure>', width=widget.winfo_width(), height=widget.winfo_height())
            root.update_idletasks()
            for child in widget.winfo_children():
                layout(root, child)

        for width, height in dimensions:
            self.records[0].update(score=100, topic='target_platform', reason='模拟很长的识别依据 ABC ' * 12)
            root = tk.Tk()
            root.withdraw()
            self.addCleanup(root.destroy)
            ui = type(self.ui)(root)
            root.geometry(f'{ui.px(width)}x{ui.px(height)}')
            root.update_idletasks()
            layout(root, root)
            # Withdrawn Tk windows may suppress child Configure notifications.
            ui.show_details()
            ui.render()
            root.update_idletasks()
            self.assertFalse(root.winfo_ismapped())
            self.assertEqual(root.winfo_geometry().split('+')[0], f'{ui.px(width)}x{ui.px(height)}')
            for control in (ui.text, ui.combo, ui.reason, ui.save_btn, ui.canvas, ui.state, ui.toggle_btn,
                            ui.scope_note, ui.privacy_note, ui.topic, *ui.stats, ui.local_check, ui.activity_btn,
                            ui.last_event, ui.queued):
                self.assertGreaterEqual(control.winfo_width(), control.winfo_reqwidth(), control)
                self.assertGreaterEqual(control.winfo_height(), control.winfo_reqheight(), control)
            lines = ui.reason['text'].splitlines()
            self.assertEqual(len(lines), 2)
            self.assertTrue(lines[0].endswith('…'))
            self.assertIn('三个不同项目出现后生效', lines[1])
            for line in lines:
                self.assertLessEqual(ui.small.measure(line), ui.reason.winfo_width())
            summaries = [ui.canvas.itemcget(i, 'text') for i in ui.canvas.find_all() if ui.canvas.type(i) == 'text']
            self.assertTrue(any('识别分 100' in s for s in summaries))
            self.assertFalse(any('%' in s for s in summaries))
            self.assertEqual(ui.stats[0]['text'], '100')
            ui._show_reason()
            detail = self.prompts.showinfo.call_args.args[1]
            self.assertIn(self.records[0]['reason'], detail)
            self.assertIn('分值不表示概率', detail)

    def test_script_entry_point(self):
        # Run the actual __main__ branch with a hidden Tk window and a fake preference store.
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        self.db.reset_mock()
        started = threading.Event()
        self.activity.recent.side_effect = lambda **_: started.set() or []
        with patch.dict(sys.modules, {'prefs': self.db, 'activity': self.activity, 'ctypes': Mock()}), \
                patch.object(sys, 'path', sys.path.copy()), patch.object(tk, 'Tk', return_value=root), \
                patch.object(root, 'deiconify') as show, patch.object(root, 'mainloop') as loop:
            runpy.run_path(str(MANAGER), run_name='__main__')
            self.assertTrue(started.wait(2))
            self.assertEqual(Path(sys.path[0]), MANAGER.parent)
        root.update_idletasks()
        self.assertIn('Codex 个人偏好', root.title())
        show.assert_called_once_with()
        loop.assert_called_once_with()
        self.assertFalse(root.winfo_ismapped())
        self.db.list_items.assert_called_once_with()
        self.db.sync.assert_not_called()

    def test_codex_scope(self):
        self.assertIn('Codex 个人偏好', self.root.title())
        header = self.ui.state.master
        labels = [child['text'] for group in header.winfo_children() for child in group.winfo_children()
                  if isinstance(child, tk.Label)]
        self.assertIn('Codex 个人偏好', labels)
        description = ' '.join(labels)
        for phrase in ('仅在本机 Codex 各项目间共享', '不与 DSH 等其他智能体共享'):
            self.assertIn(phrase, description)
        for phrase in ('候选仅保存在本机', '项目原始记录不受影响', '会使用外部向量化服务'):
            self.assertIn(phrase, self.ui.privacy_note['text'])

    def test_topic_labels_and_search(self):
        self.records[0]['topic'] = 'target_platform'
        self.records[1]['topic'] = 'learned-synthetic-id'
        self.ui.refresh()
        for category, key in [('其他偏好', 'b'), ('交付终端', 'a')]:
            self.ui.query.set(category)
            self.assertEqual([item['id'] for item in self.ui.visible], [key])
            self.assertIn(category, self.ui.topic['text'])
        self.ui.query.set('synthetic-id')
        self.assertEqual(self.ui.visible, [])
        self.db.sync.assert_not_called()

    def test_technical_and_delivery_categories_are_searchable(self):
        for key, category in [('github_delivery', 'GitHub 交付'), ('terminal_shell', '终端'),
                              ('frontend_framework', '前端框架'), ('python_test', 'Python 测试'),
                              ('mention_style', '提及方式')]:
            with self.subTest(topic=key):
                self.ui.query.set('')
                self.records[0]['topic'] = key
                self.ui.refresh()
                self.ui.query.set(category)
                self.assertEqual([row['id'] for row in self.ui.visible], ['a'])
                self.assertIn(category, self.ui.topic['text'])

    def test_candidate(self):
        self.records[1]['projects'] = 1
        self.ui.refresh()
        self.ui.filter('candidate')
        self.assertEqual(self.ui.current['id'], 'b')
        self.assertEqual(self.ui.save_btn['text'], '确认并保存')
        self.assertEqual(self.ui.ignored['text'], '已忽略 2 条')
        self.assertEqual(self.ui.stats[1]['text'], '1/3 个')
        self.ui._fit_reason(1000)
        self.assertIn('三个不同项目出现后生效', self.ui.reason['text'])
        self.assertEqual(self.ui.tabs['candidate']['text'], '候选 1')
        self.assertEqual(self.ui.tabs['active']['text'], '已生效 1')
        self.assertEqual(self.ui.stats[2]['text'], '2026-01-01 12:33')
        self.db.save.side_effect = lambda *args, **kwargs: self.records[1].update(status='active')
        self.ui.save_btn.invoke()
        self.db.save.assert_called_once_with('模拟代码缩进', '通用', item_id='b')
        self.wait_sync()
        self.assertEqual(self.ui.current['status'], 'active')

    def test_paused_learning_allows_manual_confirmation(self):
        self.db.enabled.return_value = False
        self.ui.toggle_btn.invoke()
        self.ui.filter('candidate')
        self.assertEqual(self.ui.save_btn['state'], 'normal')
        self.db.save.side_effect = lambda *args, **kwargs: self.records[1].update(status='active')
        self.ui.save_btn.invoke()
        self.wait_sync()
        self.db.save.assert_called_once_with('模拟代码缩进', '通用', item_id='b')
        self.db.sync.assert_called_once_with()
        self.db.set_enabled.assert_called_once_with(False)
        self.assertFalse(self.ui.active)
        self.assertEqual(self.ui.current['status'], 'active')

    def test_edit_and_remove(self):
        self.ui.scope.set('测试场景')
        self.prompts.askyesno.return_value = False
        self.ui.new()
        self.assertEqual(self.ui.scope.get(), '测试场景')
        self.db.save.return_value = 'a'
        self.ui.save_btn.invoke()
        self.db.save.assert_called_once_with('模拟简短回答', '测试场景', item_id='a')
        self.wait_sync()
        self.ui.remove()
        self.db.remove.assert_not_called()
        self.assertIn('Codex', self.prompts.askyesno.call_args.args[0])
        self.assertIn('各项目的原始记录会保留', self.prompts.askyesno.call_args.kwargs['detail'])
        self.prompts.askyesno.return_value = True
        self.db.remove.side_effect = lambda key: self.records.pop(0)
        self.ui.remove_btn.invoke()
        self.wait_sync()
        self.db.remove.assert_called_once_with('a')
        self.assertEqual(self.ui.current['id'], 'b')
        self.prompts.askyesno.return_value = False
        self.ui.remove()
        self.assertIn('未跨项目共享', self.prompts.askyesno.call_args.kwargs['detail'])
        self.db.remove.assert_called_once_with('a')

    def test_pending_removal_survives_refresh(self):
        self.records.pop()  # Leave one active preference and no candidates.
        self.ui.refresh()
        self.prompts.askyesno.return_value = True
        self.db.remove.side_effect = lambda key: self.records.pop()
        self.db.pending_count.return_value = 1
        self.db.sync.return_value = 1
        self.ui.remove_btn.invoke()
        self.wait_sync()
        self.assertEqual(self.ui.items, [])
        self.assertIn('1 项待同步', self.ui.notice['text'])
        self.ui.refresh()
        self.assertEqual(self.ui.pending, 1)
        self.assertIn('1 项待同步', self.ui.notice['text'])
        self.db.pending_count.return_value = 0
        self.db.sync.return_value = 0
        self.ui.sync_btn.invoke()
        self.wait_sync()
        self.assertIn('没有待同步项', self.ui.notice['text'])

    def test_empty_and_validation(self):
        self.records.clear()
        self.ui.refresh()
        self.assertIsNone(self.ui.current)
        self.ui.text.insert('1.0', '示' * 121)
        self.ui.save()
        self.db.save.assert_not_called()
        self.ui.edit(None)
        self.ui.text.insert('1.0', '模拟新偏好')
        self.ui.scope.set('示' * 25)
        self.ui.save()
        self.db.save.assert_not_called()
        self.ui.scope.set('通用')
        self.db.save.side_effect = ValueError('模拟校验未通过')
        self.ui.save()
        self.assertEqual(self.prompts.showwarning.call_count, 3)
        self.db.sync.assert_not_called()
        self.db.save.side_effect = lambda text, scope, item_id: self.records.append(record('c', text))
        self.ui.save()
        self.wait_sync()
        self.assertEqual(self.ui.current['id'], 'c')

    def test_toggle_and_search(self):
        self.db.enabled.return_value = False
        self.ui.toggle_btn.invoke()
        self.db.set_enabled.assert_called_once_with(False)
        self.assertEqual(self.ui.toggle_btn['text'], '恢复')
        self.assertIn('Codex 已暂停学习和应用个人偏好', self.ui.notice['text'])
        self.assertIn('项目记录均保留', self.ui.notice['text'])
        self.db.enabled.return_value = True
        self.ui.toggle_btn.invoke()
        self.db.set_enabled.assert_called_with(True)
        self.assertIn('Codex 已恢复学习和应用个人偏好', self.ui.notice['text'])
        self.ui.query.set('代码')
        self.assertEqual(len(self.ui.visible), 1)
        self.assertIn('交付格式', self.ui.topic['text'])
        self.ui.query.set('交付')
        self.assertEqual(len(self.ui.visible), 2)
        self.records[1]['topic'] = 'unknown_name'
        self.ui.query.set('')
        self.ui.refresh()
        self.ui.select(self.ui.items[1])
        self.assertEqual(self.ui.topic['text'], '')
        self.db.sync.assert_not_called()

    def test_read_error_disables_actions_until_refresh(self):
        self.db.list_items.side_effect = OSError('simulated read failure')
        self.ui.refresh()
        self.assertIn('读取 Codex 偏好失败', self.ui.notice['text'])
        for button in (self.ui.toggle_btn, self.ui.new_btn, self.ui.remove_btn,
                       self.ui.save_btn, self.ui.sync_btn):
            self.assertEqual(button['state'], 'disabled')
            button.invoke()
        self.db.save.assert_not_called()
        self.db.remove.assert_not_called()
        self.db.sync.assert_not_called()
        self.db.set_enabled.assert_not_called()
        self.db.list_items.side_effect = lambda: self.records.copy()
        self.ui.refresh()
        self.assertTrue(self.ui.ready)
        self.assertEqual(self.ui.new_btn['state'], 'normal')

    def test_async_sync_and_failure(self):
        event = threading.Event()

        def worker():
            if threading.current_thread() is threading.main_thread():
                raise AssertionError('sync ran on the GUI thread')
            event.wait(1)
            return 2

        self.db.sync.side_effect = worker
        self.db.pending_count.return_value = 2
        self.ui.sync()
        self.ui.sync()
        self.ui.text.insert('end', '继续编辑')
        event.set()
        self.wait_sync()
        self.assertEqual(self.db.sync.call_count, 2)
        self.assertIn('2 项待同步', self.ui.notice['text'])
        self.assertIn('继续编辑', self.ui.values()[1])
        self.db.sync.side_effect = OSError()
        self.ui.sync()
        self.wait_sync()
        self.assertIn('同步失败', self.ui.notice['text'])
        self.assertIn('2 项待同步', self.ui.notice['text'])
        self.assertTrue(self.ui.dirty())


if __name__ == '__main__':
    unittest.main(verbosity=2)
