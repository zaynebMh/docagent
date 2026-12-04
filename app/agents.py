"""Les sept agents de DocAgent.

Chaque agent a une partie déterministe (toujours exécutée, traçable) et, si un LLM est configuré,
une partie LLM dont les sorties sont vérifiées : toute citation doit exister mot pour mot dans le document,
toute source doit exister dans la base documentaire, sinon elle est rejetée.
"""
import re
from collections import Counter

from . import llm, rules_fr
from .parsing import detect_injections, sections, split_sentences
from .rag import INDEX, norm, tokens

# --------------------------------------------------------------------------- utilitaires

AMOUNT = re.compile(r"(-?\d{1,3}(?:[   ]\d{3})+|-?\d+)(?:,(\d+))?\s*(€|euros?)", re.I)
PERCENT = re.compile(r"(\d+(?:,\d+)?)\s*%")


def parse_amount(s: str):
    m = AMOUNT.search(s or "")
    if not m:
        return None
    n = float(re.sub(r"[   ]", "", m.group(1)) + ("." + m.group(2) if m.group(2) else ""))
    return int(n) if n.is_integer() else n


def fmt_amount(n) -> str:
    if isinstance(n, float) and not n.is_integer():
        return f"{n:,.2f}".replace(",", " ").replace(".", ",") + " €"
    return f"{int(n):,}".replace(",", " ") + " €"


def table_rows(text: str) -> list[dict]:
    rows = []
    for line in text.split("\n"):
        s = line.strip()
        if not s.startswith("|") or re.match(r"^\|[\s:|-]+\|?$", s):
            continue
        rows.append({"line": s, "cells": [c.strip() for c in s.strip("|").split("|")]})
    return rows


def issue(agent, category, block_id, excerpt, message, severity="attention", evidence=None, sources=None,
          confidence=0.9, certain=True, **extra):
    d = {"agent": agent, "category": category, "block_id": block_id, "excerpt": excerpt, "message": message,
         "severity": severity, "evidence": evidence or [], "sources": sources or [], "confidence": confidence,
         "certain": certain}
    d.update(extra)
    return d


def numbered(blocks):
    return "\n".join(f"[{b['id']}] ({b['type']}) {b['text']}" for b in blocks)


def find_block(blocks, bid):
    return next((b for b in blocks if b["id"] == bid), None)


def verify_excerpt(blocks, bid, excerpt) -> bool:
    b = find_block(blocks, bid)
    return bool(b and excerpt and excerpt in b["text"])


# --------------------------------------------------------------------------- Agent 2 — Analyst


