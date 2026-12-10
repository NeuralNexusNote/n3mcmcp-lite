"""The resident FastAPI server (spec §3.15, §4.5).

Every endpoint that touches Redis or the model is a plain `def`, so that
/health keeps answering during a long save or repair.
"""
import json
import os
import threading
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from . import cli, context, paths, processor, tools
from .database import CONNECTION_ERRORS


async def _json_body(request: Request) -> dict:
    try:
        data = json.loads((await request.body()).decode("utf-8", "surrogateescape") or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _exit_process() -> None:
    cli.remove_pid_file_if_own()
    os._exit(0)


def _schedule_exit() -> None:
    threading.Timer(0.3, _exit_process).start()


def create_app(cfg: dict, db, code_version: str = None, shutdown=None, preload: bool = True) -> FastAPI:
    version = code_version or cli.code_version(cfg.get("_raw"))
    port = cfg["server_port"]
    root = paths.data_dir()
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    runner = tools.ToolRunner(cfg, db)
    repair_lock = threading.Lock()
    stop = shutdown or _schedule_exit

    @asynccontextmanager
    async def lifespan(_app):
        if preload:
            processor.load_in_background(cfg["embedding_model"])
        yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        if request.headers.get("host") not in allowed_hosts or "origin" in request.headers:
            return JSONResponse({"detail": "forbidden"}, status_code=403)
        return await call_next(request)

    @app.get("/health")
    async def health():
        from .config import redis_display

        return {"status": "ok", "root": root, "code_version": version, "pid": os.getpid(),
                "redis": redis_display(cfg["redis_url"])}

    @app.post("/shutdown")
    async def shutdown_endpoint(body: dict = Depends(_json_body)):
        requested = body.get("root")
        if not isinstance(requested, str) or not paths.same_path(requested, root):
            return JSONResponse({"detail": "forbidden"}, status_code=403)
        stop()
        return {"status": "ok"}

    @app.post("/buffer")
    def buffer(body: dict = Depends(_json_body)):
        def unreachable(hint):
            return JSONResponse({"status": "error", "saved": False, "reason": hint}, status_code=503)

        try:
            status = db.ensure_connected()
            if status != "ok":
                return unreachable(db.hint(status))
            with processor.no_model_wait(body.get("no_model_wait") is True):
                result = db.save_memory(
                    body.get("content"), role=body.get("role") if body.get("role") in ("user", "claude") else None,
                    agent_name=body.get("agent_name"), session_id=body.get("session_id"),
                    turn_id=body.get("turn_id"), written_at=body.get("written_at"))
        except CONNECTION_ERRORS:
            db.mark_disconnected()
            return unreachable(db.hint())
        return result

    @app.post("/search")
    def search(body: dict = Depends(_json_body)):
        try:
            since, until = processor.parse_time_bounds(body.get("since"), body.get("until"))
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        query = body.get("query") if isinstance(body.get("query"), str) else ""
        query = processor.sanitize_surrogates(query)[: cfg["search_query_max_chars"]]
        limit = body.get("limit") if isinstance(body.get("limit"), int) else None
        max_chars = body.get("max_chars") if isinstance(body.get("max_chars"), int) else None
        try:
            status = db.ensure_connected()
            if status != "ok":
                return JSONResponse({"detail": db.hint(status)}, status_code=503)
            with processor.no_model_wait(body.get("no_model_wait") is True):
                text = tools.search_text(
                    cfg, db, query, limit=limit, session_id=body.get("session_id") or None,
                    since=since, until=until, head=context.head_for(query), max_chars=max_chars)
        except CONNECTION_ERRORS:
            db.mark_disconnected()
            return JSONResponse({"detail": db.hint()}, status_code=503)
        return {"text": text}

    @app.post("/repair")
    def repair(_body: dict = Depends(_json_body)):
        if not repair_lock.acquire(blocking=False):
            return {"status": "ok", "message": "repair already running", "reembedded": 0, "remaining": 0}
        try:
            status = db.ensure_connected()
            if status != "ok":
                return JSONResponse({"status": "error", "message": db.hint(status)}, status_code=503)
            with processor.no_model_wait():
                return db.repair()
        except CONNECTION_ERRORS:
            db.mark_disconnected()
            return JSONResponse({"status": "error", "message": db.hint()}, status_code=503)
        finally:
            repair_lock.release()

    @app.post("/tools/{name}")
    def tool(name: str, nudge: int = 1, body: dict = Depends(_json_body)):
        return {"text": runner.call(name, body, nudge=bool(nudge))}

    return app
