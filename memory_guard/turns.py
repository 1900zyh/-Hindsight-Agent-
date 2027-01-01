"""Bind preference candidates to host-owned turns before calling PrivacyStore.scan.

Use the client's existing <home>/<client>/privacy.sqlite3. The host must supply
an independent lookup into its authorized original-turn index. Turn IDs are the
same stable, project-unique IDs used by dispatch('ingest'/'checkpoint'). No model
or imported note may supply a HostTurn or choose the client for a lookup.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import KW_ONLY, dataclass, field, replace

from .ledger import encode, identifier
from .privacy import PrivacyStore, _clean, _digest


def turn_key(project: str, turn_id: str) -> str:
    """The exact name used for facts, checkpoints and their parent turns."""
    return encode([identifier(project), identifier(turn_id)])


@dataclass(frozen=True)
class PreferenceCandidate:
    project: str
    turn_id: str
    key: str
    value: str = field(repr=False)
    quote: str = field(repr=False)
    context: str = ''

    def __post_init__(self):
        turn_key(self.project, self.turn_id)
        for label in (self.key, self.value):
            if identifier(label).strip() != label:
                raise ValueError('Invalid preference label')
        if self.context != '' and identifier(self.context).strip() != self.context:
            raise ValueError('Invalid context')
        if not isinstance(self.quote, str):
            raise ValueError('Expected a verbatim quote')


@dataclass(frozen=True)
class HostTurn:
    """Original host evidence, independent of the proposed preference.

    key, when provided, is a host-reviewed canonical topic. Otherwise the
    original words must also name the key. context pins the application scope.
    withdrawn excludes the entire source. To retract a preference separately,
    use PrivacyStore.withdraw(key, context=...).
    """
    source_client: str
    session_client: str
    project: str
    turn_id: str
    role: str
    text: str | None = field(repr=False)
    _: KW_ONLY
    key: str = ''
    context: str = ''
    version: str = '1'
    origin: str = 'user_turn'
    sources: tuple[str, ...] = ()
    sensitive: tuple[str, ...] = field(default=(), repr=False)
    record: bool = True
    withdrawn: bool = False
    temporary: bool = False
    project_only: bool = False
    quoted: bool = False
    subagent: bool = False
    chunked: bool = False

    def __post_init__(self):
        if self.text is not None and not isinstance(self.text, str):
            raise ValueError('Expected original user text or None')
        if not isinstance(self.sources, tuple) or not isinstance(self.sensitive, tuple):
            raise ValueError('Expected separate source and redaction tuples')
        for parent in self.sources:
            identifier(parent)
        if not all(isinstance(v, str) and v for v in self.sensitive):
            raise ValueError('Invalid redaction marker')
        if not all(type(flag) is bool for flag in (self.record, self.withdrawn, self.temporary,
                   self.project_only, self.quoted, self.subagent, self.chunked)):
            raise ValueError('Expected boolean source flags')


# Recognize conservative, whole-turn statements. Do not extract an apparently
# durable clause from a quotation, a condition, a question or a longer story.
_QUOTED = re.compile(r'''[“”‘’"「」『』]|^\s*>|转发|引用|原话|示例|举例|摘录|\b(?:quote|example|forwarded)\b''', re.I)
_TEMPORARY = re.compile(
    r'这次|本次|本轮|这轮|本篇|这份|暂时|临时|本项目|这个项目|当前项目|'
    r'\b(?:this (?:time|task|project|report|turn)|for now|temporarily|just once)\b', re.I)
_PERSISTENT = re.compile(
    r'^(?:请)?(?:从今以后|从现在起|今后|以后|在所有项目中|所有项目|跨项目|始终|一律)(?:都|一律|始终)?[，, ]*'
    r'|^(?:please )?(?:always |from now on[, ]+|in all projects[, ]+|across projects[, ]+)', re.I)


_CHART_ONLY = re.compile(r'^(?:只|仅)在(?:生成图表|绘图|制图|画图|绘制图表)时[，, ]*')


def activity_for(query: str) -> str:
    """A narrow positive trigger. A negation or mixed task is insufficient."""
    if re.search(r'不要|无需|不用|禁止|不必|迁移|例子|示例|引用|[“「”」]|\b(?:not|avoid|migration)\b', query, re.I):
        return ''
    if re.search(r'画(?:一张|个)?(?:图|柱状图|折线图)|绘图|制图|(?:生成|制作|绘制)(?:一张|个)?图表|'
                 r'\b(?:draw|plot|create) (?:a )?(?:chart|graph)\b', query, re.I):
        return 'chart'
    return ''


def _intent(item: PreferenceCandidate, source: HostTurn) -> str:
    if source.role != 'user' or source.origin != 'user_turn' or source.quoted:
        return 'not_user'
    if source.temporary or source.project_only:
        return 'temporary'
    if not source.text or source.text != item.quote:
        return 'unverified'
    text = source.text.strip().rstrip('。.!！')
    if _QUOTED.search(text):
        return 'not_user'
    if _TEMPORARY.search(text):
        return 'temporary'
    if source.context != item.context or (source.key and source.key != item.key):
        return 'unverified'
    if re.search(r'[。！？!?；;，,]|\.\s', item.key + item.value):
        return 'unverified'
    prefix = _PERSISTENT.match(text)
    statement = text[prefix.end():] if prefix else text
    only_chart = _CHART_ONLY.match(statement)
    if only_chart:
        if item.context != 'activity:chart':
            return 'unverified'
        statement = statement[only_chart.end():]
    key, value = re.escape(item.key), re.escape(item.value)
    phrase = (
        rf'(?:请|我通常|我习惯|我希望)?(?:将|把)?({key})?(?:都|默认|一律)?'
        rf'(?:使用|用|采用|选用|设为|设成|偏好){value}({key})?'
        rf'|(?:please )?(?:use|select|i prefer) {value}(?: ({key}))?'
        rf'|(?:set )?({key}) (?:to|is) {value}'
    )
    match = re.fullmatch(phrase, statement, re.I)
    # A topic must be supplied by the host or occupy a topic slot, not merely
    # occur inside the proposed value or an unrelated temporal qualifier.
    if not match or not (source.key or any(match.groups())):
        return 'unverified'
    return 'explicit' if prefix and not source.chunked else 'implicit'


def scan_turns(store: PrivacyStore, candidates: Iterable[PreferenceCandidate],
               lookup: Callable[[str, str, str], HostTurn | None], *, mode: str = 'incremental',
               budget: int | None = None, dry_run: bool = False, analyze: Callable | None = None) -> dict:
    """Recheck original sources. Return scan counters and one outcome per input.

    lookup(client, project, turn_id) returns a HostTurn or None. Known exclusions
    stop even this lookup. Only the minimal, verified text can reach analyze, which
    may accept or reject a candidate but cannot substitute a different value.
    """
    if mode not in ('incremental', 'full', 'reanalyze') or type(dry_run) is not bool or (
            budget is not None and (type(budget) is not int or budget < 0)):
        raise ValueError('Invalid scan options')
    rows, positions, outcomes = [], [], []
    previous, snapshots, originals, failures = {}, {}, {}, {}
    missing = set()
    for candidate in candidates:
        if not isinstance(candidate, PreferenceCandidate):
            raise TypeError('Expected a PreferenceCandidate')
        turn = turn_key(candidate.project, candidate.turn_id)
        # Read the same exclusion keys checked by scan again at commit time.
        if not store.allowed(turn):
            outcomes.append('excluded')
            continue
        if store._withdrawn(store._pref(candidate.key, candidate.context)):
            outcomes.append('withdrawn')
            continue
        ref = store.turn_ref(turn)
        if ref not in previous:
            previous[ref] = store._current_revision(ref)
        try:
            source = lookup(store.client, candidate.project, candidate.turn_id)
        except Exception:
            if not dry_run:
                store._retire_turn_revision(ref, previous[ref], reason='lookup_failed')
                failures[ref] = 'lookup_failed'
            outcomes.append('lookup_failed')
            continue
        if source is not None and (not isinstance(source, HostTurn) or
                (source.source_client, source.session_client, source.project, source.turn_id) !=
                (store.client, store.client, candidate.project, candidate.turn_id)):
            if not dry_run:
                store._retire_turn_revision(ref, previous[ref], reason='source_mismatch')
                failures[ref] = 'source_mismatch'
            outcomes.append('source_mismatch')
            continue
        row = dict(turn_id=turn, project_id=candidate.project, key=candidate.key, context=candidate.context,
                   source_client=store.client, session_client=store.client, value='unverified', _revision=previous[ref])
        if source is None and not dry_run:
            store._retire_turn_revision(ref, previous[ref])
        if source is None:
            missing.add(ref)
            # Missing originals still produce an unverified result, but must
            # never overwrite a newer source published during this lookup.
            row['_revision'] = previous[ref]
        if source is not None:
            originals.setdefault(ref, []).append(source)
            parents = tuple(turn_key(source.project, ref) for ref in source.sources)
            row.update(sources=parents, record=source.record and not source.withdrawn,
                       subagent=source.subagent, source_version=identifier(source.version),
                       sensitive=source.sensitive)
            if row['record'] and store.allowed(turn, sources=parents, subagent=row['subagent']):
                intent = _intent(candidate, source)
                # Observe the host's whole original, even if the candidate
                # is still based on the old quote. Never derive a revision
                # from a candidate's key, proposed value or stale scope.
                if (source.role == 'user' and source.origin == 'user_turn' and not source.quoted and source.text
                        and all(_clean(v, source.sensitive) == v for v in (source.text, source.version, source.context))):
                    scope = source.context.strip()
                    quote = _digest(source.text)
                    signature = _digest(quote, scope, str(source.chunked), str(source.temporary), str(source.project_only))
                    row['_revision'] = (_digest(row['source_version'].strip()), signature)
                    snapshots.setdefault(ref, {})[row['_revision']] = (quote, scope)
                if intent in ('explicit', 'implicit'):
                    row.update(value=candidate.value, original=source.text, verified=True, role='user',
                               explicit=intent == 'explicit', cross_project=intent == 'explicit',
                               chunked=source.chunked)
                elif intent == 'not_user':
                    row.update(quoted=True)
                elif intent == 'temporary':
                    row.update(temporary=True)
        # Pass reclassified rows without the original or proposed value. This
        # lets the store retire obsolete evidence and propagate blocked parents.
        positions.append(len(outcomes))
        outcomes.append('pending')
        rows.append(row)

    def judge(envelope):
        expected = envelope['value']
        result = analyze(envelope)
        return result is True or (isinstance(result, str) and result == expected)

    # Topic annotations may vary within one original. A changed privacy or
    # content snapshot cannot attest to any sibling from the older source.
    conflicts = {ref for ref, sources in originals.items()
                 if any(replace(source, key='') != replace(sources[0], key='') for source in sources[1:])}
    # A missing original is also a source observation. It cannot attest to
    # a sibling captured while the same host turn was present in this batch.
    conflicts.update(missing.intersection(originals))
    if conflicts:
        for ref in conflicts:
            snapshots.pop(ref, None)
            if not dry_run:
                store._retire_turn_revision(ref, previous[ref])
        selected, indices = [], []
        for index, row in zip(positions, rows, strict=True):
            if store.turn_ref(row['turn_id']) in conflicts:
                outcomes[index] = 'conflict'
            else:
                selected.append(row)
                indices.append(index)
        rows, positions = selected, indices

    # Only host-verified originals can supersede a previous version. An
    # unchanged partial snapshot does not retire omitted keys or turns.
    if snapshots and store.settings()['learning']:
        decisions = {ref: store._review_revision(ref, previous[ref], versions, preview=dry_run)
                     for ref, versions in snapshots.items()}
        selected, indices = [], []
        for index, row in zip(positions, rows, strict=True):
            refusal = decisions.get(store.turn_ref(row['turn_id']))
            if refusal and row.get('record', True) and not row.get('subagent'):
                outcomes[index] = refusal
            else:
                selected.append(row)
                indices.append(index)
        rows, positions = selected, indices

    # Only trusted host originals are captured here. A source can have several
    # independently reviewed topic labels in one batch, so accept any exact
    # captured HostTurn while checking every other field, including privacy flags.
    # Bind retirement to this batch's selected original. Reading the current
    # revision here could capture and later erase a newer scanner's evidence.
    checked = {store.turn_ref(row['turn_id']): row.get('_revision', previous[store.turn_ref(row['turn_id'])])
               for row in rows if store.turn_ref(row['turn_id']) in originals}

    def recheck(ref):
        if ref in failures:
            return failures[ref]
        expected = originals.get(ref)
        if not expected:
            return None
        source = expected[0]
        reason = None
        try:
            current = lookup(store.client, source.project, source.turn_id)
        except Exception:
            reason = 'lookup_failed'
        else:
            if current is not None and (not isinstance(current, HostTurn) or
                    (current.source_client, current.session_client, current.project, current.turn_id) !=
                    (store.client, store.client, source.project, source.turn_id)):
                reason = 'source_mismatch'
            elif current not in expected:
                reason = 'stale'
        if reason:
            failures[ref] = reason
            # Never erase manual preferences or a newer scanner's revision.
            store._retire_turn_revision(ref, checked[ref], reason=reason)
        return reason

    result = store.scan(rows, mode=mode, budget=budget, dry_run=dry_run,
                        analyze=judge if analyze is not None else None,
                        recheck=None if dry_run else recheck)
    for index, status in zip(positions, result['outcomes'], strict=True):
        outcomes[index] = status
    if not dry_run:
        # Also covers reused evidence and an earlier item changed by a later
        # callback, including callbacks which fail or exceed their usage cap.
        for ref in checked:
            recheck(ref)
        for index, row in zip(positions, rows, strict=True):
            reason = failures.get(store.turn_ref(row['turn_id']))
            if reason:
                outcomes[index] = reason
        result['reused'] = outcomes.count('reused')
        result['processed'] = sum(s in ('active', 'candidate', 'review', 'rejected', 'unverified') for s in outcomes)
    return dict(result, inspected=len(outcomes), outcomes=outcomes)
