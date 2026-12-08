import os
import sys
import traceback

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

try:
    from app.main import app  # noqa: E402, F401
except Exception as exc:
    from fastapi import FastAPI
    from fastapi.middleware.cors import CORSMiddleware

    err_detail = traceback.format_exc()
    app = FastAPI()
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

    @app.api_route("/{path:path}", methods=["GET", "POST", "OPTIONS"])
    async def fallback_error(path: str = ""):
        return {"ok": False, "error": str(exc), "traceback": err_detail}
