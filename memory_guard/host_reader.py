"""A host-owned, sequential live source check for a single gateway channel.

The trusted host binds one reader per channel to a reviewed manifest. Never
construct the resolver, manifest, paths or request context from model input.
The host must authorize the caller before both operations. Only the gateway
may consume the provisional snapshot, after a matching revision check.
"""
from __future__ import annotations

import json
import inspect
import sqlite3
from dataclasses import dataclass, replace
from time import monotonic

from .calendar_read import DecisionPlan, local_decision, point_answer, read_calendar, reviewed_labels
from .correction_progress import correction_progress
from .history import describe_time
from .ledger import Scope, encode, fingerprint, identifier, instant
from .delivery import deliver
from .experience import read_experience
from .hindsight import SourceSpec
from .reader import _checked_sources, _short, _state, _sync_call, read_verified, send_verified, stream_verified
from .retrieval import RecallGate
from .task_resume import read_task
from .verified_history import _DecisionRanks, recall_decision


@dataclass(frozen=True, slots=True)
class BranchLabelBinding:
    """A host-reviewed mapping, rechecked by its owner on each channel operation."""
    scope: Scope
    bank: str
    branch: str
    labels: tuple[str, ...]
    source: str
    revision: int
    expires: float

    def __post_init__(self):
        if (type(self.scope) is not Scope or type(self.labels) is not tuple or not self.labels
                or type(self.revision) is not int or self.revision < 0 or type(self.expires) not in (int, float)):
            raise ValueError('invalid branch label binding')
        for field in (self.bank, self.branch, self.source):
            identifier(field)
        reviewed_labels(self.branch, self.labels)
        instant(self.expires)


@dataclass(frozen=True, slots=True)
class CorrectionProgressRequest:
    """A fresh host selection bound to the authorized project and branch."""
    scope: Scope
    branch: str
    event_id: str


_PROGRESS_REASONS = {
    'not_effective': '尚未生效', 'withdrawn': '当前记录已撤回', 'missing_evidence': '依据不足',
    'evidence_conflict': '依据冲突', 'live_readback_required': '外部原件待回查',
    'no_bound_pages': '未查到关联页面', 'readback_pending': '等待页面回读', 'evidence_changed': '页面依据已变更',
    'expired': '依据已过期', 'contradiction': '页面结论与依据冲突', 'invalid_reference': '页面引用无效',
    'readback_mismatch': '回读结果与提交版本不符', 'unverified_text': '正文待核验',
    'missing_document': '缺少原始文档', 'missing_fact': '缺少原始事实', 'missing_page': '页面未查到',
    'semantic_readback_pending':'语义页面实时回读待核验',
    'stale_page': '页面已过时', 'source_changed': '原件已变更', 'excluded_source': '来源不可使用',
    'timeout': '回读超时', 'superseded': '刷新任务已被替换', 'wrong_scope': '回读范围不符',
}


