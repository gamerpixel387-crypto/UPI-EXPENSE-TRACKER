import logging
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.ai.assistant import get_client
from app.api import router
from app.auth_api import router as auth_router
from app.config import get_settings
from app.db import Base, engine
from app.web import router as web_router

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    # MVP convenience. Switch to Alembic migrations before the first production deploy.
    Base.metadata.create_all(engine)
    if get_settings().otp_provider == "dev":
        log.warning("OTP_PROVIDER=dev: sign-in codes are written to this log, not sent by SMS")
    if get_settings().assistant_provider == "ollama":
        # Load the local model now, so the first question doesn't wait a minute for it.
        threading.Thread(target=get_client().warm_up, daemon=True).start()
    yield


app = FastAPI(title="UPI Expense Tracker API", version="0.1.0", lifespan=lifespan)
app.include_router(auth_router, prefix="/v1")
app.include_router(router, prefix="/v1")
app.include_router(web_router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
