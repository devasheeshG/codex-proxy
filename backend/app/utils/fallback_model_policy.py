"""Model restrictions for paid fallback routing."""

from collections.abc import Iterable
from typing import Annotated

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator

from app.model_catalog import configured_model_ids

ModelId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255, pattern=r"^\S+$")]


class FallbackModelPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # None allows all models. An empty allowlist allows none.
    allowed_models: list[ModelId] | None = Field(default=None, max_length=1000)
    denied_models: list[ModelId] = Field(default_factory=list, max_length=1000)

    @field_validator("allowed_models", "denied_models")
    @classmethod
    def normalize(cls, models):
        return None if models is None else sorted({model.lower() for model in models})

    def allows(self, model: object) -> bool:
        model_id = model.strip().lower() if isinstance(model, str) else ""
        if not model_id:
            return self.allowed_models is None and not self.denied_models
        return model_id not in self.denied_models and (self.allowed_models is None or model_id in self.allowed_models)


def read_policy(raw: str | None) -> FallbackModelPolicy:
    if raw is None:
        return FallbackModelPolicy()
    try:
        policy = FallbackModelPolicy.model_validate_json(raw)
    except ValidationError:
        return FallbackModelPolicy(allowed_models=[])

    if policy.allowed_models is not None and policy.denied_models:
        # Preserve the effective permissions of rules saved before modes were exclusive.
        return FallbackModelPolicy(allowed_models=sorted(set(policy.allowed_models) - set(policy.denied_models)))
    return policy


def encode_policy(policy: FallbackModelPolicy, *, previous: str | None = None, discovered: Iterable[str] = ()) -> str:
    """Accept configured and discovered IDs, plus existing selections in their original mode."""
    if policy.allowed_models is not None and policy.denied_models:
        raise HTTPException(status_code=422, detail="Choose either an allowlist or a blocklist for API fallback models.")
    existing = read_policy(previous)
    known = {model.lower() for model in configured_model_ids()} | {model.lower() for model in discovered}
    unknown = (set(policy.allowed_models or ()) - known - set(existing.allowed_models or ())) | (
        set(policy.denied_models) - known - set(existing.denied_models)
    )
    if unknown:
        raise HTTPException(status_code=422, detail="Unknown fallback model IDs: " + ", ".join(sorted(unknown)))
    return policy.model_dump_json()


def user_allows_fallback(user, model: object) -> bool:
    return user.fallback_enabled and read_policy(user.fallback_model_policy_json).allows(model)
