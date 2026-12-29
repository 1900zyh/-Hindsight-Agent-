"""Windows desktop editor for Codex personal preferences."""

import ctypes
import queue
import sys
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import font, messagebox, ttk

if __package__:
    from . import prefs
else:
    # A pythonw -I shortcut starts this file with no project path on sys.path.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import prefs


BG, PAPER, LINE = '#f2f5f8', '#ffffff', '#dde5eb'
INK, MUTED, FAINT = '#172b3c', '#53697d', '#f0f4f7'
TEAL, DARK, MINT = '#08766c', '#05574f', '#e4f5f0'
AMBER, CREAM, RED = '#925211', '#fff3dd', '#ae353d'
SYNC = {'synced': '已同步', 'pending': '待同步', 'local': '仅本地'}
EVENTS = {'prompt': '提问', 'stop': '回合结束', 'load': '插件加载', 'sync': '同步', 'learn': '大模型识别'}
RESULTS = {'ok': ('成功', TEAL), 'skipped': ('跳过', AMBER), 'error': ('失败', RED)}
TOPICS = {'response_length': '回答详略', 'response_language': '回复语言', 'ui_style': '界面风格',
          'parallelism': '并行方式', 'writing_style': '写作风格', 'delivery_format': '交付格式',
          'exe_packaging': '打包限制', 'github_delivery': 'GitHub 交付', 'target_platform': '交付终端',
          'mention_style': '提及方式', 'terminal_shell': '终端', 'frontend_framework': '前端框架',
          'python_test': 'Python 测试', 'custom': '自定义'}
ACTIVATION = '明确长期要求直接生效，普通候选在三个不同项目出现后生效。'


def topic_label(topic):
    if isinstance(topic, str) and topic.startswith('llm-'):
        return '大模型偏好'
    if isinstance(topic, str) and topic.startswith('learned-'):
        return '其他偏好'
    return TOPICS.get(topic, '')


def timestamp(value):
    try:
        return datetime.fromisoformat(value).strftime('%Y-%m-%d %H:%M')
    except (ValueError, TypeError):
        return '—'


def fit(value, face, width):
    """Clip by rendered width so mixed CJK and Latin labels fit in one row."""
    value = ' '.join(value.split())
    if face.measure(value) <= width:
        return value
    lo, hi = 0, len(value)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if face.measure(value[:mid] + '…') <= width:
            lo = mid
        else:
            hi = mid - 1
    return value[:lo] + '…'


def _activity_source():
    if __package__:
        from . import activity
    else:
        import activity
    return activity


def _read_activity(results):
    """Read a bounded, local summary without blocking Tk or retaining a window."""
    try:
        source = _activity_source()
        rows = []
        for record in source.recent(limit=20):
            event, result = record['event'], record['result']
            if event not in EVENTS or result not in RESULTS:
                continue
            at = datetime.fromtimestamp(record['at'] / 1000).strftime('%m-%d %H:%M:%S')
            rows.append((at, event, result, source.describe(record), int(record['ms'])))
        results.put(rows)
    except Exception:
        # Diagnostics are optional. Never display raw errors, paths or record fields.
        results.put(None)


