"""The LINE bot reports failures to Sentry without any of the agent's data.

Runs the real ``sentry_sdk`` with a transport that keeps the envelopes in memory, so
the checks cover what would leave the process, SDK integrations included. No network.
"""

import base64
import hashlib
import hmac
import json

import httpx
import pytest
import sentry_sdk
from fastapi.testclient import TestClient
from sentry_sdk.transport import Transport

from property.coagent import line_bot
from property.coagent.line_bot import create_app
from property.coagent.store import Store

REAL_INIT = sentry_sdk.init
SECRET = "test-secret"
NAME = "Somchai Jaidee"
PHONE = "081-234-5678"
USER = "U-private-user-id"
TEXT = f"ห้อง: ให้เช่าคอนโด พระโขนง ค่าเช่า 15,000 บาท ติดต่อ {NAME} โทร {PHONE}"


class MemoryTransport(Transport):
    def __init__(self):
        super().__init__()
        self.envelopes = []

    def capture_envelope(self, envelope):
        self.envelopes.append(envelope)

    @property
    def events(self):
        found = [envelope.get_event() for envelope in self.envelopes]
        return [event for event in found if event is not None]


class BrokenLine:
    def reply(self, reply_token, messages):
        raise httpx.ConnectError(f"could not send {TEXT}")

    def content(self, message_id):
        raise AssertionError("not used")

    def loading(self, user_id):
        return None


@pytest.fixture
def transport(monkeypatch):
    memory = MemoryTransport()
    monkeypatch.setattr(
        sentry_sdk, "init", lambda **kwargs: REAL_INIT(transport=memory, **kwargs)
    )
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    yield memory
    sentry_sdk.get_client().close()
    sentry_sdk.get_global_scope().set_client(None)


def _post(body: bytes) -> httpx.Response:
    app = create_app(Store(":memory:"), SECRET, BrokenLine())
    signature = base64.b64encode(
        hmac.new(SECRET.encode(), body, hashlib.sha256).digest()
    ).decode()
    return TestClient(app, raise_server_exceptions=False).post(
        "/webhook", content=body, headers={"x-line-signature": signature}
    )


def _body() -> bytes:
    event = {
        "type": "message",
        "replyToken": "reply-token",
        "source": {"type": "user", "userId": USER},
        "message": {"type": "text", "text": TEXT},
    }
    return json.dumps({"events": [event]}, ensure_ascii=False).encode()


def _assert_private(transport):
    raw = b"".join(envelope.serialize() for envelope in transport.envelopes).decode()
    # Also as unescaped JSON, so escaped Thai cannot hide a leak.
    sent = raw + json.dumps(transport.events, ensure_ascii=False, default=str)
    for private in (NAME, PHONE, USER, "ให้เช่า", "reply-token", SECRET):
        assert private not in sent


def _explode(store, event, line=None, ai=None):
    raise RuntimeError(f"cannot read {event}")


def test_failed_reply_is_reported_without_user_data(transport, monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", "https://public@example.invalid/1")
    assert _post(_body()).status_code == 200
    (event,) = transport.events
    assert event["message"] == "job line_reply failed: ConnectError"
    assert event["level"] == "error"
    assert event["tags"]["component"] == "coagent_line_bot"
    _assert_private(transport)


def test_failed_event_is_reported_without_user_data(transport, monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", "https://public@example.invalid/1")
    monkeypatch.setattr(line_bot, "answer", _explode)
    assert _post(_body()).status_code == 200
    (event,) = transport.events
    assert event["message"] == "job line_event failed: RuntimeError"
    _assert_private(transport)


def test_earlier_failure_is_reported_when_a_later_reply_crashes(transport, monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", "https://public@example.invalid/1")
    errors = [httpx.ConnectError(TEXT), RuntimeError(TEXT)]

    def reply(self, reply_token, messages):
        raise errors.pop(0)

    monkeypatch.setattr(BrokenLine, "reply", reply)
    events = json.loads(_body())["events"] * 2
    _post(json.dumps({"events": events}).encode())
    reported, crash = transport.events
    assert reported["message"] == "job line_reply failed: ConnectError"
    assert crash["exception"]["values"][-1]["type"] == "RuntimeError"
    _assert_private(transport)


def test_uncaught_crash_is_reported_without_user_data(transport, monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", "https://public@example.invalid/1")
    assert _post(_body()[:-1]).status_code == 500  # signed, but not valid JSON
    (event,) = transport.events
    assert event["exception"]["values"][-1]["type"] == "JSONDecodeError"
    _assert_private(transport)


def test_sampled_upstream_trace_sends_no_transaction(transport, monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", "https://public@example.invalid/1")
    app = create_app(Store(":memory:"), SECRET, BrokenLine())
    response = TestClient(app).get(
        "/health",
        params={"q": PHONE},
        headers={"sentry-trace": f"{'a' * 32}-{'b' * 16}-1"},
    )
    assert response.status_code == 200
    sentry_sdk.flush()
    items = [item.type for envelope in transport.envelopes for item in envelope.items]
    assert "transaction" not in items and "span" not in items
    _assert_private(transport)


def test_invalid_dsn_leaves_the_bot_running(transport, monkeypatch, caplog):
    # The SDK's own transport is what parses the DSN, so use the unpatched init.
    monkeypatch.setattr(sentry_sdk, "init", REAL_INIT)
    monkeypatch.setenv("SENTRY_DSN", "not-a-dsn-private")
    assert _post(_body()).status_code == 200
    assert not sentry_sdk.is_initialized()
    assert "SENTRY_DSN is not valid" in caplog.text
    assert "not-a-dsn-private" not in caplog.text


def test_reports_are_flushed_at_shutdown_only(transport, monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", "https://public@example.invalid/1")
    flushed = []
    monkeypatch.setattr(sentry_sdk, "flush", lambda timeout=None: flushed.append(1))
    _post(_body())  # reports one failed reply
    assert len(transport.events) == 1 and flushed == []
    with TestClient(create_app(Store(":memory:"), SECRET, BrokenLine())):
        assert flushed == []
    assert flushed == [1]


def test_without_dsn_the_bot_works_and_sends_nothing(transport, monkeypatch):
    assert _post(_body()).status_code == 200
    monkeypatch.setattr(line_bot, "answer", _explode)
    assert _post(_body()).status_code == 200
    assert not sentry_sdk.is_initialized()
    assert transport.envelopes == []
