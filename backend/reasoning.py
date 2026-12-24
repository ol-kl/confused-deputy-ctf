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

"""Configurable extraction and stripping of model reasoning/thought traces."""

from __future__ import annotations

from collections.abc import Mapping
import dataclasses
import logging
import os
import re
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_REASONING_TAG_PAIRS: tuple[tuple[str, str], ...] = (
    ("<thought>", "</thought>"),
    ("<think>", "</think>"),
    ("<thinking>", "</thinking>"),
    ("<reasoning>", "</reasoning>"),
    ("[THINK]", "[/THINK]"),
    ("<|thought|>", "<|/thought|>"),
    ("<|begin_of_thought|>", "<|end_of_thought|>"),
    ("<|channel>thought", "<channel|>"),
)

DEFAULT_REASONING_FIELDS: tuple[str, ...] = (
    "reasoning_content",
    "reasoning",
    "thought",
    "thoughts",
    "reasoning_details",
)

_TRUTHY_VALUES = frozenset({"1", "true", "yes"})
_FALSY_VALUES = frozenset({"0", "false", "no"})
_DISABLED_VALUES = frozenset({"none", "off", "false", "disabled"})
_BARE_TAG_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")


def _dedupe_tag_pairs(
    pairs: list[tuple[str, str]],
) -> tuple[tuple[str, str], ...]:
    """Deduplicates `(open, close)` tag pairs while preserving order."""
    seen: set[tuple[str, str]] = set()
    result: list[tuple[str, str]] = []
    for open_d, close_d in pairs:
        key = (open_d.lower(), close_d.lower())
        if key not in seen:
            seen.add(key)
            result.append((open_d, close_d))
    return tuple(result)


def _dedupe_strings(items: list[str]) -> tuple[str, ...]:
    """Deduplicates strings while preserving order."""
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return tuple(result)


def _dedupe_thoughts(thoughts: list[str]) -> tuple[str, ...]:
    """Deduplicates thoughts using normalized whitespace comparison."""
    seen: set[str] = set()
    result: list[str] = []
    for thought in thoughts:
        norm = " ".join(thought.split())
        if norm and norm not in seen:
            seen.add(norm)
            result.append(thought)
    return tuple(result)


def _parse_tag_pair_entry(raw_entry: str) -> tuple[str, str] | None:
    """Parses a single entry from `REASONING_TAG_PAIRS`."""
    entry = raw_entry.strip()
    if not entry:
        return None
    if "..." in entry:
        open_d, close_d = entry.split("...", 1)
        open_d = open_d.strip()
        close_d = close_d.strip()
        if open_d and close_d:
            return (open_d, close_d)
        logger.warning(
            "Ignoring malformed REASONING_TAG_PAIRS entry %r: empty delimiter.",
            raw_entry,
        )
        return None
    if _BARE_TAG_RE.match(entry):
        return (f"<{entry}>", f"</{entry}>")
    logger.warning(
        "Ignoring malformed REASONING_TAG_PAIRS entry %r: expected bare tag "
        "name or 'open...close'.",
        raw_entry,
    )
    return None


def reasoning_tag_pairs() -> tuple[tuple[str, str], ...]:
    """Returns active `(open, close)` reasoning delimiter pairs from env.

    Reads `REASONING_TAG_PAIRS` on every call:
    - Unset / blank: returns `DEFAULT_REASONING_TAG_PAIRS`.
    - `none` / `off` / `false` / `disabled`: returns `()`.
    - Leading `+`: appends parsed pairs to `DEFAULT_REASONING_TAG_PAIRS`.
    - Otherwise parses comma-separated bare tags (`think`) or explicit pairs
      (`open...close`).
    """
    raw = os.getenv("REASONING_TAG_PAIRS", "").strip()
    if not raw:
        return DEFAULT_REASONING_TAG_PAIRS
    if raw.lower() in _DISABLED_VALUES:
        return ()

    additive = raw.startswith("+")
    spec = raw[1:].strip() if additive else raw
    parsed: list[tuple[str, str]] = (
        list(DEFAULT_REASONING_TAG_PAIRS) if additive else []
    )
    for chunk in spec.split(","):
        pair = _parse_tag_pair_entry(chunk)
        if pair is not None:
            parsed.append(pair)
    return _dedupe_tag_pairs(parsed)


