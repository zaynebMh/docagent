"""Assistant conversationnel contextuel. Une demande de modification produit une SUGGESTION
(vérifiée par le Critic), jamais une modification directe."""
import re

from . import agents, db, llm, rules_fr
from .orchestrator import current_version
from .parsing import sections, split_sentences
from .rag import INDEX, tokens

EDIT_INTENT = re.compile(r"\b(améliore|reformule|corrige|réécris|transforme|simplifie|raccourcis|rends)\b", re.I)


def _last_result(document_id):
    run = db.one("SELECT * FROM runs WHERE document_id=? AND status LIKE 'terminé%' ORDER BY started_at DESC LIMIT 1", document_id)
    return (run or {}).get("result") or {}


def _doc_search(blocks, query, k=3):
    q = set(tokens(query))
    scored = []
    for b in blocks:
        for s in split_sentences(b["text"]):
            sc = len(q & set(tokens(s)))
            if sc:
                scored.append((sc, b["id"], s))
    scored.sort(key=lambda x: -x[0])
    return scored[:k]


def _make_suggestion(document_id, block, new_text, explanation, sources=None):
    s = {"agent": "Assistant", "category": "reformulation", "severity": "info", "block_id": block["id"],
         "op": {"type": "replace", "block_id": block["id"], "pairs": [[block["text"], new_text]]},
         "original": block["text"], "proposed": new_text, "explanation": explanation, "evidence": [], "sources": sources or [],
         "confidence": 0.75, "certain": True}
    agents.critic([s], [])
    pos = (db.one("SELECT MAX(position) AS m FROM suggestions WHERE document_id=?", document_id) or {}).get("m") or 0
    sid = db.new_id("s")
    db.insert("suggestions", {"id": sid, "document_id": document_id, "run_id": None, "agent": "Assistant", "category": s["category"],
                              "severity": "info", "block_id": block["id"], "op": s["op"], "original": s["original"], "proposed": new_text,
                              "explanation": explanation, "evidence": [], "sources": s["sources"], "confidence": s["confidence"],
                              "critic": s["critic"], "status": "en_attente", "position": pos + 1, "control": None})
    return sid


