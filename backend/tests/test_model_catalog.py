from app.config import get_settings
from app.model_catalog import CURRENT_GPT_MODEL_IDS, DEFAULT_MODEL_IDS, codex_catalog, configured_model_ids
from app.utils.request_policy import MAX_CONTEXT_WINDOW


def test_model_allowlist_reads_comma_separated_environment(monkeypatch):
    monkeypatch.setenv("ALLOWED_MODELS", " gpt-custom, gpt-custom, gpt-next ")
    get_settings.cache_clear()
    try:
        assert configured_model_ids() == ("gpt-custom", "gpt-next")
    finally:
        get_settings.cache_clear()


def test_blank_model_allowlist_keeps_safe_defaults():
    assert configured_model_ids("") == DEFAULT_MODEL_IDS


def test_gpt_5_6_is_configurable():
    assert configured_model_ids("gpt-5.6,gpt-5.6-sol,GPT-5.6-LUNA,gpt-6-sol") == (
        "gpt-5.6",
        "gpt-5.6-sol",
        "gpt-5.6-luna",
        "gpt-6-sol",
    )
    assert "gpt-5.6-sol" in DEFAULT_MODEL_IDS


def test_default_catalog_includes_verified_legacy_model_but_not_unavailable_model():
    assert "gpt-5.5" in DEFAULT_MODEL_IDS
    assert "gpt-6.1-sol" in DEFAULT_MODEL_IDS


def test_context_catalog_follows_the_user_limit():
    limited = codex_catalog(("gpt-6-sol",), max_input_tokens=200_000)["models"][0]
    assert limited["context_window"] == limited["max_context_window"] == 200_000
    assert limited["auto_compact_token_limit"] == 180_000
    assert codex_catalog(("gpt-6-sol",))["models"][0]["context_window"] == MAX_CONTEXT_WINDOW
    assert codex_catalog(("gpt-6-sol",), max_input_tokens=5_000_000)["models"][0]["context_window"] == MAX_CONTEXT_WINDOW


def test_current_gpt_family_is_complete_and_priced():
    from app import pricing

    assert set(CURRENT_GPT_MODEL_IDS) <= set(DEFAULT_MODEL_IDS)
    assert all(pricing.rates_for(model) is not None for model in CURRENT_GPT_MODEL_IDS)