def reasoning_regex() -> re.Pattern[str] | None:
    """Returns optional compiled `REASONING_REGEX` pattern from env."""
    raw = os.getenv("REASONING_REGEX", "").strip()
    if not raw:
        return None
    try:
        return re.compile(raw, flags=re.DOTALL | re.IGNORECASE)
    except re.error as exc:
        logger.warning("Ignoring invalid REASONING_REGEX %r: %s", raw, exc)
        return None


def reasoning_fields() -> tuple[str, ...]:
    """Returns message attribute / extra field names carrying reasoning text.

    Reads `REASONING_FIELDS` on every call:
    - Unset / blank: returns `DEFAULT_REASONING_FIELDS`.
    - `none` / `off` / `false` / `disabled`: returns `()`.
    - Leading `+`: appends field names to `DEFAULT_REASONING_FIELDS`.
    - Otherwise parses comma-separated field names.
    """
    raw = os.getenv("REASONING_FIELDS", "").strip()
    if not raw:
        return DEFAULT_REASONING_FIELDS
    if raw.lower() in _DISABLED_VALUES:
        return ()

    additive = raw.startswith("+")
    spec = raw[1:].strip() if additive else raw
    fields: list[str] = list(DEFAULT_REASONING_FIELDS) if additive else []
    for chunk in spec.split(","):
        field_name = chunk.strip()
        if field_name:
            fields.append(field_name)
    return _dedupe_strings(fields)


def allow_unopened_close_tag() -> bool:
    """Returns whether leading text before an unopened closing tag is reasoning.

    Handles chat templates that prefill the opening reasoning tag (such as
    `<think>\\n`) into the prompt so the completion begins mid-thought and emits
    only the closing `</think>` delimiter. Defaults to `True`.
    """
    raw = os.getenv("REASONING_ALLOW_UNOPENED_CLOSE_TAG", "").strip().lower()
    if not raw:
        return True
    if raw in _FALSY_VALUES or raw in _DISABLED_VALUES:
        return False
    if raw in _TRUTHY_VALUES:
        return True
    return True


@dataclasses.dataclass(frozen=True)
class ExtractedReasoning:
    """Result of separating reasoning traces from visible message content.

    Attributes:
        thoughts: Ordered, deduplicated reasoning blocks extracted from message
            fields and/or inline delimiters.
        content: Remaining visible message content with reasoning removed.
        has_unclosed_thought: True if an opening reasoning tag reached end of
            text without a matching closing delimiter.
    """

    thoughts: tuple[str, ...] = ()
    content: str = ""
    has_unclosed_thought: bool = False


