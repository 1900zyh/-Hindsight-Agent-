"""Opt-in startup-owned local BM25 candidates. Ranking is never evidence."""
from collections import Counter
from dataclasses import dataclass
import math
import re
from types import MappingProxyType
from .ledger import Scope, identifier

TOKEN=re.compile(r'[^\W_]+',re.UNICODE)
KINDS=frozenset(('world','experience','observation'))

@dataclass(frozen=True)
class LexicalEntry:
    unit_id:str
    fact_type:str
    text:str

class LocalLexicalIndex:
    """One fixed local index copied by the trusted startup factory.

    Text stays local and is used only to rank opaque IDs. A source may change
    after indexing. The existing source resolver still decides admissibility.
    Unicode tokenization supplies no Chinese segmentation or stemming.
    """
    __slots__=('_scope','_bank','_rows','_counts','_lengths','_average','_frequency','_sealed')
    def __setattr__(self,name,value):
        if getattr(self,'_sealed',False):raise AttributeError('fixed lexical index')
        object.__setattr__(self,name,value)
    def __init__(self,scope,bank,entries):
        if type(scope)is not Scope or type(entries)is not tuple or len(entries)>10000:
            raise ValueError('expected fixed scoped lexical entries')
        identifier(bank)
        rows=[];seen=set();total=0
        for item in entries:
            if (type(item)is not LexicalEntry or item.fact_type not in KINDS or
                type(item.unit_id)is not str or not item.unit_id or len(item.unit_id)>256 or
                type(item.text)is not str or not item.text.strip() or len(item.text)>65536 or item.unit_id in seen):
                raise ValueError('invalid fixed lexical entry')
            total+=len(item.text)
            if total>16777216:raise ValueError('local lexical index exceeds bound')
            seen.add(item.unit_id);rows.append(item)
        counts=tuple(MappingProxyType(dict(Counter(TOKEN.findall(item.text.casefold()))))for item in rows)
        self._scope,self._bank,self._rows=scope,bank,tuple((r.unit_id,r.fact_type)for r in rows)
        self._counts=counts;self._lengths=tuple(sum(c.values())for c in counts)
        self._average=sum(self._lengths)/len(rows)if rows else 0
        self._frequency=MappingProxyType(dict(Counter(term for c in counts for term in c)))
        self._sealed=True
    def bound_to(self,scope,bank):return self._scope==scope and self._bank==bank
    def rank(self,query,*,kinds,limit=5):
        if (type(query)is not str or not query.strip()or len(query)>4000 or type(limit)is not int or
            not 0<limit<=20 or type(kinds)is not tuple or any(k not in KINDS for k in kinds)):
            raise ValueError('invalid lexical request')
        terms=sorted(set(TOKEN.findall(query.casefold())));n=len(self._rows);ranked=[]
        for position,((uid,kind),count,length)in enumerate(zip(self._rows,self._counts,self._lengths,strict=True)):
            if kind not in kinds:continue
            score=0.0
            if self._average:
                norm=1.2*(1-.75+.75*length/self._average)
                for term in terms:
                    tf=count.get(term,0)
                    if tf:score+=math.log1p((n-self._frequency[term]+.5)/(self._frequency[term]+.5))*tf*2.2/(tf+norm)
            # Zero overlap supplies no extra arbitrary source candidate.
            if score>0:ranked.append((score,position,uid,kind))
        return tuple((uid,kind)for score,position,uid,kind in sorted(ranked,key=lambda x:(-x[0],x[1]))[:limit])

def reciprocal_rank_fusion(engine,lexical,*,maximum=2000):
    """Fixed equal-weight RRF60. Ties use lexical rank then engine rank."""
    if type(maximum)is not int or not 0<maximum<=2000:raise ValueError('invalid fusion bound')
    if type(engine)is not tuple or type(lexical)is not tuple or len(engine)>2000 or len(lexical)>20:
        raise ValueError('bounded candidate tuples required')
    scores={};positions=[];types={}
    for arm in (engine,lexical):
        seen=set()
        order={};positions.append(order)
        for uid,kind in arm:
            if type(uid)is not str or not uid or kind not in KINDS:raise ValueError('invalid candidate identity')
            if uid in types and types[uid]!=kind:raise ValueError('conflicting candidate type')
            types[uid]=kind
            if uid in seen:continue
            seen.add(uid);order[uid]=len(seen)
            scores[uid]=scores.get(uid,0)+1/(60+len(seen))
    e,l=positions
    return tuple((uid,types[uid])for uid in sorted(scores,key=lambda uid:(-scores[uid],l.get(uid,len(l)+1),e.get(uid,len(e)+1)))[:maximum])
