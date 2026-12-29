# Path: app/utils/provider_types.py
# Description: What differs between fallback provider types: address, model names, headers and request fields.

from __future__ import annotations

import json
import re
from typing import Mapping, Optional
from urllib.parse import urlsplit

from app.model_catalog import configured_model_ids

OPENAI = "openai"
COMPATIBLE = "openai_compatible"
AZURE = "azure"
BEDROCK = "bedrock"
PROVIDER_TYPES = (OPENAI, COMPATIBLE, AZURE, BEDROCK)
# Neither cloud lists what a key can actually call, so the admin names the models.
MAPPED_TYPES = frozenset({AZURE, BEDROCK})
# Verified not to cache `instructions`. Third-party gateways may not accept a developer role, so they are left alone.
_INLINE_INSTRUCTIONS_TYPES = frozenset({OPENAI, AZURE, BEDROCK})

_OPENAI_BASE_URL = "https://api.openai.com/v1"
_AZURE_HOSTS = (".openai.azure.com", ".services.ai.azure.com", ".cognitiveservices.azure.com")
_AZURE_RESOURCE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_REGION = re.compile(r"^[a-z]{2}(?:-[a-z]+)+-\d$")
_BEDROCK_HOST = re.compile(r"^bedrock-runtime\.([a-z0-9-]+)\.amazonaws\.com$")
_UPSTREAM_MODEL = re.compile(r"^[A-Za-z0-9._:/-]{1,255}$")


def resolve_base_url(provider_type: str, base_url: Optional[str], region: Optional[str]) -> str:
    """Return the API root for a type, raising ValueError when its address field is missing or wrong."""
    if provider_type == OPENAI:
        return _OPENAI_BASE_URL
    if provider_type == BEDROCK:
        name = (region or "").strip().lower()
        if not _REGION.fullmatch(name):
            raise ValueError("Enter the AWS region of your Bedrock account, for example us-east-1.")
        return f"https://bedrock-runtime.{name}.amazonaws.com/openai/v1"
    value = (base_url or "").strip()
    if provider_type == AZURE:
        if _AZURE_RESOURCE.fullmatch(value.lower()):
            return f"https://{value.lower()}.openai.azure.com/openai/v1"
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or parsed.port not in (None, 443) or not host.endswith(_AZURE_HOSTS):
            raise ValueError("Enter the Azure resource name or its https://<resource>.openai.azure.com endpoint.")
        return f"https://{host}/openai/v1"
    if not value:
        raise ValueError("Enter the provider's base URL.")
    return value


def region_of(base_url: str) -> Optional[str]:
    match = _BEDROCK_HOST.fullmatch((urlsplit(base_url).hostname or "").lower())
    return match.group(1) if match else None


def classify(base_url: str) -> str:
    """Type of a provider saved before types existed."""
    host = (urlsplit(base_url).hostname or "").lower()
    if host == "api.openai.com":
        return OPENAI
    if host.endswith(_AZURE_HOSTS):
        return AZURE
    if _BEDROCK_HOST.fullmatch(host):
        return BEDROCK
    return COMPATIBLE


def decode_model_map(raw: Optional[str]) -> dict[str, str]:
    try:
        value = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        return {}
    if not isinstance(value, dict):
        return {}
    return {str(key): str(target) for key, target in value.items() if key and target}


def encode_model_map(model_map: Mapping[str, str], provider_type: str, *, previous: Optional[str] = None) -> Optional[str]:
    """Validate client model -> upstream model (or deployment) names."""
    known = {model.lower() for model in configured_model_ids()} | set(decode_model_map(previous))
    result: dict[str, str] = {}
    for model, target in model_map.items():
        client = model.strip().lower()
        upstream = (target or "").strip() or client
        if client not in known:
            raise ValueError(f"Unknown model ID: {model}")
        if not _UPSTREAM_MODEL.fullmatch(upstream):
            raise ValueError(f"Invalid upstream model name for {client}.")
        result[client] = upstream
    if provider_type in MAPPED_TYPES and not result:
        raise ValueError("Choose at least one model this provider can serve.")
    return json.dumps(result, separators=(",", ":"), sort_keys=True) if result else None


def request_headers(provider_type: str, incoming: Mapping[str, str], api_key: str) -> dict[str, str]:
    """Headers for one upstream call. Clouds get none of the client's own headers."""
    if provider_type in MAPPED_TYPES:
        headers = {key: value for key, value in incoming.items() if key.lower() in {"accept", "content-type", "user-agent"}}
    else:
        headers = dict(incoming)
    headers["Authorization"] = f"Bearer {api_key}"
    return headers


def _inline_instructions(payload: dict) -> None:
    """OpenAI, Azure and Bedrock skip `instructions` when caching, but cache the same text as a developer message."""
    instructions = payload.get("instructions")
    items = payload.get("input")
    if not isinstance(instructions, str) or not instructions or not isinstance(items, (str, list)):
        return
    if isinstance(items, str):
        items = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": items}]}]
    developer = {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": instructions}]}
    payload["input"] = [developer, *items]
    del payload["instructions"]


def adapt_body(provider_type: str, body: bytes, model_map: Mapping[str, str], *, inline_instructions: bool = False) -> tuple[bytes, Optional[str]]:
    """Return the body to send and, when the model was renamed, the client's model name for billing."""
    cloud = provider_type in MAPPED_TYPES
    inline = inline_instructions and provider_type in _INLINE_INSTRUCTIONS_TYPES
    if not cloud and not model_map and not inline:
        return body, None
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return body, None
    if not isinstance(payload, dict):
        return body, None
    billed = None
    model = payload.get("model")
    if isinstance(model, str):
        upstream = model_map.get(model.strip().lower())
        if upstream and upstream != model:
            payload["model"] = upstream
            billed = model
    if cloud:
        # Premium tiers cost more than the ledger prices, and Bedrock IAM denies them outright.
        payload.pop("service_tier", None)
        payload.pop("speed", None)
    if inline:
        _inline_instructions(payload)
    return json.dumps(payload, separators=(",", ":")).encode(), billed


def without_foreign_reasoning(body: bytes, error: str) -> Optional[bytes]:
    """After an encrypted-reasoning rejection, drop reasoning another account produced."""
    if "encrypted" not in error.lower():
        return None
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return None
    items = payload.get("input") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return None
    kept = [item for item in items if not (isinstance(item, dict) and item.get("type") == "reasoning")]
    if len(kept) == len(items):
        return None
    payload["input"] = kept
    return json.dumps(payload, separators=(",", ":")).encode()


def is_permission_denial(body: str) -> bool:
    """An IAM or RBAC deny rejects one model or feature; the key itself still works."""
    text = body.lower()
    return "is not authorized to perform" in text or "permissiondenied" in text


def is_unknown_model(status_code: int, body: str) -> bool:
    text = body.lower()
    if status_code not in {400, 404}:
        return False
    return any(term in text for term in ("invalid model", "model identifier is invalid", "deploymentnotfound", "deployment for this resource"))
