"""Pure scope classification shared by receipt producers and consumers."""
import re


M099_SUITES = frozenset({
    'pg_erasure', 'pg_expiry', 'pg_cleanup', 'pg_delete', 'pg_linked_cleanup',
    'pg_trace_first', 'pg_trace_policy', 'pg_trace_policy_catalog', 'pg_session_erasure',
})

# Older unit tests devoted to the erasure scenario predate numbered IDs.
_ERASURE_METHODS = {
    'test_negative_controls_stop_even_with_clean_prevention_case',
    'test_expiry_sweep_cannot_clear_immediate_residue_or_hide_missing_evidence',
    'test_incomplete_cleanup_is_reported_without_sensitive_exception_text',
    'test_negative_controls_cannot_be_overridden_by_a_summary',
    'test_missing_or_inconsistent_controlled_erasure_stops_before_export',
}


def erasure_only(uid):
    """Keep shared checks for other cases, e.g. M020 and M087."""
    method = uid.rsplit('.', 1)[-1]
    return method in _ERASURE_METHODS or set(re.findall(r'M[0-9]{3}', method)) == {'M099'}
