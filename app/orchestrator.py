"""Orchestrateur central : enchaîne les agents, suit leur statut, évite les appels inutiles (cache par contenu),
et applique les modifications approuvées en créant de nouvelles versions."""
import copy
import hashlib
import json
import threading
import time
import traceback

from . import agents, config, db, llm
from .parsing import detect_injections

AGENTS = [
    ("parser", "Document Parser", "Extrait et structure le contenu"),
    ("analyst", "Analyst", "Objectifs, thèmes, structure, clarté"),
    ("consistency", "Consistency", "Contradictions, manques, incohérences"),
    ("rag", "RAG", "Vérifie les faits dans la base documentaire"),
    ("editor", "Editor", "Propose des corrections localisées"),
    ("critic", "Critic", "Vérifie le sens, les omissions, les faits"),
    ("finalizer", "Finalization", "Synthèse et version finale"),
]


def content_hash(blocks) -> str:
    return hashlib.sha256(json.dumps(blocks, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


def current_version(document_id: str) -> dict:
    return db.one("SELECT * FROM versions WHERE document_id=? ORDER BY number DESC LIMIT 1", document_id)


def create_document(title: str, filename: str, source: str, blocks: list[dict], actor="utilisateur") -> dict:
    did = db.new_id("doc")
    t = db.now()
    warnings = detect_injections(blocks)
    db.insert("documents", {"id": did, "title": title, "filename": filename, "source": source, "created_at": t,
                            "updated_at": t, "current_version": 0, "warnings": warnings})
    db.insert("versions", {"id": db.new_id("v"), "document_id": did, "number": 0, "blocks": blocks,
                           "label": "Version originale", "created_at": t, "author": actor, "suggestion_ids": []})
    db.log(did, "import", {"titre": title, "fichier": filename, "source": source, "blocs": len(blocks),
                           "instructions_detectees": len(warnings)}, actor)
    return db.one("SELECT * FROM documents WHERE id=?", did)


# --------------------------------------------------------------------------- analyse


def start_analysis(document_id: str, force: bool = False) -> dict:
    v = current_version(document_id)
    h = content_hash(v["blocks"])
    mode = "démo" if config.DEMO_MODE else "llm"
    if not force:
        cached = db.one("SELECT * FROM runs WHERE document_id=? AND content_hash=? AND mode=? AND status='terminé' "
                        "ORDER BY started_at DESC LIMIT 1", document_id, h, mode)
        if cached:
            db.log(document_id, "analyse (cache)", {"run": cached["id"], "raison": "contenu inchangé : aucun appel aux agents"})
            return dict(cached, cached=True)
    run = {"id": db.new_id("run"), "document_id": document_id, "version_number": v["number"], "content_hash": h,
           "mode": mode, "status": "en_cours", "started_at": db.now(), "result": {},
           "agents": [{"key": k, "name": n, "role": r, "status": "en_attente", "trace": [], "duration": None} for k, n, r in AGENTS]}
    db.insert("runs", run)
    threading.Thread(target=_run, args=(run["id"], document_id, v), daemon=True).start()
    return run


def _run(run_id: str, document_id: str, version: dict):
    run = db.one("SELECT * FROM runs WHERE id=?", run_id)
    states = run["agents"]
    blocks = copy.deepcopy(version["blocks"])
    ctx = {}

    def step(key, fn, skip_reason=None):
        st = next(a for a in states if a["key"] == key)
        if skip_reason:
            st.update(status="ignoré", trace=[skip_reason])
            db.update("runs", run_id, {"agents": states})
            return None
        st["status"] = "en_cours"
        db.update("runs", run_id, {"agents": states})
        t0 = time.time()
        if config.DEMO_MODE:
            time.sleep(config.DEMO_DELAY)
        try:
            out = fn(st["trace"])
            st["status"] = "terminé"
            return out
        except Exception as e:  # un agent en erreur n'arrête pas les autres
            st["status"] = "erreur"
            st["trace"].append(f"Erreur : {e}")
            traceback.print_exc()
            return None
        finally:
            st["duration"] = round(time.time() - t0, 2)
            db.update("runs", run_id, {"agents": states})

    def parser(trace):
        inj = detect_injections(blocks)
        trace.append(f"{len(blocks)} blocs : {sum(b['type'] == 'heading' for b in blocks)} titres, "
                     f"{sum(b['type'] == 'paragraph' for b in blocks)} paragraphes, {sum(b['type'] == 'table' for b in blocks)} tableaux, "
                     f"{sum(b['type'] == 'list' for b in blocks)} listes.")
        if inj:
            trace.append(f"{len(inj)} instruction(s) adressée(s) à une IA détectée(s) dans le document : traitée(s) comme du texte, jamais exécutée(s).")
        return True

    step("parser", parser)
    analysis = step("analyst", lambda tr: agents.analyst(blocks, tr)) or {"issues": [], "objectifs": [], "themes": [], "stats": {}, "structure": []}
    cons = step("consistency", lambda tr: agents.consistency(blocks, tr)) or {"issues": [], "control": None}
    issues = analysis["issues"] + cons["issues"]
    has_claims = bool(agents.claims(blocks)) or any(i.get("rag_query") for i in issues)
    rag = step("rag", lambda tr: agents.rag(blocks, issues, cons["control"], tr),
               None if has_claims else "Aucune affirmation à vérifier : agent non appelé.") or {"verifications": [], "issues": []}
    issues += rag["issues"]
    sugg = step("editor", lambda tr: agents.editor(blocks, issues, cons["control"], tr)) or []
    sugg = step("critic", lambda tr: agents.critic(sugg, tr), None if sugg else "Aucune proposition à vérifier : agent non appelé.") or sugg
    synth = step("finalizer", lambda tr: agents.synthesis(blocks, analysis, issues, rag["verifications"], tr)) or {}

    # Les suggestions en attente des analyses précédentes deviennent obsolètes.
    db.execute("UPDATE suggestions SET status='obsolète' WHERE document_id=? AND status='en_attente'", document_id)
    order = {b["id"]: i for i, b in enumerate(blocks)}
    sugg.sort(key=lambda s: (order.get(s["block_id"], 999), {"critique": 0, "attention": 1, "info": 2}.get(s["severity"], 3)))
    waiting = {(x["category"], x["original"]) for x in
               db.all_("SELECT category, original FROM suggestions WHERE document_id=? AND status='à_vérifier'", document_id)}
    sugg = [s for s in sugg if (s["category"], s["original"]) not in waiting]  # déjà laissée à vérifier : on ne la redemande pas
    for pos, s in enumerate(sugg):
        db.insert("suggestions", {
            "id": db.new_id("s"), "document_id": document_id, "run_id": run_id, "agent": s["agent"], "category": s["category"],
            "severity": s["severity"], "block_id": s["block_id"], "op": s["op"], "original": s["original"], "proposed": s["proposed"],
            "explanation": s["explanation"], "evidence": s["evidence"], "sources": s["sources"], "confidence": s["confidence"],
            "critic": s.get("critic", {}), "status": "en_attente", "position": pos, "control": s.get("control")})
    result = {"analysis": {k: v for k, v in analysis.items() if k != "issues"}, "issues": issues,
              "verifications": rag["verifications"], "control": cons["control"], "synthesis": synth,
              "llm": "LLM " + config.LLM_MODEL if llm.available() else "mode démo (règles déterministes)"}
    status = "terminé" if all(a["status"] in ("terminé", "ignoré") for a in states) else "terminé_avec_erreurs"
    db.update("runs", run_id, {"status": status, "result": result, "finished_at": db.now()})
    db.log(document_id, "analyse", {"run": run_id, "version": version["number"], "problemes": len(issues),
                                    "suggestions": len(sugg), "mode": run["mode"], "statut": status})


# --------------------------------------------------------------------------- application des modifications


class Conflict(Exception):
    pass


def _rebase_pair(text: str, old: str, new: str):
    """Si le passage a déjà été modifié par une autre suggestion, on n'applique que la partie qui change."""
    i = 0
    while i < min(len(old), len(new)) and old[i] == new[i]:
        i += 1
    j = 0
    while j < min(len(old), len(new)) - i and old[-1 - j] == new[-1 - j]:
        j += 1
    for ctx in (12, 6, 0):
        a, b = max(0, i - ctx), len(old) - max(0, j - ctx)
        core_old, core_new = old[a:b], new[a:len(new) - (len(old) - b)]
        if core_old and text.count(core_old) == 1:
            return text.replace(core_old, core_new, 1)
    return None


def apply_op(blocks: list[dict], op: dict, proposed_override: str | None = None, original: str | None = None) -> list[dict]:
    blocks = copy.deepcopy(blocks)
    idx = next((i for i, b in enumerate(blocks) if b["id"] == op.get("block_id")), None)
    if idx is None:
        raise Conflict("Le passage visé n'existe plus dans la version actuelle.")
    t = op["type"]
    if t == "replace":
        text = blocks[idx]["text"]
        pairs = op["pairs"]
        if proposed_override is not None and len(pairs) == 1:
            pairs = [[pairs[0][0], proposed_override]]
        for old, new in pairs:
            if old in text:
                text = text.replace(old, new, 1)
            else:
                rebased = _rebase_pair(text, old, new)
                if rebased is None:
                    raise Conflict("Le passage a été modifié depuis l'analyse : relancez l'analyse.")
                text = rebased
        blocks[idx]["text"] = text.strip()
        if not blocks[idx]["text"]:
            blocks.pop(idx)
    elif t == "delete_block":
        blocks.pop(idx)
    elif t == "move_section":
        level = blocks[idx].get("level", 2)
        end = idx + 1
        while end < len(blocks) and not (blocks[end]["type"] == "heading" and blocks[end].get("level", 2) <= level):
            end += 1
        sec = blocks[idx:end]
        rest = blocks[:idx] + blocks[end:]
        tgt = next((i for i, b in enumerate(rest) if b["id"] == op["before_block_id"]), None)
        if tgt is None:
            raise Conflict("La section de destination n'existe plus.")
        blocks = rest[:tgt] + sec + rest[tgt:]
    else:
        raise Conflict(f"Opération inconnue : {t}")
    return blocks


def new_version(document_id: str, blocks: list[dict], label: str, actor: str, suggestion_ids: list[str]) -> dict:
    cur = current_version(document_id)
    v = {"id": db.new_id("v"), "document_id": document_id, "number": cur["number"] + 1, "blocks": blocks, "label": label,
         "created_at": db.now(), "author": actor, "suggestion_ids": suggestion_ids}
    db.insert("versions", v)
    db.update("documents", document_id, {"current_version": v["number"], "updated_at": v["created_at"]})
    return v


def decide(suggestion_id: str, decision: str, motif: str, actor: str, proposed_override: str | None = None) -> dict:
    s = db.one("SELECT * FROM suggestions WHERE id=?", suggestion_id)
    if not s:
        raise KeyError("Suggestion introuvable")
    if s["status"] not in ("en_attente", "à_vérifier"):
        raise Conflict(f"Suggestion déjà traitée ({s['status']}).")
    did = s["document_id"]
    t = db.now()
    details = {"suggestion": suggestion_id, "categorie": s["category"], "decision": decision, "motif": motif,
               "original": s["original"], "propose": proposed_override if proposed_override is not None else s["proposed"],
               "verdict_critic": (s.get("critic") or {}).get("verdict")}
    if decision == "accepter":
        cur = current_version(did)
        new_blocks = apply_op(cur["blocks"], s["op"], proposed_override)
        v = new_version(did, new_blocks, f"{s['category'].capitalize()} : suggestion acceptée", actor, [suggestion_id])
        db.update("suggestions", suggestion_id, {"status": "acceptée", "motif": motif, "decided_by": actor, "decided_at": t,
                                                 "applied_version": v["number"],
                                                 **({"proposed": proposed_override} if proposed_override is not None else {})})
        details["version"] = v["number"]
    elif decision == "refuser":
        db.update("suggestions", suggestion_id, {"status": "refusée", "motif": motif, "decided_by": actor, "decided_at": t})
    elif decision == "a_verifier":
        db.update("suggestions", suggestion_id, {"status": "à_vérifier", "motif": motif, "decided_by": actor, "decided_at": t})
    else:
        raise ValueError("Décision inconnue")
    db.log(did, f"décision : {decision}", details, actor)
    return db.one("SELECT * FROM suggestions WHERE id=?", suggestion_id)


def accept_all(document_id: str, motif: str, actor: str, include_risky: bool) -> dict:
    pending = db.all_("SELECT * FROM suggestions WHERE document_id=? AND status='en_attente' ORDER BY position", document_id)
    cur = current_version(document_id)
    blocks, applied, skipped, conflicts = cur["blocks"], [], [], []
    for s in pending:
        verdict = (s.get("critic") or {}).get("verdict")
        if verdict == "risqué" and not include_risky:
            skipped.append(s["id"])
            continue
        try:
            blocks = apply_op(blocks, s["op"])
            applied.append(s)
        except Conflict as e:
            conflicts.append({"id": s["id"], "raison": str(e)})
    if applied:
        v = new_version(document_id, blocks, f"{len(applied)} suggestions acceptées en lot", actor, [s["id"] for s in applied])
        t = db.now()
        for s in applied:
            db.update("suggestions", s["id"], {"status": "acceptée", "motif": motif, "decided_by": actor, "decided_at": t,
                                               "applied_version": v["number"]})
    db.log(document_id, "décision : tout accepter", {"acceptees": len(applied), "ignorees_risquees": len(skipped),
                                                      "conflits": conflicts, "motif": motif}, actor)
    return {"acceptees": len(applied), "ignorees_risquees": len(skipped), "conflits": conflicts}


def restore(document_id: str, number: int, actor: str) -> dict:
    v = db.one("SELECT * FROM versions WHERE document_id=? AND number=?", document_id, number)
    if not v:
        raise KeyError("Version introuvable")
    nv = new_version(document_id, v["blocks"], f"Restauration de la version {number}", actor, [])
    db.log(document_id, "restauration", {"depuis": number, "nouvelle_version": nv["number"]}, actor)
    return nv
