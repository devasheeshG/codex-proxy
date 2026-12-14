"""Model restrictions for paid fallback routing."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator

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
        return FallbackModelPolicy.model_validate_json(raw)
    except ValidationError:
        return FallbackModelPolicy(allowed_models=[])


def user_allows_fallback(user, model: object) -> bool:
    return user.fallback_enabled and read_policy(user.fallback_model_policy_json).allows(model)
