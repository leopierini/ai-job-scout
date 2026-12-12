"""Starting, watching and cancelling runs; cost estimate and re-score preview."""

import hashlib
import math
import threading
import time
from collections.abc import Callable
from datetime import date
from itertools import batched
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from jobscout.cleanup import kept_linkedin
from jobscout.costs import apify_credit, estimate
from jobscout.models import POST_SOURCE, StepEvent
from jobscout.scoring.prompt import build_post_prompt, build_prompt
from jobscout.server.runner import RunManager
from jobscout.server.workspace import Workspace
from jobscout.settings import Settings

router = APIRouter(prefix="/api")

CREDIT_TTL_S = 300.0
CREDIT_TIMEOUT_S = 10.0
CHARS_PER_TOKEN = 4
RUN_FIELDS = ("id", "trigger", "started_at", "finished_at", "status", "counts", "cost_usd", "error")


class StartBody(BaseModel):
    kind: Literal["run", "rescore"]
    window_days: int | None = Field(default=None, ge=1)


class EstimateBody(BaseModel):
    settings: Settings | None = None


class CreditCache:
    """Apify's remaining credit per token for a few minutes. Keyed by a hash, so the token is never kept."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._entries: dict[str, tuple[float, float, int | None]] = {}  # expiry, credit, last finished run
        self._lock = threading.Lock()

    def get(self, token: str, fetch: Callable[[str], float | None], last_run: int | None = None) -> float | None:
        key = hashlib.sha256(token.encode()).hexdigest()
        with self._lock:
            hit = self._entries.get(key)
        if hit is not None and hit[2] == last_run and self._clock() < hit[0]:
            return hit[1]
        credit = fetch(token)
        if credit is not None:  # a failure is not remembered: the next estimate tries again
            with self._lock:
                self._entries[key] = (self._clock() + CREDIT_TTL_S, credit, last_run)
        return credit


def _workspace(request: Request) -> Workspace:
    return request.app.state.workspace


def _manager(request: Request) -> RunManager:
    return request.app.state.runs


def _fetch_credit(token: str) -> float | None:
    with httpx.Client(timeout=CREDIT_TIMEOUT_S) as client:
        return apify_credit(token, client)


def _run_out(run: dict) -> dict:
    return {field: run[field] for field in RUN_FIELDS}


def _event_out(seq: int, ev: StepEvent) -> dict:
    return {
        "seq": seq, "step": ev.step, "status": ev.status, "message": ev.message, "done": ev.done,
        "total": ev.total, "elapsed_s": ev.elapsed_s, "data": ev.data,
    }  # fmt: skip


def _with_events(ws: Workspace, run: dict, after: int) -> dict:
    events = ws.db().events_after(run["id"], after)
    return {"run": _run_out(run), "events": [_event_out(seq, ev) for seq, ev in events]}


@router.post("/runs")
def start_run(body: StartBody, request: Request) -> dict:
    return {"run_id": _manager(request).start(body.kind, body.window_days)}


@router.get("/runs/active")
def active_run(request: Request) -> dict:
    return {"run_id": _manager(request).active()}


@router.get("/runs")
def list_runs(request: Request, limit: int = Query(20, ge=1, le=200)) -> list[dict]:
    return [_run_out(r) for r in _workspace(request).db().runs(limit)]


@router.get("/runs/latest")
def latest_run(request: Request, after: int = Query(0, ge=0)) -> dict | None:
    ws = _workspace(request)
    runs = ws.db().runs(1)
    return _with_events(ws, runs[0], after) if runs else None


@router.get("/runs/{run_id}")
def get_run(run_id: int, request: Request, after: int = Query(0, ge=0)) -> dict:
    ws = _workspace(request)
    run = ws.db().get_run(run_id)
    if run is None:
        raise HTTPException(404, "That run no longer exists.")
    return _with_events(ws, run, after)


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: int, request: Request) -> dict:
    if _workspace(request).db().get_run(run_id) is None:
        raise HTTPException(404, "That run no longer exists.")
    _manager(request).cancel(run_id)  # already ended: nothing to stop, and that is fine
    return {"ok": True}


@router.post("/estimate")
def post_estimate(body: EstimateBody, request: Request) -> dict:
    ws = _workspace(request)
    settings = body.settings or ws.settings()
    est = estimate(settings, kept_linkedin(ws.db(), settings))
    token = ws.secrets().apify_token  # always the saved token: never taken from the request
    credit = None
    if token and ws.mode == "real":
        # A run from this tab, another tab or the CLI may have spent credit inside the TTL.
        credit = request.app.state.credit.get(token, _fetch_credit, ws.db().last_finished_run_id())
    return {
        "searches": est.searches,
        "max_results": est.max_results,
        "max_usd": est.max_usd,
        "credit_usd": credit,
    }


@router.get("/rescore/preview")
def rescore_preview(request: Request) -> dict:
    ws = _workspace(request)
    db = ws.db()
    rows = db.rescore_rows()
    if not rows:
        return {"count": 0, "approx_tokens": 0}
    # Jobs and hiring posts use different prompts, limits and batches. Include the repeated
    # instructions, profile and metadata, just as the first attempt does. Replies and retries vary.
    cfg, profile, today = ws.settings().scoring, ws.profile(), date.today()
    chars = 0
    for posts, build in ((False, build_prompt), (True, build_post_prompt)):
        group = (row for row in rows if (row.source == POST_SOURCE) == posts)
        for batch in batched(group, cfg.batch_size):
            chars += len(build(profile, cfg, list(batch), today))
    return {"count": len(rows), "approx_tokens": math.ceil(chars / CHARS_PER_TOKEN)}
