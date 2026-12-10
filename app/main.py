"""Run with uvicorn app.main:app --workers 1."""

import asyncio
import json
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .active_rules import Compiler
from .rules import compile_ruleset
from .session import Session
from .validate import EventError, validate


def invalid_constant(value: str):
    # The Python JSON decoder also accepts NaN and Infinity by default.
    raise ValueError(value)


def create_app(compiler: Compiler = compile_ruleset) -> FastAPI:
    sessions: dict[str, Session] = {}

    @asynccontextmanager
    async def lifespan(app):
        yield
        for session in sessions.values():
            session.close()

    api = FastAPI(lifespan=lifespan, openapi_url=None)

    @api.exception_handler(EventError)
    async def event_error(request: Request, error: EventError):
        return JSONResponse({"error": error.code}, status_code=error.status)

    @api.get("/health")
    async def health():
        return {"status": "ok"}

    @api.post("/decide")
    async def decide(request: Request):
        arrival = asyncio.get_running_loop().time()
        try:
            raw = json.loads(await request.body(), parse_constant=invalid_constant)
        except (ValueError, RecursionError) as error:
            raise EventError("MALFORMED_JSON") from error
        event = validate(raw)
        session_id = event["session_id"]
        session = sessions.get(session_id)
        if session is None:
            if event["type"] != "SESSION_START":
                raise EventError("UNKNOWN_SESSION")
            session = Session(event["config"], compiler)
            sessions[session_id] = session
        return JSONResponse(await session.submit(event, arrival))

    return api


app = create_app()
