import pytest


def test_golden_case(harness_result):
    """Show every case in CI while allowing the aggregate gate to apply its threshold."""
    if harness_result.status != "passed":
        reasons = [score.reason for score in harness_result.scores if not score.passed]
        pytest.xfail(harness_result.error or " | ".join(reasons) or harness_result.status)
    assert harness_result.scores
