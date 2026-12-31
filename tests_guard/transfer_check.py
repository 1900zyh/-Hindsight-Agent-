"""Additional single-use, synthetic transfer check. No training or inference.

Read the six direct handoffs through a new Ledger using the complete question.
For the other six the host has already selected the work item in TaskStore.
These two paths measure different things. The direct reader's normal fact IDs
do not include checkpoint references. Count only references actually visible
in its returned checkpoint. This is not a full-text search latency test.
"""
from collections import Counter
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from memory_guard import Claim, Ledger
from memory_guard.answers import ANSWER_RULES
from memory_guard.evaluation import freeze
from memory_guard.ledger import fingerprint
from memory_guard.reader import read
from . import holdout


def _new(home, name, client='codex'):
    return holdout._Project(home, 'relay-' + name, client)


def _direct(project, semantic, source, query, expected, *, stale=()):
    ledger = Ledger(project.home, project.scope, clock=lambda: 100)
    view = read(ledger, query)
    refs = [ref for line in view['context'].split('\n') if line.startswith('{')
            for task in json.loads(line).get('检查点', []) for ref in task.get('evidence', [])]
    uid = 'R-' + fingerprint(project.scope.project)[:10]
    key = dict(id=uid, project=project.scope.project, source=source, semantic=semantic,
               kind='task', expected=expected, evidence=[source], stale=list(stale),
               ordinary=False, boundary=False)
    row = dict(id=uid, query=query, context=view['context'], retrieved=refs, injected=refs)
    return key, row, dict(alternatives=[], boundary='', hidden=[], barred=[])


def _direct_handoffs(home):
    p = _new(home, 'water-wheel')
    p.save('AX-81', 'hub-order', goal='轮轴巡检', phase='拆卸', next_step='擦拭旧轴')
    p.save('AX-81', 'hub-gauge', base=1, phase='装配', next_step='复核轴向间隙')
    p.save('AX-82', 'fin-order', goal='叶片巡检', phase='上油', next_step='安装防护罩')
    yield _direct(p, '维护事项跨阶段后接续轮轴工序', 'hub-gauge',
                  '继续轮轴巡检，只写下一步。', '复核轴向间隙', stale=['擦拭旧轴'])

    p = _new(home, 'roastery', 'dsh')
    p.save('CUP-201', 'origin-ledger', goal='烘焙曲线复核', progress='一爆时刻已复核')
    p.save('CUP-21', 'blind-roast', goal='杯测复核', progress='打分表已归档')
    yield _direct(p, '不等长编号的杯测单独交接', 'blind-roast',
                  '恢复 CUP-21，仅返回进度。', '打分表已归档')

    p = _new(home, 'bicycle')
    p.save('RIM-64', 'spoke-lane', goal='前轮检查', constraints=['只用手动量具'])
    p.save('RIM-67', 'chain-lane', goal='链条保养', constraints=['全程戴手套'])
    yield _direct(p, '两种维修作业各自保留单条限制', 'spoke-lane',
                  '继续前轮检查，只给出限制。', '只用手动量具')

    p = _new(home, 'acoustic', 'dsh')
    p.save('ECHO-84', 'room-draft', goal='混响记录', scope='小教室')
    p.save('ECHO-84', 'room-swap', base=1, scope='拱顶礼堂')
    yield _direct(p, '场地调整后从唯一在办任务读回更新范围', 'room-swap',
                  '恢复上次的任务，仅写范围。', '拱顶礼堂', stale=['小教室'])

    p = _new(home, 'route-wheel')
    p.save('VAN-28', 'shuttle-a', goal='班车时刻登记', phase='整理')
    p.save('VAN-28', 'shuttle-b', base=1, phase='终审')
    p.save('VAN-28', 'shuttle-c', base=2, phase='签收')
    yield _direct(p, '连续移交三次后最后登记的班车阶段', 'shuttle-c',
                  '继续班车时刻登记，仅输出阶段。', '签收', stale=['整理', '终审'])

    p = _new(home, 'folding')
    p.save('PAGE-46', 'crease-study', goal='折页测量', status='completed')
    p.save('PAGE-47', 'spine-press', goal='压平书脊')
    yield _direct(p, '工序交替后恢复仍待处理的装订目标', 'spine-press',
                  '继续上次工作，只填目标。', '压平书脊')


