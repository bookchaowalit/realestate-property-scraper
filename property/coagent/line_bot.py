"""LINE OA webhook for co-agent matching.

Run: ``uvicorn --factory property.coagent.line_bot:create_app --port 8000`` with
``LINE_CHANNEL_SECRET`` and ``LINE_CHANNEL_ACCESS_TOKEN`` set; ``OPENAI_API_KEY``
turns on the AI that reads pictures and posts the rules cannot. The bot answers
one-to-one chats only; in a group it stays silent, so it never reads or stores
other people's posts that the agent did not choose to send.

It answers text, pictures, stickers, the rich menu and card buttons (postbacks),
shows LINE's loading dots while the AI reads, and replies with Flex cards and
Quick Reply buttons (``line_ui``). Events are handled after LINE gets its 200,
so a slow AI call never makes LINE retry.

With ``SENTRY_DSN`` set, a failed event or reply is reported by exception class
only (``property.observability``); the agent's text is never sent.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any, Protocol
from urllib.parse import parse_qs

import httpx
from fastapi import BackgroundTasks, FastAPI, HTTPException, Header, Request, Response

from property.coagent import line_ui
from property.coagent.ai import DEFAULT_MODEL, OpenAIReader, PostReader
from property.coagent.bot import Reply, merge, respond, save_post
from property.coagent.models import Listing, PostKind
from property.coagent.parse import parse_post
from property.coagent.store import Store
from property.observability import init_sentry, report_failures

log = logging.getLogger(__name__)
API = "https://api.line.me/v2/bot"
REPLY_URL = f"{API}/message/reply"
LOADING_URL = f"{API}/chat/loading/start"
CONTENT_URL = "https://api-data.line.me/v2/bot/message/{id}/content"
PURGE_SECONDS = 3_600.0  # how often posts past their keep time are deleted

Messages = list[dict[str, Any]]


class Line(Protocol):
    def reply(self, reply_token: str, messages: Messages) -> None: ...

    def content(self, message_id: str) -> tuple[bytes, str]: ...

    def loading(self, user_id: str) -> None: ...


class LineApi:
    """The few Messaging API calls the bot makes."""

    def __init__(self, token: str) -> None:
        self._auth = {"Authorization": f"Bearer {token}"}

    def reply(self, reply_token: str, messages: Messages) -> None:
        response = httpx.post(
            REPLY_URL,
            headers=self._auth,
            json={"replyToken": reply_token, "messages": messages[:5]},
            timeout=10,
        )
        response.raise_for_status()

    def content(self, message_id: str) -> tuple[bytes, str]:
        response = httpx.get(
            CONTENT_URL.format(id=message_id), headers=self._auth, timeout=30
        )
        response.raise_for_status()
        return response.content, response.headers.get("content-type", "image/jpeg")

    def loading(self, user_id: str) -> None:
        """LINE's typing dots; best effort, a failure only hides the dots."""
        try:
            httpx.post(
                LOADING_URL,
                headers=self._auth,
                json={"chatId": user_id, "loadingSeconds": 20},
                timeout=5,
            )
        except httpx.HTTPError:
            pass


def valid_signature(secret: str, body: bytes, signature: str | None) -> bool:
    """LINE signs each webhook body with the channel secret (HMAC-SHA256, base64)."""
    if not secret or not signature:
        return False  # fail closed: an empty secret would accept forged events
    digest = hmac.new(secret.encode(), body, hashlib.sha256).digest()
    return hmac.compare_digest(base64.b64encode(digest).decode(), signature)


def _read_image(
    store: Store,
    user: str,
    message: dict[str, Any],
    line: Line | None,
    ai: PostReader | None,
) -> Reply:
    if ai is None or line is None:
        return Reply("ตอนนี้ยังอ่านรูปไม่ได้ ส่งโพสต์เป็นข้อความได้เลย")
    if (message.get("contentProvider") or {}).get("type", "line") != "line":
        return Reply("อ่านรูปจากลิงก์ไม่ได้ ส่งเป็นรูปในแชทได้เลย")
    line.loading(user)
    try:
        image, mime = line.content(str(message.get("id", "")))
    except httpx.HTTPError:
        return Reply("โหลดรูปไม่สำเร็จ ลองส่งใหม่อีกครั้ง")
    post = ai.read_image(image, mime)
    if post is not None:
        # The rules read figures more reliably than the model does from a picture:
        # run them over its transcription and keep the model's answers only for gaps.
        kind = PostKind.LISTING if isinstance(post, Listing) else PostKind.REQUEST
        post = merge(parse_post(post.text, "#new", kind), post)
    if post is None:
        return Reply(
            "อ่านไม่ออกว่ารูปนี้เป็นห้องว่างหรือความต้องการลูกค้า ลองส่งรูปที่ชัดขึ้น หรือวางโพสต์เป็นข้อความ"
        )
    return save_post(store, user, post)