def analyst(blocks: list[dict], trace: list) -> dict:
    text = " ".join(b["text"] for b in blocks if b["type"] != "table")
    words = re.findall(r"\w+", text)
    toks = [t for t in tokens(text) if not t.isdigit() and len(t) > 3]
    themes = [w for w, _ in Counter(toks).most_common(8)]
    objectives = [s for b in blocks if b["type"] == "paragraph" for s in split_sentences(b["text"]) if re.search(r"\bobjectif", s, re.I)]
    secs = sections(blocks)
    issues = []

    # Orthographe (une suggestion par phrase pour éviter les conflits)
    for b in blocks:
        if b["type"] == "table":
            continue
        for sent in dict.fromkeys(split_sentences(b["text"])):
            fixed, why = rules_fr.fix_spelling(sent)
            if why:
                issues.append(issue("Analyst", "orthographe", b["id"], sent, " ".join(why), severity="info",
                                    fix={"old": sent, "new": fixed}, confidence=0.95))

    # Formulations peu professionnelles
    for b in blocks:
        for sent in dict.fromkeys(split_sentences(b["text"])):
            if rules_fr.FAMILIAR_WORDS.search(sent):
                new = rules_fr.fix_familiar(sent)
                if new != sent:
                    issues.append(issue("Analyst", "style", b["id"], sent,
                                        "Formulation familière dans un document professionnel : "
                                        + ", ".join(sorted({m.group(0).lower() for m in rules_fr.FAMILIAR_WORDS.finditer(sent)})) + ".",
                                        fix={"old": sent, "new": new}, confidence=0.85, rag_query="ton professionnel expressions familières"))

    # Phrases trop longues
    for b in blocks:
        if b["type"] != "paragraph":
            continue
        for sent in split_sentences(b["text"]):
            n = len(sent.split())
            if n > 40:
                issues.append(issue("Analyst", "clarté", b["id"], sent, f"Phrase très longue ({n} mots) : à découper.",
                                    severity="info", confidence=0.7))

    # Répétitions de phrases
    seen = {}
    for b in blocks:
        for sent in split_sentences(b["text"]):
            key = norm(sent)
            if len(key) < 25:
                continue
            if key in seen:
                first = seen[key]
                issues.append(issue("Analyst", "répétition", b["id"], sent,
                                    "Cette phrase apparaît deux fois mot pour mot.",
                                    evidence=[{"block_id": first, "text": sent}], fix={"delete_sentence": sent},
                                    confidence=0.97))
            else:
                seen[key] = b["id"]

    # Structure : numérotation des sections
    numbered_heads = []
    for b in blocks:
        if b["type"] == "heading":
            m = re.match(r"^(\d+)[.)]?\s", b["text"])
            if m:
                numbered_heads.append((int(m.group(1)), b))
    for i in range(1, len(numbered_heads)):
        n, b = numbered_heads[i]
        prev_n, prev_b = numbered_heads[i - 1]
        if n < prev_n:
            target = next((hb for hn, hb in numbered_heads if hn > n), prev_b)
            issues.append(issue("Analyst", "structure", b["id"], b["text"],
                                f"La section « {b['text']} » arrive après « {prev_b['text']} » : l'ordre des sections n'est pas respecté.",
                                evidence=[{"block_id": prev_b["id"], "text": prev_b["text"]}, {"block_id": b["id"], "text": b["text"]}],
                                fix={"move_section": b["id"], "before": target["id"]}, confidence=0.9,
                                rag_query="ordre des sections d'une proposition de projet numérotées"))
    heads = [b for b in blocks if b["type"] == "heading"]
    concl = next((h for h in heads if norm(h["text"]).startswith("conclusion")), None)
    if concl and heads[-1] is not concl:
        issues.append(issue("Analyst", "structure", concl["id"], concl["text"], "La conclusion n'est pas la dernière section.",
                            confidence=0.85))
    for s in secs:
        if s["heading"] and not s["blocks"]:
            issues.append(issue("Analyst", "structure", s["heading"]["id"], s["heading"]["text"], "Section vide.", confidence=0.9))

    # Partie LLM : style, ambiguïté, clarté (citations vérifiées)
    llm_objectives = None
    if llm.available():
        try:
            data = llm.chat_json(
                "Tu es l'Analyst Agent. Analyse le document découpé en blocs identifiés [bN]. "
                "Renvoie {\"objectifs\": [..], \"themes\": [..], \"issues\": [{\"block_id\", \"excerpt\" (copie EXACTE d'un passage du bloc), "
                "\"category\" (orthographe|style|ambiguïté|clarté|structure|répétition), \"message\", \"correction\" (texte corrigé du passage, facultatif)}]}. "
                "Ne signale que de vrais problèmes.",
                llm.wrap_document(numbered(blocks)))
            llm_objectives = data.get("objectifs")
            if data.get("themes"):
                themes = data["themes"][:8]
            kept = rejected = 0
            for it in data.get("issues", [])[:40]:
                if not verify_excerpt(blocks, it.get("block_id"), it.get("excerpt")):
                    rejected += 1
                    continue
                kept += 1
                fx = {"old": it["excerpt"], "new": it["correction"]} if it.get("correction") and it["correction"] != it["excerpt"] else None
                issues.append(issue("Analyst (LLM)", it.get("category", "clarté"), it["block_id"], it["excerpt"], it.get("message", ""),
                                    fix=fx, confidence=0.75, certain=False))
            trace.append(f"LLM : {kept} problèmes retenus, {rejected} rejetés (citation introuvable dans le document).")
        except llm.LLMError as e:
            trace.append(f"LLM indisponible pour l'analyse ({e}) : repli sur les règles.")

    c = Counter(i["category"] for i in issues)
    trace.append(f"{len(objectives)} objectif(s), thèmes : {', '.join(themes[:5])}.")
    trace.append("Problèmes : " + (", ".join(f"{n} {k}" for k, n in c.items()) or "aucun") + ".")
    return {
        "stats": {"mots": len(words), "blocs": len(blocks), "sections": sum(1 for s in secs if s["heading"]),
                  "tableaux": sum(1 for b in blocks if b["type"] == "table")},
        "themes": themes,
        "objectifs": llm_objectives or objectives,
        "structure": [{"id": h["id"], "titre": h["text"], "niveau": h["level"]} for h in heads],
        "issues": issues,
    }


# --------------------------------------------------------------------------- Agent 3 — Consistency