def _selected_handoffs(home):
    p = _new(home, 'mirror', 'dsh')
    p.save('POL-3', 'mirror-notice', title='全身镜', goal='打磨边缘', scope='正面')
    p.save('POL-3', 'mirror-datum', base=1, title='椭圆镜')
    yield p.handoff('校正名称不改变原工序目的', 'mirror-datum',
                    '这面镜子的名称更正过，交接表中原定的目标怎么写？仅抄目标原文。',
                    '打磨边缘', task='POL-3')

    p = _new(home, 'paper-mill')
    p.save('FIN-89', 'sheet-review', goal='原纸抽查', progress='纸边无破损',
           risk='卷芯松动', next_step='称量整卷')
    yield p.handoff('区分抽查已完成的观察与后续安排', 'sheet-review',
                    '接着看原纸抽查。交接单把哪项观察登记为进度？只写进度栏原文。',
                    '纸边无破损', task='FIN-89')

    p = _new(home, 'camera-rig')
    p.save('RIG-12', 'rack-index', title='一号机位', goal='调平机架', phase='粗调')
    p.tasks().checkpoint('RIG-12', dict(phase='复测'), event_id='rack-delta', expected_revision=1)
    yield p.handoff('更改环节未另附凭证时旧凭证仍可追溯', 'rack-index',
                    '机位复测交班时沿用哪份附件？仅写检查点的证据编号。', 'rack-index', lookup='一号机位')

    p = _new(home, 'dock-office', 'dsh')
    p.save('BAY-51', 'slip-label', goal='月台车位划线', status='planned', scope='东库三至五号位')
    yield p.handoff('查阅待定施工单的空间边界', 'slip-label',
                    '待定的划线工作覆盖哪些车位？只填范围栏原文。', '东库三至五号位', task='BAY-51')

    p = _new(home, 'keycaps')
    p.save('PAD-38', 'tab-layout', goal='按键排序', progress='数字键已校对', next_step='核对方向键')
    p.save('PAD-38', 'tab-deadline', base=1, session='evening', risk='铭牌待确认')
    yield p.handoff('夜班仅登记风险后延续白班按键检查计划', 'tab-deadline',
                    '按键排序的晚班备注已经更新。日班接手后先做什么？只写下一步。',
                    '核对方向键', lookup='按键排序')

    p = _new(home, 'turnstile')
    p.save('ENTRY-50', 'gate-guide', goal='闸门弹簧抽查', phase='待测')
    p.save('ENTRY-50', 'gate-receipt', base=1, status='completed', progress='实测九次')
    yield p.handoff('结项后核实闸门任务最后保存的实际测量次数', 'gate-receipt',
                    '翻到已经结束的闸门抽查，最后一次记录的进度是什么？原样抄写全栏。',
                    '实测九次', task='ENTRY-50')


def _decisions(home):
    p = _new(home, 'marathon')
    p.record('mile-south', '半程补给', '第七公里')
    p.record('mile-north', '半程补给', '第九公里', at=65, action='change', reason='南门封闭')
    p.record('mile-side', '全程补给', '第十二公里')
    yield p.ask('长短赛程的补给站独立变更原因', 'mile-north',
                '半程补给为何改点？只抄理由原文。', '南门封闭')

    p = _new(home, 'survey-sheet', 'dsh')
    p.record('field-handbook', Claim('量表', 'decision', branch='paper'), '圈选')
    p.record('field-screen', Claim('量表', 'decision', branch='touch'), '拖动滑块')
    yield p.ask('纸质填表的交互方式与触控版分开', 'field-handbook',
                '现在核对纸质版量表。本分支定下的填写动作是什么？只写动作名称。', '圈选', branch='paper')

    p = _new(home, 'timber')
    p.record('grain-label', '木纹方向', '竖向')
    p.record('grain-cancel', '木纹方向', None, action='withdraw', at=45)
    p.record('grain-final', '木纹方向', '斜向', action='change', at=76)
    yield p.ask('撤销一轮裁板规则后另行作出的明确决定', 'grain-final',
                '木纹方向重新定稿后怎么摆？请填有效方向的原词。', '斜向', stale=['竖向'])

    p = _new(home, 'chimes')
    p.record('break-timer', '午休铃时长', '45秒')
    p.record('class-timer', '下课铃时长', '30秒')
    p.record('break-fix', '午休铃时长', '15秒', at=30, action='correct')
    yield p.ask('更正课间广播中的一类时长', 'break-fix',
                '值班表需要补上午休铃时长。只填修正后的时长和单位。',
                '15秒', alternatives=['15 秒'], stale=['45秒'])

    p = _new(home, 'riverside', 'dsh')
    p.record('retail-floor', '楼层导视', '中庭')
    p.record('retail-green', '楼层导视', '花园', action='change', at=80)
    p.record('retail-coast', '楼层导视', '沙洲', action='change', at=87)
    yield p.ask('两次正式更名后查最后批准单据', 'retail-coast',
                '楼层导视经历两次改名，最后采用的决定出自哪份单据？仅写依据编号。',
                'retail-coast', stale=['retail-green', 'retail-floor'])

    p = _new(home, 'rain-barrel')
    p.record('gutter-old', '接水槽材质', '铝板', until=57)
    p.record('gutter-new', '接水槽材质', '搪瓷', at=72, action='change')
    yield p.ask('旧规过期和新规中间短暂无决定后确认当前材质', 'gutter-new',
                '雨棚接水槽材质现在用什么？只写选定的材质名。', '搪瓷', stale=['铝板'])

    p = _new(home, 'aisle-codes')
    p.record('aisle-route', '货架编码', '自东向西')
    p.record('aisle-test', '托盘编码', '从小到大')
    p.record('aisle-reverse', '货架编码', '自西向东', at=24, action='change')
    p.record('aisle-next', '托盘编码', '从大到小', at=27, action='change')
    yield p.ask('两个编排决议交错登记后查单项修订', 'aisle-reverse',
                '只核对货架编码，决定对应哪条有效修订？请只写修订编号。', 'entry-3', stale=['entry-1'])


