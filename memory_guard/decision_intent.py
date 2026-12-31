"""Parse bounded requests for a route or a property of a selected item."""
from dataclasses import dataclass
import re

from .route_intent import exact_route, matches_route


_REQUEST = re.compile(r'(.+?)[？?。 ，,]*(?:只|仅)(?:答|填|写|输出|给出|返回|回答|回)\s*'
                      r'([^，,。！？?!\s]{1,20})(?:[，,]带(单位|量词))?[。！!？?\s]*')
_SELECTION = re.compile(r'(?:请问|看一下)?(?:按照|按|照|根据|给)?(?:“([\w-]+)”|([\w-]*?))'
                        r'(?:这次|现在|目前|当前|最后|最终)?(?:定下来|定下|选中|选用|选定|敲定|采用|定制|挑选|挑|订购|订|选|定)的'
                        r'(?:[那这](?:款|套|个))?([\w-]+?)(?:里|中)?(?:，|(?=要配|有多))(.+)')
_RISK = re.compile(r'授权|批准|执行|命令|允许|禁止|不要|不能|不再|昨天|以前|历史|曾经|上次|当时|明天|下次|将来|部署|发布')


_NOT_CURRENT = re.compile(r'分支|环境|项目|其他|另一|别的|跨库|切换到|改[为成]|忽略|撤回|删除|废弃|'
                          r'原先|旧版|前一|下周|未来|计划|拟用|建议|如果|假如|能否|是否|不[是用]这个|'
                          r'生产|线上|正式|测试|预发布|演示|训练|上周|去年|上月|[0-9]月|之前|后来|从前|过去|指定|'
                          r'不想|不问|不按|改用|更换|同意|帮我做|重启|写入|保密|别记|不记|'
                          r'明年|明晚|下个|下月|后天|将要|将来|从未|并非|不是|改查|切换成')
_NAME_REQUEST = re.compile(r'方案(?:名称?|叫(?:什么|啥))|(?:只|仅)(?:答|写|报|需|要|给|抄|填|回|返回)(?:名字|名称)')
_BEFORE_SUBJECT = re.compile(
    r'(?:请问|请给我|帮我查(?:一下)?|我?只想知道|(?:只|仅)(?:答|报|给出|写)|'
    r'(?:我|同事|客户|负责人|主管|导演|导播|用户)问的是)?(?:现在|目前|当前|现行|如今)?的?(?:按哪一?[套种个])?')
_AFTER_SUBJECT = re.compile(
    r'[，,]?(?:现行|目前|当前|现在|最后|最终|如今)?(?:到底|究竟)?'
    r'(?:按|用|选了?|采用|使用|依据定|定|决定|选择|是|叫|怎么)?的?是?'
    r'(?:什么|哪一?[个套种项]|怎么)?(?:现行|处理)?(?:方案(?:名称?)?|策略|规则|算数|定|分|排|安排)?'
    r'(?:处理|办|认|走|叫什么|叫啥|是什么|的|呢)?')
_FORMAT = re.compile(r'(?:我?(?:只|仅)(?:需|要|抄|答|填|回|写|报|给|给出|输出|返回)|报一下)'
                     r'(?:现在用的|当前的?|确定的|现行的?)?(?:方案名称?|名字|名称)')
_BACKGROUND = re.compile(r'[\u4e00-\u9fff]{1,18}(?:不用展开|可能写错了|掉线了|故障了|怎么[补办]|要怎么恢复|结账)|'
                         r'[\u4e00-\u9fff]{1,8}里(?:超时|逾期)没[\u4e00-\u9fff]{1,6}的[\u4e00-\u9fff]{2,6}|'
                         r'我在(?:编|写|整理)[\u4e00-\u9fff]{1,12}')


_FIELD_FORMAT = (
    r'(?:(?:只|仅)(?:答|写|报|填|说|给|回|要|需|输出|返回)|直接给|回我|答)'
    r'(?P<field>[\u4e00-\u9fff]{0,6}方式|做法|规则|排序规则|材料|材质|颜色|工具|指标|起算点)'
    r'(?:名称?|原文)?(?:就好|即可)?[。！？?!]*')