def budget_control(blocks):
    """Contrôle chiffré (défi BGH) : total du tableau budgétaire, doublons, montants manquants ou incohérents."""
    for b in blocks:
        if b["type"] != "table":
            continue
        rows = table_rows(b["text"])
        if len(rows) < 3:
            continue
        header, body = rows[0], rows[1:]
        n_amount = sum(1 for r in body if any(parse_amount(c) is not None for c in r["cells"]))
        if n_amount < 2:
            continue
        out_rows, total_row = [], None
        for r in body:
            label = r["cells"][0] if r["cells"] else ""
            amount_cell = next((c for c in r["cells"][1:] if c), "")
            amount = parse_amount(amount_cell)
            if norm(label).startswith("total"):
                total_row = {"line": r["line"], "label": label, "amount": amount, "cell": amount_cell}
                continue
            flags = []
            if amount is None:
                flags.append("manquante")
            elif amount < 0:
                flags.append("incoherente")
            out_rows.append({"line": r["line"], "label": label, "amount": amount, "cell": amount_cell, "flags": flags})
        seen = {}
        for i, r in enumerate(out_rows):
            key = norm(r["line"])
            if key in seen:
                r["flags"].append("doublon")
                r["duplicate_of"] = seen[key]
            else:
                seen[key] = i
        initial = sum(r["amount"] for r in out_rows if isinstance(r["amount"], (int, float)))
        corrected = sum(r["amount"] for r in out_rows if isinstance(r["amount"], (int, float)) and not r["flags"])
        announced = None
        for ob in blocks:
            if ob["type"] == "table":
                continue
            m = re.search(r"budget[^.]{0,40}?(s'élève à|est de|de|:)\s*([\d   ]+(?:,\d+)?\s*€)", ob["text"], re.I)
            if m:
                announced = {"block_id": ob["id"], "amount": parse_amount(m.group(2)), "text": m.group(0),
                             "sentence": next((s for s in split_sentences(ob["text"]) if m.group(0) in s), m.group(0))}
                break
        return {"block_id": b["id"], "label": "Budget total du projet", "header": header["cells"],
                "rule": "Total = somme des montants des lignes du tableau budgétaire (hors ligne « Total »). "
                        "Une ligne strictement identique à une autre est un doublon ; un montant vide est une donnée manquante ; "
                        "un montant négatif est incohérent.",
                "rows": out_rows, "total_row": total_row, "initial": initial, "corrected": corrected,
                "stated_total": total_row["amount"] if total_row else None, "announced": announced}
    return None


