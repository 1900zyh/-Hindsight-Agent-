"""M099. Verify the separate repair of a failed linked deletion on a fresh cluster."""
import unittest

from .pg_cleanup import TraceExercise


class LinkedCleanup(TraceExercise):
    evidence = []

    async def test_M099_full_trace_delete_linked(self):
        await self.exercise_reviewed()


def load_tests(loader, tests, pattern):
    return unittest.TestSuite([LinkedCleanup('test_M099_full_trace_delete_linked')])


if __name__ == '__main__':
    from .pg_fixture import run_isolated
    run_isolated(LinkedCleanup, __doc__)
