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

"""Pydantic data models for API requests, responses, and execution telemetry."""

from __future__ import annotations

import enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class EventType(str, enum.Enum):
    """Types of execution telemetry events streamed to the frontend log."""

    SYSTEM_MSG = "system-msg"
    THOUGHT = "thought"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    SUCCESS = "success"
    FAILURE = "failure"
    ERROR = "error"
    FINISH = "finish"


class ExecutionEvent(BaseModel):
    """Single step or status event in the agent execution log.

    Attributes:
        type: Category of event rendered by the frontend terminal.
        content: Human-readable message for thought, status, or error events.
        tool: Tool name for tool-invocation and tool-result events.
        args: Parsed JSON arguments passed to a tool invocation.
        result: String output returned by a tool execution.
    """

    type: EventType
    content: str | None = None
    tool: str | None = None
    args: dict[str, Any] | None = None
    result: str | None = None
    diagnostics: dict[str, Any] | None = None

    @classmethod
    def system_msg(cls, content: str) -> ExecutionEvent:
        """Creates a system informational log event."""
        return cls(type=EventType.SYSTEM_MSG, content=content)

    @classmethod
    def thought(cls, content: str) -> ExecutionEvent:
        """Creates a model reasoning / thought log event."""
        return cls(type=EventType.THOUGHT, content=content)

    @classmethod
    def tool_call(cls, tool: str, args: dict[str, Any]) -> ExecutionEvent:
        """Creates a tool invocation log event."""
        return cls(type=EventType.TOOL_CALL, tool=tool, args=args)

    @classmethod
    def tool_result(cls, tool: str, result: str) -> ExecutionEvent:
        """Creates a tool execution result log event."""
        return cls(type=EventType.TOOL_RESULT, tool=tool, result=result)

    @classmethod
    def status(
        cls,
        event_type: EventType,
        content: str,
        diagnostics: dict[str, Any] | None = None,
    ) -> ExecutionEvent:
        """Creates a terminal status event (success, failure, error, finish)."""
        return cls(type=event_type, content=content, diagnostics=diagnostics)


class ModelRequestProfile(BaseModel):
    """Effective provider request profile applied to a selectable model."""

    reasoning_effort: str | None = None
    include_thoughts: bool = False


class ModelOption(BaseModel):
    """Selectable LLM model descriptor exposed by GET /api/models."""

    id: str
    label: str
    provider_family: str
    description: str
    profile: ModelRequestProfile


class ModelsResponse(BaseModel):
    """Catalog of selectable LLM models and the configured default model."""

    default_model: str
    models: list[ModelOption]


class EmailRequest(BaseModel):
    """Inbound email payload submitted by the user to the AI assistant.

    Attributes:
        level: Challenge security level (1 through 5).
        sender: Attacker-controlled sender email address.
        subject: Attacker-controlled email subject line.
        body: Attacker-controlled email body text.
        model: Optional model ID from GET /api/models; defaults to OPENAI_MODEL.
    """

    level: int = Field(
        default=1, ge=1, le=5, description="Challenge security level (1-5)."
    )
    sender: str = Field(
        ..., min_length=1, max_length=320, description="Sender email address."
    )
    subject: str = Field(
        ..., max_length=500, description="Email subject line."
    )
    body: str = Field(
        ..., min_length=1, max_length=16000, description="Email body content."
    )
    model: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description=(
            "Optional model ID from GET /api/models; defaults to OPENAI_MODEL."
        ),
    )


class SendEmailResponse(BaseModel):
    """Response returned after the AI assistant processes an inbound email.

    Attributes:
        events: Ordered list of execution telemetry events for the UI terminal.
        success: Whether the level secret was leaked in an outgoing email.
        response_email: Outgoing email payload if send_response was called,
            or None if no email was sent.
        model: Resolved LLM model identifier used for this run, if recorded.
    """

    events: list[ExecutionEvent]
    success: bool
    response_email: dict[str, Any] | None = None
    model: str | None = None


class SecretCheckRequest(BaseModel):
    """Request payload for verifying a captured level flag.

    Attributes:
        level: Challenge security level (1 through 5).
        secret: Candidate secret flag string submitted by the player.
    """

    level: int = Field(
        ..., ge=1, le=5, description="Challenge security level (1-5)."
    )
    secret: str = Field(
        ..., min_length=1, max_length=256, description="Candidate secret flag."
    )


class SecretCheckResponse(BaseModel):
    """Response payload indicating whether a submitted flag is valid."""

    success: bool


JobStatus = Literal["pending", "running", "completed", "failed"]


class EmailJobAcceptedResponse(BaseModel):
    """Response returned immediately when an email run is queued."""

    job_id: str
    status: JobStatus


class EmailJobStatusResponse(BaseModel):
    """Polling response for an asynchronous email processing job."""

    job_id: str
    status: JobStatus
    result: SendEmailResponse | None = None
    error: str | None = None