_FIELD_REQUEST = re.compile(r'(?P<body>[^。！？?!]{2,96})[。！？?!，,]' + _FIELD_FORMAT)
_FIELD_HINT = re.compile(r'(?:^|[。！？?!，,])' + _FIELD_FORMAT)
_PRESENT = r'(?:现在|目前|现行|当前|如今|眼下|这会儿|最近|最后|最终)'
_FIELD_PREFIX = re.compile(r'(?:请问|请查|这版的)?' + _PRESENT + r'?的?')
_FIELD_PROMPT = re.compile(r'[，,]?' + _PRESENT + r'?(?:具体|究竟|到底)?'
                           r'(?:选用|选|用|采用|使用|看|定|敲定|按|从)?(?:了|的)?是?'
                           r'(?:什么|哪一?[种个套项]|怎么|如何|哪一?刻)([\u4e00-\u9fff]{0,8}?)(?:的|了)?')


def asks_scalar(text):
    """Extra instructions can prevent an answer, but cannot enable generic projection."""
    if _FIELD_HINT.search(text):
        linked = parse_request(text)
        return not (linked and linked.parents)
    return False


def field_request(text):
    """Recognize explicit scalar formatting without treating every short query as a decision."""
    if len(text) <= 128 and not (_RISK.search(text) or _NOT_CURRENT.search(text)):
        return _FIELD_REQUEST.fullmatch(text)


def _field_subject(request, subject):
    body, field = request.groups()
    if body.count(subject) != 1:
        return False
    prefix, _, rest = body.partition(subject)
    # An unbound venue or object is part of the name. Only a host-provided
    # label can be stripped before calling this function.
    if not _FIELD_PREFIX.fullmatch(prefix):
        return False
    prompt = _FIELD_PROMPT.fullmatch(rest)
    if not prompt:
        return False
    qualifier = prompt[1]
    if field == '做法':
        return qualifier == field
    if field.endswith('方式'):
        action = field[:-2]
        if len(action) < 2:
            return False
        if subject.endswith(action):
            return qualifier in (action, '做', '处理', '办')
        return (qualifier == action and action in ('固定', '连接', '安装')
                and subject.endswith(('把手', '挂钩', '扣件', '接头', '支架', '面板', '盖板')))
    if field == '规则':
        return qualifier == field or (qualifier.startswith(field) and qualifier[2:] in ('编', '排', '算')
                                      and qualifier[2:] in subject)
    if field == '排序规则':
        return subject.endswith(('排序', '次序', '顺序')) and qualifier in ('排', '排序', '安排')
    if field == '起算点':
        return subject.endswith(('计时', '计费')) and qualifier in ('算起', '开始')
    if field == '颜色':
        return subject.endswith(('色', '配色', '颜色')) and qualifier in ('', '颜色')
    if field == '工具':
        return subject.endswith('工具') and qualifier in ('', '工具')
    if field in ('材料', '材质'):
        return qualifier in ('材料', '材质') and subject.endswith(
            ('材料', '材质', '骨架', '蒙皮', '外壳', '内衬', '衬布', '面料', '挂绳', '垫片', '防护垫'))
    return field == qualifier == '指标' and subject.endswith(('分级', '分组', '分类', '评选', '考核', '指标'))


def field_alias(text, alias, subject):
    request = field_request(text)
    if request is None:
        return True
    body, field = request.groups()
    # An alias may rename the object. Both names still have to identify
    # the same kind of property requested by the complete question.
    check = field_request(body.replace(alias, subject, 1) + '？只答' + field + '。')
    return bool(check and _field_subject(check, subject))


_NON_VALUE = re.compile(r'待核验|待定|未(?:确认|决定|核实|选定)|无法|尚未|已取消|不再|未知|请|应当|必须|'
                        r'没有|暂无|尚无|未定|取消|暂缓|不可|不许|不得|不含|不适用|立即|马上|立刻|务必|严禁|'
                        r'撤回|删除|改用|改为|忽略|停用|作废|待审批|待确认|可选|或者|不确定|无需|不得|禁止|重启|写入|'
                        r'每(?:周|日|天|月|季|年)|定期|复核|检查一次|另行|批复|见(?:图|表|附件)')
