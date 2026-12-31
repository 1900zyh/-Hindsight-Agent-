"""Collect the isolated supplemental drill receipts."""
from memory_guard.drill_evidence import drill_receipt, validate_drills

from . import (test_archive_chain, test_dual_session_chain, test_environment_chain,
               test_experience_chain, test_no_record_chain)


_DRILLS = dict(dual_session=test_dual_session_chain, environment=test_environment_chain,
               no_record=test_no_record_chain, experience=test_experience_chain, archive=test_archive_chain)


def run_drills():
    """Run each fixture once. A failed drill cannot produce a passing receipt."""
    return [drill_receipt(key, module.run_drill()) for key, module in _DRILLS.items()]
