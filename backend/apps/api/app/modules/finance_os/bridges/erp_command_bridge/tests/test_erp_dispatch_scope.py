from app.modules.finance_os.bridges.erp_command_bridge.handlers.erp_dispatch import _drop_unaccepted_scope


def _create_invoice(org_id, *, total_amount, branch_id=None):
    return None


def _report(org_id, *, branch_ids=None):
    return None


def _flexible(org_id, **kwargs):
    return None


def test_branch_scope_dropped_when_target_does_not_take_it() -> None:
    # Regression: copilot AP/AR confirms failed with "unexpected keyword argument 'branch_ids'".
    kw = {"total_amount": 1, "branch_ids": ["b1"], "branch_id": "b1"}
    assert _drop_unaccepted_scope(_create_invoice, kw) == {"total_amount": 1, "branch_id": "b1"}


def test_branch_scope_kept_when_accepted_and_other_keys_untouched() -> None:
    assert _drop_unaccepted_scope(_report, {"branch_ids": ["b1"]}) == {"branch_ids": ["b1"]}
    assert _drop_unaccepted_scope(_create_invoice, {"bogus": 1}) == {"bogus": 1}
    assert _drop_unaccepted_scope(_flexible, {"branch_ids": ["b1"]}) == {"branch_ids": ["b1"]}


def test_bad_arguments_become_readable_errors() -> None:
    import pytest

    from app.modules.finance_os.bridges.erp_command_bridge.handlers.erp_dispatch import _check_arguments

    with pytest.raises(ValueError, match="does not take notes"):
        _check_arguments(_create_invoice, {"total_amount": 1, "notes": "x"}, "first", "svc.create_invoice")
    with pytest.raises(ValueError, match="needs total_amount"):
        _check_arguments(_create_invoice, {}, "first", "svc.create_invoice")
    _check_arguments(_create_invoice, {"total_amount": 1}, "first", "svc.create_invoice")
    _check_arguments(_flexible, {"anything": 1}, "first", "svc.flexible")
