"""Read configuration files and SMTP credentials without accessing live CFG."""

import logging
import os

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


def load_email_config():
    """
    加载邮件发送配置。

    从 .env 环境变量读取 SMTP 服务器信息和收件人列表。
    字段: smtp_host, smtp_port, use_tls, username, password, from_addr, to_addrs

    .env 配置项:
        SMTP_HOST      — SMTP 服务器地址
        SMTP_PORT      — 端口 (TLS=587, SSL=465)
        SMTP_USE_TLS   — true=STARTTLS, false=SSL 直连
        SMTP_USERNAME  — 登录用户名
        SMTP_PASSWORD  — 授权码
        SMTP_FROM_ADDR — 发件人地址
        SMTP_TO_ADDRS  — 收件人列表（逗号分隔）

    Returns:
        dict: 邮件配置字典。必要字段缺失时返回空字典 {}。
    """
    host = os.getenv("SMTP_HOST", "")
    port_str = os.getenv("SMTP_PORT", "")
    username = os.getenv("SMTP_USERNAME", "")
    password = os.getenv("SMTP_PASSWORD", "")
    from_addr = os.getenv("SMTP_FROM_ADDR", "")
    to_addrs_str = os.getenv("SMTP_TO_ADDRS", "")

    if not host or not port_str or not username or not password or not from_addr:
        return {}

    try:
        port = int(port_str)
    except ValueError:
        return {}

    use_tls_str = os.getenv("SMTP_USE_TLS", "true")
    use_tls = use_tls_str.strip().lower() in ("true", "1", "yes")

    to_addrs = [addr.strip() for addr in to_addrs_str.split(",") if addr.strip()]

    return {
        "smtp_host": host,
        "smtp_port": port,
        "use_tls": use_tls,
        "username": username,
        "password": password,
        "from_addr": from_addr,
        "to_addrs": to_addrs,
    }


def _read_recipients(path):
    """Distinguish an explicit empty recipient list from an unreadable file."""
    if not path.exists():
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return [
            recipient["email"].strip()
            for recipient in data.get("recipients", [])
            if recipient.get("enabled", True) and recipient.get("email")
        ]
    except (yaml.YAMLError, KeyError, TypeError, AttributeError):
        return None
