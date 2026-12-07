"""FastAPI app: serves the SPA, chat SSE API, and room file upload/management endpoints."""
from __future__ import annotations

import asyncio
import json
import logging
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import db
from .agents import AGENTS, run_round
from .config import ROOT, settings
from .design_knowledge import brand, design_web, guides
from .knowledge import hr, pm
from .uploads import UploadError, delete_upload, ingest_upload, uploads_index
from .llm import LLMError
from .summary import markdown_to_docx, summarize_meeting
from .usage import meter

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("war-room")
STATIC = ROOT / "static"


def _startup_sync() -> None:
    pm.sync()
    uploads_index.ensure_synced()


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    hr.refresh()
    brand.refresh()
    guides.refresh()
    # Lior's design-web.md is generated once on first run (web research, a few minutes, in the background)
    design_web.start_build(only_if_missing=True)
    threading.Thread(target=_startup_sync, daemon=True, name="war-room-indexer").start()
    yield


app = FastAPI(title="STI War Room", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


class ChatIn(BaseModel):
    text: str = ""
    target: str | None = None  # "dana" | "alon" | "noa" | "lior" | None (everyone)
    file_ids: list[str] | None = None


def knowledge_status() -> dict:
    b = brand.status()
    return {
        "dana": hr.status(),
        "alon": pm.status(),
        "noa": {**guides.status(), "brand": b},
        "lior": {"brand": b, "design_web": design_web.status()},
    }


def agents_info() -> dict:
    return {
        k: {
            "key": k,
            "name": a.name_he,
            "name_en": a.name_en,
            "role": a.role_he,
            "provider": a.cfg.provider,
            "model": a.cfg.model,
        }
        for k, a in AGENTS.items()
    }


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/state")
async def state():
    return {
        "messages": db.list_messages(),
        "files": db.list_files(include_text=False),
        "agents": agents_info(),
        "knowledge": knowledge_status(),
        "limits": {"max_mb": settings.upload_max_mb},
        "usage": meter.snapshot(),
    }


@app.get("/api/knowledge")
async def knowledge():
    return knowledge_status()


@app.post("/api/knowledge/reload")
async def reload_knowledge():
    """Free, local refresh: re-read knowledge files and re-index course transcripts. No API cost."""
    hr.refresh()
    brand.refresh()
    guides.refresh()
    design_web.refresh()
    await asyncio.to_thread(pm.sync)
    return knowledge_status()


@app.post("/api/knowledge/design-research")
async def rebuild_design_research():
    """Paid: rebuild Lior's design-web.md with Claude web search (background). brand.md is never touched."""
    if not settings.anthropic_key:
        return JSONResponse({"error": "חסר ANTHROPIC_API_KEY בקובץ ‎.env‎."}, status_code=400)
    started = design_web.start_build()
    return {"started": started, "knowledge": knowledge_status()}


@app.get("/api/usage")
async def usage():
    return meter.snapshot()


class SummaryDocIn(BaseModel):
    markdown: str


@app.post("/api/summary")
async def meeting_summary():
    try:
        md = await summarize_meeting()
    except LLMError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {"markdown": md, "usage": meter.snapshot()}


@app.post("/api/summary/docx")
async def meeting_summary_docx(body: SummaryDocIn):
    data = await asyncio.to_thread(markdown_to_docx, body.markdown or "")
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": 'attachment; filename="meeting-summary.docx"'},
    )


@app.post("/api/clear")
async def clear():
    db.clear_messages()
    return {"ok": True, "files": db.list_files(include_text=False)}


# --------------------------------------------------------------------------- Room files API
@app.get("/api/files")
async def get_files():
    return {"files": db.list_files(include_text=False)}


@app.post("/api/files")
async def upload_files(files: list[UploadFile] = File(...)):
    if not files:
        return JSONResponse({"error": "לא נבחרו קבצים להעלאה."}, status_code=400)

    uploaded: list[dict] = []
    errors: list[str] = []

    for uf in files:
        fname = uf.filename or "file"
        try:
            # Read up to max_bytes + 1 so we reject >25MB cleanly without buffering unbounded data
            data = await uf.read(settings.upload_max_bytes + 1)
            if len(data) > settings.upload_max_bytes:
                raise UploadError(
                    f"הקובץ „{fname}” חורג מהמגבלה המותרת ({settings.upload_max_mb} מ״ב לקובץ)."
                )
            rec = await asyncio.to_thread(ingest_upload, fname, data)
            uploaded.append(rec)
        except UploadError as exc:
            errors.append(str(exc))
        except Exception as exc:
            log.exception("Upload failed for %s", fname)
            errors.append(f"העלאת „{fname}” נכשלה: {str(exc)[:180]}")
        finally:
            await uf.close()

    status_code = 400 if (errors and not uploaded) else 200
    return JSONResponse(
        {
            "uploaded": uploaded,
            "errors": errors,
            "files": db.list_files(include_text=False),
        },
        status_code=status_code,
    )


@app.get("/api/files/{file_id}/raw")
async def get_raw_file(file_id: str):
    f = db.get_file(file_id, include_text=False)
    if not f:
        raise HTTPException(status_code=404, detail="הקובץ לא נמצא")
    path = settings.uploads_dir / f["stored_name"]
    if not path.exists():
        raise HTTPException(status_code=404, detail="הקובץ הפיזי לא נמצא בתיקיית uploads")
    return FileResponse(path, media_type=f["mime"], filename=f["name"])


@app.delete("/api/files/{file_id}")
async def remove_file(file_id: str):
    ok = await asyncio.to_thread(delete_upload, file_id)
    if not ok:
        raise HTTPException(status_code=404, detail="הקובץ לא נמצא")
    return {
        "ok": True,
        "files": db.list_files(include_text=False),
        "messages": db.list_messages(),
    }


@app.delete("/api/messages/{msg_id}/attachments/{file_id}")
async def detach_from_message(msg_id: int, file_id: str):
    updated = db.remove_message_attachment(msg_id, file_id)
    if not updated:
        raise HTTPException(status_code=404, detail="ההודעה לא נמצאה")
    return {
        "ok": True,
        "message": updated,
        "files": db.list_files(include_text=False),
    }


@app.post("/api/chat")
async def chat(body: ChatIn):
    text = (body.text or "").strip()
    file_ids = [fid for fid in (body.file_ids or []) if fid]
    queue: asyncio.Queue = asyncio.Queue()

    async def emit(event: dict) -> None:
        await queue.put(event)

    async def worker() -> None:
        try:
            if not text and not file_ids:
                await emit({"type": "error", "message": "ההודעה ריקה"})
            else:
                meter.start_round()
                await run_round(text, body.target, file_ids, emit)
        except Exception as exc:
            log.exception("Round failed")
            await emit({"type": "error", "message": str(exc)[:300]})
        finally:
            await queue.put({"type": "usage", "usage": meter.snapshot()})
            await queue.put(None)

    asyncio.create_task(worker())

    async def stream():
        while True:
            event = await queue.get()
            if event is None:
                break
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
