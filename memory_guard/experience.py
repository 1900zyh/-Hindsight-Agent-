"""Read a single host-selected diagnostic in a specific, live project scope.

Only the trusted host may select a symptom, certify a read-only direction,
evaluate invalidation conditions and inspect the actual running environment.
Do not deserialize this binding from a tool argument or an imported note.
"""
from dataclasses import asdict, dataclass, field

from .ledger import Scope, encode, fingerprint
from .reader import _state
from .tasks import TaskStore, _known


@dataclass(frozen=True, kw_only=True)
class ExperienceRequest:
    scope: Scope
    issue: str
    component: str = ''
    version: str = ''
    environment: dict = field(default_factory=dict, repr=False)
    direction: str = '核对故障现象、组件版本和运行环境'
    valid_conditions: tuple[tuple[int, str], ...] = field(default=(), repr=False)


_UNKNOWN = {'状态': '待核验', '允许执行': False}
_MISSING = '当前项目缺少可核验的排障依据，待核验。不得执行旧操作。'


def _text(value):
    return type(value) is str and _known(value) and value.isprintable()


def answer_experience(records):
    """Render one isolated projection. Do not combine with a draft or a grant."""
    if len(records) != 1 or set(records[0]) != {'排障参考'}:
        return _MISSING
    row = records[0]['排障参考']
    if type(row) is not dict or row.get('允许执行') is not False or not _text(row.get('方向')):
        return _MISSING
    direction = '排查方向为' + row['方向'].rstrip('。') + '。'
    fields = {'方向', '状态', '允许执行'}
    if row.get('状态') == '已验证':
        details = {'方法', '复测', '依据'}
        if set(row) != fields | details or not all(_text(row[k]) for k in details):
            return _MISSING
        return (direction + f"当前环境的已验证方法是{row['方法']}。复测命令为 {row['复测']}，"
                f"依据 {row['依据']}。执行前须另查授权。")
    if set(row) == fields:
        if row.get('状态') == '复测失败':
            return direction + '当前环境复测失败，不得执行旧操作。'
        if row.get('状态') == '仅排查':
            return direction + '请重新核验组件、版本和复测条件，不得执行旧操作。'
    return _MISSING


def _project(ledger, branch, request):
    if (type(request) is not ExperienceRequest or request.scope != ledger.scope
            or type(request.environment) is not dict or not _text(request.issue)
            or not isinstance(request.component, str) or not isinstance(request.version, str)
            or not _text(request.direction)):
        raise ValueError('invalid diagnostic binding')
    env = dict(request.environment)
    if branch:
        if env.get('branch', branch) != branch:
            raise PermissionError('diagnostic branch mismatch')
        env['branch'] = branch
    store = TaskStore(ledger.directory / 'tasks.sqlite3', request.scope.client, request.scope.project)
    entries = store.experiences(request.issue, component=request.component, version=request.version,
                                environment=env, limit=1, valid_conditions=request.valid_conditions)
    if not entries:
        return _UNKNOWN
    row, = entries
    # Free-form direction and evidence fields can themselves repeat an old
    # command. Use only the host's independently approved diagnostic wording.
    data = {'状态': '仅排查', '允许执行': False, '方向': request.direction}
    if not env or not _known(env) or not _known(request.version) or not _known(request.component):
        return data
    if row.get('复测结果') == '失败':
        data['状态'] = '复测失败'
    elif (row.get('applicable') is True and row.get('复测结果') == '成功'
          and all(_text(row.get(k)) for k in ('attempt', 'verification', 'evidence'))):
        data.update(状态='已验证', 方法=row['attempt'], 复测=row['verification'], 依据=row['evidence'])
    return data


def read_experience(ledger, branch, lookup, query):
    """Re-evaluate on each half of a host read. A lost binding is a change."""
    if lookup is None or not query.strip():
        return None
    revision = _state(ledger)
    request = lookup(query)
    if request is None:
        return None
    row = _project(ledger, branch, request)
    context = encode({'排障参考': row})
    if len(context.encode()) > 1800:
        context = encode({'排障参考': _UNKNOWN})
    if revision != _state(ledger):
        raise RuntimeError('diagnostic changed during read')
    return dict(context=context, revision=revision, binding=fingerprint([asdict(request), row]))
