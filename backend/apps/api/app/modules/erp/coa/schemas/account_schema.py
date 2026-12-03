from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class AccountGroupCreateRequest(BaseModel):
    group_name: str = Field(min_length=2, max_length=256)
    group_code: str = Field(min_length=1, max_length=64)
    parent_group_id: str | None = None
    group_type: str = Field(min_length=3, max_length=32)
    nature: str = Field(min_length=4, max_length=16)
    company_id: str | None = None


class AccountGroupUpdateRequest(BaseModel):
    group_name: str = Field(min_length=2, max_length=256)
    parent_group_id: str | None = None


ACCOUNT_TYPE_ALIASES = {"income": "revenue", "sales": "revenue", "purchase": "expense"}


def _optional_uuid(value: str | None, field: str) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return str(UUID(text))
    except ValueError as exc:
        raise ValueError(f"{field} must be a UUID") from exc


class AccountCreateRequest(BaseModel):
    account_code: str = Field(min_length=1, max_length=64)
    account_name: str = Field(min_length=2, max_length=256)
    account_type: str = Field(min_length=3, max_length=32)
    group_id: str
    parent_account_id: str | None = None
    is_postable: bool = True
    currency_code: str = Field(default="INR", max_length=8)
    company_id: str | None = None

    @field_validator("account_type")
    @classmethod
    def _normalize_account_type(cls, value: str) -> str:
        normalized = value.strip().lower()
        return ACCOUNT_TYPE_ALIASES.get(normalized, normalized)

    @field_validator("group_id")
    @classmethod
    def _require_group(cls, value: str) -> str:
        group_id = _optional_uuid(value, "group_id")
        if not group_id:
            raise ValueError("Select the account group this ledger belongs to")
        return group_id

    @field_validator("parent_account_id", "company_id")
    @classmethod
    def _blank_to_none(cls, value: str | None, info) -> str | None:
        return _optional_uuid(value, info.field_name)


class AccountUpdateRequest(BaseModel):
    account_name: str = Field(min_length=2, max_length=256)
    parent_account_id: str | None = None


class CostCenterCreateRequest(BaseModel):
    cost_center_code: str = Field(min_length=1, max_length=64)
    cost_center_name: str = Field(min_length=2, max_length=256)
    parent_cost_center_id: str | None = None
    company_id: str | None = None


class CostCenterUpdateRequest(BaseModel):
    cost_center_name: str = Field(min_length=2, max_length=256)
    parent_cost_center_id: str | None = None


class FinancialMappingCreateRequest(BaseModel):
    account_id: str
    statement_type: str = Field(min_length=3, max_length=32)
    reporting_category: str = Field(min_length=2, max_length=128)
    company_id: str | None = None


class GstMappingCreateRequest(BaseModel):
    account_id: str
    gst_type: str = Field(min_length=3, max_length=32)
    itc_eligible: bool = False
    company_id: str | None = None