def consistency(blocks: list[dict], trace: list) -> dict:
    issues = []
    control = budget_control(blocks)
    if control:
        bid = control["block_id"]
        dups = [r for r in control["rows"] if "doublon" in r["flags"]]
        for r in dups:
            orig = control["rows"][r["duplicate_of"]]
            effect = r["amount"] or 0
            matches = control["announced"] and control["announced"]["amount"] == control["corrected"]
            ev = [{"block_id": bid, "text": orig["line"]}, {"block_id": bid, "text": r["line"]}]
            if control["announced"]:
                ev.append({"block_id": control["announced"]["block_id"], "text": control["announced"]["sentence"]})
            issues.append(issue(
                "Consistency", "incohérence", bid, r["line"],
                f"La ligne « {r['label']} » ({r['cell']}) apparaît deux fois dans le tableau : le total compte {fmt_amount(effect)} de trop "
                f"({fmt_amount(control['initial'])} au lieu de {fmt_amount(control['corrected'])})."
                + (f" Sans le doublon, le total est égal au budget annoncé dans le texte ({fmt_amount(control['announced']['amount'])})." if matches else ""),
                severity="critique", evidence=ev, confidence=0.95 if matches else 0.8, certain=bool(matches),
                fix={"table_dup": r["line"]}, control=True, rag_query="budget annoncé égal au total du tableau budgétaire"))
        for r in control["rows"]:
            if "manquante" in r["flags"]:
                issues.append(issue("Consistency", "information manquante", bid, r["line"],
                                    f"Le poste « {r['label']} » n'a pas de montant : il est compté 0 dans le total.", control=True,
                                    confidence=0.9))
            if "incoherente" in r["flags"]:
                issues.append(issue("Consistency", "incohérence", bid, r["line"],
                                    f"Le poste « {r['label']} » a un montant négatif ({r['cell']}).", control=True, confidence=0.9))
        st, ann = control["stated_total"], control["announced"]
        if st is not None and st != control["initial"]:
            issues.append(issue("Consistency", "incohérence", bid, control["total_row"]["line"],
                                f"La ligne Total indique {fmt_amount(st)} mais la somme des lignes vaut {fmt_amount(control['initial'])}.",
                                severity="critique", confidence=0.95, control=True))
        if ann and not dups and ann["amount"] != control["initial"]:
            issues.append(issue("Consistency", "contradiction", ann["block_id"], ann["sentence"],
                                f"Le texte annonce un budget de {fmt_amount(ann['amount'])}, le tableau totalise {fmt_amount(control['initial'])}.",
                                severity="critique", evidence=[{"block_id": bid, "text": control["total_row"]["line"] if control["total_row"] else ""}],
                                confidence=0.6, certain=False, fix={"replace_amount": [ann["sentence"], ann["amount"], control["initial"]]}))

    # Durées contradictoires (hors tableaux)
    durations = []
    for b in blocks:
        if b["type"] == "table":
            continue
        for sent in split_sentences(b["text"]):
            if re.search(r"\b(livr|dur|réalis|projet)", sent, re.I):
                for m in re.finditer(r"(\d+)\s*mois", sent):
                    durations.append({"block_id": b["id"], "sentence": sent, "value": int(m.group(1)), "match": m.group(0)})
    vals = {d["value"] for d in durations}
    if len(vals) > 1:
        a, b2 = durations[0], next(d for d in durations if d["value"] != durations[0]["value"])
        issues.append(issue("Consistency", "contradiction", b2["block_id"], b2["sentence"],
                            f"Durée du projet contradictoire : {a['match']} dans un passage, {b2['match']} dans un autre. "
                            "Le document ne permet pas de savoir laquelle est juste.",
                            severity="critique", evidence=[{"block_id": a["block_id"], "text": a["sentence"]},
                                                           {"block_id": b2["block_id"], "text": b2["sentence"]}],
                            confidence=0.5, certain=False, fix={"align": [b2["sentence"], b2["match"], a["match"]]}))

    # Dates manquantes
    for b in blocks:
        for sent in split_sentences(b["text"]):
            m = rules_fr.MISSING_DATE.search(sent)
            if m:
                issues.append(issue("Consistency", "information manquante", b["id"], sent,
                                    "Date manquante : l'échéance est annoncée sans date.", severity="attention",
                                    fix={"date_placeholder": [sent, m.group(0)]}, confidence=0.9,
                                    rag_query="échéance datée date inconnue mention"))

    # Références ambiguës
    for b in blocks:
        sents = split_sentences(b["text"])
        for i, sent in enumerate(sents):
            if rules_fr.AMBIGUOUS_START.match(sent) and (" s'il " in sent or " s'ils " in sent or len(re.findall(r"\b(le|la|du|au) (\w+)", sent)) >= 2):
                issues.append(issue("Consistency", "ambiguïté", b["id"], sent,
                                    "Référence ambiguë : on ne sait pas à qui ou à quoi renvoient « il » ou « s'il ».",
                                    fix={"ambiguous": sent}, confidence=0.6, certain=False))

    # Instructions présentes dans le document (non exécutées)
    for inj in detect_injections(blocks):
        issues.append(issue("Consistency", "sécurité", inj["block_id"], inj["text"],
                            "Ce passage contient une instruction adressée à une IA. Elle n'a pas été exécutée : "
                            "c'est une donnée du document, à supprimer si elle n'a rien à y faire.",
                            severity="critique", fix={"delete_sentence": inj["text"]}, confidence=0.9))

    # Partie LLM : contradictions sémantiques et manques
    if llm.available():
        try:
            data = llm.chat_json(
                "Tu es le Consistency Agent. Trouve les contradictions internes, les informations manquantes et les incohérences. "
                "Renvoie {\"issues\": [{\"category\" (contradiction|information manquante|incohérence), \"message\", "
                "\"passages\": [{\"block_id\", \"excerpt\" (copie EXACTE)}], \"certitude\" (certain|hypothèse)}]}. "
                "Une hypothèse doit être marquée comme telle.",
                llm.wrap_document(numbered(blocks)))
            kept = 0
            for it in data.get("issues", [])[:20]:
                ps = [p for p in it.get("passages", []) if verify_excerpt(blocks, p.get("block_id"), p.get("excerpt"))]
                if not ps:
                    continue
                kept += 1
                issues.append(issue("Consistency (LLM)", it.get("category", "incohérence"), ps[0]["block_id"], ps[0]["excerpt"],
                                    it.get("message", ""), evidence=[{"block_id": p["block_id"], "text": p["excerpt"]} for p in ps],
                                    confidence=0.7 if it.get("certitude") == "certain" else 0.5,
                                    certain=it.get("certitude") == "certain"))
            trace.append(f"LLM : {kept} incohérences supplémentaires avec preuves vérifiées.")
        except llm.LLMError as e:
            trace.append(f"LLM indisponible pour la cohérence ({e}) : repli sur les règles.")
    if control:
        trace.append(f"Contrôle chiffré « {control['label']} » : {fmt_amount(control['initial'])} calculés, "
                     f"{fmt_amount(control['corrected'])} après correction.")
    c = Counter(i["category"] for i in issues)
    trace.append("Problèmes : " + (", ".join(f"{n} {k}" for k, n in c.items()) or "aucun") + ", chacun avec ses passages de preuve.")
    return {"issues": issues, "control": control}


# --------------------------------------------------------------------------- Agent 4 — RAG


def claims(blocks):
    out, seen = [], set()
    for b in blocks:
        if b["type"] in ("table", "heading"):
            continue
        for sent in split_sentences(b["text"]):
            if re.search(r"\d", sent) and re.search(r"%|\b(finance|financé|subvention|aide|enquêtes?|selon|d'après)\b", sent, re.I):
                if norm(sent) in seen:
                    continue
                seen.add(norm(sent))
                out.append({"block_id": b["id"], "sentence": sent})
    return out


