"""Validate LLM providers and apply role, escalation and retry settings."""

import logging
import os

from common import LLM_PROTOCOL_OPENAI_CHAT, build_llm_endpoint_url

from .defaults import LLM_ROLE_CONFIG_TARGETS, _get_llm_api_key

_LEGACY_LLM_WARNING_EMITTED = False


def _apply_llm_role_settings(
    config_dict, role_settings, base_url, default_protocol, api_key=None, reset_optional=False
):
    """Apply shared LLM settings for one pipeline role.

    Parameters
    ----------
    config_dict : dict
        Mutable runtime configuration for a pipeline role.
    role_settings : dict
        YAML settings for that role.
    base_url : str
        Common provider base URL.
    default_protocol : str
        Protocol used when the role does not override it.
    """
    protocol = role_settings.get("protocol", default_protocol)
    config_dict["protocol"] = protocol
    config_dict["api_url"] = build_llm_endpoint_url(base_url, protocol)
    if api_key is not None:
        config_dict["api_key"] = api_key
    optional_keys = (
        "model",
        "thinking",
        "reasoning_effort",
        "timeout",
        "max_tokens",
        "max_output_tokens",
    )
    if reset_optional:
        for key in optional_keys:
            config_dict.pop(key, None)
    for key in optional_keys:
        if key in role_settings:
            config_dict[key] = role_settings[key]


def _resolve_llm_provider(llm_cfg):
    """Resolve and validate the selected named LLM provider.

    Parameters
    ----------
    llm_cfg : dict
        The ``llm`` section from ``settings.yaml``.

    Returns
    -------
    tuple[str, dict, str]
        Active provider name, provider mapping and resolved API key.
    """
    providers = llm_cfg.get("providers")
    if not providers:
        return "", {}, ""
    if not isinstance(providers, dict):
        raise ValueError("llm.providers must be a mapping")
    active_provider = str(llm_cfg.get("active_provider", "")).strip()
    if not active_provider:
        raise ValueError("llm.active_provider is required when providers are configured")
    provider = providers.get(active_provider)
    if not isinstance(provider, dict):
        raise ValueError(f"Unknown LLM provider: {active_provider}")
    base_url = str(provider.get("base_url", "")).strip()
    build_llm_endpoint_url(
        base_url,
        provider.get("protocol", LLM_PROTOCOL_OPENAI_CHAT),
    )
    api_key_env = str(provider.get("api_key_env", "")).strip()
    if not api_key_env:
        raise ValueError(f"LLM provider {active_provider!r} requires api_key_env")
    api_key = os.getenv(api_key_env, "").strip()
    if not api_key:
        raise ValueError(
            f"LLM provider {active_provider!r} requires environment variable {api_key_env}"
        )
    roles = provider.get("roles")
    if not isinstance(roles, dict):
        raise ValueError(f"LLM provider {active_provider!r} requires roles")
    missing_roles = [name for name in LLM_ROLE_CONFIG_TARGETS if name not in roles]
    if missing_roles:
        raise ValueError(
            f"LLM provider {active_provider!r} is missing roles: {', '.join(missing_roles)}"
        )
    for role_name in LLM_ROLE_CONFIG_TARGETS:
        role_settings = roles[role_name]
        if (
            not isinstance(role_settings, dict)
            or not str(role_settings.get("model", "")).strip()
        ):
            raise ValueError(
                f"LLM provider {active_provider!r} role {role_name!r} requires a model"
            )
        build_llm_endpoint_url(
            base_url,
            role_settings.get(
                "protocol",
                provider.get(
                    "protocol",
                    LLM_PROTOCOL_OPENAI_CHAT,
                ),
            ),
        )
    return active_provider, provider, api_key


