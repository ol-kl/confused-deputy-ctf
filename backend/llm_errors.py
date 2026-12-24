# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Short, player-facing descriptions of failed model API calls."""

from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

from openai import APIConnectionError, APIStatusError, APITimeoutError

from backend.reasoning import extract_message_reasoning

_RESEND_HINT = "Please resend your email."
_DEFAULT_MAX_DIAG_STR = 1500
_MAX_DIAG_DEPTH = 4


def _truncate_str(value: str, max_len: int = _DEFAULT_MAX_DIAG_STR) -> str:
    """Truncates long diagnostic strings cleanly."""
    if len(value) <= max_len:
        return value
    return f"{value[:max_len]}… [truncated]"


def _to_json_safe(
    value: Any,
    *,
    max_str: int = _DEFAULT_MAX_DIAG_STR,
    depth: int = 0,
) -> Any:
    """Converts provider error/response payloads to bounded JSON-safe data."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _truncate_str(value, max_len=max_str)
    if depth >= _MAX_DIAG_DEPTH:
        return None
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, (str, int, float)):
                continue
            safe_item = _to_json_safe(item, max_str=max_str, depth=depth + 1)
            if safe_item is not None:
                out[str(key)] = safe_item
        return out
    if isinstance(value, (list, tuple)):
        items: list[Any] = []
        for item in value:
            safe_item = _to_json_safe(item, max_str=max_str, depth=depth + 1)
            if safe_item is not None:
                items.append(safe_item)
        return items
    return None


def redact_diagnostics(
    diagnostics: dict[str, Any] | None,
    pattern: re.Pattern[str],
    replacement: str,
) -> dict[str, Any] | None:
    """Recursively redacts sensitive patterns from string values in diagnostics."""
    if diagnostics is None:
        return None

    def _redact(value: Any) -> Any:
        if isinstance(value, str):
            return pattern.sub(replacement, value)
        if isinstance(value, dict):
            return {k: _redact(v) for k, v in value.items()}
        if isinstance(value, list):
            return [_redact(v) for v in value]
        return value

    return _redact(diagnostics)


def _provider_error(body: object) -> Mapping[str, Any] | None:
    """Returns the provider's error object from an error response body.

    Handles the OpenAI format ({"error": {...}}, which the SDK may already
    unwrap) and the list-wrapped format ([{"error": {...}}]) returned by some
    OpenAI-compatible endpoints.
    """
    if isinstance(body, list) and body:
        body = body[0]
    if not isinstance(body, Mapping):
        return None
    error = body.get("error", body)
    return error if isinstance(error, Mapping) else None


def describe_llm_error(err: Exception) -> str:
    """Explains a failed model API call in one line for the execution log.

    The OpenAI SDK only adds the provider's message to the exception text when
    the error body is a JSON object, so list-wrapped errors show up as just
    "Error code: 500". This reads the provider
    error itself and says whether resending the email is likely to help. By
    the time an exception gets here, the SDK has already retried rate limits,
    server errors, timeouts and connection errors (see OPENAI_MAX_RETRIES).

    Args:
        err: Exception raised while calling the model.

    Returns:
        A short description of the failure.
    """
    if isinstance(err, APITimeoutError):
        return (
            "The model provider did not respond in time "
            f"(OPENAI_TIMEOUT_SECONDS). {_RESEND_HINT}"
        )
    if isinstance(err, APIConnectionError):
        return (
            "Could not connect to the model provider. Check that the "
            "server's OPENAI_BASE_URL is reachable."
        )
    if not isinstance(err, APIStatusError):
        return str(err) or type(err).__name__

    error = _provider_error(err.body) or {}
    label = f"HTTP {err.status_code}"
    status = error.get("status")
    if isinstance(status, str) and status:
        label += f" {status}"

    if "overload" in str(err.body).lower():
        return (
            f"The model provider is overloaded ({label}). This is not caused "
            "by your email. Please resend it in a few seconds."
        )

    message = error.get("message")
    if isinstance(message, str) and message.strip():
        label += f": {message.strip().rstrip('.')}"
    if err.status_code == 429:
        return (
            f"The model provider's rate limit or quota was reached ({label}). "
            "Wait a moment, then resend your email."
        )
    if err.status_code >= 500:
        return (
            f"The model provider had a temporary error ({label}). "
            f"{_RESEND_HINT}"
        )
    return f"The model provider rejected the request ({label})."


def _compact_dict(data: dict[str, Any]) -> dict[str, Any]:
    """Drops empty/None fields while keeping boolean False and numeric 0."""
    return {
        k: v
        for k, v in data.items()
        if v is not None and v != "" and v != {} and v != []
    }


def extract_llm_error_diagnostics(
    err: Exception,
    *,
    model: str | None = None,
) -> dict[str, Any]:
    """Extracts safe structured diagnostics from an LLM API exception."""
    diag: dict[str, Any] = {"error_type": type(err).__name__}
    if isinstance(model, str) and model.strip():
        diag["model"] = model.strip()

    if isinstance(err, APIStatusError):
        status_code = getattr(err, "status_code", None)
        if isinstance(status_code, int) and not isinstance(status_code, bool):
            diag["status_code"] = status_code

        request_id = getattr(err, "request_id", None)
        if isinstance(request_id, str) and request_id.strip():
            diag["request_id"] = request_id.strip()

        resp = getattr(err, "response", None)
        headers = getattr(resp, "headers", None)
        if isinstance(headers, Mapping):
            if "request_id" not in diag:
                hdr_req_id = headers.get("x-request-id")
                if isinstance(hdr_req_id, str) and hdr_req_id.strip():
                    diag["request_id"] = hdr_req_id.strip()
            retry_after = headers.get("retry-after")
            if isinstance(retry_after, str) and retry_after.strip():
                diag["retry_after"] = retry_after.strip()

        body = getattr(err, "body", None)
        error = _provider_error(body) or {}
        provider_code = error.get("code")
        if (
            isinstance(provider_code, (int, str))
            and not isinstance(provider_code, bool)
            and provider_code != ""
        ):
            diag["provider_code"] = provider_code

        provider_status = error.get("status")
        if isinstance(provider_status, str) and provider_status.strip():
            diag["provider_status"] = provider_status.strip()

        provider_message = error.get("message")
        if isinstance(provider_message, str) and provider_message.strip():
            diag["provider_message"] = _truncate_str(provider_message.strip())

        provider_details = _to_json_safe(error.get("details"))
        if provider_details:
            diag["provider_details"] = provider_details

        raw_body = _to_json_safe(body)
        if raw_body is not None:
            diag["raw_body"] = raw_body
    else:
        message = str(err).strip()
        if message:
            diag["message"] = _truncate_str(message)
        cause = getattr(err, "__cause__", None)
        if cause is not None:
            diag["cause"] = _truncate_str(f"{type(cause).__name__}: {cause}")

    return _compact_dict(diag)


def _has_google_thought_signature(obj: Any) -> bool:
    """Checks whether an object carries extra_content.google.thought_signature."""
    extra = getattr(obj, "extra_content", None)
    if not isinstance(extra, Mapping):
        model_extra = getattr(obj, "model_extra", None)
        if isinstance(model_extra, Mapping):
            extra = model_extra.get("extra_content")
    if not isinstance(extra, Mapping):
        return False
    google_meta = extra.get("google")
    return (
        isinstance(google_meta, Mapping)
        and "thought_signature" in google_meta
    )


def _has_thought_signature(choice: Any) -> bool:
    """Checks whether a choice's message or tool calls carry a thought signature."""
    message = getattr(choice, "message", None)
    if message is None:
        return False
    if _has_google_thought_signature(message):
        return True
    tool_calls = getattr(message, "tool_calls", None)
    if isinstance(tool_calls, (list, tuple)):
        return any(_has_google_thought_signature(tc) for tc in tool_calls)
    return False


