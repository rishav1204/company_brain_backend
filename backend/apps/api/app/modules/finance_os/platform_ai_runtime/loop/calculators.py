"""Read-only wrappers around platform calculators. Failures stay visible."""

from __future__ import annotations


class CalculatorService:
    def gst_liability_summary(self, org_id: str, **kwargs) -> dict:
        return _call(
            org_id,
            "app.modules.erp.tax.services.gst_return_service",
            "gst_return_service",
            "list_returns",
            **kwargs,
        )

    def tds_summary(self, org_id: str, **kwargs) -> dict:
        return _call(
            org_id,
            "app.modules.erp.tax.services.tds_return_service",
            "tds_return_service",
            "list_returns",
            **kwargs,
        )

    def treasury_cash_position(self, org_id: str, **kwargs) -> dict:
        return _call(
            org_id,
            "app.modules.erp.treasury.services.cash_position_service",
            "cash_position_service",
            "get_position",
            **kwargs,
        )

    def unreconciled_items(self, org_id: str, **kwargs) -> dict:
        return _call(
            org_id,
            "app.modules.erp.banking.services.reconciliation_service",
            "reconciliation_service",
            "list_unreconciled",
            **kwargs,
        )


def _call(org_id: str, module: str, service_name: str, fn: str, **kwargs) -> dict:
    try:
        import importlib

        mod = importlib.import_module(module)
        service = getattr(mod, service_name)
        method = getattr(service, fn)
        result = method(org_id, **kwargs) if kwargs else method(org_id)
        return {"status": "ok", "result": result}
    except Exception as exc:
        return {"status": "unavailable", "detail": str(exc)[:200]}


calculator_service = CalculatorService()
