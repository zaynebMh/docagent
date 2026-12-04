"""API FastAPI de DocAgent + service de l'interface web."""
import re
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import assistant, config, db, export, orchestrator
from .demo_data import DEMO_TEXT, DEMO_TITLE
from .parsing import ParseError, parse_file, text_to_blocks, validate_upload
from .rag import INDEX, add_kb_file

app = FastAPI(title="DocAgent", version="1.0")
INDEX.build()


@app.exception_handler(orchestrator.Conflict)
async def conflict_handler(_, exc):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(ParseError)
async def parse_handler(_, exc):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


def _doc_or_404(did):
    d = db.one("SELECT * FROM documents WHERE id=?", did)
    if not d:
        raise HTTPException(404, "Document introuvable")
    return d


# --------------------------------------------------------------------------- configuration


@app.get("/api/config")
def get_config():
    return {"mode": "démo" if config.DEMO_MODE else "llm", "model": None if config.DEMO_MODE else config.LLM_MODEL,
            "base_url": None if config.DEMO_MODE else config.LLM_BASE_URL, "embeddings": INDEX.kind,
            "max_upload_mb": config.MAX_UPLOAD_MB, "formats": sorted(config.ALLOWED_EXT),
            "agents": [{"key": k, "name": n, "role": r} for k, n, r in orchestrator.AGENTS]}


# --------------------------------------------------------------------------- documents


class TextIn(BaseModel):
    title: str = Field("Texte collé", max_length=200)
    text: str = Field(..., min_length=1, max_length=400_000)


@app.get("/api/documents")
def list_documents():
    docs = db.all_("SELECT * FROM documents ORDER BY updated_at DESC")
    for d in docs:
        d["pending"] = (db.one("SELECT COUNT(*) AS n FROM suggestions WHERE document_id=? AND status='en_attente'", d["id"]) or {})["n"]
        d["accepted"] = (db.one("SELECT COUNT(*) AS n FROM suggestions WHERE document_id=? AND status='acceptée'", d["id"]) or {})["n"]
        run = db.one("SELECT status, finished_at FROM runs WHERE document_id=? ORDER BY started_at DESC LIMIT 1", d["id"])
        d["analysis"] = run["status"] if run else None
    return docs


@app.post("/api/documents/upload")
async def upload(file: UploadFile = File(...), title: str = Form("")):
    data = await file.read()
    ext = validate_upload(file.filename or "", data, config.MAX_UPLOAD_MB, config.ALLOWED_EXT)
    safe = db.new_id("f") + ext
    path = config.UPLOAD_DIR / safe
    path.write_bytes(data)
    try:
        blocks = parse_file(path)
    except ParseError:
        raise
    except Exception as e:
        raise ParseError(f"Lecture du fichier impossible : {e}") from e
    t = title.strip() or next((b["text"] for b in blocks if b["type"] == "heading"), Path(file.filename).stem)
    return orchestrator.create_document(t[:200], file.filename, "fichier " + ext.lstrip(".").upper(), blocks)


@app.post("/api/documents/text")
def from_text(body: TextIn):
    blocks = text_to_blocks(body.text)
    if not blocks:
        raise HTTPException(400, "Le texte est vide.")
    return orchestrator.create_document(body.title.strip() or "Texte collé", "", "texte collé", blocks)


@app.post("/api/documents/demo")
def demo():
    return orchestrator.create_document(DEMO_TITLE, "exemple-campus-partage.md", "document d'exemple", text_to_blocks(DEMO_TEXT))


@app.get("/api/documents/{did}")
def get_document(did: str):
    d = _doc_or_404(did)
    d["version"] = orchestrator.current_version(did)
    d["original"] = db.one("SELECT * FROM versions WHERE document_id=? AND number=0", did)
    d["run"] = db.one("SELECT * FROM runs WHERE document_id=? ORDER BY started_at DESC LIMIT 1", did)
    d["suggestions"] = db.all_("SELECT * FROM suggestions WHERE document_id=? AND status!='obsolète' ORDER BY position", did)
    return d


@app.delete("/api/documents/{did}")
def delete_document(did: str):
    _doc_or_404(did)
    for t in ("versions", "runs", "suggestions", "journal", "chat"):
        db.execute(f"DELETE FROM {t} WHERE document_id=?", did)
    db.execute("DELETE FROM documents WHERE id=?", did)
    return {"ok": True}


# --------------------------------------------------------------------------- analyse


@app.post("/api/documents/{did}/analyze")
def analyze(did: str, force: bool = False):
    _doc_or_404(did)
    return orchestrator.start_analysis(did, force)


@app.get("/api/runs/{rid}")
def get_run(rid: str):
    r = db.one("SELECT * FROM runs WHERE id=?", rid)
    if not r:
        raise HTTPException(404, "Analyse introuvable")
    return r


