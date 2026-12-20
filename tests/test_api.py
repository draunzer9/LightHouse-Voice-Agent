from types import SimpleNamespace
from fastapi.testclient import TestClient

from app.main import create_app


class FakeTwilioCalls:
    def __init__(self):
        self.created = []

    def create(self, **kwargs):
        self.created.append(kwargs)
        return SimpleNamespace(sid="CA_TEST_001", status="queued")


class FakeTwilioClient:
    def __init__(self):
        self.calls = FakeTwilioCalls()


def test_outbound_call_and_dnc_enforcement(tmp_path):
    fake_twilio = FakeTwilioClient()
    app = create_app(database_path=str(tmp_path / "api.db"), twilio_client=fake_twilio)
    client = TestClient(app)

    # Initiate outbound call
    resp = client.post(
        "/calls/outbound",
        json={"to_number": "+15551112222", "hotel_name": "Harbor Inn", "contact_name": "Sam"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["call_sid"] == "CA_TEST_001"
    assert len(fake_twilio.calls.created) == 1

    # Mark number as DNC and verify subsequent call is blocked with 409
    app.state.storage.add_dnc("+15551112222", "Requested no further calls")
    blocked = client.post(
        "/calls/outbound",
        json={"to_number": "+15551112222"},
    )
    assert blocked.status_code == 409


def test_twilio_voice_webhook_returns_stream_twiml(tmp_path):
    app = create_app(database_path=str(tmp_path / "api.db"), twilio_client=FakeTwilioClient())
    client = TestClient(app)

    resp = client.post(
        "/twilio/voice?hotel_name=Grand+Hotel",
        data={"CallSid": "CA_VOICE_99", "To": "+15553334444"},
    )
    assert resp.status_code == 200
    assert "application/xml" in resp.headers["content-type"]
    assert "<Connect>" in resp.text
    assert "/ws/media-stream/CA_VOICE_99" in resp.text


def test_local_simulator_ui_and_offline_chat(tmp_path):
    app = create_app(database_path=str(tmp_path / "sim.db"), twilio_client=FakeTwilioClient())
    client = TestClient(app)

    ui_resp = client.get("/")
    assert ui_resp.status_code == 200
    assert "Lighthouse" in ui_resp.text

    # Initial greeting
    chat1 = client.post(
        "/simulator/chat",
        json={"call_sid": "LOCAL-1", "phone_number": "+15557778888", "messages": []},
    )
    assert chat1.status_code == 200
    assert "Revenue Manager" in chat1.json()["reply"]

    # Request DNC in offline mode
    chat2 = client.post(
        "/simulator/chat",
        json={
            "call_sid": "LOCAL-1",
            "phone_number": "+15557778888",
            "messages": [{"role": "user", "content": "Please do not call again"}],
        },
    )
    assert chat2.status_code == 200
    assert app.state.storage.is_dnc("+15557778888") is True

    # Hindi language selection in simulator
    chat_hi = client.post(
        "/simulator/chat",
        json={
            "call_sid": "LOCAL-HI",
            "phone_number": "+15557779999",
            "preferred_language": "hi-IN",
            "messages": [],
        },
    )
    assert chat_hi.status_code == 200
    assert chat_hi.json()["language"] == "hi-IN"
    assert "नमस्ते" in chat_hi.json()["reply"]

    # Local macOS TTS endpoint (if 'say' is available)
    tts_resp = client.post(
        "/simulator/tts",
        json={"text": "नमस्ते! मैं Alex बोल रहा हूँ।", "language": "hi-IN"},
    )
    assert tts_resp.status_code in (200, 404)
    if tts_resp.status_code == 200:
        assert tts_resp.headers["content-type"] == "audio/mp4"
        assert len(tts_resp.content) > 1000
