"""Read configuration files without accessing live CFG."""

import logging

import yaml


def _read_yaml(path):
    """Read an optional YAML file, retaining the missing-file fallback."""
    if not path.exists():
        return None
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        logging.getLogger("config").exception("Could not load configuration: %s", path)
        return None


def _read_keywords(path):
    """Return fresh collections for all missing keyword sections."""
    data = _read_yaml(path)
    if not isinstance(data, dict):
        data = {}
    return {
        "scope_definition": data.get("scope_definition", {}),
        "core_anchors": data.get("core_anchors", []),
        "context_gates": data.get("context_gates", []),
        "keyword_catalog": data.get("keyword_catalog", []),
        "irrelevant_fields": data.get("irrelevant_fields", {"description": "", "topics": []}),
    }