# --------------------------------------------------------------------------- décisions


class DecisionIn(BaseModel):
    decision: str = Field(..., pattern="^(accepter|refuser|a_verifier)$")
    motif: str = Field("", max_length=1000)
    actor: str = Field("utilisateur", max_length=100)
    proposed: str | None = Field(None, max_length=20000)


@app.post("/api/suggestions/{sid}/decision")
def decision(sid: str, body: DecisionIn):
    if body.decision in ("refuser", "a_verifier") and len(body.motif.strip()) < 3:
        raise HTTPException(400, "Indiquez un motif pour refuser ou laisser à vérifier.")
    try:
        return orchestrator.decide(sid, body.decision, body.motif.strip(), body.actor.strip() or "utilisateur", body.proposed)
    except KeyError as e:
        raise HTTPException(404, str(e))


class AcceptAllIn(BaseModel):
    motif: str = Field("Acceptation groupée", max_length=1000)
    actor: str = Field("utilisateur", max_length=100)
    include_risky: bool = False


@app.post("/api/documents/{did}/accept-all")
def accept_all(did: str, body: AcceptAllIn):
    _doc_or_404(did)
    return orchestrator.accept_all(did, body.motif, body.actor, body.include_risky)


# --------------------------------------------------------------------------- versions, journal


@app.get("/api/documents/{did}/versions")
def versions(did: str):
    _doc_or_404(did)
    return db.all_("SELECT * FROM versions WHERE document_id=? ORDER BY number DESC", did)


class RestoreIn(BaseModel):
    actor: str = "utilisateur"


@app.post("/api/documents/{did}/versions/{number}/restore")
def restore(did: str, number: int, body: RestoreIn):
    _doc_or_404(did)
    try:
        return orchestrator.restore(did, number, body.actor)
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.get("/api/documents/{did}/journal")
def journal(did: str):
    _doc_or_404(did)
    return db.all_("SELECT * FROM journal WHERE document_id=? ORDER BY at DESC, rowid DESC", did)


# --------------------------------------------------------------------------- chat


class ChatIn(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    block_id: str | None = None


@app.get("/api/documents/{did}/chat")
def chat_history(did: str):
    _doc_or_404(did)
    msgs = db.all_("SELECT * FROM chat WHERE document_id=? ORDER BY rowid", did)
    for m in msgs:
        if m.get("suggestion_id"):
            m["suggestion"] = db.one("SELECT * FROM suggestions WHERE id=?", m["suggestion_id"])
    return msgs


@app.post("/api/documents/{did}/chat")
def chat(did: str, body: ChatIn):
    _doc_or_404(did)
    msg = assistant.answer(did, body.message.strip(), body.block_id)
    if msg.get("suggestion_id"):
        msg["suggestion"] = db.one("SELECT * FROM suggestions WHERE id=?", msg["suggestion_id"])
    return msg


# --------------------------------------------------------------------------- export


@app.get("/api/documents/{did}/export")
def export_doc(did: str, format: str = "md", version: int | None = None):
    d = _doc_or_404(did)
    v = (db.one("SELECT * FROM versions WHERE document_id=? AND number=?", did, version) if version is not None
         else orchestrator.current_version(did))
    if not v:
        raise HTTPException(404, "Version introuvable")
    base = re.sub(r"[^\w\- ]+", "", d["title"], flags=re.UNICODE).strip().replace(" ", "-")[:60] or "document"
    name = f"{base}-v{v['number']}"
    if format == "md":
        data, mime, ext = export.to_markdown(d["title"], v["blocks"]), "text/markdown; charset=utf-8", "md"
    elif format == "docx":
        data, mime, ext = export.to_docx(d["title"], v["blocks"]), "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx"
    elif format == "pdf":
        data, mime, ext = export.to_pdf(d["title"], v["blocks"]), "application/pdf", "pdf"
    else:
        raise HTTPException(400, "Format inconnu (md, docx, pdf)")
    db.log(did, "export", {"format": ext, "version": v["number"]})
    from urllib.parse import quote
    return Response(data, media_type=mime,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name + '.' + ext)}"})


# --------------------------------------------------------------------------- base documentaire


@app.get("/api/kb")
def kb():
    return {"embeddings": INDEX.kind, "sources": INDEX.sources()}


@app.post("/api/kb")
async def kb_add(file: UploadFile = File(...)):
    data = await file.read()
    validate_upload(file.filename or "", data, config.MAX_UPLOAD_MB, config.ALLOWED_EXT)
    add_kb_file(file.filename, data)
    return kb()


@app.get("/api/kb/search")
def kb_search(q: str):
    return INDEX.search(q, k=5)


# --------------------------------------------------------------------------- interface


app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")


@app.get("/")
def index():
    return FileResponse(config.STATIC_DIR / "index.html")
