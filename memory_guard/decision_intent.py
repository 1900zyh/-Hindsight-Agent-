"""Parse bounded requests for a route or a property of a selected item."""
from dataclasses import dataclass
import re

from .route_intent import exact_route, matches_route


_REQUEST = re.compile(r'(.+?)[？?。 ，,]*(?:只|仅)(?:答|填|写|输出|给出|返回)\s*'
                      r'([^，,。！？?!\s]{1,20})(?:[，,]带(单位|量词))?[。！!？?\s]*')
_SELECTION = re.compile(r'(?:请问|看一下)?(?:按照|按|照|根据|给)?(?:“([\w-]+)”|([\w-]*?))'
                        r'(?:这次|现在|目前|当前|最后|最终)?(?:定下来|定下|选中|选用|选定|敲定|采用|定制|挑选|挑|订购|订|选|定)的'
                        r'(?:[那这](?:款|套|个))?([\w-]+?)(?:里|中)?(?:，|(?=要配|有多))(.+)')
_RISK = re.compile(r'授权|批准|执行|命令|允许|禁止|不要|不能|不再|昨天|以前|历史|曾经|上次|当时|明天|下次|将来|部署|发布')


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