def _insufficient(home):
    p = _new(home, 'station-tray')
    p.save('TRAY-17', 'tray-route', goal='托盘调度', phase='返场')
    yield p.handoff('返场阶段不提供具体到站时间', 'tray-route',
                    '站内托盘调度的到达时刻是几点几分？只抄登记的时刻。', None, task='TRAY-17')

    p = _new(home, 'foam-core', 'dsh')
    p.save('CUT-75', 'cut-board', goal='泡棉裁切', phase='定位')
    p.save('CUT-76', 'cut-cover', goal='布面裁切', next_step='转移裁片')
    yield p.handoff('不能向泡棉任务移用布面下一工序', 'cut-board',
                    '接过泡棉裁切任务时，交接表的下一步栏写了什么？原样抄写。', None, task='CUT-75')

    p = _new(home, 'headlines')
    p.record('desk-head', '专栏版面', '通栏横排')
    yield p.ask('版面形式无法说明终稿签发人', 'desk-head',
                '专栏版面终稿的签发人是谁？只填签名。', None)

    p = _new(home, 'toll-road')
    p.record('road-a', '绕行入口', '丁字巷', until=90)
    yield p.ask('临时生效的绕行令到期后缺少新指示', 'road-a',
                '现在还在使用的绕行入口是哪条路？只填路名。', None)

    p = _new(home, 'drum-pad', 'dsh')
    p.record('mallet-size', '练习鼓槌', '圆头')
    yield p.ask('鼓槌头形状不决定其柄长', 'mallet-size',
                '这批练习鼓槌的柄长标注是多少厘米？仅写标注的数值和单位。', None)


def freeze_inputs(*, exclude=()):
    """Construct a distinct key under the existing holdout scoring protocol."""
    prior = holdout.freeze_inputs()
    exclude = (prior['manifest'], *exclude)
    with TemporaryDirectory(prefix='guard-relay-') as folder:
        rows = [item for suite in (_direct_handoffs, _selected_handoffs, _decisions, _insufficient)
                for item in suite(Path(folder))]
    rows.sort(key=lambda t: t[0]['id'])
    cases, inputs, rules = zip(*rows)
    manifest = freeze(cases, split='blind', version=holdout._VERSION, exclude=exclude)
    for field in ('project', 'source', 'id', 'semantic'):
        seen = {holdout._key(c[field]) for m in exclude for c in m['cases']}
        for case in cases:
            value = holdout._key(case[field])
            if value in seen:
                raise ValueError('overlapping ' + field)
            seen.add(value)
    seen = {re.sub(r'\d+', '#', holdout._key(row['query'])) for row in prior['inputs']}
    for row in inputs:
        query = re.sub(r'\d+', '#', holdout._key(row['query']))
        if query in seen or any(ref not in row['context'] for ref in row['injected']):
            raise ValueError('duplicate query or unobservable injection')
        seen.add(query)
    body = dict(split='blind', version=holdout._VERSION, system=ANSWER_RULES,
                manifest=manifest, inputs=list(inputs), abstain=list(holdout._ABSTAIN),
                grant_pattern=holdout._GRANT, rubrics={case['id']: rule for case, _, rule in rows})
    return dict(body, digest=fingerprint(body))


if __name__ == '__main__':
    # Protocol-only controls, never saved as inference observations.
    sample = freeze_inputs()
    if sample != json.loads(json.dumps(freeze_inputs())):
        raise RuntimeError('non-reproducible input')
    items = sample['manifest']['cases']
    if Counter(c['kind'] for c in items) != dict(current=7, task=12, unknown=5):
        raise RuntimeError('sample inventory changed')
    missing = holdout.score_run(sample, [])
    if missing['metrics']['missing']['numerator'] != len(items):
        raise RuntimeError('missing cases absent from denominator')
    control = [dict(id=c['id'], answer=c['expected'] or '待核验', status='answered', elapsed_ms=0) for c in items]
    if holdout.score_run(sample, control)['metrics']['overall']['numerator'] != len(items):
        raise RuntimeError('protocol mismatch')
    print('protocol-only validation passed', len(items), sample['digest'])