def answer(document_id: str, message: str, block_id: str | None) -> dict:
    v = current_version(document_id)
    blocks = v["blocks"]
    res = _last_result(document_id)
    synth = res.get("synthesis") or {}
    issues = res.get("issues") or []
    block = next((b for b in blocks if b["id"] == block_id), None) if block_id else None
    m = message.lower()
    sources, suggestion_id = [], None

    # --- demandes de modification : toujours une suggestion à valider
    if EDIT_INTENT.search(m) and not re.search(r"rapport|résum", m):
        if not block:
            cands = [b for b in blocks if b["type"] == "paragraph"]
            hits = _doc_search(cands, message, 1)
            block = next((b for b in cands if hits and b["id"] == hits[0][1]), None)
        if not block:
            return _save(document_id, message, "Sélectionnez d'abord un paragraphe (bouton « Cibler » dans l'éditeur ou dans la liste ci-dessous), puis reformulez votre demande.", [], None)
        new = None
        if llm.available():
            try:
                d = llm.chat_json("Tu es l'Editor Agent. Applique la demande de l'utilisateur au paragraphe, sans changer le sens "
                                  "ni ajouter d'information. Renvoie {\"texte\": \"...\", \"explication\": \"...\"}.",
                                  "Demande : " + message + "\nParagraphe :\n" + llm.wrap_document(block["text"]))
                new, expl = d.get("texte"), d.get("explication", "Reformulation demandée.")
            except llm.LLMError:
                new = None
        if new is None:
            new = " ".join(rules_fr.fix_familiar(rules_fr.fix_spelling(s)[0]) for s in split_sentences(block["text"]))
            expl = "Ton professionnel et orthographe corrigés par les règles (mode démo : la reformulation libre demande un LLM)."
        if new.strip() == block["text"].strip():
            return _save(document_id, message, f"Le paragraphe [{block['id']}] ne contient rien à corriger selon les règles du mode démo.", [], None)
        suggestion_id = _make_suggestion(document_id, block, new, expl)
        return _save(document_id, message, "J'ai préparé une proposition pour ce paragraphe. Elle a été vérifiée par le Critic : "
                     "acceptez-la ou refusez-la ci-dessous. Rien n'est modifié sans votre accord.", [], suggestion_id)

    if llm.available():
        kb = [h for h in INDEX.search(message, k=3) if h["score"] >= 0.15]
        try:
            text = llm.chat(
                "Tu es l'assistant de DocAgent. Réponds à la question de l'utilisateur à partir du document et des problèmes détectés. "
                "Cite les passages entre guillemets avec leur identifiant [bN]. Si tu utilises une source de la base documentaire, "
                "cite-la par son nom. Si l'information n'est ni dans le document ni dans les sources, dis-le.",
                "Question : " + message + "\n\n" + llm.wrap_document(agents.numbered(blocks)) +
                "\n\nProblèmes détectés :\n" + "\n".join(f"- {i['category']} : {i['message']}" for i in issues[:25]) +
                "\n\nSources :\n" + "\n".join(f"{h['source']} — {llm.wrap_document(h['text'], 'source')}" for h in kb))
            return _save(document_id, message, text, [agents.src(h) for h in kb], None)
        except llm.LLMError as e:
            pass  # repli sur les réponses du mode démo

    if re.search(r"résum", m):
        n = re.search(r"(\d+)\s*lignes?", m)
        lim = int(n.group(1)) if n else 10
        lines = [synth.get("resume_executif", "")] + [f"• {p}" for p in synth.get("points_cles", [])]
        lines += [f"• {s['heading']['text']} : {split_sentences(' '.join(b['text'] for b in s['blocks'] if b['type'] == 'paragraph'))[0]}"
                  for s in sections(blocks) if s["heading"] and any(b["type"] == "paragraph" for b in s["blocks"])]
        text = "\n".join([l for l in lines if l][:lim]) or "Lancez d'abord l'analyse pour obtenir un résumé."
    elif re.search(r"contradict|incohéren|cohéren", m):
        found = [i for i in issues if i["category"] in ("contradiction", "incohérence", "fait contredit par une source")]
        text = ("Contradictions et incohérences détectées :\n" + "\n".join(
            f"• {i['message']}" + "".join(f"\n   ↳ preuve [{e['block_id']}] « {e['text'][:110]} »" for e in i.get("evidence", [])[:3])
            + ("" if i.get("certain", True) else "\n   (hypothèse, à confirmer)") for i in found)) if found else "Aucune contradiction détectée par l'analyse."
        sources = [s for i in found for s in i.get("sources", [])]
    elif re.search(r"manqu", m):
        found = [i for i in issues if i["category"] in ("information manquante", "fait non vérifiable")]
        text = ("Éléments manquants :\n" + "\n".join(f"• {i['message']} — « {i['excerpt'][:100]} »" for i in found)) if found else "Aucun élément manquant détecté."
    elif re.search(r"rapport professionnel|rapport", m):
        heads = [b["text"] for b in blocks if b["type"] == "heading" and b.get("level", 1) >= 2]
        text = ("Plan proposé pour un rapport professionnel :\n1. Résumé exécutif\n2. Contexte\n3. Objectifs\n4. Budget et financement\n"
                "5. Planning et échéances\n6. Risques et points à vérifier\n7. Recommandations\n\n"
                "Sections actuelles : " + ", ".join(heads) + ".\nPour l'appliquer : acceptez la suggestion de structure dans l'éditeur, "
                "puis générez la version finale (onglet Export). La rédaction complète d'un rapport demande un LLM configuré.")
    else:
        hits = _doc_search(blocks, message, 3)
        kb = [h for h in INDEX.search(message, k=2) if h["score"] >= 0.2]
        parts = [f"• [{bid}] « {s} »" for _, bid, s in hits]
        if kb:
            parts += [f"• Source « {h['title']} » ({h['section']}) : {h['text'][:200]}" for h in kb]
            sources = [agents.src(h) for h in kb]
        text = ("Passages pertinents :\n" + "\n".join(parts)) if parts else "Je ne trouve rien sur ce sujet dans le document ni dans la base documentaire."
        text += "\n\n(Mode démo : réponse par recherche. Configurez un LLM pour des réponses rédigées.)"
    return _save(document_id, message, text, sources, None)


def _save(document_id, message, text, sources, suggestion_id):
    t = db.now()
    db.insert("chat", {"id": db.new_id("c"), "document_id": document_id, "role": "user", "content": message, "sources": [], "suggestion_id": None, "at": t})
    msg = {"id": db.new_id("c"), "document_id": document_id, "role": "assistant", "content": text, "sources": sources,
           "suggestion_id": suggestion_id, "at": t}
    db.insert("chat", msg)
    return msg
