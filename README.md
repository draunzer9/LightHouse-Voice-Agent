# Yanolja cloud solution RMS Outbound AI Voice Agent

Outbound AI sales voice agent for **Yanolja cloud solution Revenue Management System (RMS)** built with **FastAPI**, **Twilio Media Streams**, and the **OpenAI Realtime API**.

## Features
- **Campaign Script & Guardrails** (`app/prompts.py`): Implements the Yanolja cloud solution RMS opening, product introduction, conversational discovery questions, value proposition (without revenue/occupancy guarantees), pricing deflection, and polite closing.
- **Real-Time Voice Bridge** (`app/realtime_bridge.py`): Bidirectional `g711_ulaw` WebSocket bridge between Twilio Media Streams and OpenAI Realtime API with barge-in support and function calling.
- **Calendar Availability & Demo Booking** (`app/calendar_service.py`): Checks sales rep availability before confirming a 20-minute demo and collects Name, Designation, Hotel Name, Business Email, Date, and Time.
- **Approved Knowledge Base** (`app/knowledge_base.py`): Answers technical/product questions strictly from approved Yanolja cloud solution product facts or offers a product specialist.
- **Call Outcomes & Do-Not-Call (DNC) Enforcement** (`app/storage.py`): SQLite persistence for calls, demo bookings, callback requests, and DNC numbers (automatically blocking outbound calls to DNC numbers).

## Setup

1. Create a virtual environment and install dependencies:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```

2. Configure environment variables:
   ```bash
   cp .env.example .env
   ```
   Fill in `OPENAI_API_KEY`, `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER`, and `PUBLIC_BASE_URL` (e.g. your ngrok HTTPS URL).

3. Run the server:
   ```bash
   uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
   ```

4. Trigger an outbound call:
   ```bash
   curl -X POST http://localhost:8000/calls/outbound \
     -H "Content-Type: application/json" \
     -d '{"to_number": "+15551234567", "hotel_name": "Grand Horizon Hotel"}'
   ```

## API Endpoints
- `GET /health` — Service health check
- `POST /calls/outbound` — Initiate an outbound call (enforces DNC check)
- `POST /twilio/voice` — Twilio voice webhook returning `<Connect><Stream>` TwiML
- `POST /twilio/status` — Twilio call status callback
- `WS /ws/media-stream/{call_sid}` — Twilio Media Streams WebSocket
- `GET /calls`, `GET /bookings`, `GET /callbacks`, `GET /dnc` — Inspect campaign data

## Running Tests
```bash
pytest -v
```
