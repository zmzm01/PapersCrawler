"""Endpoint, payload, header and response mapping for supported LLM protocols."""

from typing import Any
from urllib.parse import urlsplit, urlunsplit

LLM_PROTOCOL_OPENAI_CHAT = "openai_chat"
LLM_PROTOCOL_OPENAI_RESPONSES = "openai_responses"
LLM_PROTOCOL_ANTHROPIC_MESSAGES = "anthropic_messages"
SUPPORTED_LLM_PROTOCOLS = {
    LLM_PROTOCOL_OPENAI_CHAT,
    LLM_PROTOCOL_OPENAI_RESPONSES,
    LLM_PROTOCOL_ANTHROPIC_MESSAGES,
}


def build_llm_endpoint_url(base_url: str, protocol: str = LLM_PROTOCOL_OPENAI_CHAT) -> str:
    """Build an LLM endpoint for a supported wire protocol.

    Parameters
    ----------
    base_url : str
        Service base URL, optionally including a version prefix such as ``/v1``.
    protocol : str
        Wire protocol. Supported values are ``openai_chat``,
        ``openai_responses``, and ``anthropic_messages``.

    Returns
    -------
    str
        The normalized protocol endpoint URL.

    Raises
    ------
    ValueError
        If ``base_url`` is invalid.
    """
    if protocol not in SUPPORTED_LLM_PROTOCOLS:
        supported_protocols = ", ".join(sorted(SUPPORTED_LLM_PROTOCOLS))
        raise ValueError(
            f"Unsupported LLM protocol {protocol!r}; "
            f"choose one of: {supported_protocols}"
        )

    normalized_base_url = str(base_url or "").strip().rstrip("/")
    if not normalized_base_url:
        raise ValueError("LLM base_url must not be empty")

    parsed_url = urlsplit(normalized_base_url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        raise ValueError("LLM base_url must be an absolute HTTP(S) URL")
    if parsed_url.query or parsed_url.fragment:
        raise ValueError("LLM base_url must not include a query string or fragment")

    endpoint_suffix = {
        LLM_PROTOCOL_OPENAI_CHAT: "/chat/completions",
        LLM_PROTOCOL_OPENAI_RESPONSES: "/responses",
        LLM_PROTOCOL_ANTHROPIC_MESSAGES: "/messages",
    }[protocol]
    endpoint_path = parsed_url.path.rstrip("/")
    for known_suffix in ("/chat/completions", "/responses", "/messages"):
        if endpoint_path.endswith(known_suffix):
            endpoint_path = endpoint_path[: -len(known_suffix)].rstrip("/")
            break
    return urlunsplit((
        parsed_url.scheme,
        parsed_url.netloc,
        f"{endpoint_path}{endpoint_suffix}",
        "",
        "",
    ))


def build_chat_completions_url(base_url: str) -> str:
    """Build the legacy OpenAI Chat Completions endpoint.

    Parameters
    ----------
    base_url : str
        Service base URL, optionally including a version prefix such as ``/v1``.

    Returns
    -------
    str
        The normalized ``/chat/completions`` endpoint URL.
    """
    return build_llm_endpoint_url(base_url, LLM_PROTOCOL_OPENAI_CHAT)


def _build_protocol_payload(
    config: dict[str, Any],
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Translate the internal canonical payload to a wire-format payload."""
    protocol = config.get("protocol", LLM_PROTOCOL_OPENAI_CHAT)
    if protocol == LLM_PROTOCOL_OPENAI_CHAT:
        return payload
    if protocol == LLM_PROTOCOL_OPENAI_RESPONSES:
        messages = payload.get("messages", [])
        system_parts = [
            message.get("content", "")
            for message in messages
            if message.get("role") == "system"
        ]
        input_messages = [
            {
                "role": message.get("role", "user"),
                "content": message.get("content", ""),
            }
            for message in messages
            if message.get("role") != "system"
        ]
        request_payload = {
            "model": payload.get("model", config.get("model")),
            "input": input_messages,
            "max_output_tokens": payload.get(
                "max_output_tokens",
                payload.get("max_tokens", config.get("max_tokens", 8192)),
            ),
        }
        if system_parts:
            request_payload["instructions"] = "\n\n".join(system_parts)

        response_format = payload.get("response_format")
        if response_format:
            request_payload["text"] = {"format": response_format}

        reasoning_effort = config.get("reasoning_effort")
        if reasoning_effort in {"low", "medium", "high"}:
            request_payload["reasoning"] = {"effort": reasoning_effort}
        return request_payload
    if protocol != LLM_PROTOCOL_ANTHROPIC_MESSAGES:
        raise ValueError(f"Unsupported LLM protocol: {protocol}")

    messages = payload.get("messages", [])
    system_parts = [
        message.get("content", "")
        for message in messages
        if message.get("role") == "system"
    ]
    message_list = [
        {"role": message.get("role"), "content": message.get("content", "")}
        for message in messages
        if message.get("role") != "system"
    ]
    request_payload = {
        "model": payload.get("model", config.get("model")),
        "max_tokens": config.get("max_tokens", 8192),
        "messages": message_list,
    }
    if system_parts:
        request_payload["system"] = "\n\n".join(system_parts)

    thinking = payload.get("thinking", {}).get("type")
    if thinking in {"adaptive", "disabled"}:
        request_payload["thinking"] = {"type": thinking}
    elif thinking == "enabled":
        # ``enabled`` is an OpenAI-compatible gateway convention.  Anthropic's
        # Messages API uses ``adaptive`` or ``disabled`` instead.
        request_payload["thinking"] = {"type": "adaptive"}
    return request_payload


def _build_protocol_headers(
    config: dict[str, Any],
    headers: dict[str, str],
) -> dict[str, str]:
    """Build HTTP headers for the configured wire protocol."""
    protocol = config.get("protocol", LLM_PROTOCOL_OPENAI_CHAT)
    request_headers = dict(headers)
    if protocol == LLM_PROTOCOL_ANTHROPIC_MESSAGES:
        api_key = config.get("api_key", "")
        request_headers.pop("Authorization", None)
        request_headers["x-api-key"] = api_key
        request_headers["anthropic-version"] = config.get(
            "anthropic_version", "2023-06-01"
        )
    request_headers.setdefault("Content-Type", "application/json")
    return request_headers


def _extract_protocol_content(
    protocol: str,
    response_data: dict[str, Any],
) -> str:
    """Extract text content from an OpenAI or Anthropic response."""
    if protocol == LLM_PROTOCOL_OPENAI_CHAT:
        return response_data["choices"][0]["message"]["content"]
    if protocol == LLM_PROTOCOL_OPENAI_RESPONSES:
        output_text = response_data.get("output_text")
        if isinstance(output_text, str) and output_text:
            return output_text

        text_parts = []
        for output_item in response_data.get("output", []):
            if not isinstance(output_item, dict):
                continue
            if output_item.get("type") == "output_text":
                text = output_item.get("text")
                if isinstance(text, str):
                    text_parts.append(text)
            for content_item in output_item.get("content", []):
                if not isinstance(content_item, dict):
                    continue
                if content_item.get("type") == "output_text":
                    text = content_item.get("text")
                    if isinstance(text, str):
                        text_parts.append(text)
        if text_parts:
            return "".join(text_parts)
        raise KeyError("output[].content[].text")
    if protocol == LLM_PROTOCOL_ANTHROPIC_MESSAGES:
        content_blocks = response_data["content"]
        text_parts = [
            block.get("text", "")
            for block in content_blocks
            if block.get("type") == "text"
        ]
        if not text_parts:
            raise KeyError("content[].text")
        return "".join(text_parts)
    raise ValueError(f"Unsupported LLM protocol: {protocol}")
