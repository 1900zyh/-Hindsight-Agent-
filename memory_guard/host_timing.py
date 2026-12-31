"""Optional in-memory prompt-to-injection measurements for a trusted host.

Freeze the plan before observing any attempts. Use opaque, host-assigned
identifiers only. Call start at prompt submission and finish on confirmed
injection or terminal failure, before generation. A hit requires the host to
have checked the actual injection against its intended evidence and scope.
These receipts never attest their own provenance or issue a timing review.
"""
import re
from threading import Lock
from time import perf_counter_ns
from uuid import uuid4

from .ledger import fingerprint


def _opaque(value):
    return type(value) is str and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}', value)


def _attempt(row, *, synthetic):
    return (type(row) is tuple and len(row) == 4 and all(_opaque(v) for v in row)
            and row[1] in ('codex', 'dsh') and (row[3] in ('first', 'ordinary', 'expected_empty')
                                                or synthetic and row[3] == 'timeout_probe'))


class HostTimingCapture:
    """A single ordered run. Concurrent attempts may finish in any order.

    The host must independently retain run_id, candidate and attempts before
    starting. Fixtures are synthetic by default. An injected test clock cannot
    produce the production format. Never use a query, path or project name as
    an ID. The recorder keeps only the digest of the candidate file manifest.
    """

    def __init__(self, files, attempts, *, run_id=None, clock_ns=None, synthetic=True):
        if type(synthetic) is not bool or clock_ns is not None and (not synthetic or not callable(clock_ns)):
            raise ValueError('invalid timing mode or clock')
        if type(files) is not dict or not files:
            raise ValueError('missing candidate manifest')
        files = files.copy()
        if not all(type(k) is str and k.strip() and type(v) is str and re.fullmatch('[0-9a-f]{64}', v)
                   for k, v in files.items()):
            raise ValueError('invalid candidate manifest')
        self._candidate = fingerprint(files)
        self._run_id = uuid4().hex if run_id is None else run_id
        if not _opaque(self._run_id) or type(attempts) not in (list, tuple):
            raise ValueError('invalid run or plan')
        self._attempts = tuple(attempts)
        if (not self._attempts or not all(_attempt(row, synthetic=synthetic) for row in self._attempts)
                or len({row[0] for row in self._attempts}) != len(self._attempts)):
            raise ValueError('invalid or duplicate attempt')
        self._synthetic = synthetic
        self._split = 'synthetic-host-recall' if synthetic else 'host-recall'
        # Some Windows Python versions back monotonic_ns with a coarse
        # millisecond tick. perf_counter_ns uses the high-resolution counter.
        self._clock = perf_counter_ns if clock_ns is None else clock_ns
        self._lock = Lock()
        self._last = -1
        self._active = {}
        self._completed = {}
        self._invalid = False

    @property
    def run_id(self):
        return self._run_id

    @property
    def candidate(self):
        return self._candidate

    @property
    def attempts(self):
        return self._attempts

    def _require(self, valid):
        # Dropping a malformed event and continuing could bias the denominator.
        if self._invalid or not valid:
            self._invalid = True
            raise RuntimeError('inconsistent timing run')

    def _now(self):
        try:
            stamp = self._clock()
        except Exception:
            self._invalid = True
            raise RuntimeError('timing clock unavailable') from None
        self._require(type(stamp) is int and 0 <= stamp < 2**63 and stamp >= self._last)
        self._last = stamp
        return stamp

    def start(self, uid, client, project, phase):
        """Check the planned submission and return a run-local opaque handle."""
        with self._lock:
            stamp = self._now()
            row = uid, client, project, phase
            index = len(self._active) + len(self._completed)
            self._require(_attempt(row, synthetic=self._synthetic) and index < len(self.attempts)
                          and self.attempts[index] == row)
            handle = object()
            self._active[handle] = index, stamp
            return handle

    def finish(self, handle, outcome):
        """Record exactly one terminal outcome, including timeouts and failures."""
        with self._lock:
            stamp = self._now()
            self._require(type(handle) is object and handle in self._active and type(outcome) is str
                          and outcome in ('hit', 'empty', 'timeout', 'failure', 'mismatch'))
            index, start = self._active.pop(handle)
            # Keep sub-millisecond resolution at the 1,500 ms threshold.
            self._completed[index] = (stamp - start) / 1_000_000, outcome

    def export(self):
        """Return an independent snapshot in planned order, never a partial run."""
        with self._lock:
            if self._invalid or len(self._completed) != len(self.attempts):
                raise RuntimeError('invalid or incomplete timing run')
            samples = []
            for index, (uid, client, project, phase) in enumerate(self.attempts):
                ms, outcome = self._completed[index]
                samples.append(dict(id=uid, client=client, project=project, phase=phase, ms=ms, outcome=outcome))
            return dict(split=self._split, scope='prompt-through-injection', complete=True,
                        run_id=self.run_id, candidate=self.candidate, samples=samples)
