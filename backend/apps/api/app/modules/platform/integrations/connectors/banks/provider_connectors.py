from __future__ import annotations

from app.modules.platform.integrations.connectors.banks.stub_bank_connector import StubBankConnector
from app.modules.platform.integrations.services.connector_registry import connector_registry


def _make_provider_connector(provider_name: str) -> StubBankConnector:
    class ProviderConnector(StubBankConnector):
        def execute_payment(self, **kwargs):
            from app.core.config import settings

            if settings.integrations_use_stubs():
                return super().execute_payment(**kwargs)
            raise RuntimeError(
                f"{self.provider_name} has no live bank API; stub payment is disabled"
            )

        def import_transactions(self, **kwargs):
            from app.core.config import settings

            if settings.integrations_use_stubs():
                return super().import_transactions(**kwargs)
            raise RuntimeError(
                f"{self.provider_name} has no live bank API; stub import is disabled"
            )

    ProviderConnector.provider_name = provider_name
    return ProviderConnector()


for _name in ("icici", "hdfc", "axis", "razorpayx", "yes_bank", "kotak"):
    connector_registry.register(_make_provider_connector(_name))