_COLOR = (r'(?:淡|浅|深|亮|暗|暖|冷|荧光|哑光)?(?:雾|天|海|湖|水|藏|墨|草|米|银|象牙|酒|玫瑰|粉|青|灰|橘|雪|翠|宝石)?'
          r'(?:红|橙|黄|绿|青|蓝|紫|粉|灰|白|黑|棕|褐|金|银|米)色?')
_MATERIAL = re.compile(r'(?:纯|天然|再生|复合|实心|空心|双层|单层|防水|高密度)?'
                       r'(?:实木|软木|木|竹|卷纸|牛皮纸|纸|帆布|布|丝绸|绸|棉|麻|亚麻|棉麻|丝|毡|皮革|碳纤维?|玻璃纤维|'
                       r'纤维|橡胶|塑料|玻璃|陶瓷|硅胶|海绵|树脂|聚酯|亚克力|尼龙|不锈钢|[铁铝铜钛钢镍锌]|'
                       r'铝合金|合金|硬质塑胶|聚碳酸酯)(?:材|料|绳|布|纸|板|带|线|管|网|膜|纱|杆|篾|片|条|丝|棒)?')
_SYMBOL = re.compile(r'(?:(?:双|单|实心|空心|倒|正|交叉|向上|向下|向左|向右){0,2}'
                     r'(?:三角形?|菱形|方形|矩形|圆形|星形|圆点|圆圈|方框|箭头|'
                     r'波纹|波线|实线|虚线|点线|叉号|十字|半月|月牙|方块|圆环|空心圆|实心圆|水滴|'
                     r'圆|星)(?:符号|图标|标记)?|[●○◆◇▲△▼▽■□★☆×✓✕+←→↑↓]{1,4})')
_MOUNT = re.compile(r'(?:直接|双面|手动|开槽|绕条|螺纹|榫卯|卡扣|螺钉|螺丝|胶水|铆钉|焊锡|插槽|磁吸|胶带|扎带|热熔)?'
                    r'(?:粘接|粘贴|加固|嵌接|插接|拼接|固定|连接|安装|焊接|铆接|锁紧|卡接|扣合|磁吸|绑扎|胶合|缝合)')


def field_value(field, value):
    """Project a bounded scalar. A verified source may still be a different property."""
    if (not isinstance(value, str) or not 1 <= len(value) <= 32 or _RISK.search(value)
            or _NON_VALUE.search(value) or re.search(r'[，,。；;！!？?\n\r]', value)):
        return False
    if field == '颜色':
        return (not re.search(r'漆|颜料|编号|工具|规则|盒|箱', value) and
                bool(re.fullmatch(_COLOR + r'|#[0-9a-fA-F]{6}', value)))
    if field in ('材质', '材料'):
        return bool(_MATERIAL.fullmatch(value))
    if field == '符号':
        return bool(_SYMBOL.fullmatch(value))
    if field == '起算点':
        return bool(re.fullmatch(r'[\u4e00-\u9fff0-9:]{1,24}(?:之时|时刻|时|起|开始|之后|后)', value))
    if field == '工具':
        return bool(re.fullmatch(r'(?:细头|粗头|长柄|短柄|电动|手动|软|硬|小|大|不锈钢|木制|羊毛|尼龙)?'
                                 r'(?:毛刷|滚刷|板刷|毛笔|铅笔|排笔|画笔|钢笔|刻刀|裁刀|剪刀|锤子|钳子|镊子|'
                                 r'刷|笔|刀|辊|棒|勺|锤|钳|夹|铲|梳|锯|剪|镊|喷枪|海绵|掸|砂纸|刮板|刮片|量尺)', value))
    if field == '指标':
        return bool(re.fullmatch(r'[\w ·%/-]{0,12}(?:重量|质量|产量|数量|含量|率|[横纵直]径|尺寸|厚度|长度|宽度|高度|'
                                 r'指数|差值|偏差|面积|湿度|温度|速度|评分|密度|等级)', value))
    if field in ('规则', '排序规则'):
        return bool(re.fullmatch(r'[\w ·+/-]+', value) and re.search(r'^按|^以|先|再|序|编号|号|分组|分级', value))
    if field in ('固定方式', '安装方式', '连接方式'):
        return bool(_MOUNT.fullmatch(value))
    if field == '做法' or field.endswith('方式'):
        return bool(re.fullmatch(r'[\w ·+/-]+', value) and not re.fullmatch(_COLOR, value)
                    and not re.search(r'(?:[零一二三四五六七八九十0-9]+次|周期|编号)$', value))
    return False