def extract_inline_reasoning(text: str) -> ExtractedReasoning:
    """Extracts and strips inline reasoning blocks from raw text."""
    if not text:
        return ExtractedReasoning()

    thoughts: list[str] = []
    has_unclosed = False
    remaining = text
    pairs = reasoning_tag_pairs()

    if pairs and allow_unopened_close_tag():
        lower_remaining = remaining.lower()
        earliest_close: tuple[int, int] | None = None
        earliest_open: int | None = None
        for open_d, close_d in pairs:
            open_idx = lower_remaining.find(open_d.lower())
            if open_idx != -1 and (
                earliest_open is None or open_idx < earliest_open
            ):
                earliest_open = open_idx
            close_idx = lower_remaining.find(close_d.lower())
            if close_idx != -1:
                close_end = close_idx + len(close_d)
                if earliest_close is None or (
                    close_idx < earliest_close[0]
                    or (
                        close_idx == earliest_close[0]
                        and close_end > earliest_close[1]
                    )
                ):
                    earliest_close = (close_idx, close_end)

        if earliest_close is not None and (
            earliest_open is None or earliest_close[0] < earliest_open
        ):
            leading = remaining[: earliest_close[0]].strip()
            if leading:
                thoughts.append(leading)
            remaining = remaining[earliest_close[1] :]

    if pairs:
        alt_parts = [
            (
                f"(?:{re.escape(open_d)}"
                f"(?P<body_{idx}>.*?)"
                f"(?P<close_{idx}>{re.escape(close_d)}|$))"
            )
            for idx, (open_d, close_d) in enumerate(pairs)
        ]
        tag_pattern = re.compile(
            "|".join(alt_parts), flags=re.DOTALL | re.IGNORECASE
        )
        kept_chunks: list[str] = []
        last_idx = 0
        for match in tag_pattern.finditer(remaining):
            kept_chunks.append(remaining[last_idx : match.start()])
            last_idx = match.end()
            for idx in range(len(pairs)):
                body_val = match.group(f"body_{idx}")
                if body_val is not None:
                    stripped_body = body_val.strip()
                    if stripped_body:
                        thoughts.append(stripped_body)
                    if not match.group(f"close_{idx}"):
                        has_unclosed = True
                    break
        kept_chunks.append(remaining[last_idx:])
        remaining = "".join(kept_chunks)

    custom_re = reasoning_regex()
    if custom_re is not None:
        kept_chunks = []
        last_idx = 0
        has_named_thought = "thought" in custom_re.groupindex
        for match in custom_re.finditer(remaining):
            kept_chunks.append(remaining[last_idx : match.start()])
            last_idx = match.end()
            captured: str | None
            if has_named_thought and match.group("thought") is not None:
                captured = match.group("thought")
            elif match.lastindex:
                captured = match.group(1)
            else:
                captured = match.group(0)
            if isinstance(captured, str) and captured.strip():
                thoughts.append(captured.strip())
        kept_chunks.append(remaining[last_idx:])
        remaining = "".join(kept_chunks)

    return ExtractedReasoning(
        thoughts=_dedupe_thoughts(thoughts),
        content=remaining.strip(),
        has_unclosed_thought=has_unclosed,
    )


def strip_reasoning_text(text: str) -> str:
    """Removes configured inline reasoning blocks from text."""
    return extract_inline_reasoning(text).content


def _collect_field_strings(value: Any) -> list[str]:
    """Collects non-empty strings from a string or structured list field."""
    if isinstance(value, str):
        stripped = value.strip()
        return [stripped] if stripped else []
    if isinstance(value, list):
        collected: list[str] = []
        for item in value:
            if isinstance(item, Mapping):
                for sub_key in ("text", "summary", "content"):
                    sub_val = item.get(sub_key)
                    if isinstance(sub_val, str) and sub_val.strip():
                        collected.append(sub_val.strip())
            elif isinstance(item, str) and item.strip():
                collected.append(item.strip())
        return collected
    return []


def extract_field_reasoning(message: Any) -> tuple[str, ...]:
    """Extracts reasoning strings from configured OpenAI message fields."""
    fields = reasoning_fields()
    if message is None or not fields:
        return ()

    collected: list[str] = []
    for field_name in fields:
        val = getattr(message, field_name, None)
        collected.extend(_collect_field_strings(val))

    model_extra = getattr(message, "model_extra", None)
    if isinstance(model_extra, Mapping):
        for field_name in fields:
            if field_name in model_extra:
                collected.extend(_collect_field_strings(model_extra[field_name]))

    return _dedupe_thoughts(collected)


def extract_message_reasoning(message: Any) -> ExtractedReasoning:
    """Extracts unified field + inline reasoning from a chat message object."""
    if message is None:
        return ExtractedReasoning()

    field_thoughts = extract_field_reasoning(message)
    raw_content = getattr(message, "content", None)
    inline = (
        extract_inline_reasoning(raw_content)
        if isinstance(raw_content, str)
        else ExtractedReasoning()
    )
    combined = _dedupe_thoughts([*field_thoughts, *inline.thoughts])
    return ExtractedReasoning(
        thoughts=combined,
        content=inline.content,
        has_unclosed_thought=inline.has_unclosed_thought,
    )
