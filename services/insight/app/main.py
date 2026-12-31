"""Insight Service -- news context + LLM narration of the Market Data
Service's signal, plus a tool-equipped chat agent. The slowest, most
failure-prone piece of the system (paid LLM + two news APIs) is isolated
here on purpose: an outage here must never block price ingestion or basic
alert delivery, which is exactly what happens once it's a separate process
instead of an in-process call in the routine push.
"""
from __future__ import annotations

import logging
import traceback

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from app import chat, db, market_data_client, news
from app.config import (
    CHAT_RATE_LIMIT_PER_CLIENT,
    CHAT_RATE_LIMIT_PER_DAY,
    CHAT_RATE_LIMIT_WINDOW_SECONDS,
)
from app.narration import GROUPS, format_summary, llm_reasoning
from app.rate_limit import ChatRateLimiter, RateLimited, client_key

logging.basicConfig(level=logging.INFO)

app = FastAPI(title="Insight Service")
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]
)

# In-memory counters are per process, so this assumes the single uvicorn worker in the Dockerfile.
chat_limiter = ChatRateLimiter(
    CHAT_RATE_LIMIT_PER_CLIENT, CHAT_RATE_LIMIT_WINDOW_SECONDS, CHAT_RATE_LIMIT_PER_DAY
)


class NarrateRequest(BaseModel):
    group: str
    banner: str | None = None


class ChatRequest(BaseModel):
    chat_id: str = Field(max_length=64)
    message: str = Field(max_length=2000)
    # Optional per-request facts from the web app (the viewer's holdings).
    # Given to the model for this turn only, never persisted to chat_history.
    context: str | None = Field(None, max_length=4000)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/narrate")
def narrate(req: NarrateRequest):
    if req.group not in GROUPS:
        raise HTTPException(404, f"unknown group {req.group!r}, expected one of {sorted(GROUPS)}")
    group = GROUPS[req.group]

    try:
        signals_resp = market_data_client.get_group_signals(req.group)
    except Exception as exc:
        raise HTTPException(502, f"market-data unavailable: {exc}")

    stats = signals_resp.get("sources") or {}
    if not stats:
        raise HTTPException(404, f"no price history yet for group {req.group!r}")

    headlines = news.context_headlines()
    try:
        reasoning = llm_reasoning(stats, group, headlines)
    except Exception:
        traceback.print_exc()
        reasoning = None

    summary_text = format_summary(stats, group, reasoning)

    conn = db.connect()
    try:
        db.save_analysis_run(conn, req.group, stats, reasoning, headlines, summary_text, req.banner)
    finally:
        conn.close()

    return {
        "group": req.group,
        "title": group["title"],
        "stats": stats,
        "reasoning": reasoning,
        "summary_text": summary_text,
        "headlines": headlines,
        "banner": req.banner,
    }


@app.get("/analysis/{group}")
def analysis(group: str):
    if group not in GROUPS:
        raise HTTPException(404, f"unknown group {group!r}, expected one of {sorted(GROUPS)}")
    conn = db.connect()
    try:
        run = db.latest_analysis_run(conn, group)
        if not run:
            raise HTTPException(404, f"no analysis saved yet for group {group!r}")
        return run
    finally:
        conn.close()


@app.get("/analysis/{group}/history")
def analysis_history(group: str, limit: int = Query(2, ge=1, le=20)):
    if group not in GROUPS:
        raise HTTPException(404, f"unknown group {group!r}, expected one of {sorted(GROUPS)}")
    conn = db.connect()
    try:
        return {"group": group, "runs": db.recent_analysis_runs(conn, group, limit)}
    finally:
        conn.close()


@app.get("/why-moved")
def why_moved(display: str, pct: float):
    return {"why": news.why_moved(display, pct)}


@app.post("/chat")
def chat_endpoint(req: ChatRequest, request: Request):
    # Checked here, after body validation, so a 422 costs no quota.
    try:
        chat_limiter.check(
            client_key(
                request.headers.getlist("x-forwarded-for"),
                request.client.host if request.client else None,
            )
        )
    except RateLimited as exc:
        raise HTTPException(429, exc.detail, headers={"Retry-After": str(exc.retry_after)})
    reply = chat.answer(req.chat_id, req.message, context=req.context)
    return {"chat_id": req.chat_id, "reply": reply}
