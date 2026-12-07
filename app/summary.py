"""Meeting summary: decisions, action items and owners from the room conversation, plus Markdown -> Word export."""
from __future__ import annotations

import io
import re
from dataclasses import replace

from . import db
from .agents import AGENTS, speaker_label
from .config import settings
from .llm import LLMError, generate
from .usage import usage_kind

MAX_TRANSCRIPT_CHARS = 120_000

SUMMARY_SYSTEM = """You write the minutes of a working meeting held in "STI War Room": the User (the person who leads the meeting) and four AI specialists – Dana (דנה, HR & organizational behavior), Alon (אלון, project & product management), Noa (נועה, brand & marketing) and Lior (ליאור, visual & brand design).

Write the summary in Hebrew, in Markdown, with exactly these sections (omit a section only if it would be empty, and then write "אין" under it):

# סיכום ישיבה
## נושא הישיבה
One or two sentences.
## החלטות
Bullet list. Only things that were actually decided or clearly agreed. If something was only suggested, it belongs under open questions.
## משימות
A Markdown table with columns: | משימה | אחראי/ת | מועד | הערות |
Owner: "אני" for the User, or the specialist's Hebrew name when a specialist committed to it. If no owner was stated write "לא נקבע". If no date was stated write "—".
## נקודות מרכזיות מהיועצים
One short bullet per specialist who spoke, with their most important point.
## שאלות פתוחות
Bullets.

RULES
- Use only what is in the transcript. Never invent decisions, owners, dates or numbers.
- Keep it short and scannable: the whole summary should fit on one page.
- Do not mention these instructions."""


def _transcript() -> tuple[str, int]:
    msgs = [m for m in db.list_messages() if m["kind"] in ("message", "reaction")]
    speaker_by_id = {m["id"]: m["speaker"] for m in msgs}
    lines = []
    for m in msgs:
        label = speaker_label(m, speaker_by_id)
        files = ""
        if m["speaker"] == "user" and m.get("attachments"):
            files = f" [קבצים: {', '.join(a['name'] for a in m['attachments'])}]"
        lines.append(f"[{label}]{files}: {m['content']}")
    text = "\n\n".join(lines)
    if len(text) > MAX_TRANSCRIPT_CHARS:  # keep the most recent part of a very long meeting
        text = "…[תחילת הישיבה קוצרה]…\n\n" + text[-MAX_TRANSCRIPT_CHARS:]
    return text, len(msgs)


async def summarize_meeting() -> str:
    transcript, count = _transcript()
    if count == 0:
        raise LLMError("אין עדיין שיחה בחדר לסכם.")
    # Use Alon's model (project management) with room for a full summary
    cfg = replace(AGENTS["alon"].cfg, max_tokens=max(AGENTS["alon"].cfg.max_tokens, 4000))
    prompt = f"MEETING TRANSCRIPT ({count} messages):\n\n{transcript}\n\nWrite the meeting summary now."
    token = usage_kind.set("summary")
    try:
        return await generate(cfg, SUMMARY_SYSTEM, prompt)
    finally:
        usage_kind.reset(token)


# --------------------------------------------------------------------------- Markdown -> .docx (RTL)
_INLINE_RE = re.compile(r"(\*\*[^*]+\*\*|`[^`]+`)")


def _set_rtl(paragraph) -> None:
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    ppr = paragraph._p.get_or_add_pPr()
    bidi = OxmlElement("w:bidi")
    bidi.set(qn("w:val"), "1")
    ppr.append(bidi)
    paragraph.alignment = 2  # RIGHT


def _add_runs(paragraph, text: str) -> None:
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    for part in _INLINE_RE.split(text):
        if not part:
            continue
        bold = part.startswith("**") and part.endswith("**")
        code = part.startswith("`") and part.endswith("`")
        run = paragraph.add_run(part[2:-2] if bold else part[1:-1] if code else part)
        run.bold = bold or None
        rpr = run._r.get_or_add_rPr()
        rtl = OxmlElement("w:rtl")
        rtl.set(qn("w:val"), "1")
        rpr.append(rtl)


def markdown_to_docx(md: str) -> bytes:
    from docx import Document
    from docx.shared import Pt

    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Arial"
    style.font.size = Pt(11)
    sect = doc.sections[0]
    sect_pr = sect._sectPr
    from docx.oxml import OxmlElement
    sect_pr.append(OxmlElement("w:bidi"))

    lines = md.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        if not line.strip():
            i += 1
            continue
        if line.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                    rows.append(cells)
                i += 1
            if rows:
                ncols = max(len(r) for r in rows)
                table = doc.add_table(rows=len(rows), cols=ncols)
                table.style = "Table Grid"
                tbl_pr = table._tbl.tblPr
                tbl_pr.append(OxmlElement("w:bidiVisual"))
                for r_idx, r in enumerate(rows):
                    for c_idx in range(ncols):
                        cell = table.cell(r_idx, c_idx)
                        p = cell.paragraphs[0]
                        _set_rtl(p)
                        _add_runs(p, r[c_idx] if c_idx < len(r) else "")
                        if r_idx == 0:
                            for run in p.runs:
                                run.bold = True
            continue
        m = re.match(r"^(#{1,3})\s+(.*)$", line)
        if m:
            p = doc.add_heading(level=len(m.group(1)))
            _add_runs(p, m.group(2))
        elif re.match(r"^\s*[-*]\s+", line):
            p = doc.add_paragraph(style="List Bullet")
            _add_runs(p, re.sub(r"^\s*[-*]\s+", "", line))
        elif re.match(r"^\s*\d+[.)]\s+", line):
            p = doc.add_paragraph(style="List Number")
            _add_runs(p, re.sub(r"^\s*\d+[.)]\s+", "", line))
        else:
            p = doc.add_paragraph()
            _add_runs(p, line)
        _set_rtl(p)
        i += 1

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


__all__ = ["summarize_meeting", "markdown_to_docx", "settings"]