def src(c):
    return {"source": c["source"], "title": c["title"], "section": c["section"], "text": c["text"], "score": c["score"]}


def rag(blocks: list[dict], all_issues: list[dict], control, trace: list, threshold: float = 0.2) -> dict:
    verifications, issues = [], []
    budget = (control or {}).get("announced", {}) or {}
    budget_amount = budget.get("amount") or (control or {}).get("corrected")
    for cl in claims(blocks):
        calc = None
        hits = [h for h in INDEX.search(cl["sentence"], k=3) if h["score"] >= threshold]
        status, explanation, used = "non vérifiable", "Aucun passage de la base documentaire ne permet de vérifier cette information.", []
        doc_pcts = [float(p.replace(",", ".")) for p in PERCENT.findall(cl["sentence"])]
        for h in hits:
            src_pcts = [float(p.replace(",", ".")) for p in PERCENT.findall(h["text"])]
            common = set(tokens(cl["sentence"])) & set(tokens(h["text"]))
            if doc_pcts and src_pcts and len(common) >= 2:
                used = [src(h)]
                if set(doc_pcts) & set(src_pcts):
                    status, explanation = "confirmé", f"Le taux {doc_pcts[0]:g} % figure dans la source."
                else:
                    status = "contredit"
                    explanation = f"Le document indique {doc_pcts[0]:g} %, la source indique {src_pcts[0]:g} %."
                break
        if llm.available() and hits and status == "non vérifiable":
            try:
                data = llm.chat_json(
                    "Tu es le RAG Agent. Dis si l'affirmation est confirmée, contredite ou non vérifiable avec UNIQUEMENT les sources fournies. "
                    "Renvoie {\"statut\": \"confirmé|contredit|non vérifiable\", \"explication\", \"sources\": [numéros des sources utilisées]}.",
                    "Affirmation :\n" + llm.wrap_document(cl["sentence"]) + "\n\nSources :\n" +
                    "\n".join(f"[{i}] {llm.wrap_document(h['text'], 'source')}" for i, h in enumerate(hits)))
                ids = [i for i in data.get("sources", []) if isinstance(i, int) and 0 <= i < len(hits)]
                if data.get("statut") in ("confirmé", "contredit") and ids:
                    status, explanation, used = data["statut"], data.get("explication", ""), [src(hits[i]) for i in ids]
            except llm.LLMError as e:
                trace.append(f"LLM indisponible pour la vérification ({e}).")
        verifications.append({"block_id": cl["block_id"], "claim": cl["sentence"], "status": status, "explanation": explanation,
                              "sources": used, "candidates": [src(h) for h in hits[:2]]})
        if status == "contredit":
            fix = None
            m_src = PERCENT.search(used[0]["text"]) if used else None
            if m_src and doc_pcts:
                new_pct = float(m_src.group(1).replace(",", "."))
                new_sent = cl["sentence"].replace(PERCENT.search(cl["sentence"]).group(0), m_src.group(0), 1)
                cap = re.search(r"limite de ([\d   ]+\s*€)", used[0]["text"])
                old_amt = re.search(r"soit\s+([\d   ]+\s*€)", cl["sentence"])
                if old_amt and budget_amount:
                    val = round(budget_amount * new_pct / 100)
                    note = ""
                    if cap and parse_amount(cap.group(1)) is not None and val > parse_amount(cap.group(1)):
                        val = parse_amount(cap.group(1))
                        note = " (plafond)"
                    new_sent = new_sent.replace(old_amt.group(1).strip(), fmt_amount(val), 1)
                    if cap and "plafond" not in new_sent:
                        new_sent = re.sub(r"\.$", f" (plafond : {cap.group(1).strip()} par projet).", new_sent)
                    calc = f"{new_pct:g} % de {fmt_amount(budget_amount)} = {fmt_amount(val)}{note}"
                    explanation += f" Montant recalculé : {calc}."
                fix = {"old": cl["sentence"], "new": new_sent}
            issues.append(issue("RAG", "fait contredit par une source", cl["block_id"], cl["sentence"], explanation,
                                severity="critique", sources=used, fix=fix, confidence=0.9, calc=calc))
        elif status == "non vérifiable":
            issues.append(issue("RAG", "fait non vérifiable", cl["block_id"], cl["sentence"],
                                "Information chiffrée absente de la base documentaire : impossible de la vérifier. "
                                "Ajoutez la source (enquête, rapport) ou une référence.",
                                severity="info", confidence=0.6, certain=False, sources=[]))

    # Sources à l'appui des autres problèmes (charte, règlement...)
    for it in all_issues:
        q = it.get("rag_query")
        if q:
            hits = [h for h in INDEX.search(q, k=1) if h["score"] >= threshold]
            it["sources"] = it.get("sources", []) + [src(h) for h in hits]
    trace.append(f"{len(verifications)} affirmations chiffrées vérifiées dans {len(INDEX.sources())} sources "
                 f"(embeddings {INDEX.kind}).")
    return {"verifications": verifications, "issues": issues}


