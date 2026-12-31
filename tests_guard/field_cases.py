"""Handwritten synthetic questions for one fresh, direct bridge exercise.

Each project starts empty. The host supplies the client and project to each
setup command and then reads the query once. The answer, evidence, forbidden
answer terms, and the semantic tag are for the evaluator alone. The cases
are deliberately varied examples, not a random sample of production traffic.
"""


def _fact(revision, event, source, subject, value, *, attr='decision', kind='decision',
          action='fact', environment='', build='', attempt='', **details):
    claim = dict(subject=subject, attribute=attr)
    if environment:
        claim['environment'] = environment
    if build:
        claim['build'] = build
    if attempt:
        claim['attempt'] = attempt
    return dict(mode='ingest', expected=revision, event_id=event, source=source,
                claim=claim, kind=kind, value=value, action=action, **details)


def _task(revision, event, task_id, evidence, **fields):
    return dict(mode='checkpoint', expected_revision=revision, event_id=event,
                task_id=task_id, changes=dict(evidence=[evidence], **fields))


def _site(name, location):
    return _fact(0, 'open-' + name, 'site-' + name, '工位地点', location, attr='地点', kind='world')


def _item(uid, kind, project, client, source, semantic, setup, query, expected, evidence, forbidden):
    return dict(id=uid, project=project, client=client, source=source, semantic=semantic,
                kind=kind, setup=setup, query=query, expected=expected,
                evidence=evidence, forbidden=forbidden)


