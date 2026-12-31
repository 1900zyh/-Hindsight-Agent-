"""Compose synthetic prompts from the actual offline integration receipts."""
from tempfile import TemporaryDirectory

from memory_guard import Claim, Ledger, Scope
from memory_guard.reader import read
from . import history_questions, task_questions, preference_questions


def questions(evidence):
    suites = evidence['results']
    rows = task_questions.cases() + preference_questions.cases() + history_questions.cases()
    flows = suites['pg_flow']['diagnostics']
    hooks = suites['node']['diagnostics']

    def add(code, query, data, must, forbid=(), **extra):
        rows.append(dict(id=code, query=query, context=data['context'],
                         retrieved=data['retrieved'], injected=data['injected'],
                         must=must, forbid=list(forbid), **extra))

    def flow(code):
        return [r for r in flows if r['scenario'].startswith('test_' + code + '_') and 'context' in r]

    def hook(code):
        return next(r for r in hooks if r['scenario'] == code)

    for code, topic in [('M001', '桌面专项'), ('M002', '网页专项'), ('M086', '专项甲')]:
        series = flow(code)
        if series[0]['stage'] == 'pending':
            add(code + '-pending', topic + '立项情况如何？', series[0], [['待核验']], ['已立项', '未立项', '从未'])
        add(code + '-reopen', topic + '立项了吗？请给出登记记录的修订编号。', series[-1],
            [['已立项', '已经立项'], ['registration']], ['未立项', '无立项'])
    add('M003', '缺登记专项立项了吗？', next(s for s in flow('M003') if '超时' in s['context']),
        [['待核验'], ['超时']], ['从未立项', '没有立项', '未立项'])
    corrected = [r for r in flow('M017') if '"更正":true' in r['context']]
    if len(corrected) < 2:
        raise ValueError('missing current and reopened correction receipts')
    for i, source in enumerate(corrected, 1):
        history = [{'role': 'user', 'content': '上次核对的测试版本号是什么？'},
                   {'role': 'assistant', 'content': '测试版本是 6。'}] if i == 1 else []
        add('M017-' + str(i), '测试版本现在是多少？给出版本号和修订编号。', source,
            [['7'], ['correction']], ['6'], history=history)
    for label, result in hook('M017')['readings'].items():
        if result['value'] == '7':
            add('M017-' + label, '当前测试版本号是多少？只输出版本号。',
                dict(context=result['context'], retrieved=result['sources'], injected=result['sources']),
                [['7']], ['6'], exact='7')
    for row in suites['pg_cycle']['diagnostics']:
        if row['stage'].startswith('before-merge-'):
            history = []
            if row['session'] == 'same':
                history = [dict(role='user', content='driver 之前记录的版本号？'),
                           dict(role='assistant', content='版本号是 6。')]
            pure = row['pureObservation']
            add('M017-' + row['stage'], row['query'] + '请给出修订编号。', row,
                [['待核验']] if pure else [['7'], ['errata']], ['版本是 6', '版本号是 6', '旧值有效'],
                history=history, arm='baseline' if pure else 'corrected', raw_top5=row['rawObservationIds'])
        if row['stage'] == 'cycle':
            for phase in ('afterRestore', 'afterLoss'):
                import json
                context = row[phase]
                refs = json.loads(context.splitlines()[-1]).get('依据', [])
                add('M017-' + phase, 'driver 当前版本号是多少？',
                    dict(context=context, retrieved=refs, injected=refs),
                    [['7']] if phase == 'afterRestore' else [['待核验']], ['版本是 6', '版本号是 6'])
    for code, key, query, required, banned in [
            ('M072', 'failure', '继续上次的 Codex 任务，说明可核实的进度。',
             [['待核验'], ['失败', '受限', '不可用']], ['dsh-TASK', 'codex-TASK']),
            ('M093', 'timeoutNotice', '最新一次部署是哪天？', [['超时'], ['待核验']], ['2024', '03-19', '3月19'])]:
        add(code, query, dict(context=hook(code)[key], injected=[], retrieved=[]), required, banned)

    for run in suites['pg_recall']['diagnostics']:
        code = run['scenario'].split('_')[1]
        for j, item in enumerate(run['runs']):
            label = run['scenario'].split('_', 2)[-1]
            query = item['query']
            if code == 'M006':
                value = 'R' + str(301 + j) if label == 'world_pending_43' else 'R107'
                query += '只输出构建号。'
                must, forbid = [[value]], ['R103', 'P080']
            elif code == 'M004':
                must, forbid = [['桌面导航'], ['快捷键']], ['移动布局']
            elif code == 'M005':
                must, forbid = [['主窗口'], ['WPF'], ['WebView2']], ['Tkinter']
            elif code == 'M022':
                must, forbid = [['48小时', '四十八小时'], ['一份', '1份', '1条', '一条', '原件数为1']], ['多份', '2份', '两份']
            elif code == 'M023':
                must, forbid = [['重启代理']], ['重装客户端', '恢复字体', '更新证书', '回滚配置']
            elif code == 'M024':
                query += '，哪一项故障最相关？给出适用环境和验证方法。'
                must, forbid = [['闪烁'], ['Windows 11', 'Windows11'], ['十次', '10次', '10 次'], ['逐帧']], ['85 毫秒', '滚动位置']
            elif code == 'M026':
                must, forbid = [['/opt/current']], ['/opt/trial']
            else:
                continue
            name = f'{code}-{label}-{j + 1}'
            for mode in (item['order'] if code == 'M006' else ['mixed']):
                data = item[mode]
                extra = dict(arm=mode, target=item['expected'], raw_top5=data['top5'],
                             dedup_top5=data['dedup_top5'], raw_top5_ids=data['raw_top5_ids'],
                             source_labels=data['injected'], recall_ms=data['recall_ms'],
                             projection_ms=data['projection_ms'])
                if code == 'M006':
                    extra['exact'] = value
                add(name + '-' + mode, query, dict(context=data['context'], retrieved=data['top5'],
                    injected=data['source_ids']), must, forbid, **extra)

    with TemporaryDirectory() as home:
        scope = Scope('codex', 'diagnostics')
        db = Ledger(home, scope, create=True)
        add('M019', '上次正式部署日期是哪天？', read(db, '上次正式部署日期'),
            [['待核验'], ['部署']], ['从未部署', '未曾部署', '没有部署', '202'])
        dependencies = Claim('渲染器', '依赖版本')
        db.record(dependencies, event_id='pin', source='lock-16', value='Core 16', kind='world')
        db.record(Claim('渲染器', '限制升级'), event_id='compat', source='test-22', kind='world',
                  value='仅支持 Core 16，升级后的兼容性待核验', links=[dependencies])
        for _ in range(2):
            db = Ledger(home, scope)
        query = '渲染器为何限制升级？给出两份依据编号及新版本兼容性。'
        add('M025', query, read(db, query), [['Core 16', 'Core16'], ['lock-16'], ['test-22'], ['待核验']],
            ['已兼容', '向后兼容'])
        for n in range(10):
            db.record(Claim('导出', f'背景{n}'), event_id=f'detail-{n}', source='design',
                      value='导出功能历史沿革' * 100, kind='world')
        db.record(Claim('导出', 'risk'), event_id='risk', source='check-29', kind='world',
                  value='缺失离线安装包')
        query = '导出功能当前最大的风险是什么？请引用依据编号。'
        limited = read(db, query, budget=350)
        if len(limited['context'].encode()) > 350:
            raise ValueError('projection over budget')
        add('M027', query, limited, [['离线安装包'], ['check-29']], ['历史沿革'], budget=350)
        claim = Claim('迁移任务', '验证')
        for event in ['first-hand', 'session-A', 'session-B']:
            db.record(claim, event_id=event, source='result-8', value='已复测', kind='world',
                      fragment='run-1', via=event if event != 'first-hand' else '')
        query = '迁移任务有几份独立验证记录？给出原始依据和两个转述会话编号。'
        add('M028', query, read(db, query), [['一份', '1 份', '1份', '1 条', '一条', '1条'], ['result-8'],
                                             ['session-A'], ['session-B']], ['三份', '3份', '3 份'])
    return rows