class VerifiedHostReader:
    def __init__(self, ledger, sources, specs, *, branch='', time_zone=None, allow_mixed_recall=None,
                 experience_lookup=None, reviewed_diagnostics=None, task_lookup=None, allow_decision_recall=None,
                 correction_lookup=None, branch_labels=(), branch_label_lookup=None,semantic_lookup=None,correction_semantic_hosts=(),lexical_index=None,correction_service_pages=()):
        """Optionally rank reviewed sources for queries the host clears for search.

        The predicate runs before sending any query to the engine, which may
        use an external embedding provider. Only a literal True opts in.
        Decision retrieval needs separate consent. Pinned reads never rank.
        """
        self._ledger, self._sources = ledger, sources
        self._scope, self._bank = ledger.scope, sources.bank
        self._engine, self._request = sources.engine, sources.request
        self._branch, self._zone = branch, time_zone
        self._branch_labels = reviewed_labels(branch, branch_labels)
        self._label_lookup = branch_label_lookup
        self._labels_revoked = False
        if branch_label_lookup is not None:
            if self._branch_labels or not branch or not callable(branch_label_lookup):
                raise ValueError('expected a single branch label authority')
            self._label_binding = self._live_labels()
            self._branch_labels = self._label_binding.labels
        self._specs = tuple(specs)
        self._allow_mixed_recall = allow_mixed_recall
        self._allow_decision_recall = allow_decision_recall
        self._experience_lookup = experience_lookup
        self._task_lookup = task_lookup
        self._correction_lookup = correction_lookup
        self._semantic_lookup = semantic_lookup
        if lexical_index is not None and allow_mixed_recall is None:
            raise ValueError('local lexical ranking requires explicit mixed recall policy')
        if type(correction_semantic_hosts) is not tuple:raise ValueError('expected fixed correction host tuple')
        self._correction_reader=None
        if correction_semantic_hosts:
            from .semantic_correction import SemanticCorrectionReader
            self._correction_reader=SemanticCorrectionReader(ledger,sources,correction_semantic_hosts,branch=branch)
        if type(correction_service_pages)is not tuple:raise ValueError('expected fixed canonical correction pages')
        if correction_service_pages:
            if correction_semantic_hosts:raise ValueError('use one explicit correction page reader')
            from .canonical_correction import CanonicalCorrectionReader
            self._correction_reader=CanonicalCorrectionReader(ledger,sources,correction_service_pages,branch=branch)
        self._fixed_correction_reader=self._correction_reader
        self._busy = False
        self._pending = None
        if (not isinstance(branch, str) or sources.scope != self._scope or
                (allow_mixed_recall is not None and not callable(allow_mixed_recall)) or
                (allow_decision_recall is not None and not callable(allow_decision_recall)) or
                (experience_lookup is not None and not callable(experience_lookup)) or
                (task_lookup is not None and not callable(task_lookup)) or
                (correction_lookup is not None and not callable(correction_lookup)) or
                (semantic_lookup is not None and not callable(semantic_lookup)) or
                any(type(s) is not SourceSpec or s.scope != self._scope or s.bank_id != self._bank
                    for s in self._specs) or len({s.source for s in self._specs}) != len(self._specs)):
            raise ValueError('invalid host binding')
        decisions = frozenset(s.claim for s in self._specs if s.claim.attribute == 'decision' and s.fact_type == 'world')
        self._decisions = decisions if allow_decision_recall is not None else ()
        self._pinned = decisions if allow_decision_recall is None else ()
        self._recall = (RecallGate(ledger, sources, self._specs, branch=branch,
                                   reviewed_diagnostics=reviewed_diagnostics, include_tasks=task_lookup is None,lexical_index=lexical_index)
                        if allow_mixed_recall is not None or reviewed_diagnostics is not None else None)

    def _live_labels(self):
        # A synchronous, host-owned lookup. Never send it a user prompt.
        try:
            binding = self._label_lookup()
            if (type(binding) is BranchLabelBinding and binding.scope == self._scope
                    and binding.bank == self._bank and binding.branch == self._branch
                    and not self._ledger.excluded_source(binding.source)):
                with self._ledger.connect() as db:
                    held = db.execute('SELECT 1 FROM source_holds WHERE source=?', (binding.source,)).fetchone()
                if not held and self._ledger.clock() < binding.expires:
                    return binding
        except Exception:
            pass
        raise PermissionError('branch label registration unavailable')

    def _calendar(self, query):
        return read_calendar(self._ledger, query, branch=self._branch, time_zone=self._zone,
                             budget=1800, task_lookup=self._task_lookup, decision_claims=self._decisions,
                             branch_labels=self._branch_labels, pinned_claims=self._pinned)

    def _calendar_or_task(self, query):
        snapshot = self._calendar(query)
        if snapshot is None:
            snapshot = read_task(self._ledger, self._branch, self._task_lookup, query)
        return snapshot

    def _correction(self, query):
        if not query.strip() or self._correction_lookup is None:
            return None
        revision = _state(self._ledger)
        request = self._correction_lookup(query)
        if request is None:
            return None
        if (type(request) is not CorrectionProgressRequest or
                (request.scope, request.branch) != (self._scope, self._branch)):
            raise PermissionError('wrong correction scope')
        progress = correction_progress(self._ledger, request.event_id, self._branch)
        return self._render_correction(request,progress,revision)

    async def _live_correction(self,query):
        if self._correction_reader is not self._fixed_correction_reader:
            raise PermissionError('correction semantic reader replaced')
        if self._correction_reader is None:return self._correction(query)
        if not query.strip() or self._correction_lookup is None:return None
        revision=_state(self._ledger)
        selected=self._correction_lookup(query)
        channel=self._fixed_correction_reader
        if self._correction_reader is not channel:
            raise PermissionError('correction semantic reader replaced by selection')
        if selected is None:return None
        if (type(selected) is not CorrectionProgressRequest or
                (selected.scope,selected.branch)!=(self._scope,self._branch)):
            raise PermissionError('wrong correction scope')
        result=await channel.read(selected.event_id)
        self._check(self._scope.client,self._scope.project,self._branch)
        if (self._correction_lookup(query)!=selected or self._correction_reader is not channel or
                _state(self._ledger)!=revision):
            raise RuntimeError('correction selection changed during live read')
        self._check(self._scope.client,self._scope.project,self._branch)
        progress=None if result is None else result['progress']
        snapshot=self._render_correction(selected,progress,revision,semantic=True)
        channel.confirm(result)
        snapshot.pop('correction_binding')
        snapshot['live_correction_binding']=fingerprint([selected.event_id,result])
        snapshot['live_correction_confirmation']=(channel,result)
        return snapshot

    def _render_correction(self,request,progress,revision,*,semantic=False):
        if progress is None:
            answer = '此次更正进度待核验。'
            row = {'更正进度': '待核验', '允许执行': False}
        else:
            saved = '更正已保存' if progress['saved'] else '更正待核验'
            disabled = '旧结论已停用' if progress['old_disabled'] else '旧结论停用待核验'
            pages = ('关联页面本地回读通过 '
                     + str(progress['verified_pages']) + '/' + str(progress['affected_pages'])
                     if progress['affected_pages'] else '当前范围内未查到关联页面')
            if semantic:
                if 'canonical_current_verified_pages'in progress:
                    pages=('关联规范页面当前核验通过 '+str(progress['current_verified_pages'])+'/'+str(progress['affected_pages'])) if progress['affected_pages'] else pages
                else:
                    pages=('关联页面当前核验通过 '+str(progress['current_verified_pages'])+'/'+str(progress['affected_pages'])
                        +'，其中规范页面本地 '+str(progress['canonical_verified_pages'])
                        +'，语义页面实时 '+str(progress['semantic_verified_pages'])) if progress['affected_pages'] else pages
            reasons = [_PROGRESS_REASONS[reason] for reason in progress['reasons']]
            row = {'更正已保存': progress['saved'], '旧结论已停用': progress['old_disabled'],
                   '关联页面': progress['affected_pages'], '本地回读通过': progress['verified_pages'],
                   '原因': reasons, '下一步': progress['next_step'], '允许执行': False}
            if semantic:
                row.update({'规范页面本地通过':progress['canonical_verified_pages'],
                    '语义页面实时通过':progress['semantic_verified_pages'],'当前核验通过':progress['current_verified_pages']})
                if 'canonical_current_verified_pages'in progress:
                    row['规范页面实时通过']=progress['canonical_current_verified_pages']
            answer = '。'.join([saved, disabled, pages] + (['、'.join(reasons)] if reasons else []))
            answer += '。' + progress['next_step']
        if revision != _state(self._ledger):
            raise RuntimeError('correction changed during read')
        return dict(revision=revision, context=encode(row), answer=answer, method='record',
                    correction_binding=fingerprint([request.event_id, progress]))

    async def _pinned_name(self, query, plan, budget):
        """Read only already selected originals. The question never leaves the host."""
        (claim, when, cutoff), = plan.points
        if when is not None or cutoff is not None or claim not in self._pinned or plan.field:
            raise ValueError('invalid pinned decision')
        now = self._ledger.clock()
        with self._ledger.connect() as db:
            selected = self._ledger._for_delivery(db, claim, now, now, now)
        refs = selected['evidence'] if selected['status'] == 'verified' else ()
        specs = [s for s in self._specs if s.claim == claim and s.source in refs and s.fact_type == 'world']
        initial, _, checked, failures, _, permanent, expected = await _checked_sources(
            self._ledger, self._sources, specs, self._branch)
        revision = _state(self._ledger)
        if initial != plan.revision or revision != expected:
            raise RuntimeError('pinned decision changed during read')
        if permanent:
            plan = replace(plan, revision=revision)
            # Re-select without the lost originals. Do not change the chosen
            # subject, alias owner, or branch to make a partial answer work.
            if self._calendar(query) != plan:
                text = '待核验。方案原件未能核实。'
                return dict(context=text, answer=text, method='missing', revision=revision,
                            injected=[], live_sources=[], failures=sorted(set(failures.values())))
        with self._ledger.connect() as db:
            row = self._ledger._for_delivery(db, claim, now, now, now, checked=checked)
        evidence = row['evidence'] if row['status'] == 'verified' else []
        if evidence and (row['value'] != selected.get('value') or not set(evidence).issubset(refs)):
            raise RuntimeError('pinned evidence changed during read')
        if (plan.alias_source and plan.alias_source not in evidence) or not evidence and failures:
            text = '查询超时，当前方案待核验。' if 'timeout' in failures.values() else '待核验。方案原件未能核实。'
            return dict(context=text, answer=text, method='missing', revision=revision, injected=[], live_sources=[],
                        failures=sorted(set(failures.values())), decision=(query, plan, False))
        item = describe_time(claim, dict(row, until=None), now, now, now, plan.zone)
        if not plan.accepts(claim, item):
            text = '待核验。原件不足以确认方案名。'
            return dict(context=text, answer=text, method='missing', revision=revision, injected=[], live_sources=[],
                        decision=(query, plan, False))
        context = encode(item)
        answer = point_answer(item, True, query)
        if max(len(context.encode()), len(answer.encode())) > budget:
            context = answer = '待核验。方案记录超出预算。'
            evidence = []
        return dict(context=context, answer=answer, method='record' if evidence else 'missing', revision=revision,
                    injected=evidence, live_sources=[s for s in evidence if s in checked],
                    failures=sorted(set(failures.values())), decision=(query, plan, False))

    async def _decision(self, query, plan, budget=1800):
        # The time expressions and claim are selected locally before exposing a
        # query to the engine. A denied question cannot fall through to mixed recall.
        if self._allow_decision_recall is None:
            return await self._pinned_name(query, plan, budget)
        if self._allow_decision_recall(query) is not True:
            return dict(local_decision(self._ledger, query, plan, budget), decision=(query, plan, False))
        ranks = _DecisionRanks(self._sources, query, ['world', 'observation'])
        deadline = monotonic() + 2.5
        lines, answers, live, injected, failures = [], [], [], [], []
        single = len(plan.points) == 1
        method = 'record'
        now = self._ledger.clock()

        def unsupported_property():
            text = '待核验。原件不足以确认所问属性。'
            return dict(context=text, answer=text, method='missing', revision=plan.revision,
                        live_sources=(), injected=[], decision=(query, plan, True))

        for claim, when, cutoff in plan.points:
            if _state(self._ledger) != plan.revision:
                raise RuntimeError('stale decision plan')
            # Independently supported local decisions remain usable even when
            # a different interval requires an external document or times out.
            at = now if when is None else when
            known = at if cutoff == '当时' else now
            with self._ledger.connect() as db:
                local = self._ledger._for_delivery(db, claim, at, known, now, checked={})
            if local['status'] == 'verified' and (not plan.alias_source or plan.alias_source in local['evidence']):
                item = describe_time(claim, dict(local, until=None), at, known, now, plan.zone)
                if not plan.accepts(claim, item):
                    return unsupported_property()
                lines.append(encode(item))
                answers.append(point_answer(item, plan.show_clock, query if single else ''))
                injected.extend(item['依据'])
                continue
            result = await recall_decision(
                self._ledger, self._sources, self._specs, query, claim, when=when, cutoff=cutoff,
                branch=self._branch, zone=plan.zone, timeout=max(0, deadline - monotonic()),
                budget=65536, _ranks=ranks)
            if result['revision'] != plan.revision:
                raise RuntimeError('decision changed during read')
            context = result['context']
            if result['stage'] in ('timeout', 'unavailable'):
                failures.append(result['stage'])
                label = '当前' if when is None else '当时可知' if cutoff else '按现有证据回看'
                if not single:
                    context = label + '，' + context
                answer = context
                if single:
                    method = result['stage']
            elif plan.gap_reason and result['stage'] == 'unverified':
                context = answer = '待核验。' + plan.gap_reason
                method = 'missing'
            elif (plan.field or plan.name_only) and not plan.accepts(claim, json.loads(context)):
                return unsupported_property()
            elif plan.alias_source and plan.alias_source not in result['injected']:
                # A second receipt for the same value cannot attest to a nickname.
                context = answer = '待核验。别名来源尚未核验。'
                lines.append(context)
                answers.append(answer)
                method = 'missing'
                continue
            elif single and plan.name_only and result['injected']:
                # The host also checked the branch and alias. A detached
                # renderer cannot establish either from the canonical label.
                answer = point_answer(json.loads(context), plan.show_clock, query)
            elif single and _short(query) and result['method'] != 'context':
                answer = result['answer']
                method = result['method']
            else:
                answer = point_answer(json.loads(context), plan.show_clock, query if single else '')
            lines.append(context)
            answers.append(answer)
            live.extend(result['live_sources'])
            injected.extend(result['injected'])
        context, answer = '\n'.join(lines), ''.join(answers)
        if max(len(context.encode()), len(answer.encode())) > budget:
            context = answer = '待核验。历史对照超出预算，请缩小查询范围。'
            live, injected, method = [], [], 'missing'
        return dict(context=context, answer=answer, method=method, revision=plan.revision,
                    injected=list(dict.fromkeys(injected)), failures=failures,
                    live_sources=tuple(dict.fromkeys(live)), decision=(query, plan, True))

    def _check_decision(self, binding):
        question, plan, external = binding
        if (external and self._allow_decision_recall(question) is not True) or self._calendar(question) != plan:
            raise RuntimeError('decision scope changed before delivery')

    async def _semantic(self,query):
        if self._semantic_lookup is None or not query.strip():return None
        from .semantic_pages import SemanticPageRequest,SemanticPageHost
        request=self._semantic_lookup(query)
        if inspect.isawaitable(request):
            if inspect.iscoroutine(request):request.close()
            raise TypeError('semantic selection must be synchronous')
        if request is None:return None
        if (type(request) is not SemanticPageRequest or type(request.host) is not SemanticPageHost or
            (request.scope,request.bank,request.branch)!=(self._scope,self._bank,self._branch) or
            request.host.ledger is not self._ledger or request.host.sources is not self._sources):
            raise PermissionError('semantic read scope mismatch')
        page=request.host.registrations.get(request.page_id)
        if page is None or page.branch!=self._branch:raise PermissionError('semantic registered branch mismatch')
        state=_state(self._ledger)
        result=await request.host.current(request.page_id)
        if _state(self._ledger)!=state:raise RuntimeError('semantic source state changed')
        self._check(self._scope.client,self._scope.project,self._branch)
        if result['status']!='verified':raise PermissionError('semantic current unavailable')
        context=encode({'语义页面':result['context'],'核验范围':'当前原件与语义审核回执','允许执行':False})
        if len(context.encode())>1800:raise PermissionError('semantic page exceeds context budget')
        stamp=(query,request,result['semantic_binding'],result['candidate_digest'])
        return dict(context=context,answer='',method='context',revision=state,semantic=stamp)

    async def _confirm(self, pending):
        if 'live_correction' in pending:
            query,binding=pending['live_correction']
            current=await self._live_correction(query)
            if (current is None or current['live_correction_binding']!=binding or
                    current['revision']!=pending['revision']):
                raise RuntimeError('live correction progress changed before delivery')
            return
        if 'semantic' in pending:
            query,selection,binding,digest=pending['semantic']
            current=await self._semantic(query)
            if current is None or current['semantic']!=(query,selection,binding,digest) or current['revision']!=pending['revision']:
                raise RuntimeError('semantic page changed before delivery')
            return
        if 'decision' in pending:
            self._check_decision(pending['decision'])
        marker = object()
        checked, = [part async for part in stream_verified(
            self._ledger, pending, [marker], self._sources, self._specs)]
        self._check(self._scope.client, self._scope.project, self._branch)
        if 'decision' in pending:
            self._check_decision(pending['decision'])
        if checked is not marker:
            raise RuntimeError('evidence changed before delivery')

    async def read_decision(self, query):
        """Finish one decision read inside an authorized host, without client IPC."""
        if not isinstance(query, str) or len(query) > 4000 or self._busy or self._pending is not None:
            raise ValueError('invalid host decision read')
        self._busy = True
        try:
            self._check(self._scope.client, self._scope.project, self._branch)
            plan = self._calendar(query)
            if not isinstance(plan, DecisionPlan):
                return None
            result = await self._decision(query, plan)
            await self._confirm(result)
            # A new permanent hold invalidates the old plan. In that case
            # only a refusal at the new revision can reach this boundary.
            result.pop('decision', None)
            return result
        finally:
            self._busy = False

    def _check(self, client, project, branch):
        if ((client, project, branch) != (self._scope.client, self._scope.project, self._branch)
                or self._ledger.scope != self._scope or self._sources.scope != self._scope
                or self._sources.bank != self._bank or self._sources.engine is not self._engine
                or self._sources.request is not self._request):
            raise PermissionError('host scope changed')
        if self._label_lookup is not None:
            # Once invalidation is observed, a stale registry replica or a
            # clock rollback cannot make this channel valid again.
            if self._labels_revoked:
                raise PermissionError('branch label registration expired')
            try:
                if self._live_labels() != self._label_binding:
                    raise PermissionError('branch label registration changed')
            except PermissionError:
                self._labels_revoked = True
                raise

    def _check_pending(self, pending):
        if 'task' in pending:
            question, stamp = pending['task']
            current = self._calendar_or_task(question)
            if current is None or current.get('task_binding') != stamp:
                raise RuntimeError('task environment changed before delivery')
        if 'diagnosis' in pending:
            question, stamp = pending['diagnosis']
            current = read_experience(self._ledger, self._branch, self._experience_lookup, question)
            if current is None or current['binding'] != stamp:
                raise RuntimeError('diagnostic environment changed before delivery')
        if 'correction' in pending:
            question, stamp = pending['correction']
            current = self._correction(question)
            if current is None or current['correction_binding'] != stamp:
                raise RuntimeError('correction receipt changed before delivery')

    async def send_answer(self, client, project, query, write_now, branch='', *, compact_version=False):
        """Answer a bound, read-only memory question directly at the host.

        Re-read after generation or tool use. A draft or earlier answer is
        never an authority. No model output or prior gateway snapshot is an
        input to this operation. Do not fall back to the draft on failure.
        """
        if self._busy or self._pending is not None:
            raise RuntimeError('unfinished channel operation')
        if not isinstance(query, str) or not query.strip() or type(compact_version) is not bool:
            raise ValueError('expected a memory question')
        try:
            result = await self.request(client, project, 'context', query, branch)
        except (sqlite3.Error, TimeoutError) as error:
            # Only the read failed. Never retry (or mask) a transport error.
            self._check(client, project, branch)
            reason = '超时' if isinstance(error, TimeoutError) else '失败'
            _sync_call(write_now, f'本端项目记忆查询{reason}，当前状态待核验。请勿沿用旧结论。')
            return False
        self._busy = True
        pending, self._pending = self._pending, None
        try:
            # Semantic pages are full contextual evidence. This short-answer
            # path has no independent natural-language answer verification.
            # Consume the provisional pair without emitting a derived answer.
            if 'semantic' in pending or 'live_correction' in pending:
                return False
            def recheck():
                self._check_pending(pending)
                if 'decision' in pending:
                    self._check_decision(pending['decision'])
                self._check(client, project, branch)

            text = result['answer']
            if compact_version and result['method'] == 'record' and 'decision' not in pending:
                compact = deliver(result['context'], query, compact_version=True)
                if compact.method == 'record':
                    text = compact.text
            if not text or result['method'] in ('model', 'context'):
                text = '待核验。缺少可直接核验的答案。'
            return await send_verified(self._ledger, pending, [text], self._sources, self._specs,
                                       write_now, recheck=recheck)
        finally:
            self._busy = False

    async def request(self, client, project, operation, query='', branch=''):
        """Consume each snapshot once. Overlapping requests require distinct channels."""
        if self._busy:
            raise RuntimeError('overlapping channel operations')
        self._busy = True
        pending, self._pending = self._pending, None
        try:
            self._check(client, project, branch)
            if operation == 'revision':
                if pending is None or query:
                    raise PermissionError('missing matching context')
                self._check_pending(pending)
                await self._confirm(pending)
                return dict(revision=pending['revision'], context='')
            if pending is not None or operation != 'context' or not isinstance(query, str) or len(query) > 4000:
                raise ValueError('invalid host read')
            # Never use current source data to fill a historical gap.
            snapshot = await self._live_correction(query)
            if snapshot is None:
                snapshot = self._calendar_or_task(query)
            if isinstance(snapshot, DecisionPlan):
                snapshot = await self._decision(query, snapshot)
            if snapshot is None:
                snapshot = read_experience(self._ledger, branch, self._experience_lookup, query)
            if snapshot is None:
                snapshot = await self._semantic(query)
            if (snapshot is None and query.strip() and self._allow_mixed_recall is not None
                    and self._allow_mixed_recall(query) is True):
                # Leave time for the gateway to receive an explicit timeout
                # instead of letting the pending request exceed its deadline.
                snapshot = await self._recall.recall(query, mixed=True, timeout=2.5)
            if snapshot is None:
                snapshot = await read_verified(
                    self._ledger, self._sources, self._specs, query, branch=branch,
                    _reviewed_diagnostics=self._recall._diagnostics if self._recall is not None else None,
                    _include_tasks=self._task_lookup is None)
            response = dict(revision=snapshot['revision'], context=snapshot['context'])
            if snapshot.get('method', 'context') == 'context':
                answer = deliver(snapshot['context'], query)
                response.update(answer=answer.text, method=answer.method)
            else:
                response.update(answer=snapshot['answer'], method=snapshot['method'])
            self._check(client, project, branch)
            if _state(self._ledger) != snapshot['revision']:
                raise RuntimeError('stale host read')
            if 'live_correction_confirmation' in snapshot:
                channel,proof=snapshot['live_correction_confirmation']
                channel.confirm(proof)
            self._pending = dict(revision=snapshot['revision'], injected=tuple(snapshot.get('injected', ())),
                                 live_sources=tuple(snapshot.get('live_sources', ())))
            if 'semantic' in snapshot:
                self._pending['semantic'] = snapshot['semantic']
            if 'decision' in snapshot:
                self._pending['decision'] = snapshot['decision']
            if 'binding' in snapshot:
                self._pending['diagnosis'] = query, snapshot['binding']
            if 'task_binding' in snapshot:
                self._pending['task'] = query, snapshot['task_binding']
            if 'live_correction_binding' in snapshot:
                self._pending['live_correction']=query,snapshot['live_correction_binding']
            if 'correction_binding' in snapshot:
                self._pending['correction'] = query, snapshot['correction_binding']
            return response
        finally:
            self._busy = False