def answer(
    store: Store,
    event: dict[str, Any],
    line: Line | None = None,
    ai: PostReader | None = None,
) -> Messages | None:
    """The messages to send back for one webhook event, or ``None`` to stay silent."""
    source = event.get("source") or {}
    user = source.get("userId")
    if source.get("type") != "user" or not user:
        return None
    if (event.get("deliveryContext") or {}).get("isRedelivery"):
        return None  # the reply token of a redelivered event no longer works
    kind = event.get("type")
    if kind == "follow":
        return line_ui.welcome(store)
    reader = ai.read_text if ai else None
    if kind == "postback":
        data = str((event.get("postback") or {}).get("data", ""))
        command = parse_qs(data).get("q", [""])[0]
        return line_ui.messages(respond(store, user, command)) if command else None
    if kind != "message":
        return None
    message = event.get("message") or {}
    if message.get("type") == "text":
        text = str(message.get("text", ""))
        if reader and line and len(text.strip()) >= 15:
            line.loading(user)
        return line_ui.messages(respond(store, user, text, reader))
    if message.get("type") == "image":
        return line_ui.messages(_read_image(store, user, message, line, ai))
    if message.get("type") == "sticker":
        return line_ui.sticker_reply()
    return line_ui.messages(
        Reply("ตอนนี้อ่านได้เฉพาะข้อความและรูป ส่งโพสต์เป็นข้อความหรือรูปได้เลย")
    )


def _ai_from_environment() -> PostReader | None:
    key = os.environ.get("OPENAI_API_KEY", "")
    if not key:
        return None
    return OpenAIReader(
        key,
        model=os.environ.get("COAGENT_AI_MODEL", DEFAULT_MODEL),
        daily_limit=int(os.environ.get("COAGENT_AI_DAILY_LIMIT", "300")),
    )


async def _purge_forever(store: Store) -> None:
    """Delete old posts on time, even when no agent sends a new one."""
    while True:
        try:
            await asyncio.to_thread(store.purge)
        except sqlite3.Error as error:  # try again next round
            log.warning("purge failed: %s", type(error).__name__)
        await asyncio.sleep(PURGE_SECONDS)


def create_app(
    store: Store | None = None,
    secret: str | None = None,
    line: Line | None = None,
    ai: PostReader | None = None,
) -> FastAPI:
    # First, so a crash while starting up is reported too.
    sentry = init_sentry("coagent_line_bot")
    secret = os.environ.get("LINE_CHANNEL_SECRET", "") if secret is None else secret
    db = store or Store(
        os.environ.get("COAGENT_DB", "coagent.db"),
        keep_days=int(os.environ.get("COAGENT_KEEP_DAYS", "60")),
    )
    api: Line = line or LineApi(os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", ""))
    reader = ai or _ai_from_environment()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        task = asyncio.create_task(_purge_forever(db))
        yield
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        if sentry is not None:
            sentry.flush(timeout=5)  # reports still queued when the server stops

    app = FastAPI(
        title="co-agent matcher", docs_url=None, redoc_url=None, lifespan=lifespan
    )

    def report(job: str, error: Exception) -> None:
        # No flush: waiting for Sentry here would hold a worker other replies need.
        failure = {"job": job, "error": type(error).__name__}
        report_failures(sentry, [failure], flush=False)

    def handle(events: list[dict[str, Any]]) -> None:
        for event in events:
            try:
                messages = answer(db, event, api, reader)
            except Exception as error:  # one bad event must not drop the others
                log.warning("event failed: %s", type(error).__name__)
                report("line_event", error)
                continue
            token = event.get("replyToken")
            if messages and token:
                try:
                    api.reply(token, messages)
                except httpx.HTTPError as error:
                    # Never log the text: it is an agent's post.
                    log.warning("LINE reply failed for one event")
                    report("line_reply", error)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    def ready(response: Response) -> dict[str, str]:
        """503 when the posts cannot be read; /health only says that the process runs."""
        try:
            db.ping()
        except sqlite3.Error as error:
            log.warning("not ready: %s", type(error).__name__)
            response.status_code = 503
            return {"status": "not_ready"}
        return {"status": "ready"}

    @app.post("/webhook")
    async def webhook(
        request: Request,
        background: BackgroundTasks,
        x_line_signature: str | None = Header(default=None),
    ) -> dict[str, str]:
        body = await request.body()
        if not valid_signature(secret, body, x_line_signature):
            raise HTTPException(status_code=401, detail="bad signature")
        payload = json.loads(body)
        background.add_task(handle, list(payload.get("events") or []))
        return {"status": "ok"}

    return app