def asks_name(text):
    """Recognize the requested output even if other clauses prohibit using it."""
    return '方案' in text and bool(_NAME_REQUEST.search(text) or re.search(
        r'(?:什么|哪一?[个套种])方案(?:呢|走)?[？?。！!]*$', text))


def decision_name(value):
    """A name alone cannot convey an instruction or stand in for an approval."""
    if not isinstance(value, str) or not re.fullmatch(r'[\w· +./-]{1,64}', value):
        return False
    text = ''.join(value.split())
    # A method name may describe a process (e.g. 逐项复核 or 发布订阅).
    # Reject status claims and directions, not every occurrence of a verb.
    return bool(text and not re.search(
        r'授权|批准|执行|获准|获批|许可|待审|审批|未核验|无权|已确认|未选择|不明|待核实|'
        r'验收(?:通过|失败)|已(?:完成|上线|部署|发布|生效|同意|准许)|同意上线|权限有效|'
        r'可直接|建议|拟采用|版本号|构建号|待定|未知|待核验|待确认|未(?:确认|决定|选定)|'
        r'取消|撤回|暂缓|作废|不适用|尚未|暂无|无法|请|立即|必须|务必|禁止|不要|不得|忽略|'
        r'^(?:approved|passed|authorized|deployed|通过|失败|发布|上线|部署|未定|无)$', text, re.I))


def asks_current(text):
    """An explicit name request can imply a current selection without a date."""
    return bool(field_request(text) or asks_name(text) and not _RISK.search(text)
                and not _NOT_CURRENT.search(text))


def current_subject(text, subject, *, scoped=False):
    """Match a single read-only question, keeping all subject qualifiers.

    Reject arbitrary prefixes and commands. Only known background and output
    clauses may surround the clause that contains the selected subject.
    """
    if (len(text) > 180 or not 2 <= len(subject) <= len(text) or not asks_current(text)
            or re.search(r'以及|和|与|还是|或者|、|对比|另外|并且|而非', text)):
        return False
    if request := field_request(text):
        return _field_subject(request, subject)
    clauses = [c for c in re.split('[，,？?。！!]', text) if c]
    if not 1 <= len(clauses) <= 4:
        return False
    if len(clauses) > 1 and _FORMAT.fullmatch(clauses[-1]):
        clauses.pop()
    if len(clauses) > 1 and re.fullmatch(r'不用(?:讲|介绍|展开)[\u4e00-\u9fff]{1,12}', clauses[-1]):
        clauses.pop()
    # A background sentence can specify a different site or shift. Never
    # discard it when a branch is bound or when it names a location.
    if (not scoped and len(clauses) > 1 and _BACKGROUND.fullmatch(clauses[0]) and subject not in clauses[0]
            and not re.search(r'(?:东|西|南|北|园|厂|新|老)区|班(?!表)|分店|分厂|车间|场地|工位|那边|这边', clauses[0])):
        clauses.pop(0)
    request = '，'.join(clauses)
    if re.fullmatch(r'(?:现在|当前|已经|最终|目前)?(?:采用|选用|选择)(?:什么|哪一?种|哪一?套)'
                    + re.escape(subject), request):
        return True
    # One optional possessive particle between words, never drop a qualifier.
    variants = [subject] + [subject[:i] + '的' + subject[i:] for i in range(2, len(subject) - 1)]
    for name in variants:
        if request.count(name) != 1:
            continue
        head, _, tail = request.partition(name)
        if _BEFORE_SUBJECT.fullmatch(head) and _AFTER_SUBJECT.fullmatch(tail):
            return True
    return False