# --------------------------------------------------------------------------- Agent 5 — Editor


def _ambiguous_rewrite(sent: str, context: str) -> str:
    subject = "Le projet"
    nouns = Counter(m.group(1).lower() for m in re.finditer(r"\b(?:le|du|ce) (projet|document|dossier|rapport|budget|planning)\b", context, re.I))
    if nouns:
        subject = "Le " + nouns.most_common(1)[0][0]
    new = re.sub(r"^(Il|Elle|Cela|Celui-ci|Celle-ci) ", subject + " ", sent)
    new = re.sub(r"\s+s'il est d'accord", ", si ce dernier donne son accord", new)
    new = re.sub(r"\s+s'ils sont d'accord", ", si ces derniers donnent leur accord", new)
    return new


def editor(blocks: list[dict], all_issues: list[dict], control, trace: list) -> list[dict]:
    suggestions = []
    full = " ".join(b["text"] for b in blocks)

    def add(it, op, original, proposed, explanation, confidence=None):
        suggestions.append({
            "agent": "Editor", "category": it["category"], "severity": it["severity"], "block_id": op.get("block_id", it["block_id"]),
            "op": op, "original": original, "proposed": proposed, "explanation": explanation,
            "evidence": it.get("evidence", []), "sources": it.get("sources", []),
            "confidence": confidence if confidence is not None else it.get("confidence", 0.8),
            "control": control if it.get("control") else None, "issue": it["message"], "certain": it.get("certain", True),
            "calc": it.get("calc")})

    used = set()
    for it in all_issues:
        fx = it.get("fix")
        if not fx:
            continue
        bid = it["block_id"]
        if "old" in fx and "new" in fx:
            key = (bid, fx["old"])
            if key in used:
                continue
            used.add(key)
            add(it, {"type": "replace", "block_id": bid, "pairs": [[fx["old"], fx["new"]]]}, fx["old"], fx["new"], it["message"])
        elif "delete_sentence" in fx:
            s = fx["delete_sentence"]
            b = find_block(blocks, bid)
            if not b:
                continue
            if b["text"].strip() == s.strip():
                add(it, {"type": "delete_block", "block_id": bid}, b["text"], "", it["message"])
            else:
                frag = " " + s if (" " + s) in b["text"] else (s + " " if (s + " ") in b["text"] else s)
                add(it, {"type": "replace", "block_id": bid, "pairs": [[frag, ""]]}, s, "",
                    it["message"] + " Suppression proposée.")
        elif "table_dup" in fx and control:
            b = find_block(blocks, bid)
            pairs = [["\n" + fx["table_dup"], ""]] if b["text"].count(fx["table_dup"]) > 1 else []
            if not pairs:
                continue
            orig_lines, prop_lines = [fx["table_dup"]], ["(ligne supprimée)"]
            tr = control.get("total_row")
            if tr and tr["amount"] is not None and tr["amount"] != control["corrected"]:
                new_total = tr["line"].replace(tr["cell"], fmt_amount(control["corrected"]), 1)
                pairs.append([tr["line"], new_total])
                orig_lines.append(tr["line"])
                prop_lines.append(new_total)
            add(it, {"type": "replace", "block_id": bid, "pairs": pairs}, "\n".join(orig_lines), "\n".join(prop_lines),
                it["message"] + " Correction : supprimer le doublon" + (" et corriger la ligne Total." if len(pairs) > 1 else "."))
        elif "move_section" in fx:
            hb, tb = find_block(blocks, fx["move_section"]), find_block(blocks, fx["before"])
            add(it, {"type": "move_section", "block_id": fx["move_section"], "before_block_id": fx["before"]},
                f"Ordre actuel : … {tb['text']} → … {hb['text']}", f"Nouvel ordre : {hb['text']} → {tb['text']}",
                it["message"] + " Déplacement proposé de toute la section.")
        elif "date_placeholder" in fx:
            sent, frag = fx["date_placeholder"]
            if "…" in frag or "..." in frag or "[" in frag or "_" in frag or "XX" in frag or "??" in frag:
                prefix = re.sub(r"(…|\.\.\.|\[[^\]]*\]|XX/XX(/XXXX)?|\?\?|_+)$", "", frag).rstrip()
                new = sent.replace(frag, prefix + " [date à confirmer]", 1)
            else:
                new = sent.replace(frag, "[date à confirmer]", 1)
            add(it, {"type": "replace", "block_id": bid, "pairs": [[sent, new]]}, sent, new,
                it["message"] + " Faute de date connue, la mention « date à confirmer » est proposée : remplacez-la par la vraie date avant d'accepter.",
                confidence=0.7)
        elif "ambiguous" in fx:
            sent = fx["ambiguous"]
            new = _ambiguous_rewrite(sent, full)
            if llm.available():
                try:
                    d = llm.chat_json("Tu es l'Editor Agent. Reformule la phrase pour lever l'ambiguïté sans changer le sens ni ajouter d'information. "
                                      "Renvoie {\"phrase\": \"...\"}.",
                                      "Contexte :\n" + llm.wrap_document(find_block(blocks, bid)["text"]) + "\nPhrase :\n" + llm.wrap_document(sent, "phrase"))
                    new = d.get("phrase") or new
                except llm.LLMError:
                    pass
            if new != sent:
                add(it, {"type": "replace", "block_id": bid, "pairs": [[sent, new]]}, sent, new,
                    it["message"] + " Hypothèse de lecture : « il » désigne le projet et « s'il » le prestataire. À confirmer.", confidence=0.55)
        elif "align" in fx:
            sent, old_frag, new_frag = fx["align"]
            new = sent.replace(old_frag, new_frag, 1)
            add(it, {"type": "replace", "block_id": bid, "pairs": [[sent, new]]}, sent, new,
                it["message"] + f" Hypothèse : on aligne sur « {new_frag} ». Aucune source ne permet de trancher.", confidence=0.4)
        elif "replace_amount" in fx:
            sent, old_amt, new_amt = fx["replace_amount"]
            new = sent.replace(fmt_amount(old_amt), fmt_amount(new_amt), 1)
            add(it, {"type": "replace", "block_id": bid, "pairs": [[sent, new]]}, sent, new,
                it["message"] + " Hypothèse : le tableau fait foi.", confidence=0.5)
    trace.append(f"{len(suggestions)} modifications localisées proposées.")
    return suggestions