def _apply_provider(runtime, settings):
    """Resolve and apply one provider without importing the live configuration."""
    global _LEGACY_LLM_WARNING_EMITTED

    # LLM API 配置
    formula_cfg = settings.get("formula_fix", {})
    llm_cfg = settings.get("llm", {})
    active_provider, provider_cfg, provider_api_key = _resolve_llm_provider(llm_cfg)
    if active_provider:
        runtime.LLM_ACTIVE_PROVIDER = active_provider
        runtime.LLM_BASE_URL = str(provider_cfg["base_url"]).strip()
        runtime.LLM_MODEL_LIST_URL = str(provider_cfg.get("model_list_url", "")).strip()
        runtime.LLM_API_KEY = provider_api_key
        default_protocol = provider_cfg.get(
            "protocol",
            LLM_PROTOCOL_OPENAI_CHAT,
        )
        role_settings = provider_cfg["roles"]
        for role_name, target_name in LLM_ROLE_CONFIG_TARGETS.items():
            _apply_llm_role_settings(
                getattr(runtime, target_name),
                role_settings[role_name],
                runtime.LLM_BASE_URL,
                default_protocol,
                provider_api_key,
                reset_optional=True,
            )
    else:
        if not _LEGACY_LLM_WARNING_EMITTED:
            logging.getLogger("config").warning(
                "Deprecated legacy LLM configuration; define "
                "llm.active_provider and llm.providers"
            )
            _LEGACY_LLM_WARNING_EMITTED = True
        runtime.LLM_ACTIVE_PROVIDER = "legacy"
        env_base_url = os.getenv("LLM_BASE_URL", "").strip()
        base_url = env_base_url or llm_cfg.get("base_url", runtime.LLM_BASE_URL)
        runtime.LLM_BASE_URL = str(base_url).strip()
        runtime.LLM_MODEL_LIST_URL = os.getenv("LLM_MODEL_LIST", "").strip()
        runtime.LLM_API_KEY = _get_llm_api_key()
        default_protocol = llm_cfg.get("protocol", LLM_PROTOCOL_OPENAI_CHAT)
        rele = llm_cfg.get("relevance", {})
        rele_escalation = llm_cfg.get("relevance_escalation", {})
        summ = llm_cfg.get("summary", {})
        fulltext = llm_cfg.get("fulltext_relevance", {})
        formula_llm = formula_cfg.get("llm", {})
        role_pairs = (
            (runtime.LLM_API_CONFIG_DICT_RELE, rele),
            (runtime.LLM_API_CONFIG_DICT_RELE_ESCALATION, rele_escalation),
            (runtime.LLM_API_CONFIG_DICT_SUMM, summ),
            (runtime.LLM_API_CONFIG_DICT_FULLTEXT, fulltext),
        )
        for config_dict, role_config in role_pairs:
            _apply_llm_role_settings(
                config_dict,
                role_config,
                runtime.LLM_BASE_URL,
                default_protocol,
                runtime.LLM_API_KEY,
            )
        formula_base_url = formula_llm.get("base_url", runtime.LLM_BASE_URL)
        _apply_llm_role_settings(
            runtime.LLM_API_CONFIG_DICT_FORMULA,
            formula_llm,
            str(formula_base_url).strip(),
            default_protocol,
            runtime.LLM_API_KEY,
        )
    escalation_behavior = llm_cfg.get("relevance_escalation", {})
    if not active_provider:
        escalation_behavior = rele_escalation
    runtime.RELEVANCE_ESCALATION_ENABLED = bool(
        escalation_behavior.get("enabled", runtime.RELEVANCE_ESCALATION_ENABLED)
    )
    configured_transitions = escalation_behavior.get(
        "transitions",
        runtime.RELEVANCE_ESCALATION_TRANSITIONS,
    )
    if isinstance(configured_transitions, str):
        configured_transitions = [configured_transitions]
    runtime.RELEVANCE_ESCALATION_TRANSITIONS = frozenset(
        str(value).strip().upper() for value in configured_transitions if str(value).strip()
    )
    fulltext_behavior = llm_cfg.get("fulltext_relevance", {})
    if not active_provider:
        fulltext_behavior = fulltext
    runtime.FULLTEXT_RELEVANCE_MAX_CHARS = fulltext_behavior.get(
        "evidence_max_chars",
        runtime.FULLTEXT_RELEVANCE_MAX_CHARS,
    )
    runtime.LLM_CONCURRENT_MAX = llm_cfg.get("concurrent_max", runtime.LLM_CONCURRENT_MAX)
    retry_cfg = llm_cfg.get("retry", {})
    for target in LLM_ROLE_CONFIG_TARGETS.values():
        config_dict = getattr(runtime, target)
        config_dict["api_key"] = runtime.LLM_API_KEY
        config_dict["retry_max_attempts"] = retry_cfg.get(
            "max_attempts",
            config_dict["retry_max_attempts"],
        )
        config_dict["retry_backoff_max_seconds"] = retry_cfg.get(
            "backoff_max_seconds",
            config_dict["retry_backoff_max_seconds"],
        )
    runtime.LLM_CIRCUIT_BREAKER_THRESHOLD = llm_cfg.get(
        "circuit_breaker_threshold",
        runtime.LLM_CIRCUIT_BREAKER_THRESHOLD,
    )
