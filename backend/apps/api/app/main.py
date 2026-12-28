from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.modules.core.iam import iam_router
from app.modules.platform.documents.routes.router import documents_router
from app.modules.platform.governance.routes.router import governance_router
from app.modules.platform.billing.routes.router import billing_router
from app.modules.platform.notifications.routes.router import notifications_router
from app.modules.platform.operator.routes.router import operator_router
from app.modules.platform.control_plane.routes.router import control_plane_router
from app.modules.platform.regulatory.routes.router import regulatory_router
from app.modules.platform.integrations.routes.router import integrations_router
from app.modules.platform.integrations import connectors as _integrations_connectors  # noqa: F401
from app.modules.erp.coa.routes.router import erp_coa_router
from app.modules.erp.gl.routes.router import erp_gl_router
from app.modules.erp.journals.routes.router import erp_journals_router
from app.modules.erp.vouchers.routes.router import erp_vouchers_router
from app.modules.erp.accounts_payable.routes.router import erp_ap_router
from app.modules.erp.accounts_receivable.routes.router import erp_ar_router
from app.modules.erp.banking.routes.router import erp_m22_banking_router, legacy_banking_router
from app.modules.erp.reconciliation.routes.router import erp_m23_reconciliation_router, legacy_reconciliation_alias
from app.modules.erp.treasury.routes.treasury_router import erp_m24_treasury_router, legacy_treasury_router
from app.modules.erp.tax.routes.tax_router import erp_gst_router, erp_tds_router, erp_tax_compliance_router
from app.modules.erp.compliance.routes.router import erp_compliance_alias_router, erp_m21_compliance_router
from app.modules.erp.fiscal.routes.router import erp_fiscal_router
from app.modules.erp.procurement.routes.router import erp_procurement_router
from app.modules.erp.expenses.routes.router import erp_expenses_router
from app.modules.erp.assets.routes.router import erp_assets_router
from app.modules.erp.inventory.routes.router import erp_inventory_router
from app.modules.finance_os.invoice_ai.routes.router import router as finance_os_invoice_ai_router
from app.modules.finance_os.workflow_intelligence.routes.router import router as finance_os_workflow_intelligence_router
from app.modules.finance_os.memory.routes.router import router as finance_os_memory_router
from app.modules.finance_os.graph.routes.router import router as finance_os_graph_router
from app.modules.finance_os.agents.routes.router import router as finance_os_agents_router
from app.modules.finance_os.platform_ai_runtime.routes.router import copilot_router as finance_os_copilot_router
from app.modules.finance_os.platform_ai_runtime.routes.router import router as finance_os_platform_runtime_router
from app.modules.finance_os.forecasting.routes.router import router as finance_os_forecasting_router
from app.modules.finance_os.analytics.routes.router import router as finance_os_analytics_router
from app.modules.finance_os.audit_explorer.routes.router import router as finance_os_audit_explorer_router
from app.modules.erp.reporting.routes.router import router as erp_reporting_router
from app.modules.erp.consolidation.routes.router import router as erp_consolidation_router
from app.modules.erp.fx.routes.router import erp_fx_router
from app.modules.erp.import_customs.routes.router import erp_import_customs_router
from app.modules.erp.payroll.routes.router import erp_payroll_router
from app.modules.erp.security.routes.company_data_quality_routes import router as erp_company_dq_router
from app.modules.platform.api_gateway.routes.router import api_gateway_router
from app.modules.platform.api_gateway.middleware.gateway_middleware import GatewayMiddleware
from app.modules.platform.api_gateway.middleware.idempotency_middleware import IdempotencyMiddleware
from app.modules.platform.governance.middleware.audit_middleware import AuditCaptureMiddleware
from app.modules.platform.governance.middleware.governance_middleware import GovernanceEnforcementMiddleware
from app.modules.platform.governance.middleware.trace_middleware import GovernanceTraceMiddleware
from app.modules.workflows.routes.router import router as workflows_router
from app.api.routes import (
    agents,
    auth,
    companies,
    connectors,
    decisions_memory,
    graph,
    ingestion,
    job_schedules,
    memory_admin,
    observability,
    ops,
    platform_events,
    platform_webhooks,
    queue,
    retrieval,
    retrieval_eval,
    sources,
    training_eval,
    workflows,
)
from app.core.config import settings
from app.core.exception_handlers import register_exception_handlers
from app.legacy_deprecation_middleware import LegacyDeprecationMiddleware
from app.middleware import RequestMiddleware


