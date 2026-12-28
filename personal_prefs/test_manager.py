"""Run with python -I -B -X utf8 test_manager.py. Never import the real prefs module."""

import importlib.util
import runpy
import sys
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


def record(key, text, status='active'):
    return dict(id=key, text=text, topic='delivery_format', scope='通用', status=status, score=84, projects=3,
                reason='示例依据', updated='2026-01-01T12:33:42+08:00', sync='local', manual=False)


class EditorTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('_test_manager', Path(__file__).with_name('manager.py'))
        module = importlib.util.module_from_spec(spec)
        self.db = Mock()
        self.db.enabled.return_value = True
        self.db.ignored_count.return_value = 2
        self.db.pending_count.return_value = 0
        self.db.sync.return_value = 0
        self.records = [record('a', '模拟简短回答'), record('b', '模拟代码缩进', 'candidate')]
        self.db.list_items.side_effect = lambda: [item.copy() for item in self.records]
        with patch.dict(sys.modules, {'prefs': self.db}), patch.object(sys, 'path', sys.path.copy()):
            spec.loader.exec_module(module)
        self.prompts = module.messagebox = Mock()
        self.root = tk.Tk()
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
                            ui.scope_note, ui.privacy_note, ui.topic, *ui.stats):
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
        with patch.dict(sys.modules, {'prefs': self.db, 'ctypes': Mock()}), \
                patch.object(sys, 'path', sys.path.copy()), patch.object(tk, 'Tk', return_value=root), \
                patch.object(root, 'deiconify') as show, patch.object(root, 'mainloop') as loop:
            runpy.run_path(str(Path(__file__).with_name('manager.py')), run_name='__main__')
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
        for phrase in ('仅在本机 Codex 各项目间共享', '不与其他智能体共享'):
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

    def test_candidate(self):
        self.ui.filter('candidate')
        self.assertEqual(self.ui.current['id'], 'b')
        self.assertEqual(self.ui.save_btn['text'], '确认并保存')
        self.assertEqual(self.ui.ignored['text'], '已忽略 2 条')
        self.assertEqual(self.ui.stats[2]['text'], '2026-01-01 12:33')
        self.db.save.side_effect = lambda *args, **kwargs: self.records[1].update(status='active')
        self.ui.save_btn.invoke()
        self.db.save.assert_called_once_with('模拟代码缩进', '通用', item_id='b')
        self.wait_sync()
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
