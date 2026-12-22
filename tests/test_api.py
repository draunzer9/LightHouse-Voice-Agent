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


def test_local_simulator_ui_and_offline_chat(tmp_path, monkeypatch):
    from app import config as app_config

    monkeypatch.setattr(app_config.settings, "openai_api_key", "")
    monkeypatch.setattr(app_config.settings, "gemini_api_key", "")
    app = create_app(database_path=str(tmp_path / "sim.db"), twilio_client=FakeTwilioClient())
    client = TestClient(app)

    ui_resp = client.get("/")
    assert ui_resp.status_code == 200
    assert "Yanolja cloud solution" in ui_resp.text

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

    # Local macOS / gTTS endpoint
    tts_resp = client.post(
        "/simulator/tts",
        json={"text": "नमस्ते! मैं Alex बोल रहा हूँ।", "language": "hi-IN"},
    )
    assert tts_resp.status_code in (200, 503)
    if tts_resp.status_code == 200:
        assert tts_resp.headers["content-type"] in ("audio/mp4", "audio/mpeg")
        assert len(tts_resp.content) > 1000


def test_offline_full_hindi_and_english_booking_workflow(tmp_path, monkeypatch):
    from app import config as app_config

    monkeypatch.setattr(app_config.settings, "openai_api_key", "")
    monkeypatch.setattr(app_config.settings, "gemini_api_key", "")

    app = create_app(database_path=str(tmp_path / "flow.db"), twilio_client=FakeTwilioClient())
    client = TestClient(app)

    # Turn 1: greeting -> user chooses Hindi
    convo = []
    r1 = client.post("/simulator/chat", json={"call_sid": "H1", "messages": convo}).json()
    convo.append({"role": "assistant", "content": r1["reply"]})
    convo.append({"role": "user", "content": "Hindi"})

    # Turn 2: product intro in Hindi
    r2 = client.post("/simulator/chat", json={"call_sid": "H1", "messages": convo}).json()
    assert r2["language"] == "hi-IN"
    assert "नमस्ते" in r2["reply"]
    convo.append({"role": "assistant", "content": r2["reply"]})
    convo.append({"role": "user", "content": "हम मैनुअल प्राइसिंग करते हैं"})

    # Turn 3: discovery follow-up in Hindi
    r3 = client.post("/simulator/chat", json={"call_sid": "H1", "messages": convo}).json()
    assert r3["language"] == "hi-IN"
    convo.append({"role": "assistant", "content": r3["reply"]})
    convo.append({"role": "user", "content": "हाँ ज़्यादा समय लगता है"})

    # Turn 4: demo request in Hindi
    r4 = client.post("/simulator/chat", json={"call_sid": "H1", "messages": convo}).json()
    assert "20 मिनट" in r4["reply"]
    convo.append({"role": "assistant", "content": r4["reply"]})
    convo.append({"role": "user", "content": "हाँ डेमो शेड्यूल कर दीजिए"})

    # Turn 5: asks for name -> user provides all details
    r5 = client.post("/simulator/chat", json={"call_sid": "H1", "messages": convo}).json()
    assert "नाम" in r5["reply"]
    convo.append({"role": "assistant", "content": r5["reply"]})
    convo.append({"role": "user", "content": "Anish"})

    r6 = client.post("/simulator/chat", json={"call_sid": "H1", "hotel_name": "Taj", "messages": convo}).json()
    assert "पद" in r6["reply"]
    convo.append({"role": "assistant", "content": r6["reply"]})
    convo.append({"role": "user", "content": "Revenue Manager"})

    r7 = client.post("/simulator/chat", json={"call_sid": "H1", "hotel_name": "Taj", "messages": convo}).json()
    assert "ईमेल" in r7["reply"]
    convo.append({"role": "assistant", "content": r7["reply"]})
    convo.append({"role": "user", "content": "anish@taj.example.com"})

    r8 = client.post("/simulator/chat", json={"call_sid": "H1", "hotel_name": "Taj", "messages": convo}).json()
    assert "तारीख" in r8["reply"]
    convo.append({"role": "assistant", "content": r8["reply"]})
    convo.append({"role": "user", "content": "2026-12-23 at 15:00"})

    r9 = client.post("/simulator/chat", json={"call_sid": "H1", "hotel_name": "Taj", "messages": convo}).json()
    assert r9["call_ended"] is True
    assert r9["language"] == "hi-IN"
    assert any(ev["name"] == "book_demo" for ev in r9["tool_events"])
    assert len(app.state.storage.list_demo_bookings()) == 1


def test_normalize_spoken_email():
    from app.simulator import _normalize_spoken_email

    assert (
        _normalize_spoken_email("my email is anish gaya 1997 at the rate gmail dot com")
        == "my email is anishgaya1997@gmail.com"
    )
    assert _normalize_spoken_email("anish dot kumar at hotel dot com") == "anish.kumar@hotel.com"
    assert _normalize_spoken_email("maya@oceanview.example.com") == "maya@oceanview.example.com"