@asynccontextmanager
async def lifespan(_app: FastAPI):
    from app.services.observability_service import startup_observability

    startup_observability()
    from app.core.security_validation import assert_prod_security

    assert_prod_security()
    # Phase 1 Wave 1 — ERP ACL bootstrap (command allowlists + intelligence ports)
    from app.modules.finance_os.bridges.erp_command_bridge.bootstrap import bootstrap_wave1_boundaries

    bootstrap_wave1_boundaries()
    if settings.postgres_dsn:
        from app.services.schema_registry import set_core_ready, warm_common_tables

        warm_common_tables()
        from app.modules.core.iam.services.iam_schema_service import core_schema_ready

        set_core_ready(core_schema_ready())
    if settings.postgres_dsn and settings.iam_use_db_auth:
        from app.modules.core.iam.services.iam_schema_service import core_schema_ready
        import logging

        if not core_schema_ready():
            logging.getLogger(__name__).warning(
                "IAM core schema not ready — run migrations 009+ before IAM_USE_DB_AUTH in production"
            )
        from app.modules.platform.governance.repositories.policy_repository import policy_repository

        if settings.postgres_dsn and not policy_repository.schema_ready():
            logging.getLogger(__name__).warning(
                "Governance schema not ready — run migrations 016+ (and 017 for physical audit table) in production"
            )
        from app.modules.platform.notifications.repositories.notification_repository import notification_repository

        if settings.postgres_dsn and not notification_repository.schema_ready():
            logging.getLogger(__name__).warning(
                "Notifications schema not ready — run migration 018 before production"
            )
        from app.modules.platform.billing.repositories.billing_repository import billing_repository

        if settings.postgres_dsn and not billing_repository.schema_ready():
            logging.getLogger(__name__).warning(
                "Billing schema not ready — run migration 065 before production"
            )
    yield
    from app.services.db import close_pool
    from app.services.redis_client import close_redis_pool

    close_pool()
    close_redis_pool()


app = FastAPI(title=settings.app_name, lifespan=lifespan)
register_exception_handlers(app)
app.add_middleware(IdempotencyMiddleware)
app.add_middleware(GatewayMiddleware)
app.add_middleware(AuditCaptureMiddleware)
app.add_middleware(GovernanceEnforcementMiddleware)
app.add_middleware(GovernanceTraceMiddleware)
app.add_middleware(LegacyDeprecationMiddleware)
app.add_middleware(RequestMiddleware)
cors_origins = [o.strip() for o in (settings.cors_allow_origins or "").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins or ["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_origin_regex=r"http://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_credentials=settings.cors_allow_credentials,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Org-Id", "X-Request-Id", "X-Idempotency-Key"],
)
from app.services.request_memo import RequestMemoMiddleware  # noqa: E402

app.add_middleware(RequestMemoMiddleware)  # outermost: every middleware and route shares one memo per request

app.include_router(auth.router, prefix=settings.api_prefix)  # legacy/compat auth surface + dual with iam_router
app.include_router(iam_router, prefix=settings.api_prefix)
app.include_router(sources.router, prefix=settings.api_prefix)  # legacy ops → prefer integrations
app.include_router(retrieval.router, prefix=settings.api_prefix)  # no modular twin yet
app.include_router(workflows.router, prefix=settings.api_prefix)  # legacy v1 workflows (deprecated headers)
app.include_router(workflows_router, prefix=settings.api_prefix)  # canonical modular workflows
app.include_router(decisions_memory.router, prefix=settings.api_prefix)  # legacy → finance-os/memory
app.include_router(agents.router, prefix=settings.api_prefix)  # legacy → finance-os/agents
app.include_router(governance_router, prefix=settings.api_prefix)
app.include_router(billing_router, prefix=settings.api_prefix)
app.include_router(notifications_router, prefix=settings.api_prefix)
app.include_router(documents_router, prefix=settings.api_prefix)
app.include_router(integrations_router, prefix=settings.api_prefix)
app.include_router(operator_router, prefix=settings.api_prefix)
app.include_router(control_plane_router, prefix=settings.api_prefix)
app.include_router(regulatory_router, prefix=settings.api_prefix)
app.include_router(api_gateway_router, prefix=settings.api_prefix)
app.include_router(erp_coa_router, prefix=settings.api_prefix)
app.include_router(erp_gl_router, prefix=settings.api_prefix)
app.include_router(erp_journals_router, prefix=settings.api_prefix)
app.include_router(erp_vouchers_router, prefix=settings.api_prefix)
app.include_router(erp_ap_router, prefix=settings.api_prefix)
app.include_router(erp_ar_router, prefix=settings.api_prefix)
app.include_router(erp_m22_banking_router, prefix=settings.api_prefix)  # canonical /erp/banking
app.include_router(legacy_banking_router, prefix=settings.api_prefix)  # FE fallback /banking/*
app.include_router(erp_m23_reconciliation_router, prefix=settings.api_prefix)  # canonical /erp/reconciliation
app.include_router(legacy_reconciliation_alias, prefix=settings.api_prefix)  # FE fallback /banking/reconciliation/*
app.include_router(erp_m24_treasury_router, prefix=settings.api_prefix)  # canonical /erp/treasury
app.include_router(legacy_treasury_router, prefix=settings.api_prefix)  # FE fallback /treasury/*
app.include_router(erp_gst_router, prefix=settings.api_prefix)
app.include_router(erp_tds_router, prefix=settings.api_prefix)
app.include_router(erp_tax_compliance_router, prefix=settings.api_prefix)
app.include_router(erp_compliance_alias_router, prefix=settings.api_prefix)  # alias /compliance → same M21 handlers
app.include_router(erp_m21_compliance_router, prefix=settings.api_prefix)  # canonical /erp/compliance
app.include_router(erp_fiscal_router, prefix=settings.api_prefix)
app.include_router(erp_procurement_router, prefix=settings.api_prefix)
app.include_router(erp_expenses_router, prefix=settings.api_prefix)
app.include_router(erp_assets_router, prefix=settings.api_prefix)
app.include_router(erp_inventory_router, prefix=settings.api_prefix)
app.include_router(finance_os_invoice_ai_router, prefix=settings.api_prefix)
app.include_router(finance_os_workflow_intelligence_router, prefix=settings.api_prefix)
app.include_router(finance_os_memory_router, prefix=settings.api_prefix)
app.include_router(finance_os_graph_router, prefix=settings.api_prefix)
app.include_router(finance_os_agents_router, prefix=settings.api_prefix)
app.include_router(finance_os_platform_runtime_router, prefix=settings.api_prefix)
app.include_router(finance_os_copilot_router, prefix=settings.api_prefix)
app.include_router(finance_os_forecasting_router, prefix=settings.api_prefix)
app.include_router(finance_os_analytics_router, prefix=settings.api_prefix)
app.include_router(finance_os_audit_explorer_router, prefix=settings.api_prefix)
app.include_router(erp_reporting_router, prefix=settings.api_prefix)
app.include_router(erp_consolidation_router, prefix=settings.api_prefix)
app.include_router(erp_fx_router, prefix=settings.api_prefix)
app.include_router(erp_import_customs_router, prefix=settings.api_prefix)
app.include_router(erp_payroll_router, prefix=settings.api_prefix)
app.include_router(erp_company_dq_router, prefix=settings.api_prefix)
app.include_router(companies.router, prefix=settings.api_prefix)
app.include_router(observability.router, prefix=settings.api_prefix)
app.include_router(ingestion.router, prefix=settings.api_prefix)
app.include_router(queue.router, prefix=settings.api_prefix)
app.include_router(memory_admin.router, prefix=settings.api_prefix)
app.include_router(graph.router, prefix=settings.api_prefix)
app.include_router(retrieval_eval.router, prefix=settings.api_prefix)
app.include_router(connectors.router, prefix=settings.api_prefix)
app.include_router(ops.router, prefix=settings.api_prefix)
app.include_router(platform_events.router, prefix=settings.api_prefix)
app.include_router(job_schedules.router, prefix=settings.api_prefix)
app.include_router(platform_webhooks.router, prefix=settings.api_prefix)
app.include_router(training_eval.router, prefix=settings.api_prefix)


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "service": settings.app_name}


