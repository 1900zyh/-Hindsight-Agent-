"""Fresh correction progress for host-registered semantic pages.

The local/canonical receipt remains read-only and unchanged. This path uses
protected current(), which independently reads originals and updates its read
receipt. A numerical result never grants an external action or model accuracy.
"""
from types import MappingProxyType

from .correction_progress import _correction_snapshot,_NEXT_STEPS
from .hindsight import HindsightSources
from .ledger import Ledger,fingerprint
from .reader import _state
from .semantic_pages import SemanticPageHost


class SemanticCorrectionReader:
    def __init__(self,ledger,sources,hosts,*,branch=''):
        if (type(ledger) is not Ledger or type(sources) is not HindsightSources or
                type(hosts) is not tuple or not hosts or sources.scope!=ledger.scope):
            raise ValueError('expected fixed semantic correction hosts')
        bindings={};pins=[]
        for host in hosts:
            if type(host) is not SemanticPageHost or host.ledger is not ledger or host.sources is not sources:
                raise ValueError('semantic correction object mismatch')
            pins.append((host,host.registrations))
            for page in host.registrations.values():
                if page.branch!=branch:continue
                if page.page_id in bindings:raise ValueError('ambiguous semantic correction page')
                bindings[page.page_id]=host
        if not bindings:raise ValueError('semantic correction branch has no registered pages')
        self._ledger,self._sources,self._branch=ledger,sources,branch
        self._scope,self._bank=ledger.scope,sources.bank
        self._hosts=tuple(pins);self._bindings=MappingProxyType(bindings)
        self._check()

    def _check(self):
        if (self._ledger.scope!=self._scope or self._sources.scope!=self._scope or self._sources.bank!=self._bank or
                any(host.ledger is not self._ledger or host.sources is not self._sources or
                    host.registrations is not pages for host,pages in self._hosts)):
            raise PermissionError('semantic correction registration changed')
        for page_id,host in self._bindings.items():
            if host.registrations[page_id].branch!=self._branch:
                raise PermissionError('semantic correction page branch changed')

    def _local_receipt(self,page_id,observed,db):
        host=self._bindings[page_id]
        if (host.closed or host.ledger is not host._ledger or host.sources is not host._sources or
                host.pages.ledger is not host._ledger or host.ledger.scope!=host._scope or
                host.sources.scope!=host._scope or host.sources.bank!=host._bank or
                host.sources.engine is not host._engine or host.sources.request is not host._request_context or
                page_id in host._quarantined or observed.get('reviewer_version')!=host.reviewer_version or
                observed.get('rules_version')!=host.rules_version):
            raise RuntimeError('semantic correction current binding invalidated')
        binding=observed['semantic_binding']
        proof=db.execute('SELECT decision FROM semantic_page_proofs WHERE page=? AND binding=?',(page_id,binding)).fetchone()
        read=db.execute('SELECT binding,snapshot FROM semantic_page_reads WHERE page=?',(page_id,)).fetchone()
        gate=db.execute('SELECT * FROM semantic_page_maintenance WHERE page=?',(page_id,)).fetchone()
        usage=None
        if gate is not None:
            if gate['status']!='verified' or gate['binding']!=binding or db.execute('SELECT 1 FROM worker WHERE slot=0').fetchone():
                raise RuntimeError('semantic correction maintenance invalidated')
            usage=db.execute('SELECT day,job,tokens,settled FROM usage WHERE day=? AND job=?',(gate['day'],gate['ticket'])).fetchone()
            if usage is None or usage['settled']!=1:raise RuntimeError('semantic correction usage unsettled')
        if (proof is None or not isinstance(proof['decision'],str) or len(proof['decision'])!=64 or
                read is None or read['binding']!=binding or not isinstance(read['snapshot'],str) or len(read['snapshot'])!=64):
            raise RuntimeError('semantic correction proof or current read invalidated')
        return dict(proof=tuple(proof),read=tuple(read),gate=None if gate is None else tuple(gate),
                    usage=None if usage is None else tuple(usage))

    def confirm(self,result):
        if result is None:return
        confirmation=result['_confirmation'];state=confirmation['state']
        current,receipts=confirmation['current'],confirmation['receipts']
        # Run every authorization callback before the shared synchronous local
        # snapshot, including callbacks for pages read earlier in the batch.
        for host in dict.fromkeys(self._bindings[page_id] for page_id in receipts):host.check()
        self._check()
        progress,inventory=_correction_snapshot(self._ledger,confirmation['event_id'],self._branch)
        if progress!=confirmation['progress'] or inventory!=confirmation['inventory']:
            raise RuntimeError('correction page inventory changed before aggregate delivery')
        if _state(self._ledger)!=state:raise RuntimeError('correction policy changed during final checks')
        with self._ledger.connect() as db:
            for page_id,before in receipts.items():
                if self._local_receipt(page_id,current[page_id],db)!=before:
                    raise RuntimeError('semantic correction receipt changed before aggregate delivery')

    async def read(self,event_id):
        self._check();state=_state(self._ledger)
        progress,inventory=_correction_snapshot(self._ledger,event_id,self._branch)
        if progress is None:return None
        current={};receipts={}
        if progress['old_disabled']:
            for row in inventory['pages']:
                page_id=row['page']['page'];host=self._bindings.get(page_id)
                if host is None:continue
                registration=host.registrations[page_id]
                if inventory['claim'] not in {spec.claim.key for spec in registration.specs}:
                    raise PermissionError('semantic correction claim binding changed')
                current[page_id]=await host.current(page_id,reaudit=False)
                self._check()
                if current[page_id].get('status')=='verified':
                    with self._ledger.connect() as db:receipts[page_id]=self._local_receipt(page_id,current[page_id],db)
        # Earlier pages are re-read after the other source awaits. Keep all
        # returned candidate, original and maintenance binding digests private.
        for page_id,before in current.items():
            after=await self._bindings[page_id].current(page_id,reaudit=False)
            self._check()
            if after!=before:raise RuntimeError('semantic correction page changed during read')
        after,after_inventory=_correction_snapshot(self._ledger,event_id,self._branch)
        self._check()
        if after!=progress or after_inventory!=inventory or _state(self._ledger)!=state:
            raise RuntimeError('correction evidence changed during semantic read')
        canonical=progress['verified_pages'];semantic=0
        reasons=set(inventory['root_reasons'])
        reasons.discard('live_readback_required')
        for row in inventory['pages']:
            page_id=row['page']['page'];observed=current.get(page_id)
            if (observed is not None and observed.get('status')=='verified' and
                    observed.get('branch')==self._branch and observed.get('revision')==inventory['head'] and
                    all(isinstance(observed.get(key),str) and len(observed[key])==64
                        for key in ('semantic_binding','candidate_digest','snapshot_digest'))):
                if not row['canonical_verified']:semantic+=1
            else:
                reasons.update(row['reasons'])
                if observed is not None:reasons.add('semantic_readback_pending')
        if not inventory['pages'] and 'live_readback_required' in inventory['root_reasons']:
            reasons.add('live_readback_required')
        total=canonical+semantic
        next_step=next((text for reason,text in _NEXT_STEPS if reason in reasons),None)
        if next_step is None:
            next_step=('请核对其他读取入口是否仍会采用旧结论。' if total==progress['affected_pages']
                       else '请核对受影响页面的失败原因，定向刷新后独立回读。')
        public=dict(progress,canonical_verified_pages=canonical,semantic_verified_pages=semantic,
                    current_verified_pages=total,reasons=sorted(reasons),next_step=next_step)
        result=dict(progress=public,revision=state,
                    binding=fingerprint([event_id,inventory,current,receipts,public]),
                    _confirmation=dict(state=state,current=current,receipts=receipts,event_id=event_id,
                        progress=progress,inventory=inventory))
        self.confirm(result)
        return result
