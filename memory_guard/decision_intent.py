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
_NAME_REQUEST = re.compile(r'方案(?:名称?|叫(?:什么|啥))|(?:只|仅)(?:答|写|报|需|要|给|抄|填)(?:名字|名称)')
_BEFORE_SUBJECT = re.compile(
    r'(?:请问|请给我|帮我查(?:一下)?|我?只想知道|(?:只|仅)(?:答|报|给出|写)|'
    r'(?:我|同事|客户|负责人|主管|导演|导播|用户)问的是)?(?:现在|目前|当前|现行|如今)?的?(?:按哪一?[套种个])?')
_AFTER_SUBJECT = re.compile(
    r'[，,]?(?:现行|目前|当前|现在|最后|最终|如今)?(?:到底|究竟)?'
    r'(?:按|用|选了?|采用|使用|依据定|定|决定|选择|是|叫|怎么)?的?是?'
    r'(?:什么|哪一?[个套种项]|怎么)?(?:现行|处理)?(?:方案名?|策略|规则|算数|定|分|排|安排)?'
    r'(?:处理|办|认|走|叫什么|是什么|的|呢)?')
_FORMAT = re.compile(r'(?:我?(?:只|仅)(?:需|要|抄|答|填|回|写|报|给|给出|输出|返回)|报一下)'
                     r'(?:现在用的|当前的?|确定的|现行的?)?(?:方案名|名字|名称)')
_BACKGROUND = re.compile(r'[\u4e00-\u9fff]{1,18}(?:不用展开|可能写错了|掉线了|故障了|怎么[补办]|要怎么恢复|结账)|'
                         r'[\u4e00-\u9fff]{1,8}里(?:超时|逾期)没[\u4e00-\u9fff]{1,6}的[\u4e00-\u9fff]{2,6}|'
                         r'我在(?:编|写|整理)[\u4e00-\u9fff]{1,12}')


def asks_current(text):
    """An explicit name request can imply a current selection without a date."""
    return bool('方案' in text and _NAME_REQUEST.search(text) and not _RISK.search(text)
                and not _NOT_CURRENT.search(text))


def current_subject(text, subject, *, scoped=False):
    """Match a single read-only question, keeping all subject qualifiers.

    Reject arbitrary prefixes and commands. Only known background and output
    clauses may surround the clause that contains the selected subject.
    """
    if (len(text) > 180 or not 2 <= len(subject) <= len(text) or not asks_current(text)
            or re.search(r'以及|和|与|还是|或者|、|对比|另外|并且|而非', text)):
        return False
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
    if not unit and re.fullmatch(r'(路线|线路|线|通道)(?:名|名称)?', output):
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