class Manager:
    def __init__(self, root):
        self.root = root
        width, height = root.winfo_screenwidth(), root.winfo_screenheight()
        self.scale = max(.8, min(root.winfo_fpixels('1i') / 96, (width - 50) / 900, (height - 88) / 620))
        p = self.px
        w, h = min(p(1000), width - 40), min(p(680), height - 88)
        root.title('Codex 个人偏好  ·  Hindsight')
        root.geometry(f'{w}x{h}+{(width-w)//2}+{max(0, (height-h)//2 - 20)}')
        root.minsize(min(w, p(880)), min(h, p(625)))
        root.configure(bg=BG)
        self.small, self.body, self.bold, self.heading, self.title = [
            font.Font(root=root, family='Microsoft YaHei UI', size=-p(size), weight=weight)
            for size, weight in [(13, 'normal'), (14, 'normal'), (14, 'bold'), (18, 'bold'), (22, 'bold')]
        ]
        self.items, self.visible = [], []
        self.current = None
        self.original = ('通用', '')
        self.original_local = False
        self.tab, self.ready, self.active = 'all', False, False
        self.pending, self.syncing, self.again = 0, False, False
        self.results = queue.SimpleQueue()
        self.activity_results = queue.SimpleQueue()
        self.activity_rows = []
        self.activity_window = None
        self.activity_timer = None
        self.activity_busy = False
        self._header()
        self._activity_bar()
        self._footer()
        main = tk.Frame(root, bg=BG)
        main.pack(fill='both', expand=True, padx=p(22))
        main.columnconfigure(0, minsize=p(318), weight=1)
        main.columnconfigure(1, minsize=p(500), weight=3)
        main.rowconfigure(0, weight=1)
        self._sidebar(self._card(main, 0))
        self._editor(self._card(main, 1))
        self.refresh()
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.bind('<Control-s>', lambda _: self.save_btn.invoke())
        root.bind('<Control-n>', lambda _: self.new_btn.invoke())
        root.bind('<F5>', lambda _: self.refresh())
        root.bind('<Destroy>', self._cancel_activity, add='+')

    def px(self, value):
        return round(self.scale * value)

    def label(self, parent, text='', face=None, color=INK, **options):
        return tk.Label(parent, text=text, font=face or self.body, fg=color, bg=parent['bg'],
                        anchor='w', padx=0, pady=0, **options)

    def button(self, parent, text, command, primary=False, color=INK):
        return tk.Button(parent, text=text, command=command, font=self.bold if primary else self.body,
                         fg=PAPER if primary else color, bg=TEAL if primary else FAINT,
                         activebackground=DARK if primary else LINE, activeforeground=PAPER if primary else INK,
                         disabledforeground='#b0d4cf' if primary else '#899aa8', relief='flat', bd=0,
                         cursor='hand2', padx=self.px(13), pady=self.px(6), highlightthickness=0)

    def _card(self, parent, column):
        card = tk.Frame(parent, bg=PAPER, highlightthickness=1, highlightbackground=LINE)
        card.grid(row=0, column=column, sticky='nsew', padx=(self.px(16) if column else 0, 0))
        return card

    def _header(self):
        p = self.px
        bar = tk.Frame(self.root, bg=BG)
        bar.pack(fill='x', padx=p(23), pady=(p(10), p(8)))
        mark = tk.Canvas(bar, width=p(44), height=p(44), bg=TEAL, highlightthickness=0)
        mark.pack(side='left', padx=(0, p(13)))
        for x, y in ((17, 13), (27, 22), (19, 31)):
            mark.create_line(p(10), p(y), p(34), p(y), fill=PAPER, width=p(2))
            mark.create_oval(p(x-3), p(y-3), p(x+3), p(y+3), fill=TEAL, outline=PAPER, width=p(2))
        titles = tk.Frame(bar, bg=BG)
        titles.pack(side='left')
        self.label(titles, 'Codex 个人偏好', self.title).pack(anchor='w')
        self.scope_note = self.label(titles, '已生效的偏好仅在本机 Codex 各项目间共享，不与 DSH 等其他智能体共享。',
                                     self.small, MUTED)
        self.scope_note.pack(anchor='w')
        self.button(bar, '刷新', self.refresh).pack(side='right')
        self.toggle_btn = self.button(bar, '暂停', self.toggle, color=TEAL)
        self.toggle_btn.pack(side='right', padx=p(6))
        self.state = self.label(bar, face=self.small)
        self.state.pack(side='right', padx=p(8))

    def _activity_bar(self):
        p = self.px
        bar = tk.Frame(self.root, bg=PAPER, padx=p(11), pady=p(4), highlightthickness=1, highlightbackground=LINE)
        bar.pack(fill='x', padx=p(22), pady=(0, p(10)))
        self.activity_btn = self.button(bar, '运行记录', self._open_activity, color=TEAL)
        self.activity_btn.configure(font=self.small, pady=p(3))
        self.activity_btn.pack(side='right')
        self.learning_btn = self.button(bar, '学习状态', self._open_learning, color=TEAL)
        self.learning_btn.configure(font=self.small, pady=p(3))
        self.learning_btn.pack(side='right', padx=(0, p(8)))
        self.queued = self.label(bar, face=self.small, color=MUTED)
        self.queued.pack(side='right', padx=p(13))
        self.last_event = self.label(bar, '正在读取运行记录…', self.small, MUTED, width=1)
        self.last_event.pack(side='left', fill='x', expand=True)
        self.last_event.bind('<Configure>', lambda _: self._show_activity_summary())

    def _open_learning(self):
        try:
            if __package__:
                from . import service
            else:
                import service
            data = service.status()
            labels = {'waiting': '等待回合结束', 'ready': '等待识别', 'running': '正在识别',
                      'retry': '等待重试', 'paused': '已暂停，保留任务', 'done': '处理完成', 'cancelled': '已跳过'}
            lines = ['识别模型  ' + data['model'],
                     '主要来源  ' + ('项目事实记忆' if data.get('input_source')=='project_facts' else '用户会话'),
                     '学习方式  ' + ('大模型为主' if data['enabled'] else '本机兼容模式'),
                     '后台服务  ' + ('正在运行' if data.get('worker', {}).get('recent') else '暂无近期运行记录'),
                     '接口失败时保留队列重试，不切换其他模型。', '']
            lines.extend(labels.get(key, key) + '  ' + str(value) for key, value in data['counts'].items())
            lines.extend(['', '项目处理进度'])
            lines.extend((row['project_name'] or '未命名项目') + '  已采集 ' + str(row['total']) +
                         ' 条，待处理 ' + str(row['pending']) + ' 条' for row in data['projects'])
            errors = data.get('meta', {})
            if errors.get('last_error'):
                lines.extend(['', '最近错误代码  ' + errors['last_error']])
            if errors.get('provider_code'):
                lines.append('供应商错误代码  ' + errors['provider_code'])
            if errors.get('api_not_before'):
                lines.append('下次重试时间  ' + datetime.fromtimestamp(float(errors['api_not_before'])).strftime('%m-%d %H:%M:%S'))
            if data.get('input_source')=='project_facts':
                lines.extend(['', '事实采集错误数  '+errors.get('fact_scan_errors','尚未采集'),
                              '仅在发现偏好候选时核验对应用户原话。'])
                stage_labels={'discovery_empty':'模型未发现长期偏好','candidate_found':'已发现候选，等待原话核验',
                              'origin_missing':'未找到可核验的用户原话','verification_rejected':'原话未识别到对应偏好',
                              'verification_ambiguous':'原话核验结果不唯一或不匹配','verified':'已通过原话核验'}
                lines.extend(stage_labels.get(row['stage'],'其他核验结果')+'  '+str(row['total'])+
                             ' 条，处理结果 '+(labels.get(row['outcome']) or _activity_source().describe({'reason':row['outcome']}))
                             for row in data.get('diagnostics',[]))
            lines.extend(['', '仅发送必要的脱敏事实及核验片段。候选及证据留在本机。',
                          '此窗口不显示聊天原文、密钥或完整项目路径。'])
            window = tk.Toplevel(self.root, bg=BG)
            window.title('Codex 个人偏好学习状态')
            window.geometry('720x520')
            body = tk.Text(window, wrap='word', font=self.body, bg=PAPER, fg=INK, padx=18, pady=18)
            body.pack(fill='both', expand=True)
            body.insert('1.0', '\n'.join(lines))
            body.configure(state='disabled')
        except Exception:
            messagebox.showwarning('学习状态', '暂时无法读取学习状态，请稍后重试。', parent=self.root)

    def _cancel_activity(self, event):
        if event.widget is self.root and self.activity_timer is not None:
            self.root.after_cancel(self.activity_timer)
            self.activity_timer = None

    def _refresh_activity(self):
        if self.activity_busy:
            return
        if self.activity_timer is not None:
            self.root.after_cancel(self.activity_timer)
        self.activity_busy = True
        try:
            threading.Thread(target=_read_activity, args=(self.activity_results,), daemon=True,
                             name='codex-activity-reader').start()
        except RuntimeError:
            self.activity_results.put(None)
        self.activity_timer = self.root.after(40, self._poll_activity)

    def _poll_activity(self):
        previous = self.activity_rows
        try:
            self.activity_rows = self.activity_results.get_nowait()
        except queue.Empty:
            self.activity_timer = self.root.after(100, self._poll_activity)
            return
        self.activity_busy = False
        self._show_activity_summary()
        if previous != self.activity_rows:
            self._show_activity_rows()
        self.activity_timer = self.root.after(15000, self._refresh_activity)

    def _show_activity_summary(self):
        rows = self.activity_rows
        if rows:
            # Sync and load events should not hide the last conversation outcome.
            latest = next((row for row in rows if row[1] in ('prompt', 'stop')), None)
            at, event, result, detail, ms = latest or rows[0]
            title = '最近处理' if latest else '最近事件'
            label, color = RESULTS[result]
            text = f'{title}  {at}  ·  {EVENTS[event]}  ·  {label}  ·  {detail}  ·  {ms} 毫秒'
        elif rows is None:
            text, color = '运行记录暂不可用，可稍后刷新', AMBER
        else:
            text, color = '近期没有对话处理记录', MUTED
        width = self.last_event.winfo_width() - self.px(5)
        self.last_event.config(text=fit(text, self.small, width) if width > 1 else text, fg=color)

    def _open_activity(self):
        self._refresh_activity()
        if self.activity_window and self.activity_window.winfo_exists():
            self.activity_window.lift()
            return
        p = self.px
        window = self.activity_window = tk.Toplevel(self.root, bg=BG)
        window.title('Codex 运行记录')
        window.transient(self.root)
        window.minsize(p(735), p(330))
        window.bind('<Escape>', lambda _: window.destroy())
        window.bind('<F5>', lambda _: self._refresh_activity())
        top = tk.Frame(window, bg=BG)
        top.pack(fill='x', padx=p(16), pady=p(12))
        self.button(top, '刷新', self._refresh_activity, color=TEAL).pack(side='right')
        self.activity_note = self.label(top, face=self.small, color=MUTED)
        self.activity_note.pack(side='left')
        box = tk.Frame(window, bg=PAPER)
        box.pack(fill='both', expand=True, padx=p(16), pady=(0, p(16)))
        style = ttk.Style(window)
        style.configure('Codex.Treeview', font=self.small, rowheight=p(30), background=PAPER)
        style.configure('Codex.Treeview.Heading', font=self.bold)
        columns = ('时间', '事件', '结果', '说明', '耗时')
        table = self.activity_table = ttk.Treeview(box, style='Codex.Treeview', show='headings', columns=columns,
                                                  height=11, selectmode='browse')
        for key, width in zip(columns, (146, 92, 70, 422, 90)):
            table.heading(key, text=key, anchor='w')
            table.column(key, width=p(width), stretch=key == '说明')
        for key, (_, color) in RESULTS.items():
            table.tag_configure(key, foreground=color)
        scroll = ttk.Scrollbar(box, orient='vertical', command=table.yview)
        scroll.pack(side='right', fill='y')
        table.configure(yscrollcommand=scroll.set)
        table.pack(fill='both', expand=True)
        self._show_activity_rows()

    def _show_activity_rows(self):
        if not self.activity_window or not self.activity_window.winfo_exists():
            return
        rows = self.activity_rows
        table = self.activity_table
        table.delete(*table.get_children())
        if rows is None:
            self.activity_note.config(text='暂时无法读取本机运行记录，请稍后刷新。', fg=AMBER)
            return
        self.activity_note.config(text='最近 20 条事件，时间按本机显示。记录不含对话和偏好原文。' if rows
                                  else '尚无运行记录。', fg=MUTED)
        for at, event, result, detail, ms in rows:
            table.insert('', 'end', values=(at, EVENTS[event], RESULTS[result][0], detail, f'{ms} 毫秒'),
                         tags=(result,))

    def _footer(self):
        p = self.px
        bar = tk.Frame(self.root, bg=BG, height=p(45))
        bar.pack(side='bottom', fill='x', padx=p(23))
        bar.pack_propagate(False)
        self.sync_btn = self.button(bar, '立即同步', self.sync, color=TEAL)
        self.sync_btn.pack(side='right')
        self.ignored = self.label(bar, face=self.small, color=MUTED)
        self.ignored.pack(side='right', padx=p(10))
        self.notice = self.label(bar, face=self.small, color=MUTED)
        self.notice.pack(side='left', fill='x', expand=True)

    def _sidebar(self, card):
        p = self.px
        head = tk.Frame(card, bg=PAPER)
        head.pack(fill='x', padx=p(16), pady=p(14))
        self.label(head, '偏好列表', self.heading).pack(side='left')
        self.new_btn = self.button(head, '＋ 新增', self.new, True)
        self.new_btn.pack(side='right')
        search = tk.Frame(card, bg=FAINT, padx=p(9), pady=p(7))
        search.pack(fill='x', padx=p(16))
        self.label(search, '搜索', self.small, MUTED).pack(side='left', padx=(0, p(8)))
        self.query = tk.StringVar(card)
        tk.Entry(search, textvariable=self.query, relief='flat', bg=FAINT, fg=INK,
                 font=self.body, width=12).pack(side='left', expand=True, fill='x')
        self.query.trace_add('write', lambda *_: self.filter(self.tab))
        tabs = tk.Frame(card, bg=PAPER)
        tabs.pack(fill='x', padx=p(12), pady=p(10))
        self.tabs = {}
        for key in ('all', 'active', 'candidate'):
            control = self.button(tabs, '', lambda k=key: self.filter(k))
            control.configure(padx=p(5), font=self.small)
            control.pack(side='left', fill='x', expand=True)
            self.tabs[key] = control
        tk.Frame(card, bg=LINE, height=1).pack(fill='x')
        self.canvas = tk.Canvas(card, width=1, height=1, bg=PAPER, highlightthickness=0, takefocus=True)
        scrollbar = ttk.Scrollbar(card, orient='vertical', command=self.canvas.yview)
        scrollbar.pack(side='right', fill='y')
        self.canvas.configure(yscrollcommand=scrollbar.set, yscrollincrement=p(22))
        self.canvas.pack(fill='both', expand=True)
        self.canvas.bind('<Configure>', lambda _: self.render())
        self.canvas.bind('<Button-1>', self._click)
        self.canvas.bind('<MouseWheel>', lambda e: self.canvas.yview_scroll(-int(e.delta / 120) * 3, 'units'))
        self.canvas.bind('<Up>', lambda _: self._move(-1))
        self.canvas.bind('<Down>', lambda _: self._move(1))

    def _editor(self, card):
        p = self.px
        panel = tk.Frame(card, bg=PAPER)
        panel.pack(fill='both', expand=True, padx=p(23), pady=p(11))
        head = tk.Frame(panel, bg=PAPER)
        head.pack(fill='x', pady=(0, p(6)))
        self.editor_title = self.label(head, face=self.heading)
        self.editor_title.pack(side='left')
        self.badge = self.label(head, face=self.small)
        self.badge.configure(padx=p(9), pady=p(4))
        self.badge.pack(side='right')
        self.cloud = self.label(head, face=self.small, color=MUTED)
        self.cloud.pack(side='right', padx=p(12))
        context = tk.Frame(panel, bg=PAPER)
        context.pack(fill='x')
        self.label(context, '适用场景', self.bold).pack(side='left')
        self.label(context, '别名用 | 分隔，如 摄影|拍照', self.small, MUTED).pack(side='left', padx=p(8))
        self.topic = self.label(context, face=self.small, color=MUTED)
        self.topic.pack(side='right')
        self.scope = tk.StringVar(panel, value='通用')
        self.combo = ttk.Combobox(panel, font=self.body, textvariable=self.scope)
        self.combo.configure(height=8)
        self.combo.pack(fill='x', pady=(p(4), p(7)), ipady=p(4))
        line = tk.Frame(panel, bg=PAPER)
        line.pack(fill='x')
        self.label(line, '偏好内容', self.bold).pack(side='left')
        self.local_only = tk.BooleanVar(panel)
        self.local_check = tk.Checkbutton(line, variable=self.local_only, text='仅本机使用，不同步', font=self.small,
                                         bg=PAPER, activebackground=PAPER, fg=TEAL, activeforeground=DARK,
                                         highlightthickness=0, bd=0, padx=0, pady=0, cursor='hand2')
        self.local_check.pack(side='left', padx=p(10))
        self.local_only.trace_add('write', self._changed)
        self.counter = self.label(line, face=self.small, color=MUTED)
        self.counter.pack(side='right')
        # Let the editor shrink on compact displays without clipping the action bar.
        self.text = tk.Text(panel, font=self.body, fg=INK, bg=PAPER, width=1, height=2, wrap='char',
                            undo=True, highlightbackground=LINE, highlightcolor=TEAL, highlightthickness=1,
                            relief='flat', padx=p(10), pady=p(8), spacing2=p(3), insertbackground=TEAL)
        self.text.pack(fill='both', expand=True, pady=(p(4), p(7)))
        self.text.bind('<<Modified>>', self._changed)
        self.scope.trace_add('write', self._changed)
        self.text.bind('<Tab>', self._tab_next)
        self.details = tk.Frame(panel, bg='#f5f8fa', padx=p(13), pady=p(6))
        self.details.pack(fill='x')
        self.stats = []
        for col, name in enumerate(('识别分', '关联项目', '最后更新')):
            self.details.columnconfigure(col, weight=1)
            self.label(self.details, name, self.small, MUTED).grid(row=0, column=col, sticky='w')
            value = self.label(self.details, face=self.bold)
            value.grid(row=1, column=col, sticky='w', pady=(p(1), p(4)))
            self.stats.append(value)
        self.reason_text = ''
        self.reason = self.label(self.details, face=self.small, justify='left', height=2, width=1)
        self.reason.grid(row=2, column=0, columnspan=3, sticky='ew')
        self.reason.bind('<Configure>', lambda e: self._fit_reason(e.width))
        self.reason.bind('<Button-1>', lambda _: self._show_reason())
        self.privacy_note = self.label(panel, face=self.small, color=MUTED, justify='left', wraplength=p(440))
        self.privacy_note.pack(anchor='w', pady=p(5))
        actions = tk.Frame(panel, bg=PAPER)
        actions.pack(fill='x')
        self.remove_btn = self.button(actions, '删除', self.remove, color=RED)
        self.remove_btn.pack(side='left')
        self.save_btn = self.button(actions, '保存偏好', self.save, True)
        self.save_btn.pack(side='right')
        self.reset_btn = self.button(actions, '撤销修改', lambda: self.edit(self.current))
        self.reset_btn.pack(side='right', padx=p(9))

    def _tab_next(self, event):
        event.widget.tk_focusNext().focus_set()
        return 'break'

    def _fit_reason(self, width):
        # Preserve the full reason for the dialog, even in a narrow editor.
        available = max(1, width - self.px(5))
        lines = [self.reason_text]
        if self.current:
            lines.append(ACTIVATION)
        self.reason.config(text='\n'.join(fit(line, self.small, available) for line in lines))

    def _show_reason(self):
        if self.current:
            details = self.reason_text + '\n\n' + ACTIVATION + '\n识别分满分为 100 分，分值不表示概率。'
            try:
                if __package__:
                    from . import learning
                else:
                    import learning
                for proof in learning.evidence(self.current['id']):
                    at = datetime.fromtimestamp(proof['at']).strftime('%Y-%m-%d %H:%M')
                    details += '\n\n' + (proof['project'] or '未命名项目') + '  ' + at + '\n' + proof['text']
                    if proof.get('memory'):
                        details+='\n事实编号  '+proof['memory']+'\n项目库  '+proof['bank']
            except Exception:
                pass
            messagebox.showinfo('识别依据', details, parent=self.root)

    def render(self):
        query = self.query.get().strip().casefold()
        self.visible = [item for item in self.items if (self.tab == 'all' or item['status'] == self.tab)
                        and query in ' '.join([item['text'], item['scope'], topic_label(item.get('topic'))]).casefold()]
        for key, name in [('all', '全部'), ('active', '已生效'), ('candidate', '候选')]:
            count = sum(key == 'all' or i['status'] == key for i in self.items)
            self.tabs[key].config(text=f'{name} {count}', fg=TEAL if self.tab == key else MUTED,
                                  bg=MINT if self.tab == key else PAPER)
        area, p = self.canvas, self.px
        w, row = area.winfo_width(), p(88)
        area.delete('all')
        area.configure(scrollregion=(0, 0, w, len(self.visible) * row))
        if w < p(140):
            return
        if not self.visible:
            empty = '没有匹配的偏好' if query else {'all': '还没有个人偏好', 'active': '还没有已生效的偏好',
                                                   'candidate': '没有待确认的候选'}[self.tab]
            area.create_text(w//2, p(78), text=empty if self.ready else '暂时无法读取 Codex 偏好', fill=INK, font=self.bold)
            tip = '尝试其他关键词' if query else '点击「＋ 新增」添加一条偏好'
            area.create_text(w//2, p(106), text=tip if self.ready else '请稍后刷新', fill=MUTED, font=self.small)
        for index, item in enumerate(self.visible):
            y = index * row
            if self.current and item['id'] == self.current['id']:
                area.create_rectangle(0, y, w, y+row, fill=MINT, outline='')
                area.create_rectangle(0, y, p(4), y+row, fill=TEAL, outline='')
            active = item['status'] == 'active'
            state = ('已生效' if active else f"候选 · {item['projects']}/3")
            if active and item.get('local_only'):
                state = '已生效 · 仅本机'
            area.create_text(p(17), y+p(18), text=fit(item['scope'], self.bold, w-p(120)), anchor='w', font=self.bold, fill=INK)
            area.create_text(w-p(14), y+p(18), text=state, anchor='e', font=self.small, fill=TEAL if active else AMBER)
            area.create_text(p(17), y+p(44), text=fit(item['text'], self.body, w-p(33)), anchor='w', font=self.body, fill=INK)
            method = '手动' if item['manual'] else f"识别分 {item['score']}"
            summary = fit(f"{method}  ·  {timestamp(item['updated'])}", self.small, w-p(33))
            area.create_text(p(17), y+p(68), text=summary, anchor='w', font=self.small, fill=MUTED)
            area.create_line(p(13), y+row-1, w-p(13), y+row-1, fill=LINE)

    def _click(self, event):
        self.canvas.focus_set()
        index = int(self.canvas.canvasy(event.y) // self.px(88))
        if 0 <= index < len(self.visible):
            self.select(self.visible[index])

    def _move(self, delta):
        index = next((n for n, i in enumerate(self.visible) if i == self.current), -1) + delta
        if self.visible:
            self.select(self.visible[max(0, min(index, len(self.visible)-1))])

    def select(self, item):
        if self.current != item and self.discard():
            self.edit(item)

    def filter(self, key):
        self.tab = key
        self.canvas.yview_moveto(0)
        self.render()
        if self.current not in self.visible and not self.dirty():
            self.edit(self.visible[0] if self.visible else None)

    def edit(self, item):
        self.current = item
        self.original = (item['scope'], item['text']) if item else ('通用', '')
        self.original_local = bool(item and item.get('local_only'))
        self.local_only.set(self.original_local)
        self.scope.set(self.original[0])
        self.text.delete('1.0', 'end')
        self.text.insert('1.0', self.original[1])
        self.text.edit_reset()
        self._changed()
        self.show_details()
        self.render()
        if item and item in self.visible:
            row = self.px(88)
            y = self.visible.index(item) * row
            top, height = self.canvas.canvasy(0), self.canvas.winfo_height()
            if height >= row and (y < top or y+row > top+height):
                self.canvas.yview_moveto(y / (row * len(self.visible)))

    def show_details(self):
        item = self.current or {}
        candidate = item.get('status') == 'candidate'
        self.editor_title.config(text='审核候选' if candidate else ('编辑偏好' if item else '新增偏好'))
        self.badge.config(text='待确认' if candidate else ('已生效' if item else '草稿'),
                          bg=CREAM if candidate else MINT, fg=AMBER if candidate else TEAL)
        self.cloud.config(text='仅本机' if item.get('local_only') else SYNC.get(item.get('sync'), ''))
        category = topic_label(item.get('topic'))
        self.topic.config(text=f'分类   {category}' if category else '')
        self.remove_btn.config(state='normal' if self.ready and item else 'disabled')
        self.save_btn.config(text='确认并保存' if candidate else ('保存更改' if item else '保存偏好'))
        values = ['—'] * 3
        if item:
            projects = f"{item['projects']}/3 个" if candidate else f"{item['projects']} 个"
            values = ['手动' if item['manual'] else str(item['score']), projects, timestamp(item['updated'])]
        for label, value in zip(self.stats, values):
            label.config(text=value)
        reason = item.get('reason') or ('手动指定' if item.get('manual') else '暂无识别依据')
        self.reason_text = f'识别依据   {reason}' if item else '保存后，这条偏好仅供 Codex 各项目在适用场景中使用。'
        self.reason.config(cursor='hand2' if item else '')
        self._fit_reason(self.reason.winfo_width())

    def values(self):
        return self.scope.get().strip(), self.text.get('1.0', 'end-1c').strip()

    def dirty(self):
        return self.values() != self.original or self.local_only.get() != self.original_local

    def _changed(self, *_):
        if self.text.edit_modified():
            self.text.edit_modified(False)
        scope, text = self.values()
        count = f'{len(text)} / 120'
        if not 1 <= len(scope) <= 24:
            count = '场景需 1–24 字    ' + count
        self.counter.config(text=count, fg=RED if len(text) > 120 or not 1 <= len(scope) <= 24 else MUTED)
        dirty = self.dirty()
        if self.local_only.get():
            note = '仅本机使用的偏好仍会进入 Codex 模型上下文。请勿填写凭据。\n'
            if self.current and not self.original_local and self.current['status'] == 'active':
                note += '保存后会请求移除已有的 Hindsight 副本。'
            else:
                note += '本插件不会把这条偏好同步到 Hindsight。'
        else:
            note = ('候选仅保存在本机，项目原始记录不受影响。\n'
                    '同步到 Hindsight 时会使用外部向量化服务。路径等细节建议选仅本机。')
        self.privacy_note.config(text=note)
        candidate = self.current and self.current['status'] == 'candidate'
        self.reset_btn.config(state='normal' if dirty else 'disabled')
        self.save_btn.config(state='normal' if self.ready and (dirty or candidate) else 'disabled')

    def discard(self):
        return not self.dirty() or messagebox.askyesno('放弃修改', '当前修改尚未保存。要放弃这些修改吗？',
                                                       parent=self.root, default='no')

    def close(self):
        if self.discard():
            self.root.destroy()

    def new(self):
        if self.discard():
            self.edit(None)
            self.text.focus_set()

    def message(self, text, color=MUTED):
        self.notice.config(text=text, fg=color)

    def _state(self):
        self.toggle_btn.config(text='暂停' if self.active else '恢复', state='normal' if self.ready else 'disabled')
        self.state.config(text=('●  学习与应用已开启' if self.active else '●  学习与应用已暂停') if self.ready else '状态未知',
                          fg=TEAL if self.active else AMBER)
        self.new_btn.config(state='normal' if self.ready else 'disabled')
        self.local_check.config(state='normal' if self.ready else 'disabled')
        self.queued.config(text=f'待同步 {self.pending} 项' if self.ready else '待同步数量未知',
                           fg=AMBER if self.pending or not self.ready else MUTED)
        self.sync_btn.config(text='同步中…' if self.syncing else '立即同步',
                             state='normal' if self.ready and not self.syncing else 'disabled')

    def read(self):
        self._refresh_activity()
        try:
            records = prefs.list_items()
            self.active = prefs.enabled()
            self.items = [i for i in records if i['status'] in ('active', 'candidate')]
            # Queued deletions no longer appear in the visible list.
            self.pending = prefs.pending_count()
            ignored = len(records) - len(self.items)
            if hasattr(prefs, 'ignored_count'):
                ignored = prefs.ignored_count()
            self.ignored.config(text=f'已忽略 {ignored} 条' if ignored or hasattr(prefs, 'ignored_count') else '')
            scopes = dict.fromkeys(['通用', *(i['scope'] for i in self.items)])
            self.combo.config(values=list(scopes))
            self.ready = True
        except Exception:
            self.ready = False
            self.message('读取 Codex 偏好失败，请稍后刷新。', RED)
        self._state()
        self._changed()
        self.show_details()
        self.render()
        return self.ready

    def refresh(self):
        if not self.discard() or not self.read():
            return
        key = self.current and self.current['id']
        target = next((i for i in self.visible if i['id'] == key), None)
        self.edit(target or (self.visible[0] if self.visible else None))
        self.message(f'已读取本地列表，{self.pending} 项待同步。' if self.pending else '已读取本地列表。')

    def toggle(self):
        try:
            prefs.set_enabled(not self.active)
            self.active = prefs.enabled()
        except Exception:
            self.message('未能更新 Codex 偏好状态，请刷新后重试。', RED)
            return
        self._state()
        self.message('Codex 已恢复学习和应用个人偏好。' if self.active else
                     'Codex 已暂停学习和应用个人偏好。已有偏好和项目记录均保留。', TEAL)

    def save(self):
        scope, text = self.values()
        local = self.local_only.get()
        key = self.current and self.current['id']
        try:
            if not 1 <= len(scope) <= 24 or not 1 <= len(text) <= 120:
                raise ValueError('场景需 1–24 字，偏好内容需 1–120 字。')
            if local:
                saved = prefs.save(text, scope, item_id=key, local_only=True)
            else:
                saved = prefs.save(text, scope, item_id=key)
        except ValueError as exc:
            messagebox.showwarning('请检查偏好', str(exc), parent=self.root)
            return
        except Exception:
            self.message('未能保存 Codex 偏好，请刷新后重试。', RED)
            return
        if not self.read():
            return
        self.tab = 'all'
        self.query.set('')
        target = next((i for i in self.items if i['id'] == (saved or key)), None)
        self.edit(target or next((i for i in self.items if (i['scope'], i['text']) == (scope, text)), None))
        self.message('已保存，仅供本机 Codex 使用。' if local else '已保存至 Codex 个人偏好。', TEAL)
        if not local or self.pending:
            self.sync()

    def remove(self):
        if not self.current:
            return
        detail = ('这条候选仅保存在本地，未跨项目共享。' if self.current['status'] == 'candidate' else
                  '这条偏好将从 Codex 各项目共享的偏好列表中移除。')
        if not messagebox.askyesno('删除 Codex 个人偏好', '确定删除这条偏好吗？',
                                   detail=detail + '各项目的原始记录会保留。', default='no', parent=self.root):
            return
        try:
            prefs.remove(self.current['id'])
        except Exception:
            self.message('未能删除，请刷新后重试。', RED)
            return
        if self.read():
            self.edit(self.visible[0] if self.visible else None)
            self.message('已从 Codex 个人偏好中删除。各项目的原始记录已保留。', TEAL)
            self.sync()

    def sync(self):
        if self.syncing:
            self.again = True
            return
        self.syncing = True
        self._state()

        def worker():
            try:
                self.results.put(prefs.sync())
            except Exception:
                self.results.put(None)

        threading.Thread(target=worker, daemon=True, name='preference-sync').start()
        self.root.after(100, self._poll)

    def _poll(self):
        try:
            result = self.results.get_nowait()
        except queue.Empty:
            self.root.after(100, self._poll)
            return
        self.syncing = False
        if self.again:
            self.again = False
            self.sync()
            return
        if not self.read():
            return
        # The user can continue editing while the remote request is in flight.
        if self.current:
            updated = next((i for i in self.items if i['id'] == self.current['id']), None)
            if updated:
                self.current = updated
                self.show_details()
        if result is None:
            remaining = f'还有 {self.pending} 项待同步。' if self.pending else ''
            self.message(f'同步失败，本地修改已保留。{remaining}可点击「立即同步」重试。', RED)
        elif self.pending:
            self.message(f'还有 {self.pending} 项待同步，可稍后重试。', AMBER)
        else:
            self.message('同步检查完成，没有待同步项。', TEAL)


def main():
    if sys.platform == 'win32':
        ctypes.windll.user32.SetProcessDPIAware()
    root = tk.Tk()
    root.withdraw()
    Manager(root)
    root.deiconify()
    root.mainloop()


if __name__ == '__main__':
    main()