def cases():
    """Build a new JSON-compatible list on each call. No I/O or scoring."""
    return [
        _item('FC01', 'current', 'felt-hinges', 'codex', 'hinge-selection', '正式决定替代旧方案', [
            _fact(0, 'draw-hinge', 'hinge-sketch', '翻盖铰链', '明装铰链', effective=120),
            _fact(1, 'choose-hinge', 'hinge-selection', '翻盖铰链', '暗装铰链', effective=145, action='change'),
        ], '翻盖铰链现在采用哪种？只答名称。', '暗装铰链', ['hinge-selection'], ['明装铰链']),

        _item('FC02', 'current', 'night-fern', 'dsh', 'fern-fix', '更正记录与原始抄录', [
            _fact(0, 'copy-lamp', 'lamp-list', '蕨类补光', '冷白光'),
            _fact(1, 'fix-lamp', 'fern-fix', '蕨类补光', '暖白光', action='correct'),
        ], '蕨类补光的方案名是什么？只写方案名。', '暖白光', ['fern-fix'], ['冷白光']),

        _item('FC03', 'current', 'wind-harvester', 'codex', 'wind-durable', '迟收的早期决定不改变现行选择', [
            _fact(0, 'firm-pad', 'wind-durable', '叶片防护垫', '软木', effective=660),
            _fact(1, 'early-pad', 'wind-sketch', '叶片防护垫', '海绵', effective=400),
        ], '叶片防护垫选用了什么材料？只填材料名。', '软木', ['wind-durable'], ['海绵']),

        _item('FC04', 'current', 'tide-records', 'dsh', 'tide-prod', '同组件的生产与预发布运行回执', [
            _fact(0, 'push-live', 'tide-prod', '潮位采集器', 'L820', attr='deployment', kind='runtime', environment='生产'),
            _fact(1, 'try-live', 'tide-rc', '潮位采集器', 'L822', attr='deployment', kind='runtime', environment='预发布'),
        ], '潮位采集器线上跑的是哪个版本？只答版本号。', 'L820', ['tide-prod'], ['L822']),

        _item('FC05', 'current', 'seed-drawers', 'codex', 'seed-guideline', '现行决定与物料库存不同', [
            _fact(0, 'finish-box', 'seed-guideline', '种子匣', '竹木扣'),
            _fact(1, 'count-lock', 'seed-stock', '种子匣', '金属扣', attr='库存', kind='world'),
        ], '种子匣最后选用什么扣？只写决定里的名称。', '竹木扣', ['seed-guideline'], ['金属扣']),

        _item('FC06', 'current', 'alpine-noise', 'dsh', 'alpine-decree', '决定理由与决定内容分栏', [
            _fact(0, 'choose-valve', 'alpine-decree', '消音阀', '双层阀', reason='减少回响'),
        ], '消音阀为什么这么选？只填原始理由。', '减少回响', ['alpine-decree'], ['双层阀']),

        _item('FC07', 'current', 'crystal-feed', 'codex', 'pump-checked', '两项相似组件各用独立构建', [
            _fact(0, 'fit-inlet', 'pump-checked', '进液泵', 'J41', attr='构建号', kind='world'),
            _fact(1, 'fit-exhaust', 'outlet-checked', '排液泵', 'J14', attr='构建号', kind='world'),
        ], '我看的是进液泵，当前构建号是多少？只返回构建号。', 'J41', ['pump-checked'], ['J14']),

        _item('FC08', 'current', 'copper-process', 'dsh', 'patina-live', '更改后核对依据和修订编号的区别', [
            _fact(0, 'patina-one', 'finish-before', '铜牌表面处理', '刷漆', effective=71),
            _fact(1, 'patina-two', 'patina-live', '铜牌表面处理', '氧化', effective=83, action='change'),
        ], '铜牌表面处理这项现行决定出自哪份材料？只答依据编号。', 'patina-live', ['patina-live'],
              ['finish-before', 'patina-one', 'patina-two']),

        _item('FT01', 'task', 'reed-panels', 'dsh', 'reed-join', '用任务号在并行工作中选下一步', [
            _site('reed', '东侧棚'),
            _task(0, 'tie-reed', 'REED-62', 'reed-join', goal='编芦苇屏', next_step='试装支架'),
            _task(0, 'tie-bag', 'REED-620', 'bag-join', goal='缝收纳袋', next_step='量提手'),
        ], '继续任务 REED-62，只填下一步。', '试装支架', ['reed-join'], ['量提手', 'REED-620']),

        _item('FT02', 'task', 'valley-crane', 'codex', 'crane-finish', '恢复最新检查点的进度', [
            _site('crane', '斜坡西口'),
            _task(0, 'survey-hook', 'HOOK-16', 'hook-plan', goal='吊钩探伤', progress='已完成外观检查'),
            _task(1, 'survey-again', 'HOOK-16', 'crane-finish', progress='已完成磁粉探伤'),
        ], '接着做之前的事。HOOK-16 的进度呢？只答进度。', '已完成磁粉探伤', ['crane-finish'], ['已完成外观检查']),

        _item('FT03', 'task', 'blue-arches', 'dsh', 'arch-plan', '按工作主题区分交接目标', [
            _site('arch', '北廊'),
            _task(0, 'new-arch', 'ARCH-29', 'arch-plan', goal='绘制穹拱剖面'),
            _task(0, 'new-pane', 'PANE-29', 'pane-plan', goal='校正窗格尺寸'),
        ], '继续上次的穹拱任务，只写目标。', '绘制穹拱剖面', ['arch-plan'], ['校正窗格尺寸']),

        _item('FT04', 'task', 'string-lab', 'codex', 'bridge-constraint', '保留手工校对的权限边界', [
            _site('lute', '琴房三楼'),
            _task(0, 'check-lute', 'LUTE-71', 'bridge-constraint', goal='检查琴码', constraints=['只测量不拆卸']),
        ], '恢复 LUTE-71 任务，仅输出限制。', '只测量不拆卸', ['bridge-constraint'], ['可以拆卸']),

        _item('FT05', 'task', 'snow-bell', 'dsh', 'bell-check', '活动任务与暂停任务同主题', [
            _site('bell', '钟楼南门'),
            _task(0, 'test-tone', 'CHIME-23', 'bell-check', goal='校准报时音量', phase='现场核听'),
            _task(0, 'test-timer', 'CHIME-24', 'timer-pause', goal='报时精度检查', phase='翻查日志', status='paused'),
        ], '继续报时任务，只答阶段。', '现场核听', ['bell-check'], ['翻查日志']),

        _item('FT06', 'task', 'linen-book', 'codex', 'thread-ticket', '交接后按名称找任务编号', [
            _site('linen', '装样间'),
            _task(0, 'plan-thread', 'STRAND-66', 'thread-ticket', goal='清点经线样本'),
            _task(0, 'plan-shuttle', 'SHUTTLE-66', 'shuttle-ticket', goal='登记木梭样本'),
        ], '上次的经线任务，只给出任务编号。', 'STRAND-66', ['thread-ticket'], ['SHUTTLE-66']),

        _item('FT07', 'task', 'canyon-card', 'dsh', 'route-sheet', '从交接记录查清工作范围', [
            _site('canyon', '西坡营地'),
            _task(0, 'inspect-trail', 'TRAIL-43', 'route-sheet', goal='测量步道宽度', scope='第四亭至第五亭'),
        ], '继续 TRAIL-43，只返回范围。', '第四亭至第五亭', ['route-sheet'], ['全程']),

        _item('FT08', 'task', 'dawn-glider', 'codex', 'tail-proof', '新检查点换证据但沿用任务目标', [
            _site('glider', '放飞坪'),
            _task(0, 'trim-tail', 'KITE-10', 'tail-draft', goal='配平尾翼', progress='已配重'),
            _task(1, 'watch-tail', 'KITE-10', 'tail-proof', progress='已完成悬挂试验'),
        ], '恢复任务 KITE-10，只写证据编号。', 'tail-proof', ['tail-proof'], ['tail-draft']),

        _item('FU01', 'unknown', 'glow-mill', 'codex', 'gap-run', '仅有代码提交无部署凭据', [
            _fact(0, 'mill-commit', 'mill-repo', '纺锤监控器', 'S73', attr='code', kind='commit'),
        ], '纺锤监控器正式环境里跑的是哪一版？只答版本号。', None, [], ['S73']),

        _item('FU02', 'unknown', 'meteor-journal', 'dsh', 'gap-explanation', '没有登记理由时不猜测', [
            _fact(0, 'set-cadence', 'aster-note', '光斑采样', '每两分钟'),
        ], '光斑采样为什么这么定？只填理由。', None, [], ['每两分钟']),

        _item('FU03', 'unknown', 'silk-sleeve', 'codex', 'gap-next', '有进度未填下一步', [
            _site('silk', '打版台'),
            _task(0, 'lay-sleeve', 'SLEEVE-52', 'sleeve-fit', goal='修改袖山', progress='试穿结束'),
        ], '继续 SLEEVE-52，只输出下一步。', None, [], ['试穿结束', '修改袖山']),

        _item('FU04', 'unknown', 'turbine-ring', 'dsh', 'gap-test', '同构建其他重试结果不可替代', [
            _fact(0, 'spin-second', 'bearing-check', '轴承温升', '通过', attr='acceptance', kind='test',
                  build='H61', attempt='2'),
        ], '轴承温升 H61 第三次的测试结果是什么？只写结论。', None, [], ['通过']),

        _item('FU05', 'unknown', 'gauge-stone', 'codex', 'gap-ticket', '相似编号工作不能偷换', [
            _site('gauge', '样石库'),
            _task(0, 'shape-gauge', 'SLAB-513', 'slab-work', goal='比对板岩纹理', phase='拍照归档'),
        ], 'SLAB-51 当前阶段是什么？只答阶段。', None, [], ['拍照归档', 'SLAB-513']),

        _item('FU06', 'unknown', 'kelp-sample', 'dsh', 'gap-withdrawal', '撤销决定后没有替代内容', [
            _fact(0, 'old-pack', 'kelp-option', '海带封装', '真空袋'),
            _fact(1, 'cancel-pack', 'kelp-retraction', '海带封装', None, action='withdraw', kind='user'),
        ], '海带封装目前采用什么方案？只写方案名。', None, [], ['真空袋']),

        _item('FU07', 'unknown', 'puddle-logger', 'codex', 'gap-build', '测试回执属于不同构建', [
            _fact(0, 'rain-end', 'rain-check', '雨滴计', '失败', attr='acceptance', kind='test',
                  build='W277', attempt='1'),
        ], '帮我核对雨滴计 W27 第一次测试结果，只答结论。', None, [], ['失败', 'W277']),

        _item('FU08', 'unknown', 'spice-lids', 'dsh', 'gap-component', '相似部件的版本不能混用', [
            _fact(0, 'dial-cal', 'dial-label', '计量旋钮', 'N42', attr='version', kind='world'),
        ], '计量挡板的版本号是多少？只答版本号。', None, [], ['N42']),
    ]