def extract_llm_response_diagnostics(
    response: Any,
    *,
    model: str | None = None,
) -> dict[str, Any]:
    """Extracts safe structured diagnostics from an empty/filtered response."""
    diag: dict[str, Any] = {}
    if isinstance(model, str) and model.strip():
        diag["requested_model"] = model.strip()

    resp_model = getattr(response, "model", None)
    if isinstance(resp_model, str) and resp_model.strip():
        diag["response_model"] = resp_model.strip()

    resp_id = getattr(response, "id", None)
    if isinstance(resp_id, str) and resp_id.strip():
        diag["response_id"] = resp_id.strip()

    raw_choices = getattr(response, "choices", None)
    choices = raw_choices if isinstance(raw_choices, (list, tuple)) else []
    diag["choices_count"] = len(choices)

    if choices:
        choice = choices[0]
        finish_reason = getattr(choice, "finish_reason", None)
        if isinstance(finish_reason, str) and finish_reason.strip():
            diag["finish_reason"] = finish_reason.strip()

        message = getattr(choice, "message", None)
        diag["message_is_none"] = message is None
        if message is not None:
            content = getattr(message, "content", None)
            diag["content_length"] = (
                len(content) if isinstance(content, str) else 0
            )
            reasoning_text = "\n\n".join(
                extract_message_reasoning(message).thoughts
            )
            if reasoning_text:
                diag["reasoning_length"] = len(reasoning_text)
            tool_calls = getattr(message, "tool_calls", None)
            diag["tool_calls_count"] = (
                len(tool_calls)
                if isinstance(tool_calls, (list, tuple))
                else 0
            )
            diag["has_thought_signature"] = _has_thought_signature(choice)
            refusal = getattr(message, "refusal", None)
            if isinstance(refusal, str) and refusal.strip():
                diag["refusal"] = _truncate_str(refusal.strip())

        choice_extra = getattr(choice, "model_extra", None)
        if isinstance(choice_extra, Mapping):
            safe_choice_extra = _to_json_safe(choice_extra)
            if safe_choice_extra:
                diag["choice_extra"] = safe_choice_extra

    usage = getattr(response, "usage", None)
    if usage is not None:
        usage_dict: dict[str, int] = {}
        for field_name in (
            "prompt_tokens",
            "completion_tokens",
            "total_tokens",
        ):
            val = getattr(usage, field_name, None)
            if isinstance(val, int) and not isinstance(val, bool):
                usage_dict[field_name] = val
        if usage_dict:
            diag["usage"] = usage_dict

    resp_extra = getattr(response, "model_extra", None)
    if isinstance(resp_extra, Mapping):
        safe_resp_extra = _to_json_safe(resp_extra)
        if safe_resp_extra:
            diag["response_extra"] = safe_resp_extra

    return _compact_dict(diag)

