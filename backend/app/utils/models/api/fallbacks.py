# Path: app/utils/models/api/fallbacks.py
# Description: Admin API models for encrypted OpenAI-compatible fallback providers.

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.utils.fallback_model_policy import FallbackModelPolicy

from .base import AccountStatus, ProviderHealth

ProviderType = Literal["openai", "openai_compatible", "azure", "bedrock"]


class OpenAIFallback(BaseModel):
    """A managed pay-as-you-go fallback without exposing its stored API key."""

    id: uuid.UUID
    label: str
    provider_type: ProviderType
    model_map: Dict[str, str]
    region: Optional[str]
    base_url: str
    key_hint: str
    status: AccountStatus
    provider_health: ProviderHealth
    provider_health_message: Optional[str]
    provider_health_checked_at: Optional[datetime]
    cooldown_until: Optional[datetime]
    priority: int
    egress_target_id: Optional[str]
    monthly_spend_limit_usd: Optional[float]
    monthly_spend_usd: float
    monthly_spend_remaining_usd: Optional[float]
    monthly_spend_reset_at: datetime
    fallback_model_policy: FallbackModelPolicy
    discovered_models: list[str]
    model_count: int
    model_catalog_refreshed_at: Optional[datetime]
    last_used_at: Optional[datetime]
    created_at: datetime


class CreateOpenAIFallbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fallback_model_policy: FallbackModelPolicy = Field(default_factory=FallbackModelPolicy)

    label: str = Field(min_length=1, max_length=200)
    provider_type: ProviderType = "openai_compatible"
    model_map: Dict[str, str] = Field(default_factory=dict, max_length=200)
    region: Optional[str] = Field(default=None, max_length=32)
    base_url: Optional[str] = Field(default=None, max_length=2048)
    api_key: str = Field(min_length=8, max_length=4096)
    monthly_spend_limit_usd: Optional[float] = Field(default=None, gt=0, le=10_000_000)
    priority: int = Field(default=1, ge=1, le=10_000)
    egress_target_id: Optional[str] = Field(default=None, max_length=128)


class UpdateOpenAIFallbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fallback_model_policy: Optional[FallbackModelPolicy] = None

    label: Optional[str] = Field(default=None, min_length=1, max_length=200)
    provider_type: Optional[ProviderType] = None
    model_map: Optional[Dict[str, str]] = Field(default=None, max_length=200)
    region: Optional[str] = Field(default=None, max_length=32)
    base_url: Optional[str] = Field(default=None, max_length=2048)
    api_key: Optional[str] = Field(default=None, min_length=8, max_length=4096)
    monthly_spend_limit_usd: Optional[float] = Field(default=None, gt=0, le=10_000_000)
    clear_monthly_spend_limit: bool = False
    priority: Optional[int] = Field(default=None, ge=1, le=10_000)
    egress_target_id: Optional[str] = Field(default=None, max_length=128)


class OpenAIFallbackResponse(BaseModel):
    fallback: OpenAIFallback


class ListOpenAIFallbacksResponse(BaseModel):
    fallbacks: List[OpenAIFallback]
    configured_models: list[str]
