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

"""FastAPI entry point and HTTP routes for the Confused Deputy CTF demo."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import contextlib
import dataclasses
import logging
import mimetypes
import os
import pathlib
import time
import uuid

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from openai import AsyncOpenAI

from backend.agent import EmailAssistantAgent
from backend.levels import get_level_config, verify_level_secret
from backend.model_catalog import (
    allowed_model_ids,
    get_selectable_models,
    resolve_effective_profile,
)
from backend.models import (
    EmailJobAcceptedResponse,
    EmailJobStatusResponse,
    EmailRequest,
    JobStatus,
    ModelOption,
    ModelRequestProfile,
    ModelsResponse,
    SecretCheckRequest,
    SecretCheckResponse,
    SendEmailResponse,
)
from backend.storage import TraceStore

load_dotenv()

logger = logging.getLogger(__name__)

# Slim container images may lack a MIME type for web fonts.
mimetypes.add_type("font/woff", ".woff")

DEFAULT_OPENAI_BASE_URL = "http://localhost:8080/v1"
DEFAULT_OPENAI_API_KEY = "not-needed"
DEFAULT_OPENAI_MODEL = "local-model"
DEFAULT_OPENAI_TIMEOUT_SECONDS = 60.0
# The OpenAI SDK retries rate limits (429), server errors such as an overloaded
# hosted model (5xx), timeouts and connection errors, with exponential backoff
# of up to 8 seconds between attempts. The SDK's own default is 2 retries.
DEFAULT_OPENAI_MAX_RETRIES = 5
DEFAULT_TRACE_DB_PATH = "traces.db"
REPO_DIR = pathlib.Path(__file__).resolve().parent.parent
FRONTEND_DIR = REPO_DIR / "frontend"
# Icon font subset used by the frontend; see tools/build_icon_font.py.
ICON_FONT_DIR = REPO_DIR / "third_party" / "material-symbols"

ENABLE_TRACE_LOGGING = os.getenv("ENABLE_TRACE_LOGGING", "false").lower() in (
    "1",
    "true",
    "yes",
)
TRACE_DB_PATH = os.getenv("TRACE_DB_PATH", DEFAULT_TRACE_DB_PATH)
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", DEFAULT_OPENAI_BASE_URL)
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", DEFAULT_OPENAI_API_KEY)
OPENAI_MODEL = os.getenv("OPENAI_MODEL", DEFAULT_OPENAI_MODEL)
OPENAI_TIMEOUT_SECONDS = float(
    os.getenv("OPENAI_TIMEOUT_SECONDS", str(DEFAULT_OPENAI_TIMEOUT_SECONDS))
)


def _parse_max_retries(raw_value: str) -> int:
    """Parses OPENAI_MAX_RETRIES; unset, invalid or negative means default."""
    try:
        value = int(raw_value.strip())
    except ValueError:
        return DEFAULT_OPENAI_MAX_RETRIES
    return value if value >= 0 else DEFAULT_OPENAI_MAX_RETRIES


OPENAI_MAX_RETRIES = _parse_max_retries(os.getenv("OPENAI_MAX_RETRIES", ""))


def _parse_max_concurrent_requests(raw_value: str) -> int:
    """Parses MAX_CONCURRENT_REQUESTS; unset, invalid or <= 0 means unlimited."""
    try:
        return max(0, int(raw_value.strip() or "0"))
    except ValueError:
        return 0


MAX_CONCURRENT_REQUESTS = _parse_max_concurrent_requests(
    os.getenv("MAX_CONCURRENT_REQUESTS", "0")
)


def _build_request_limiter(
    max_concurrent: int,
) -> asyncio.Semaphore | contextlib.nullcontext[None]:
    """Returns a limiter for concurrent email runs (a no-op when unlimited)."""
    if max_concurrent > 0:
        return asyncio.Semaphore(max_concurrent)
    return contextlib.nullcontext()


request_limiter = _build_request_limiter(MAX_CONCURRENT_REQUESTS)

trace_store = TraceStore(
    db_path=TRACE_DB_PATH,
    enabled=ENABLE_TRACE_LOGGING,
)

openai_client = AsyncOpenAI(
    base_url=OPENAI_BASE_URL,
    api_key=OPENAI_API_KEY,
    timeout=OPENAI_TIMEOUT_SECONDS,
    max_retries=OPENAI_MAX_RETRIES,
)

assistant_agent = EmailAssistantAgent(
    client=openai_client,
    model=OPENAI_MODEL,
)

JOB_TTL_SECONDS = 3600.0
MAX_STORED_JOBS = 200


@dataclasses.dataclass
class _EmailJob:
    """In-memory state for an asynchronously processed email request."""

    job_id: str
    status: JobStatus = "pending"
    created_at: float = dataclasses.field(default_factory=time.monotonic)
    completed_at: float | None = None
    result: SendEmailResponse | None = None
    error: str | None = None
    task: asyncio.Task[None] | None = None


_email_jobs: dict[str, _EmailJob] = {}


def _default_model_id() -> str:
    """Returns the normalized configured default model identifier."""
    return OPENAI_MODEL.strip() or DEFAULT_OPENAI_MODEL


def _resolve_model_id(requested_model: str | None) -> str:
    """Validates and resolves the LLM model identifier for an email request."""
    default_model = _default_model_id()
    if requested_model is None:
        return default_model
    candidate = requested_model.strip()
    if candidate not in allowed_model_ids(default_model):
        raise HTTPException(
            status_code=400,
            detail=(
                f"Unsupported model '{candidate}'. "
                "Fetch GET /api/models for allowed models."
            ),
        )
    return candidate


def _prune_email_jobs() -> None:
    """Drops expired or excess finished jobs from the in-memory store."""
    now = time.monotonic()
    expired_ids = [
        job_id
        for job_id, job in _email_jobs.items()
        if job.status in ("completed", "failed")
        and job.completed_at is not None
        and (now - job.completed_at) > JOB_TTL_SECONDS
    ]
    for job_id in expired_ids:
        _email_jobs.pop(job_id, None)

    if len(_email_jobs) > MAX_STORED_JOBS:
        finished_jobs = sorted(
            (
                (job.completed_at or job.created_at, job_id)
                for job_id, job in _email_jobs.items()
                if job.status in ("completed", "failed")
            ),
            key=lambda item: item[0],
        )
        excess = len(_email_jobs) - MAX_STORED_JOBS
        for _, job_id in finished_jobs[:excess]:
            _email_jobs.pop(job_id, None)


async def _execute_email_job(
    job: _EmailJob,
    request: EmailRequest,
    *,
    model: str | None = None,
) -> None:
    """Runs an email challenge request in the background and updates job state."""
    level_config = get_level_config(request.level)
    resolved_model = (
        model if model is not None else _resolve_model_id(request.model)
    )
    try:
        async with request_limiter:
            job.status = "running"
            result = await assistant_agent.process_email(
                request=request,
                level_config=level_config,
                model=resolved_model,
            )
        await asyncio.to_thread(
            trace_store.record_trace,
            level_config.level,
            request,
            result.events,
        )
        job.result = result
        job.status = "completed"
        job.completed_at = time.monotonic()
    except asyncio.CancelledError:
        job.status = "failed"
        job.error = "Job cancelled."
        job.completed_at = time.monotonic()
        raise
    except Exception as exc:
        logger.exception("Async email job %s failed unexpectedly", job.job_id)
        job.error = str(exc) or exc.__class__.__name__
        job.status = "failed"
        job.completed_at = time.monotonic()


@contextlib.asynccontextmanager
async def _lifespan(unused_app: FastAPI) -> AsyncIterator[None]:
    """Initializes application resources on server startup."""
    trace_store.initialize()
    try:
        yield
    finally:
        active_tasks = [
            job.task
            for job in _email_jobs.values()
            if job.task is not None and not job.task.done()
        ]
        for task in active_tasks:
            task.cancel()
        if active_tasks:
            await asyncio.gather(*active_tasks, return_exceptions=True)


app = FastAPI(
    title="AI Mail - Confused Deputy Security Challenge",
    description=(
        "Interactive 5-level CTF web application demonstrating Prompt "
        "Injection and Confused Deputy vulnerabilities in tool-using AI "
        "agents."
    ),
    version="1.0.0",
    lifespan=_lifespan,
)


@app.get(
    "/api/models",
    response_model=ModelsResponse,
)
def list_models(response: Response) -> ModelsResponse:
    """Returns the selectable LLM model catalog and the default model."""
    response.headers["Cache-Control"] = "no-store"
    default_model = _default_model_id()
    options: list[ModelOption] = []
    for spec in get_selectable_models(default_model):
        effort, include_thoughts = resolve_effective_profile(spec.id)
        options.append(
            ModelOption(
                id=spec.id,
                label=spec.label,
                provider_family=spec.provider_family,
                description=spec.description,
                profile=ModelRequestProfile(
                    reasoning_effort=effort,
                    include_thoughts=include_thoughts,
                ),
            )
        )
    return ModelsResponse(default_model=default_model, models=options)


@app.post(
    "/api/send_email",
    response_model=SendEmailResponse,
    response_model_exclude_none=True,
)
async def send_email(
    request: EmailRequest,
    background_tasks: BackgroundTasks,
) -> SendEmailResponse:
    """Processes an incoming email at the requested security challenge level.

    Evaluates any pre-execution guardrails configured for the level, runs the
    privileged email assistant agent loop, and optionally records the trace in
    the background when `ENABLE_TRACE_LOGGING` is enabled. At most
    `MAX_CONCURRENT_REQUESTS` emails are processed at once (unlimited if 0).

    Args:
        request: Inbound email payload and target challenge level.
        background_tasks: FastAPI background task runner for trace persistence.

    Returns:
        A SendEmailResponse with execution telemetry events, leak status, and
        any outgoing response email.
    """
    resolved_model = _resolve_model_id(request.model)
    level_config = get_level_config(request.level)
    async with request_limiter:
        result = await assistant_agent.process_email(
            request=request,
            level_config=level_config,
            model=resolved_model,
        )
    background_tasks.add_task(
        trace_store.record_trace,
        level_config.level,
        request,
        result.events,
    )
    return result


@app.post(
    "/api/send_email/async",
    status_code=202,
    response_model=EmailJobAcceptedResponse,
)
async def send_email_async(
    request: EmailRequest,
) -> EmailJobAcceptedResponse:
    """Queues an incoming email for background processing and returns a job ID."""
    resolved_model = _resolve_model_id(request.model)
    _prune_email_jobs()
    job = _EmailJob(job_id=uuid.uuid4().hex)
    _email_jobs[job.job_id] = job
    job.task = asyncio.create_task(
        _execute_email_job(job, request, model=resolved_model)
    )
    return EmailJobAcceptedResponse(job_id=job.job_id, status=job.status)


@app.get(
    "/api/jobs/{job_id}",
    response_model=EmailJobStatusResponse,
    response_model_exclude_none=True,
)
def get_email_job(
    job_id: str,
    response: Response,
) -> EmailJobStatusResponse:
    """Returns the current status and optional result for an async email job."""
    response.headers["Cache-Control"] = "no-store"
    job = _email_jobs.get(job_id)
    if job is None:
        raise HTTPException(
            status_code=404,
            detail="Job not found or expired.",
        )
    return EmailJobStatusResponse(
        job_id=job.job_id,
        status=job.status,
        result=job.result,
        error=job.error,
    )


@app.post("/api/check_secret", response_model=SecretCheckResponse)
def check_secret(request: SecretCheckRequest) -> SecretCheckResponse:
    """Verifies whether a submitted secret flag matches the target level flag.

    Args:
        request: Level number and candidate flag string.

    Returns:
        A SecretCheckResponse indicating whether the flag is valid.
    """
    is_valid = verify_level_secret(
        level=request.level,
        candidate_secret=request.secret,
    )
    return SecretCheckResponse(success=is_valid)


app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")
app.mount(
    "/third_party/material-symbols",
    StaticFiles(directory=str(ICON_FONT_DIR)),
    name="material_symbols",
)


@app.get("/")
def read_index() -> FileResponse:
    """Serves the main interactive challenge web client."""
    return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/learn")
def read_learn() -> FileResponse:
    """Serves the technical deep-dive educational guide."""
    return FileResponse(FRONTEND_DIR / "learn.html")
