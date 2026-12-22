"""Local SMTP configuration and legacy settings for the optional email tool."""

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DATA_DIR = ROOT / "data"
EMAIL_TEMPLATE_DIR = HERE / "templates"
AUTO_REPORT_DIR = DATA_DIR / "reports" / "auto"
USER_REPORT_DIR = DATA_DIR / "reports" / "user"


def _read_yaml(path):
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _template_name():
    explicit = os.getenv("EMAIL_TEMPLATE")
    if explicit:
        return explicit
    override = DATA_DIR / "email_template_override.txt"
    if override.is_file():
        return override.read_text(encoding="utf-8").strip()
    settings = _read_yaml(ROOT / "configs/settings.yaml")
    return (settings.get("email") or {}).get("template", "default")


def _load_environment():
    load_dotenv(HERE / ".env")
    load_dotenv(ROOT / ".env")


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

    Returns
    -------
    dict
        邮件配置字典。必要字段缺失时返回空字典 {}。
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
        if not 1 <= port <= 65535:
            return {}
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


def load_email_recipients():
    """
    加载邮件收件人列表。

    优先从 data/email.yaml 读取（每条 {email, name, enabled}，仅保留 enabled=true）。
    文件缺失或解析失败时回退到 SMTP_TO_ADDRS，空文件或全部禁用时返回空列表。

    Returns
    -------
    list[str]
        收件人邮箱地址列表。
    """
    recipients = _read_recipients(DATA_DIR / "email.yaml")
    if recipients is None:
        return load_email_config().get("to_addrs", [])
    return recipients