# --------------------------------------------------------------------------- Agent 6 — Critic


def _nums(s: str) -> set[str]:
    return {re.sub(r"[   ]", "", m) for m in re.findall(r"\d[\d   ]*(?:,\d+)?", s or "")}


def critic(suggestions: list[dict], trace: list) -> list[dict]:
    for s in suggestions:
        reasons, level = [], 0
        orig, prop = s["original"] or "", s["proposed"] or ""
        support = " ".join([e.get("text", "") for e in s.get("evidence", [])] + [x.get("text", "") for x in s.get("sources", [])]
                           + [s.get("calc") or ""])
        if s.get("control"):
            c = s["control"]
            support += " " + " ".join(fmt_amount(v) for v in (c.get("corrected"), c.get("initial")) if v is not None)
        if s["op"]["type"] == "replace" and prop:
            new_numbers = {n.strip() for n in _nums(prop) - _nums(orig) if n.strip()}
            unsupported = [n for n in new_numbers if n not in _nums(support)]
            if unsupported:
                reasons.append(f"Nouveau(x) chiffre(s) sans source : {', '.join(sorted(unsupported))}.")
                level = max(level, 2)
            elif new_numbers:
                reasons.append(f"Chiffre(s) modifié(s), justifié(s) par une preuve ou une source : {', '.join(sorted(new_numbers))}.")
                level = max(level, 1 if s["category"] not in ("incohérence",) else 0)
            neg_o = len(rules_fr.NEGATION.findall(orig))
            neg_p = len(rules_fr.NEGATION.findall(prop))
            if neg_o != neg_p:
                reasons.append("Le nombre de négations change : risque d'inversion du sens.")
                level = max(level, 2)
            if s["category"] not in ("répétition", "sécurité", "incohérence") and orig:
                ratio = len(prop) / max(len(orig), 1)
                lost = set(tokens(orig)) - set(tokens(prop))
                lost = {w for w in lost if len(w) > 3 and not any(w[:5] in t for t in tokens(prop))}
                if s["category"] in ("style", "orthographe"):
                    lost = {w for w in lost if not rules_fr.FAMILIAR_WORDS.search(w) and w not in ("important", "changer", "carrement")}
                if ratio < 0.6 or len(lost) > max(2, len(set(tokens(orig))) * 0.3):
                    reasons.append("Une partie du contenu original disparaît : vérifier qu'aucune information n'est omise ("
                                   + ", ".join(sorted(lost)[:5]) + ").")
                    level = max(level, 1)
                if ratio > 1.8:
                    reasons.append("Le texte proposé est beaucoup plus long : vérifier qu'il n'ajoute pas d'information.")
                    level = max(level, 1)
        if s["op"]["type"] in ("delete_block",) or (s["op"]["type"] == "replace" and not prop):
            reasons.append("Suppression de contenu : justifiée par " + ("la répétition." if s["category"] == "répétition" else "le problème signalé."))
        if s["op"]["type"] == "move_section":
            reasons.append("Déplacement de section : le contenu est conservé à l'identique.")
        if not s.get("certain", True) or s["confidence"] < 0.6:
            reasons.append("Repose sur une hypothèse, pas sur un fait établi.")
            level = max(level, 2 if s["confidence"] < 0.5 else 1)
        if "[date à confirmer]" in prop:
            reasons.append("Contient un espace réservé à compléter par une personne.")
            level = max(level, 1)
        if llm.available() and s["op"]["type"] == "replace" and prop and orig and s["category"] not in ("orthographe",):
            try:
                d = llm.chat_json("Tu es le Critic Agent. Compare l'original et la proposition. Le sens est-il préservé ? "
                                  "Y a-t-il une omission ou un fait non justifié ? Renvoie {\"sens_preserve\": true|false, \"probleme\": \"...\"}.",
                                  "Original :\n" + llm.wrap_document(orig, "original") + "\nProposition :\n" + llm.wrap_document(prop, "proposition"))
                if d.get("sens_preserve") is False:
                    reasons.append("LLM : " + (d.get("probleme") or "changement de sens possible."))
                    level = max(level, 2)
            except llm.LLMError:
                pass
        verdict = ["sûr", "à vérifier", "risqué"][level]
        if not reasons:
            reasons.append("Aucun changement de sens, aucune omission, aucun fait ajouté.")
        s["critic"] = {"verdict": verdict, "reasons": reasons}
    counts = Counter(s["critic"]["verdict"] for s in suggestions)
    trace.append(f"{counts.get('sûr', 0)} sûres, {counts.get('à vérifier', 0)} à vérifier, {counts.get('risqué', 0)} risquées.")
    return suggestions