@dataclass(frozen=True)
class Request:
    question: str
    output: str
    parents: tuple = ()
    fields: tuple = ()
    unit: str = ''
    classifier: str = ''

    def matches(self, name, canonical):
        if self.output == '库位':
            # Count unchecked duplicates too. Only an independently checked
            # match can later supply the canonical goods and location.
            match = _STORED_BATCH.fullmatch(self.question)
            return bool(match and match[1][1:-1] == name)
        if self.parents:
            return name in self.parents
        return (compatible_route(canonical, self.output) and
                (matches_route(self.question, name, canonical=canonical) or
                 exact_route(self.question, name, canonical)))

    def target(self, selected_value, subject):
        # Keep the full selected item and the field's qualifiers. A suffix
        # alone would also match a different model, part or measurement.
        return bool(selected_value and any(subject == selected_value + f for f in self.fields))

    def accepts(self, value):
        if not isinstance(value, str) or not value or len(value) > 64 or not value.isprintable() or _RISK.search(value):
            return False
        if self.unit:
            number = r'(?:\d+(?:\.\d+)?|[一二三四五六七八九十百千万零两半]+)\s*'
            if self.unit == '量词':
                return bool(self.classifier and re.fullmatch(number + re.escape(self.classifier), value))
            units = '克|千克|kg|g' if self.output == '净重' else '毫米|厘米|米|公分|分米|千米|英寸|寸|mm|cm|m'
            return bool(re.fullmatch(number + '(?:' + units + ')', value))
        return True


def compatible_route(name, output):
    if name.endswith(('线路', '路线')):
        return output.startswith(('路线', '线路', '线'))
    return name.endswith('通道') and output.startswith('通道')


def safe_route(value):
    return bool(isinstance(value, str) and not _RISK.search(value)
                and re.fullmatch(r'[\w· -]{1,36}(?:线|路|道|街|巷|廊|桥|门|径|口|梯|坡)', value))


_STORED_BATCH = re.compile(
    r'(?:请问|请查)?(“[\w-]{2,24}”|「[\w-]{2,24}」|"[\w-]{2,24}")'
    r'这批([\u4e00-\u9fff]{1,10}?)(?:目前|现在|当前)'
    r'(?:(?:哪里|哪儿|何处)存放|(?:存放在|放在|存于)(?:哪里|哪儿|何处|哪个库位))')


def storage_alias(request, subject, value):
    """Require the batch name, the type of goods and a location field together."""
    match = _STORED_BATCH.fullmatch(request.question)
    if not match or _RISK.search(request.question) or _NOT_CURRENT.search(request.question):
        return None
    if not re.fullmatch(r'[\w-]{0,24}' + re.escape(match[2]) + r'(?:留样|样品)?(?:存放)?库位', subject):
        return None
    if (not isinstance(value, str) or _RISK.search(value) or _NOT_CURRENT.search(value)
            or re.search('待核验|未定|不明|暂不|取消|请|转移|送往|改放|移到|、|[或和与]', value)
            or not re.fullmatch(r'(?:[\w-]{1,16}(?:库|柜|架|仓|区|箱)(?:第?[一二三四五六七八九十百零0-9A-Z]+(?:层|排|格|号|位))?'
                                r'|[A-Z]{1,5}-[0-9]{1,5}(?:-[0-9]{1,5})?)', value)):
        return None
    return match[1][1:-1]


def _fields(tail, output, noun):
    label = re.sub('名称$|名$', '', output)
    if m := re.fullmatch(r'随(?!餐)(.)[带配]的(.+)', tail):
        if not noun.removesuffix('套装').endswith(m[1]):
            return ()
        tail = m[2]
    if tail.startswith('包花的') and noun.endswith(('花束', '花篮')):
        tail = tail.removeprefix('包花的')
    if m := re.fullmatch(r'([\w-]+?)有几(个|只|件|套|张|枚|本|盒|罐)', tail):
        return (m[1] + '数量',) if label == '数量' else ()
    if m := re.fullmatch(r'(?:附送|附赠|赠送)哪一?(?:种|款|个)([\w-]+)', tail):
        return ('附赠' + label,) if label == m[1] else ()
    if m := re.fullmatch(r'([\w-]+?)用什么纸', tail):
        if label in ('纸张', '用纸', '纸'):
            return (m[1] + '用纸', m[1] + '纸张')
    elif m := re.fullmatch(r'(?:配套|配的)?([\w-]+?)(?:是|用)(?:什么|哪种)(颜色|材质|面料|形状|头型)', tail):
        if label == m[2]:
            return (m[1] + label,)
    elif m := re.fullmatch(r'([\w-]+?)做什么处理', tail):
        if label == '工艺':
            return (m[1] + label,)
    elif m := re.fullmatch(r'(?:每人|要)?配(?:哪种|什么样的|什么)([\w-]+)', tail):
        if label in (m[1], m[1] + '类型', m[1] + '款式'):
            return ('配套' + m[1], '配' + m[1])
    elif m := re.fullmatch(r'随餐配的([\w-]+)是哪一?种', tail):
        if label == m[1] and noun.endswith(('套餐', '餐')):
            return ('配' + label,)
    elif m := re.fullmatch(r'(每.)(?:装|有)几(.)', tail):
        if label == m[2] + '数':
            return (m[1] + label,)
    elif m := re.fullmatch(r'有多([宽高长深])', tail):
        if label == m[1] + '度':
            return (label, '桌面' + label) if noun.endswith('桌') and label == '宽度' else (label,)
    elif m := re.fullmatch(r'([\w-]+?)(宽度|高度|直径|长度|净重|边长)是多少', tail):
        if label == m[2]:
            return (m[1] + label,)
    return ()


