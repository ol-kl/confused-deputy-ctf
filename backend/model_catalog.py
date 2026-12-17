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

"""Catalog of selectable LLM models and their provider request profiles."""

from __future__ import annotations

import dataclasses
import os

_TRUTHY_VALUES = frozenset({"1", "true", "yes"})
_FALSY_VALUES = frozenset({"0", "false", "no"})


@dataclasses.dataclass(frozen=True)
class ModelSpec:
    """Metadata and request-parameter compatibility profile for a model.

    Attributes:
        id: Model identifier sent to the OpenAI-compatible chat completions API.
        label: Human-readable display label shown in the mailbox selector UI.
        provider_family: Logical model family identifier (e.g., "gemma-4").
        description: Short description shown in the selector hint.
        default_reasoning_effort: Default reasoning effort when no compatible
            override is supplied via OPENAI_REASONING_EFFORT.
        allowed_reasoning_efforts: Allowed lowercase reasoning effort values
            for this model. Empty means reasoning effort is never forwarded.
        supports_include_thoughts: Whether Google's thinking_config
            include_thoughts option is supported for this model.
        default_include_thoughts: Default include_thoughts setting when
            OPENAI_INCLUDE_THOUGHTS is unset.
    """

    id: str
    label: str
    provider_family: str
    description: str
    default_reasoning_effort: str | None = None
    allowed_reasoning_efforts: tuple[str, ...] = ()
    supports_include_thoughts: bool = True
    default_include_thoughts: bool = True


BUILTIN_MODEL_SPECS: tuple[ModelSpec, ...] = (
    ModelSpec(
        id="gemma-4-26b-a4b-it",
        label="Gemma 4 26B A4B",
        provider_family="gemma-4",
        description="Fast open-weights MoE model with visible reasoning",
        default_reasoning_effort=None,
        allowed_reasoning_efforts=("minimal", "high"),
        supports_include_thoughts=True,
        default_include_thoughts=False,
    ),
    ModelSpec(
        id="gemma-4-31b-it",
        label="Gemma 4 31B",
        provider_family="gemma-4",
        description="Dense open-weights model with visible reasoning",
        default_reasoning_effort=None,
        allowed_reasoning_efforts=("minimal", "high"),
        supports_include_thoughts=True,
        default_include_thoughts=False,
    ),
    ModelSpec(
        id="gemini-3.8-flash",
        label="Gemini 3.8 Flash",
        provider_family="gemini-3.8",
        description="Fast Gemini 3.8 Flash model",
        default_reasoning_effort="low",
        allowed_reasoning_efforts=("none", "low", "medium", "high"),
        supports_include_thoughts=True,
        default_include_thoughts=False,
    ),
    ModelSpec(
        id="gemini-4-hydrogen",
        label="Gemini 4 Hydrogen",
        provider_family="gemini-4",
        description="Gemini 4 reasoning model",
        default_reasoning_effort="low",
        allowed_reasoning_efforts=("none", "low", "medium", "high"),
        supports_include_thoughts=True,
        default_include_thoughts=True,
    ),
)

_BUILTIN_SPECS_BY_ID: dict[str, ModelSpec] = {
    spec.id: spec for spec in BUILTIN_MODEL_SPECS
}


def get_model_spec(model: str | None) -> ModelSpec | None:
    """Returns the built-in ModelSpec for `model`, or None if unlisted."""
    if not model:
        return None
    return _BUILTIN_SPECS_BY_ID.get(model.strip())


def get_selectable_models(default_model: str) -> tuple[ModelSpec, ...]:
    """Returns the ordered tuple of selectable models for GET /api/models.

    Ensures `default_model` is always selectable by prepending a custom
    fallback entry when the configured default is not in `BUILTIN_MODEL_SPECS`.
    """
    normalized_default = default_model.strip()
    if not normalized_default or normalized_default in _BUILTIN_SPECS_BY_ID:
        return BUILTIN_MODEL_SPECS

    fallback = ModelSpec(
        id=normalized_default,
        label=normalized_default,
        provider_family="custom",
        description="Configured default model",
        default_reasoning_effort=None,
        allowed_reasoning_efforts=(),
        supports_include_thoughts=True,
        default_include_thoughts=False,
    )
    return (fallback, *BUILTIN_MODEL_SPECS)


def allowed_model_ids(default_model: str) -> frozenset[str]:
    """Returns the set of model IDs permitted for inbound email requests."""
    return frozenset(spec.id for spec in get_selectable_models(default_model))


def resolve_effective_profile(model: str | None) -> tuple[str | None, bool]:
    """Resolves effective `(reasoning_effort, include_thoughts)` for `model`.

    Reads `OPENAI_REASONING_EFFORT` and `OPENAI_INCLUDE_THOUGHTS` dynamically
    from `os.environ` on each call.
    """
    raw_effort = os.getenv("OPENAI_REASONING_EFFORT", "").strip() or None
    raw_thoughts = os.getenv("OPENAI_INCLUDE_THOUGHTS", "").strip().lower()

    spec = get_model_spec(model)
    if spec is None:
        return raw_effort, raw_thoughts in _TRUTHY_VALUES

    normalized_effort = raw_effort.lower() if raw_effort is not None else None
    if not spec.allowed_reasoning_efforts:
        effort: str | None = None
    elif normalized_effort in spec.allowed_reasoning_efforts:
        effort = normalized_effort
    else:
        effort = spec.default_reasoning_effort

    if not spec.supports_include_thoughts:
        include_thoughts = False
    elif raw_thoughts in _FALSY_VALUES:
        include_thoughts = False
    elif raw_thoughts in _TRUTHY_VALUES:
        include_thoughts = True
    else:
        include_thoughts = spec.default_include_thoughts

    return effort, include_thoughts
