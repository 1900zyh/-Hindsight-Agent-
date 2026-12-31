"""M099. Test both legacy policies with authorized pre-removal of trace text.

Create disposable clusters and synthetic originals exclusively through the
same isolated fixture used by the separate after-the-fact repair experiments.
"""
import unittest

from .pg_delete import DeleteRestore


class TraceFirst(DeleteRestore):
    evidence = []
    trace_first = True


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(TraceFirst(name) for name in ('test_M099_legacy', 'test_M099_legacy_linked'))


if __name__ == '__main__':
    from .pg_fixture import run_isolated
    run_isolated(TraceFirst, __doc__)