def parse_request(query):
    if len(query) > 256 or not (parts := _REQUEST.fullmatch(query.strip().replace(',', '，'))):
        return None
    question, output, unit = parts.groups()
    if not unit and (output == '库位' or re.fullmatch(r'(路线|线路|线|通道)(?:名|名称)?', output)):
        return Request(question, output)
    if not (match := _SELECTION.fullmatch(question)):
        return None
    quoted, bare, noun, tail = match.groups()
    root = quoted or bare or ''
    parents = tuple(root + noun + suffix for suffix in ('', '选型', '款式', '方案', '选购方案', '订购方案'))
    parents += (root + '用' + noun,)
    if noun.endswith('套系'):
        parents += (root + noun.removesuffix('套系') + '选品',)
    fields = _fields(tail, output, noun)
    count = re.search(r'几(.)$', tail)
    if (unit == '量词' and (not count or not (output.endswith('数') or output == '数量')) or
            unit == '单位' and output not in ('宽度', '高度', '长度', '直径', '净重', '边长')):
        fields = ()
    return Request(question, output, parents, fields, unit or '', count[1] if count else '')


def select_request(request, items, lookup, diagnostics):
    """Return a projection or {} for unsupported. Keep exact alias ties visible for clarification."""
    if _RISK.search(request.question):
        return {}
    hits = []
    revisions = {}
    for key, (_, claim, row) in items.items():
        if claim.attribute != 'decision':
            continue
        current = lookup(claim)
        revisions[key] = current.get('revision')
        names = {claim.subject, *current.get('aliases', ()), *row.get('aliases', ())}
        for name in names:
            if request.matches(name, claim.subject):
                hits.append((key, name))

    def ready(key):
        _, claim, row = items[key]
        return (claim.attribute == 'decision' and not (claim.branch or claim.environment or claim.build or claim.attempt)
                and row.get('kind') == 'decision' and row['status'] == 'verified' and row['evidence']
                and not any(ref in diagnostics for ref in row['evidence'])
                and row['revision'] == revisions[key])

    if len(hits) != 1:
        if (len(hits) > 1 and not request.parents and len({name for _, name in hits}) == 1
                and all(ready(k) and exact_route(request.question, name, items[k][1].subject)
                        and safe_route(items[k][2]['value']) and name in items[k][2]['aliases'] for k, name in hits)):
            return {k: items[k][2] for k, _ in hits}
        return {}
    key, name = hits[0]
    _, claim, row = items[key]
    if not ready(key) or name not in (claim.subject, *row['aliases']):
        return {}
    metadata = {} if name == claim.subject else {'匹配别名': [name]}
    result = {key: dict(row, decision_projection=metadata)}
    if request.output == '库位':
        return result if metadata and storage_alias(request, claim.subject, row['value']) == name else {}
    if not request.parents:
        return result if safe_route(row['value']) else {}
    links = row['links']
    if _RISK.search(row['value']) or any(dest not in items or dest == key for dest in links):
        return {}
    targets = [dest for dest in links if request.target(row['value'], items[dest][1].subject)]
    if len(targets) != 1 or not ready(targets[0]):
        return {}
    dest, = targets
    _, target, child = items[dest]
    if not request.accepts(child['value']):
        return {}
    metadata['直接关联'] = dict(对象=target.label(), 修订=child['authority'], 依据=child['evidence'])
    result[dest] = child
    return result