@app.get("/ready")
def ready() -> dict:
    checks: dict[str, str] = {"api": "ok"}
    if settings.postgres_dsn:
        try:
            from app.services.db import get_db_conn

            with get_db_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
            checks["postgres"] = "ok"
        except Exception as exc:
            checks["postgres"] = f"error:{exc.__class__.__name__}"
        from app.services.migration_readiness import migration_status

        mig = migration_status()
        if mig.get("status") == "ok":
            checks["migrations"] = "ok"
        elif mig.get("status") == "pending":
            pending = mig.get("pending") or []
            checks["migrations"] = f"error:pending:{len(pending)}"
        elif mig.get("status") == "skipped":
            checks["migrations"] = "skipped"
        else:
            checks["migrations"] = f"error:{mig.get('detail', 'unknown')}"
    else:
        checks["postgres"] = "skipped"
        checks["migrations"] = "skipped"
    if settings.redis_url:
        try:
            from app.services.redis_client import get_redis_client

            client = get_redis_client()
            if client:
                client.ping()
                checks["redis"] = "ok"
            else:
                checks["redis"] = "skipped"
        except Exception as exc:
            checks["redis"] = f"error:{exc.__class__.__name__}"
    else:
        checks["redis"] = "skipped"
    if settings.postgres_dsn and settings.iam_use_db_auth:
        from app.modules.core.iam.services.iam_schema_service import core_schema_ready

        checks["iam_core_schema"] = "ok" if core_schema_ready() else "error:missing_core_schema"
    else:
        checks["iam_core_schema"] = "skipped"
    from app.services.observability_service import observability_status, validate_prod_observability

    obs = observability_status()
    checks["otel_ready"] = "ok" if obs["otel_ready"] else "degraded"
    checks["log_sink_configured"] = "ok" if obs["log_sink_configured"] else "skipped"
    valid, issues = validate_prod_observability()
    checks["observability"] = "ok" if valid else f"error:{','.join(issues)}"
    if any(str(value).startswith("error:") for value in checks.values()):
        from fastapi import HTTPException

        raise HTTPException(status_code=503, detail={"status": "not_ready", "checks": checks})
    return {"status": "ready", "service": settings.app_name, "checks": checks}
