"""Read-only current receipts for explicitly registered canonical pages."""
from dataclasses import asdict
from types import MappingProxyType

from .correction_progress import _correction_snapshot,_NEXT_STEPS
from .hindsight import HindsightSources
from .ledger import Ledger,encode,fingerprint
from .pages import Pages
from .reader import _state
from .service_integration import ServicePage

def _path_identity(path):
    state=path.stat()
    return path.resolve(),state.st_dev,state.st_ino

class CanonicalCorrectionReader:
    """Verify external originals and the exact persisted page on every read.

    Registrations come from trusted startup. No page is chosen by query text.
    This channel performs no refresh, page verification write or usage change.
    Current observations and the revision pair remain cooperative snapshots.
    """
    def __init__(self,ledger,sources,registrations,*,branch=''):
        if (type(ledger)is not Ledger or type(sources)is not HindsightSources or
                sources.scope!=ledger.scope or type(registrations)is not tuple or not registrations or
                any(type(page)is not ServicePage or any(spec.scope!=ledger.scope or spec.bank_id!=sources.bank
                    or spec.claim.branch not in ('',branch) for spec in page.specs) for page in registrations) or
                len({page.page_id for page in registrations})!=len(registrations)):
            raise ValueError('expected fixed same-scope canonical correction pages')
        self.ledger,self.sources,self.branch=ledger,sources,branch
        self.pages=Pages(ledger)
        self.registrations=MappingProxyType({page.page_id:page for page in registrations})
        self._pin=self._identity()
        self._methods=(self.check,self.read,self.confirm,self._observe,self._local)

    def _identity(self):
        ledger,sources=self.ledger,self.sources
        return (id(ledger),ledger.scope,_path_identity(ledger.path),_path_identity(ledger.directory),ledger.clock,ledger.connect,
            tuple(getattr(ledger,n)for n in('_resolve','_revision','_events','_validate','excluded_source')),
            id(sources),sources.scope,sources.bank,id(sources.engine),id(sources.request),sources.timeout,
            sources.snapshot,sources.publication_receipt,sources.engine.get_mental_model,
            tuple(getattr(sources,n)for n in('_originals','_original','_unit','_trace','_readback',
                '_references','_metadata','_validate_unit','_matches')),
            sources.engine.get_document,sources.engine.get_memory_unit,sources.engine.list_memory_units,
            self.branch,id(self.pages),self.pages.ledger is ledger,self.pages.current,
            self.pages._project,self.pages._keys,
            id(self.registrations),encode([asdict(page)for page in self.registrations.values()]))

    def check(self):
        if ((self.check,self.read,self.confirm,self._observe,self._local)!=self._methods or
                CanonicalCorrectionReader._identity(self)!=self._pin):
            raise PermissionError('canonical correction registration changed')
        return True

    def _local(self):
        CanonicalCorrectionReader.check(self)
        with self.ledger.connect()as db:
            return fingerprint([
                [tuple(row)for row in db.execute('SELECT * FROM pages ORDER BY page')],
                [tuple(row)for row in db.execute('SELECT * FROM jobs ORDER BY page,rev')],
                [tuple(row)for row in db.execute('SELECT * FROM usage ORDER BY day,job')],
                [tuple(row)for row in db.execute('SELECT * FROM worker ORDER BY slot')],
                [tuple(row)for row in db.execute('SELECT * FROM bindings ORDER BY page,claim')]])

    async def _observe(self,page,inventory):
        CanonicalCorrectionReader.check(self)
        with self.ledger.connect()as db:
            local=db.execute('SELECT * FROM pages WHERE page=?',(page.page_id,)).fetchone()
            if (local is None or local['status']!='verified' or
                    db.execute('SELECT 1 FROM worker').fetchone() is not None or
                    db.execute('SELECT 1 FROM usage WHERE settled=0').fetchone() is not None):
                return None
            revision=local['rev']
        if revision!=inventory['head']:
            return None
        try:
            model=await self.sources.engine.get_mental_model(self.sources.bank,page.page_id,detail='full',request_context=self.sources.request)
            CanonicalCorrectionReader.check(self)
            written=self.sources.snapshot(model,revision=revision)
            if written.name!=page.name:return None
            _written,readback,_sources=await self.sources.publication_receipt(written,page.specs,recheck=self.check)
            CanonicalCorrectionReader.check(self)
            if not self.pages.current(readback)['verified']:return None
            return fingerprint(asdict(readback))
        except PermissionError:
            raise
        except Exception:
            # Missing, stale or changed originals/pages are unavailable. They
            # cannot restore an older value or become a current verification.
            CanonicalCorrectionReader.check(self)
            return None

    def confirm(self,result):
        if result is None:return
        CanonicalCorrectionReader.check(self);confirmation=result['_confirmation']
        progress,inventory=_correction_snapshot(self.ledger,confirmation['event_id'],self.branch)
        if (progress!=confirmation['progress'] or inventory!=confirmation['inventory'] or
                _state(self.ledger)!=confirmation['state'] or self._local()!=confirmation['local']):
            raise RuntimeError('canonical correction state changed before delivery')

    async def read(self,event_id):
        CanonicalCorrectionReader.check(self);state=_state(self.ledger);local=self._local()
        progress,inventory=_correction_snapshot(self.ledger,event_id,self.branch)
        if progress is None:return None
        observed={}
        if progress['old_disabled']:
            for row in inventory['pages']:
                page_id=row['page']['page'];page=self.registrations.get(page_id)
                if page is None:continue
                if inventory['claim']not in {spec.claim.key for spec in page.specs}:
                    raise PermissionError('canonical correction claim changed')
                observed[page_id]=await self._observe(page,inventory)
        for page_id,before in observed.items():
            if await self._observe(self.registrations[page_id],inventory)!=before:
                raise RuntimeError('canonical page changed during aggregate read')
        CanonicalCorrectionReader.check(self)
        after,after_inventory=_correction_snapshot(self.ledger,event_id,self.branch)
        if progress!=after or inventory!=after_inventory or state!=_state(self.ledger) or local!=self._local():
            raise RuntimeError('canonical correction inventory changed during read')
        reasons=set(inventory['root_reasons']);reasons.discard('live_readback_required')
        current=0
        for row in inventory['pages']:
            if observed.get(row['page']['page'])is not None:current+=1
            else:reasons.update(row['reasons'])
        if not inventory['pages']and 'live_readback_required'in inventory['root_reasons']:reasons.add('live_readback_required')
        next_step=next((text for flag,text in _NEXT_STEPS if flag in reasons),None)
        if next_step is None:
            next_step=('请核对其他读取入口是否仍会采用旧结论。'if current==progress['affected_pages']
                else'请核对受影响页面的失败原因，定向刷新后独立回读。')
        public=dict(progress,canonical_verified_pages=progress['verified_pages'],semantic_verified_pages=0,
            canonical_current_verified_pages=current,current_verified_pages=current,reasons=sorted(reasons),next_step=next_step)
        result=dict(progress=public,revision=state,binding=fingerprint([event_id,inventory,observed,public]),
            _confirmation=dict(event_id=event_id,progress=progress,inventory=inventory,state=state,local=local))
        self.confirm(result);return result
