"""Opt-in preference worker for one client and one host change feed.

Use one consumer per client. The trusted host supplies history(client, after),
returning the current (sequence, PreferenceCandidate) pairs in increasing order.
Sequences start at one, never reset, and must advance on any change to the
proposal or its original (including retractions). lookup is a separate host
original-turn lookup as in scan_turns. Neither input is copied to a new queue.

infer(route, payload) must enforce max_total_tokens and report total_tokens.
Only the host chooses this callable and the project extraction model. There is
no default network client, model, timer, or background scan.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from .ledger import identifier
from .privacy import PrivacyStore
from .turns import HostTurn, PreferenceCandidate, scan_turns, turn_key


@dataclass(frozen=True)
class PreferenceBatch:
    store: PrivacyStore
    history: Callable[[str, int], Iterable[tuple[int, PreferenceCandidate]]]
    lookup: Callable[[str, str, str], HostTurn | None]
    infer: Callable[[str, dict], dict]
    project_model: str
    max_total_tokens: int

    def __post_init__(self):
        identifier(self.project_model)
        if type(self.max_total_tokens) is not int or self.max_total_tokens <= 0:
            raise ValueError('Expected a positive request token cap')

    def _cursor(self):
        # An initial preview can use an existing read-only PrivacyStore.
        db = self.store._db
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='preference_cursor'").fetchone():
            return 0
        return db.execute('SELECT seq FROM preference_cursor WHERE id=1').fetchone()[0]

    def _advance(self, seq, route):
        with self.store._write():
            if self.store.settings() != route:
                return
            db = self.store._db
            db.execute('CREATE TABLE IF NOT EXISTS preference_cursor(id INTEGER PRIMARY KEY CHECK(id=1), seq INTEGER)')
            db.execute('''INSERT INTO preference_cursor VALUES(1,?)
                          ON CONFLICT(id) DO UPDATE SET seq=max(seq,excluded.seq)''', (seq,))

    def _request(self, route, payload):
        result = self.infer(route, dict(payload, max_total_tokens=self.max_total_tokens))
        used = result.get('total_tokens') if isinstance(result, dict) else None
        if type(used) is not int or used < 0:
            raise ValueError('Missing model usage')
        return result, used

    def run(self, *, mode='incremental', dry_run=False, budget=None, token_budget=None):
        """Run or preview a batch. Both optional budgets apply per invocation.

        Reserve the maximum total token cost of every planned judgment before
        making the first request. A bad receipt stops further requests. Failed
        work leaves the cursor in place. An incremental retry can reuse each
        decision already committed by PrivacyStore before an interruption.
        """
        if mode not in ('incremental', 'full', 'reanalyze') or type(dry_run) is not bool:
            raise ValueError('Invalid scan options')
        limits = [n for n in (budget, token_budget) if n is not None]
        if any(type(n) is not int or n < 0 for n in limits):
            raise ValueError('Expected nonnegative integer budgets')
        if token_budget is not None:
            capacity = token_budget // self.max_total_tokens
            budget = capacity if budget is None else min(budget, capacity)

        route = self.store.settings()
        cursor = self._cursor()
        last = cursor if mode == 'incremental' else 0
        candidates = []
        if route['learning']:
            for seq, candidate in self.history(self.store.client, last):
                if type(seq) is not int or not last < seq <= 2**63 - 1:
                    raise ValueError('Invalid history sequence')
                last = seq
                candidates.append(candidate)

        requests = tokens = 0
        stopped = None

        def analyze(payload):
            nonlocal requests, tokens, stopped
            if stopped or self.store.settings() != route:
                stopped = stopped or 'route_changed'
                raise RuntimeError('Batch stopped')
            requests += 1
            stopped = 'unverified_usage'
            result, used = self._request('preference', payload)
            tokens += used
            if used > self.max_total_tokens:
                stopped = 'over_budget'
                raise ValueError('Model exceeded its token cap')
            if type(result.get('accepted')) is not bool:
                stopped = 'invalid_verdict'
                raise ValueError('Expected a boolean decision')
            stopped = None
            return result['accepted']

        report = scan_turns(self.store, candidates, self.lookup, mode=mode, dry_run=dry_run,
                            budget=budget, analyze=analyze)
        if route != self.store.settings():
            stopped = stopped or 'route_changed'
        elif not route['learning']:
            stopped = 'learning_paused'
        elif report['paused']:
            stopped = 'budget'
        failures = {'lookup_failed', 'analysis_failed', 'source_mismatch', 'conflict', 'stale', 'paused', 'pending'}
        if not (dry_run or stopped or failures.intersection(report['outcomes'])) and last > cursor:
            self._advance(last, route)
        # scan_turns counts invocations of analyze. After a faulty receipt the
        # callback fails closed without making another model request.
        return dict(report, calls=requests, tokens=tokens, estimated_tokens=report['estimated'] * self.max_total_tokens,
                    paused=bool(stopped), reason=stopped, cursor=self._cursor())

    def extract_project(self, project: str, turn_id: str) -> str | None:
        """Return an untrusted fragment for review, without writing a fact."""
        turn = turn_key(project, turn_id)
        if not self.store.allowed(turn):
            return None
        client = self.store.client
        try:
            source = self.lookup(client, project, turn_id)
        except Exception:
            return None
        if not isinstance(source, HostTurn) or (source.source_client, source.session_client,
                source.project, source.turn_id) != (client, client, project, turn_id):
            return None
        cleaned = self.store.guard(turn, source.text, channel='model', record=source.record and not source.withdrawn,
                                   sources=tuple(turn_key(project, t) for t in source.sources),
                                   sensitive=source.sensitive, subagent=source.subagent)
        if (not cleaned or cleaned != source.text or source.role != 'user' or source.quoted
                or source.origin != 'user_turn'):
            return None
        result, used = self._request('project', dict(model=self.project_model, original=cleaned))
        fragment = result.get('fragment')
        if used > self.max_total_tokens:
            raise ValueError('Model exceeded its token cap')
        try:
            current = self.lookup(client, project, turn_id)
        except Exception:
            return None
        if not isinstance(current, HostTurn) or current != source:
            return None
        if isinstance(fragment, str) and fragment.strip() and fragment in cleaned and self.store.allowed(turn):
            return fragment
        return None
