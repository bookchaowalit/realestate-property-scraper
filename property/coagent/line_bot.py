"""LINE OA webhook for co-agent matching.

Run: ``uvicorn --factory property.coagent.line_bot:create_app --port 8000`` with
``LINE_CHANNEL_SECRET`` and ``LINE_CHANNEL_ACCESS_TOKEN`` set. The bot answers
one-to-one chats only; in a group it stays silent, so it never reads or stores
other people's posts that the agent did not choose to send.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
from collections.abc import Callable
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException, Request

from property.coagent.bot import HELP, handle_text
from property.coagent.store import Store

log = logging.getLogger(__name__)
REPLY_URL = "https://api.line.me/v2/bot/message/reply"

Sender = Callable[[str, str], None]


def valid_signature(secret: str, body: bytes, signature: str | None) -> bool:
    """LINE signs each webhook body with the channel secret (HMAC-SHA256, base64)."""
    if not secret or not signature:
        return False  # fail closed: an empty secret would accept forged events
    digest = hmac.new(secret.encode(), body, hashlib.sha256).digest()
    return hmac.compare_digest(base64.b64encode(digest).decode(), signature)


def line_reply(token: str) -> Sender:
    def send(reply_token: str, text: str) -> None:
        response = httpx.post(
            REPLY_URL,
            headers={"Authorization": f"Bearer {token}"},
            json={
                "replyToken": reply_token,
                "messages": [{"type": "text", "text": text}],
            },
            timeout=10,
        )
        response.raise_for_status()

    return send


def answer(store: Store, event: dict[str, Any]) -> str | None:
    """The reply to one webhook event, or ``None`` when the bot stays silent."""
    source = event.get("source") or {}
    user = source.get("userId")
    if source.get("type") != "user" or not user:
        return None
    if event.get("type") == "follow":
        return "สวัสดีครับ ผู้ช่วยจับคู่ห้องเช่าสำหรับนายหน้า\n\n" + HELP.format(
            days=store.keep_seconds // 86_400
        )
    message = event.get("message") or {}
    if event.get("type") != "message":
        return None
    if message.get("type") != "text":
        return "ตอนนี้อ่านได้เฉพาะข้อความ ส่งโพสต์เป็นข้อความได้เลย"
    return handle_text(store, user, str(message.get("text", "")))


def create_app(
    store: Store | None = None, secret: str | None = None, send: Sender | None = None
) -> FastAPI:
    secret = os.environ.get("LINE_CHANNEL_SECRET", "") if secret is None else secret
    if store is None:
        store = Store(
            os.environ.get("COAGENT_DB", "coagent.db"),
            keep_days=int(os.environ.get("COAGENT_KEEP_DAYS", "60")),
        )
    if send is None:
        send = line_reply(os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", ""))
    app = FastAPI(title="co-agent matcher", docs_url=None, redoc_url=None)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/webhook")
    async def webhook(
        request: Request, x_line_signature: str | None = Header(default=None)
    ) -> dict[str, str]:
        body = await request.body()
        if not valid_signature(secret, body, x_line_signature):
            raise HTTPException(status_code=401, detail="bad signature")
        payload = await request.json()
        for event in payload.get("events", []):
            reply = answer(store, event)
            token = event.get("replyToken")
            if reply and token:
                try:
                    send(token, reply)
                except httpx.HTTPError:
                    # Never log the text: it is an agent's post.
                    log.warning("LINE reply failed for one event")
        return {"status": "ok"}

    return app
