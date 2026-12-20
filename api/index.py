from pathlib import Path
import sys
import traceback

ROOT_DIR = str(Path(__file__).resolve().parent.parent)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

try:
    from app.main import app
except Exception:
    _startup_error = traceback.format_exc()

    async def app(scope, receive, send):
        if scope["type"] != "http":
            return
        body = f"Startup Error:\n\n{_startup_error}".encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 500,
                "headers": [(b"content-type", b"text/plain; charset=utf-8")],
            }
        )
        await send({"type": "http.response.body", "body": body})
