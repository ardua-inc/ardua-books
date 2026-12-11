"""THROWAWAY PROOF -- removed before merge. Fails on purpose to show CI's
test job stops everything gated behind it."""


def test_deliberate_failure_to_prove_the_ci_gate():
    assert False, "deliberate failure: the CI gate must stop build and deploy"
