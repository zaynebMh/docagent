"""Export du document final : Markdown, DOCX, PDF."""
import io
import re
from pathlib import Path

from .agents import table_rows
from .parsing import blocks_to_markdown

FONT_DIRS = ["/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/dejavu", "/Library/Fonts", "C:/Windows/Fonts",
             str(Path(__file__).resolve().parent.parent / "static" / "fonts")]


def to_markdown(title: str, blocks: list[dict]) -> bytes:
    return blocks_to_markdown(blocks).encode("utf-8")


def _md_inline(s: str) -> str:
    return re.sub(r"\*\*(.+?)\*\*", r"\1", s)


def to_docx(title: str, blocks: list[dict]) -> bytes:
    import docx
    from docx.shared import Pt

    d = docx.Document()
    d.core_properties.title = title
    d.styles["Normal"].font.name = "Calibri"
    d.styles["Normal"].font.size = Pt(11)
    for b in blocks:
        if b["type"] == "heading":
            d.add_heading(_md_inline(b["text"]), level=min(max(b.get("level", 1) - 1, 0), 3) if b.get("level", 1) > 1 else 0)
        elif b["type"] == "table":
            rows = table_rows(b["text"])
            if not rows:
                continue
            ncol = max(len(r["cells"]) for r in rows)
            t = d.add_table(rows=len(rows), cols=ncol)
            t.style = "Light Grid Accent 1"
            for i, r in enumerate(rows):
                for j, c in enumerate(r["cells"]):
                    t.cell(i, j).text = _md_inline(c)
            d.add_paragraph()
        elif b["type"] == "list":
            for line in b["text"].split("\n"):
                d.add_paragraph(re.sub(r"^([-*•]|\d+\))\s+", "", line), style="List Bullet")
        else:
            d.add_paragraph(_md_inline(b["text"]))
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _font():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    for folder in FONT_DIRS:
        reg, bold = Path(folder) / "DejaVuSans.ttf", Path(folder) / "DejaVuSans-Bold.ttf"
        if reg.exists() and bold.exists():
            try:
                pdfmetrics.registerFont(TTFont("DocSans", str(reg)))
                pdfmetrics.registerFont(TTFont("DocSans-Bold", str(bold)))
                return "DocSans", "DocSans-Bold", True
            except Exception:
                pass
    return "Helvetica", "Helvetica-Bold", False


def to_pdf(title: str, blocks: list[dict]) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape

    reg, bold, unicode_ok = _font()

    def clean(s):
        s = escape(_md_inline(s))
        if not unicode_ok:
            s = s.replace("€", "EUR").replace("œ", "oe").replace("’", "'").replace("…", "...").replace("\u202f", " ")
        return s

    body = ParagraphStyle("body", fontName=reg, fontSize=11, leading=15.5, spaceAfter=8)
    h = {1: ParagraphStyle("h1", fontName=bold, fontSize=19, leading=24, spaceAfter=12, textColor=colors.HexColor("#141a3a")),
         2: ParagraphStyle("h2", fontName=bold, fontSize=14, leading=18, spaceBefore=10, spaceAfter=6, textColor=colors.HexColor("#4c33b8")),
         3: ParagraphStyle("h3", fontName=bold, fontSize=12, leading=16, spaceBefore=6, spaceAfter=4)}
    story = []
    for b in blocks:
        if b["type"] == "heading":
            story.append(Paragraph(clean(b["text"]), h.get(b.get("level", 1), h[3])))
        elif b["type"] == "table":
            rows = table_rows(b["text"])
            if not rows:
                continue
            data = [[Paragraph(clean(c), body) for c in r["cells"]] for r in rows]
            t = Table(data, repeatRows=1, hAlign="LEFT")
            t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#c9c6e6")),
                                   ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eeeafd")),
                                   ("VALIGN", (0, 0), (-1, -1), "TOP")]))
            story += [t, Spacer(1, 8)]
        elif b["type"] == "list":
            for line in b["text"].split("\n"):
                story.append(Paragraph("• " + clean(re.sub(r"^([-*•]|\d+\))\s+", "", line)), body))
        else:
            story.append(Paragraph(clean(b["text"]), body))
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=2.2 * cm, rightMargin=2.2 * cm, topMargin=2 * cm, bottomMargin=2 * cm,
                            title=title, author="DocAgent")
    doc.build(story)
    return buf.getvalue()
