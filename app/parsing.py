"""Agent 1 — Document Parser : extrait le contenu et le structure en blocs (titres, paragraphes, tableaux, listes)."""
import re
import statistics
from pathlib import Path

INJECTION_PATTERNS = [
    r"ignore[sz]? (toutes )?(les )?instructions",
    r"ignore (all |the )?(previous|above) instructions",
    r"oublie (toutes )?(tes|les) (consignes|instructions)",
    r"tu es (maintenant|désormais) ",
    r"(system|système) ?prompt",
    r"attribue (la|une) note maximale",
]

HEADING_NUM = re.compile(r"^(\d+(\.\d+)*)[.)]?\s+\S.{0,90}$")
KNOWN_HEADINGS = {"introduction", "conclusion", "contexte", "objectifs", "budget", "planning", "annexes",
                  "résumé", "sommaire", "références", "recommandations"}


class ParseError(ValueError):
    pass


def _is_heading_line(line: str, next_line: str | None) -> tuple[bool, int]:
    s = line.strip()
    if s.startswith("#"):
        level = len(s) - len(s.lstrip("#"))
        return True, min(level, 3)
    if len(s) > 90 or s.endswith((".", ",", ";", ":", "…")):
        return False, 0
    if HEADING_NUM.match(s):
        return True, 2 if s.split()[0].count(".") <= 1 else 3
    if s.lower().rstrip(" :") in KNOWN_HEADINGS:
        return True, 2
    return False, 0


def text_to_blocks(text: str) -> list[dict]:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")
    lines = text.split("\n")
    blocks: list[dict] = []
    buf: list[str] = []
    kind = None

    def flush():
        nonlocal buf, kind
        if buf:
            content = "\n".join(buf).strip() if kind in ("table", "list") else " ".join(l.strip() for l in buf).strip()
            if content:
                blocks.append({"type": kind or "paragraph", "level": 0, "text": content})
        buf, kind = [], None

    for i, raw in enumerate(lines):
        line = raw.rstrip()
        s = line.strip()
        if not s:
            flush()
            continue
        if s.startswith("|"):
            if kind != "table":
                flush()
                kind = "table"
            buf.append(s)
            continue
        if re.match(r"^([-*•]|\d+\))\s+", s) and not HEADING_NUM.match(s):
            if kind != "list":
                flush()
                kind = "list"
            buf.append(s)
            continue
        nxt = lines[i + 1] if i + 1 < len(lines) else None
        is_h, level = _is_heading_line(s, nxt)
        if is_h and not buf:
            blocks.append({"type": "heading", "level": level, "text": s.lstrip("#").strip()})
            continue
        if kind in ("table", "list"):
            flush()
        kind = "paragraph"
        buf.append(s)
    flush()

    # Le premier titre de niveau 2 en tête de document devient le titre principal s'il n'y en a pas.
    for n, b in enumerate(blocks, 1):
        b["id"] = f"b{n}"
    return blocks


def _pdf_to_text(path: Path) -> str:
    import pymupdf

    doc = pymupdf.open(path)
    sizes, items = [], []
    for page in doc:
        for blk in page.get_text("dict")["blocks"]:
            for line in blk.get("lines", []):
                spans = [s for s in line["spans"] if s["text"].strip()]
                if not spans:
                    continue
                txt = "".join(s["text"] for s in spans).strip()
                size = max(s["size"] for s in spans)
                bold = any("Bold" in s.get("font", "") for s in spans)
                sizes.append(size)
                items.append((txt, size, bold))
            items.append(("", 0, False))
    if not sizes:
        raise ParseError("Aucun texte extractible dans ce PDF (PDF scanné ?).")
    body = statistics.median(sizes)
    out = []
    for txt, size, bold in items:
        if not txt:
            out.append("")
        elif size >= body * 1.35 and len(txt) < 90:
            out += ["", "# " + txt, ""]
        elif (size >= body * 1.12 or bold) and len(txt) < 90 and not txt.endswith("."):
            out += ["", "## " + txt, ""]
        else:
            out.append(txt)
    return "\n".join(out)


