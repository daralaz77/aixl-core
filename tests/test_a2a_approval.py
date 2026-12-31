"""The human question of `aixl_negotiate` is answered only with the approver's secret."""
import pytest

pytest.importorskip("a2a")
from aixl.agents.a2a_negotiate import approval_problem  # noqa: E402

ENV = {"AIXL_A2A_APPROVER_TOKEN": "person", "AIXL_A2A_TOKEN": "agent"}


def test_only_the_approvers_token_counts():
    assert approval_problem({"approval_token": "person"}, ENV) == ""
    for bad in ({}, {"approval_token": "agent"}, {"approval_token": 7}, {"approval_token": ""}):
        assert approval_problem(bad, ENV), bad


def test_it_fails_closed_without_a_separate_approver():
    assert approval_problem({"approval_token": ""}, {})
    assert approval_problem({"approval_token": "same"}, {"AIXL_A2A_APPROVER_TOKEN": "same", "AIXL_A2A_TOKEN": "same"})
