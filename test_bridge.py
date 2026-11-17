"""Offline tests for the AI disclosure (EU AI Act Article 50).

No Twilio account and no Claude call: the signature check, the Claude Agent
SDK client and the Twilio REST client are all replaced with small fakes.
"""
import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("TWILIO_ACCOUNT_SID", "ACtest")
os.environ.setdefault("TWILIO_AUTH_TOKEN", "test")
os.environ.setdefault("TWILIO_WHATSAPP_NUMBER", "whatsapp:+10000000000")
os.environ.setdefault("TRUSTED_WHATSAPP_NUMBERS", "whatsapp:+10000000001,whatsapp:+10000000002")
sys.path.insert(0, str(Path(__file__).parent))

import bridge  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

ALICE = "whatsapp:+10000000001"
BOB = "whatsapp:+10000000002"


class TextBlock:
    def __init__(self, text):
        self.text = text


class AssistantMessage:
    def __init__(self, text):
        self.content = [TextBlock(text)]


class ResultMessage:
    def __init__(self, session_id):
        self.session_id = session_id


class FakeSDKClient:
    counter = 0

    def __init__(self, options):
        self.resume = options.resume

    async def connect(self):
        pass

    async def query(self, message):
        self.message = message

    async def receive_response(self):
        if self.resume:
            sid = self.resume
        else:
            FakeSDKClient.counter += 1
            sid = f"session-{FakeSDKClient.counter}"
        yield AssistantMessage(f"answer to: {self.message}")
        yield ResultMessage(sid)

    async def disconnect(self):
        pass


class FakeTwilio:
    sent = []
    fail = False

    def __init__(self, *a):
        self.messages = self

    def create(self, from_, to, body):
        if FakeTwilio.fail:
            raise RuntimeError("twilio down")
        FakeTwilio.sent.append((to, body))


class AlwaysValid:
    def __init__(self, token):
        pass

    def validate(self, url, form, signature):
        return True


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(bridge, "SESSION_FILE", tmp_path / ".session_id")
    monkeypatch.setattr(bridge, "LOG_FILE", tmp_path / "log.md")
    monkeypatch.setattr(bridge, "ClaudeSDKClient", FakeSDKClient)
    monkeypatch.setattr(bridge, "TwilioClient", FakeTwilio)
    monkeypatch.setattr(bridge, "RequestValidator", AlwaysValid)
    monkeypatch.setattr(bridge, "AI_DISCLOSURE", bridge.resolve_ai_disclosure({}))
    bridge.DISCLOSED_SENDERS.clear()
    FakeTwilio.sent = []
    FakeTwilio.fail = False
    return TestClient(bridge.app)


def send(client, sender, body):
    r = client.post("/whatsapp", data={"Body": body, "From": sender})
    assert r.status_code == 200
    return FakeTwilio.sent[-1][1] if FakeTwilio.sent else None


def test_first_reply_discloses_ai(client):
    reply = send(client, ALICE, "hi")
    assert reply.startswith("I'm an AI assistant")
    assert "answer to: hi" in reply


def test_not_repeated_on_second_reply(client):
    send(client, ALICE, "hi")
    second = send(client, ALICE, "and again")
    assert "AI assistant" not in second
    assert second == "answer to: and again"


def test_each_sender_gets_it_once(client):
    send(client, ALICE, "hi")
    assert send(client, BOB, "hello").startswith("I'm an AI assistant")


def test_new_conversation_after_session_reset_discloses_again(client):
    send(client, ALICE, "hi")
    assert "AI assistant" not in send(client, ALICE, "second")
    bridge.SESSION_FILE.unlink()  # conversation store reset
    assert send(client, ALICE, "third").startswith("I'm an AI assistant")


def test_failed_delivery_does_not_count_as_disclosed(client):
    FakeTwilio.fail = True
    client.post("/whatsapp", data={"Body": "hi", "From": ALICE})
    FakeTwilio.fail = False
    assert send(client, ALICE, "hi again").startswith("I'm an AI assistant")


def test_untrusted_sender_gets_nothing(client):
    client.post("/whatsapp", data={"Body": "hi", "From": "whatsapp:+19999999999"})
    assert FakeTwilio.sent == []


def test_resolve_defaults_and_business_name():
    assert bridge.resolve_ai_disclosure({}) == "I'm an AI assistant, not a person."
    assert bridge.resolve_ai_disclosure({"BUSINESS_NAME": "Acme"}) == "I'm an AI assistant for Acme."
    assert bridge.resolve_ai_disclosure({"AI_DISCLOSURE": "Custom AI line."}) == "Custom AI line."


def test_blank_disclosure_without_written_request_falls_back():
    assert bridge.resolve_ai_disclosure({"AI_DISCLOSURE": ""}).startswith("I'm an AI assistant")
    assert bridge.resolve_ai_disclosure({"AI_DISCLOSURE": "   "}).startswith("I'm an AI assistant")


def test_removed_only_with_written_request_reference(client, monkeypatch):
    env = {"AI_DISCLOSURE": "", "AI_DISCLOSURE_REMOVED_BY_WRITTEN_REQUEST": "2026-11-17 email from client"}
    monkeypatch.setattr(bridge, "AI_DISCLOSURE", bridge.resolve_ai_disclosure(env))
    assert send(client, ALICE, "hi") == "answer to: hi"