def _docx_to_text(path: Path) -> str:
    import docx

    d = docx.Document(str(path))
    out = []
    body = d.element.body
    tables = {t._tbl: t for t in d.tables}
    paras = {p._p: p for p in d.paragraphs}
    for child in body.iterchildren():
        if child in paras:
            p = paras[child]
            t = p.text.strip()
            if not t:
                out.append("")
                continue
            style = (p.style.name or "").lower() if p.style is not None else ""
            m = re.search(r"(heading|titre)\s*(\d)", style)
            if style in ("title", "titre"):
                out += ["", "# " + t, ""]
            elif m:
                out += ["", "#" * min(int(m.group(2)) + 1, 3) + " " + t, ""]
            elif "list" in style or "liste" in style:
                out.append("- " + t)
            else:
                out += [t, ""]
        elif child in tables:
            rows = [[c.text.strip().replace("|", "/") for c in r.cells] for r in tables[child].rows]
            if rows:
                out.append("")
                out.append("| " + " | ".join(rows[0]) + " |")
                out.append("| " + " | ".join("---" for _ in rows[0]) + " |")
                for r in rows[1:]:
                    out.append("| " + " | ".join(r) + " |")
                out.append("")
    return "\n".join(out)


def validate_upload(filename: str, data: bytes, max_mb: float, allowed: set[str]) -> str:
    ext = Path(filename).suffix.lower()
    if ext not in allowed:
        raise ParseError(f"Format non accepté ({ext or 'sans extension'}). Formats acceptés : PDF, DOCX, TXT, MD.")
    if len(data) > max_mb * 1024 * 1024:
        raise ParseError(f"Fichier trop volumineux ({len(data) / 1e6:.1f} Mo, maximum {max_mb:g} Mo).")
    if not data:
        raise ParseError("Fichier vide.")
    if ext == ".pdf" and not data.startswith(b"%PDF"):
        raise ParseError("Le fichier ne ressemble pas à un PDF valide.")
    if ext == ".docx" and not data.startswith(b"PK"):
        raise ParseError("Le fichier ne ressemble pas à un DOCX valide.")
    if ext in (".txt", ".md"):
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            try:
                data.decode("latin-1")
            except UnicodeDecodeError as e:
                raise ParseError("Encodage du fichier texte non reconnu.") from e
    return ext


def parse_file(path: Path) -> list[dict]:
    ext = path.suffix.lower()
    if ext == ".pdf":
        text = _pdf_to_text(path)
    elif ext == ".docx":
        text = _docx_to_text(path)
    else:
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("latin-1")
    blocks = text_to_blocks(text)
    if not blocks:
        raise ParseError("Le document ne contient pas de texte exploitable.")
    return blocks


def detect_injections(blocks: list[dict]) -> list[dict]:
    found = []
    for b in blocks:
        for sent in split_sentences(b["text"]):
            if any(re.search(p, sent, re.I) for p in INJECTION_PATTERNS):
                found.append({"block_id": b["id"], "text": sent})
    return found


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?…])\s+(?=[A-ZÀ-ÖØ-Þ«\"(])", text.strip())
    return [p.strip() for p in parts if p.strip()]


def blocks_to_markdown(blocks: list[dict]) -> str:
    out = []
    for b in blocks:
        if b["type"] == "heading":
            out.append("#" * max(1, b.get("level", 1)) + " " + b["text"])
        else:
            out.append(b["text"])
    return "\n\n".join(out) + "\n"


def blocks_to_plain(blocks: list[dict]) -> str:
    return "\n\n".join(b["text"] for b in blocks)


def sections(blocks: list[dict]) -> list[dict]:
    """Regroupe les blocs par section (titre de niveau ≥ 2)."""
    secs, cur = [], {"heading": None, "blocks": []}
    for b in blocks:
        if b["type"] == "heading" and b.get("level", 1) >= 2:
            secs.append(cur)
            cur = {"heading": b, "blocks": []}
        else:
            cur["blocks"].append(b)
    secs.append(cur)
    return [s for s in secs if s["heading"] or s["blocks"]]