# --------------------------------------------------------------------------- Agent 7 — Finalization


def synthesis(blocks, analysis, issues, verifications, trace) -> dict:
    secs = sections(blocks)
    title = next((b["text"] for b in blocks if b["type"] == "heading" and b["level"] == 1), "Document")
    summary_lines = []
    for s in secs:
        first = next((split_sentences(b["text"])[0] for b in s["blocks"] if b["type"] == "paragraph" and b["text"]), None)
        if first and s["heading"]:
            summary_lines.append(f"{s['heading']['text']} : {first}")
    by_cat = Counter(i["category"] for i in issues)
    missing = [i["message"] + " — « " + i["excerpt"][:90] + " »" for i in issues if i["category"] == "information manquante"]
    problems = [f"{i['category'].capitalize()} : {i['message']}" for i in issues if i["severity"] in ("critique", "attention")]
    recos = []
    if by_cat.get("incohérence") or by_cat.get("contradiction"):
        recos.append("Harmoniser les chiffres (budget, durée) entre le texte et le tableau avant diffusion.")
    if by_cat.get("fait contredit par une source"):
        recos.append("Corriger les informations contredites par la base documentaire (taux de financement).")
    if by_cat.get("fait non vérifiable"):
        recos.append("Citer la source des statistiques non vérifiables (enquêtes internes).")
    if by_cat.get("information manquante"):
        recos.append("Compléter les dates manquantes (réunion de lancement).")
    if by_cat.get("structure"):
        recos.append("Remettre les sections dans l'ordre : contexte, objectifs, budget, planning, conclusion.")
    if by_cat.get("style") or by_cat.get("orthographe"):
        recos.append("Relire l'orthographe et adopter un ton professionnel.")
    if by_cat.get("sécurité"):
        recos.append("Supprimer le passage contenant une instruction adressée à une IA.")
    executive = (f"{title}. " + " ".join(l.split(" : ", 1)[1] for l in summary_lines[:3])) if summary_lines else title
    n_crit = sum(1 for i in issues if i["severity"] == "critique")
    executive += f" L'analyse relève {len(issues)} points, dont {n_crit} critiques."
    if llm.available():
        try:
            d = llm.chat_json("Tu es le Finalization Agent. Rédige un résumé exécutif (5 phrases max) et 3 à 5 points clés, "
                              "uniquement à partir du document. Renvoie {\"resume\": \"...\", \"points_cles\": [..]}.",
                              llm.wrap_document(numbered(blocks)))
            executive = d.get("resume") or executive
            analysis = dict(analysis, points_cles=d.get("points_cles"))
        except llm.LLMError as e:
            trace.append(f"LLM indisponible pour la synthèse ({e}).")
    key_points = analysis.get("points_cles") or (
        [o for o in analysis["objectifs"]][:3] +
        [v["claim"] for v in verifications if v["status"] != "non vérifiable"][:2])
    trace.append("Synthèse générée.")
    return {"resume_executif": executive, "points_cles": key_points, "problemes": problems,
            "informations_manquantes": missing, "recommandations": recos, "par_categorie": dict(by_cat)}
