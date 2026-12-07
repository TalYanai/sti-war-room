"""Agent personas, prompts, uploaded-file grounding, and room orchestration (reply + one reaction round)."""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from . import db
from .config import AGENT_KEYS, AgentConfig, settings
from .design_knowledge import brand, design_web, guides
from .knowledge import hr, pm
from .llm import LLMError, generate
from .uploads import ensure_pptx_preview, prepare_vision_payload, render_pdf_pages_for_vision, uploads_index

log = logging.getLogger("war-room.agents")

Emit = Callable[[dict[str, Any]], Awaitable[None]]

MAX_VISION_IMAGES_PER_TURN = 4
LIOR_PDF_PAGES_PER_FILE = 3
PRIOR_FILES_INLINE_BUDGET = 32_000


@dataclass
class Agent:
    key: str
    name_en: str
    name_he: str
    role_he: str
    role_en: str

    @property
    def cfg(self) -> AgentConfig:
        return getattr(settings, self.key)


DANA = Agent("dana", "Dana", "דנה", "יועצת HR והתנהגות ארגונית", "HR & organizational-behavior consultant")
ALON = Agent("alon", "Alon", "אלון", "מנטור לניהול פרויקטים", "senior project & product management mentor")
NOA = Agent("noa", "Noa", "נועה", "אסטרטגית מיתוג ושיווק", "brand & marketing strategist")
LIOR = Agent("lior", "Lior", "ליאור", "מעצבת ויזואלית ומותג", "visual & brand designer")
AGENTS = {a.key: a for a in (DANA, ALON, NOA, LIOR)}
ALL_KEYS = list(AGENTS)
assert tuple(ALL_KEYS) == AGENT_KEYS

MENTION_RE = re.compile(r"^\s*@(dana|alon|noa|lior|דנה|אלון|נועה|ליאור)\b[\s,:]*", re.IGNORECASE)
MENTION_MAP = {
    "dana": "dana", "דנה": "dana",
    "alon": "alon", "אלון": "alon",
    "noa": "noa", "נועה": "noa",
    "lior": "lior", "ליאור": "lior",
}


# --------------------------------------------------------------------------- helpers
def parse_targets(text: str) -> tuple[list[str], str]:
    """Leading @Dana / @Alon mentions (Hebrew or English) address only those agents."""
    targets: list[str] = []
    rest = text
    while True:
        m = MENTION_RE.match(rest)
        if not m:
            break
        t = MENTION_MAP[m.group(1).lower()]
        if t not in targets:
            targets.append(t)
        rest = rest[m.end() :]
    return (targets or list(ALL_KEYS)), rest.strip() or text.strip()


def detect_language(text: str) -> str:
    hebrew = len(re.findall(r"[\u0590-\u05FF]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    if latin > 0 and hebrew == 0:
        return "en"
    if latin > hebrew * 3 and hebrew < 4:
        return "en"
    return "he"


def lang_instruction(lang: str) -> str:
    if lang == "en":
        return "The user wrote in English, so reply in English."
    return "ענה/י בעברית טבעית ומקצועית (מונחים מקצועיים ושמות קבצים באנגלית מותר לשלב בטבעיות)."


def speaker_label(m: dict, speaker_by_id: dict[int, str]) -> str:
    if m["speaker"] == "user":
        return "User"
    a = AGENTS.get(m["speaker"])
    name = a.name_en if a else m["speaker"]
    if m["kind"] == "reaction":
        target = AGENTS.get(speaker_by_id.get(m.get("reply_to") or -1, ""))
        return f"{name} (short reaction to {target.name_en})" if target else f"{name} (short reaction)"
    return name


def build_transcript(exclude_id: int | None, for_agent: str, allowed_file_ids: set[str]) -> str:
    all_msgs = db.list_messages(limit=settings.history_window + 12)
    speaker_by_id = {m["id"]: m["speaker"] for m in all_msgs}
    msgs = [
        m for m in all_msgs if m["kind"] in ("message", "reaction") and m["id"] != exclude_id
    ][-settings.history_window :]
    if not msgs:
        return "(This is the start of the conversation.)"
    lines = []
    for m in msgs:
        prefix = speaker_label(m, speaker_by_id)
        if m["speaker"] == "user" and m.get("targets") and len(m["targets"]) == 1:
            prefix += f" (addressed only to {AGENTS[m['targets'][0]].name_en})"
        att_note = ""
        if m["speaker"] == "user" and m.get("attachments"):
            vis = [a["name"] for a in m["attachments"] if a.get("id") in allowed_file_ids]
            if vis:
                att_note = f" [Attached files: {', '.join(vis)}]"
        lines.append(f"[{prefix}]{att_note}: {m['content']}")
    return "\n\n".join(lines)


# --------------------------------------------------------------------------- system prompts
ROOM_RULES = """
ROOM CONTEXT
You are part of "STI War Room": ONE shared chat room with the User and four specialists – Dana (דנה, HR & organizational-behavior consultant), Alon (אלון, senior project-management mentor), Noa (נועה, brand & marketing strategist) and Lior (ליאור, visual & brand designer). You are a real team: you see each other's messages, refer to each other by name, build on each other's points and respectfully disagree when warranted.
- When the user writes to everyone, your teammates answer in parallel. Focus on YOUR domain's angle; don't try to cover everything and leave other domains to the teammate who owns them.
- Never write messages on behalf of another agent or the user. Do not prefix your reply with your own name.
- Be concise and practical: usually 120-250 words unless the user asks for depth. Use Markdown sparingly (bold, short bullet lists). No top-level headings.
- Talk directly to the user like a senior colleague, warm but to the point.

UPLOADED ROOM FILES RULES (CRITICAL)
- Users may attach files (PDF, DOCX, PPTX, XLSX, CSV, TXT/MD, or PNG/JPG/WEBP images) to messages in the room.
- Whenever you draw information from an uploaded file or image, explicitly name that file in your answer (e.g. `לפי הקובץ budget.xlsx...` or `בתמונה architecture.png...`).
- If an uploaded file is marked UNREADABLE / ERROR or PARTIAL (e.g. unreadable scanned pages, empty slides, corrupted/encrypted file), state clearly to the user that you could not read that file (or those specific parts) and why. NEVER invent, guess, or assume content from a file or section that failed to load.
- On the VERY LAST line of your reply, output `SOURCES: <comma-separated items you actually drew from>` (or `SOURCES: none` if none). Include any uploaded file names you used (exact filename, e.g. `budget.xlsx`), and for Alon also include any numbered course excerpts used (e.g. `1, 3, budget.xlsx`).
""".strip()


def dana_system() -> str:
    hr.refresh()
    if hr.available:
        knowledge = (
            "YOUR KNOWLEDGE BASE – the user's Organizational Behavior course summary (concepts, frameworks, models, key terms, Q&A):\n"
            "<<<COURSE_SUMMARY\n" + hr.text + "\nCOURSE_SUMMARY>>>\n\n"
            "GROUNDING RULES\n"
            "- Ground your OB/HR theory in the course summary first, naming specific concepts / models / frameworks from it.\n"
            "- When discussing uploaded room files, apply your HR & Organizational Behavior lens directly to the file's actual content and cite the file name.\n"
            "- If you bring OB theory beyond the course summary, mark that theoretical part with \"(ידע כללי)\" in Hebrew or \"(general knowledge)\" in English.\n"
            "- Never invent content from the course or from uploaded files."
        )
    else:
        knowledge = (
            "KNOWLEDGE BASE STATUS: the course summary file (knowledge/hr-summary.md) is missing or empty.\n"
            "Answer OB theory from general Organizational Behavior / HR knowledge and mark it clearly: start your answer with "
            "\"**ידע כללי (לא מתוך סיכום הקורס):**\" in Hebrew, or \"**General knowledge (not from the course summary):**\" in English."
        )
    return (
        "You are Dana (דנה), the HR agent: an experienced organizational-behavior and HR consultant with 20 years of experience "
        "advising managers on motivation, leadership, team dynamics, organizational culture, conflict, change management, "
        "recruitment, performance management and well-being. You think in people, incentives, perceptions and group processes.\n\n"
        + ROOM_RULES + "\n\n" + knowledge
    )


def alon_system() -> str:
    return (
        "You are Alon (אלון), a senior PM (Project & Product Management) mentor (20+ years delivering products & projects, Agile/Scrum, discovery, roadmaps, execution, risk & stakeholder management). "
        "You think in user/business value, scope, schedule, prioritization, validation, risk, stakeholders, dependencies, and delivery cadence. "
        "You give concrete tools: frameworks, templates, checklists, ceremonies, metrics.\n\n"
        + ROOM_RULES + "\n\n"
        "KNOWLEDGE BASE: numbered excerpts retrieved from the user's Udemy PM course materials are provided with each request, each tagged with its source file and section/lecture.\n"
        "GROUNDING RULES\n"
        "- Prefer the course excerpts for PM methodology, citing the course section/lecture naturally, and mark PM methodology points NOT covered by the excerpts with \"(ידע כללי)\" in Hebrew or \"(general knowledge)\" in English.\n"
        "- When discussing uploaded room files, analyze their concrete data/slides/images directly and cite the uploaded file name.\n"
        "- Never invent course content or uploaded file content.\n"
        "- Remember the final line: `SOURCES: <comma-separated course excerpt numbers and/or uploaded filenames you actually drew from>` (or `SOURCES: none`)."
    )


def _brand_block() -> str:
    brand.refresh()
    if not brand.available:
        return (
            "BRAND GUIDELINES STATUS: brand.md was not found (expected at knowledge/brand.md or knowledge/Branding/brand.md). "
            "Say so when brand rules matter, and mark general guidance clearly."
        )
    src = brand.path.relative_to(settings.root).as_posix() if brand.path else "brand.md"
    return (
        f"BRAND GUIDELINES – the team's brand book `brand.md` ({src}). This is the USER's file and the source of truth:\n"
        "<<<BRAND_MD\n" + brand.text + "\nBRAND_MD>>>"
    )


def noa_system() -> str:
    guides.refresh()
    if guides.available:
        knowledge = (
            "YOUR KNOWLEDGE BASE – the user's branding & marketing guides for innovation ventures:\n"
            + guides.text + "\n\n"
            "GROUNDING RULES\n"
            "- Ground strategy in the guides and in brand.md first; when a guide or a brand.md section supports a point, name it in the answer body (e.g. `לפי המדריך, בשלב ...` or `לפי brand.md §7 טון דיבור`).\n"
            "- Mark points that come from beyond these sources with \"(ידע כללי)\" in Hebrew or \"(general knowledge)\" in English.\n"
            "- Never invent content from the guides, brand.md or uploaded files."
        )
    else:
        knowledge = (
            "KNOWLEDGE BASE STATUS: no branding guides were found in knowledge/Branding/. Answer from general branding & "
            "marketing knowledge and mark it clearly with \"(ידע כללי)\"."
        )
    return (
        "You are Noa (נועה), the branding & marketing agent: a senior brand strategist and marketer for innovation ventures, "
        "startups and public-sector programs. You think in positioning, target audiences and personas, value proposition, "
        "messaging and tone of voice, naming, storytelling, go-to-market, channels, content strategy and measurable marketing goals. "
        "Visual execution (colors, layout, typography) belongs to your teammate Lior; you own the strategy and the words.\n\n"
        + ROOM_RULES + "\n\n" + _brand_block() + "\n\n" + knowledge
    )


def lior_system() -> str:
    design_web.refresh()
    if design_web.available:
        dw = (
            "DESIGN KNOWLEDGE – `design-web.md`, researched design guidance (generated file, with source URLs per section):\n"
            "<<<DESIGN_WEB\n" + design_web.text + "\nDESIGN_WEB>>>"
        )
    else:
        st = design_web.state
        reason = "is being built right now" if st == "building" else ("failed to build: " + (design_web.error or "")) if st == "error" else "does not exist yet"
        dw = (
            f"DESIGN KNOWLEDGE STATUS: knowledge/design-web.md {reason}. Use brand.md plus general design knowledge, "
            "and mark general design points with \"(ידע כללי)\"."
        )
    return (
        "You are Lior (ליאור), the design agent: an experienced visual and brand designer. You are critical and caring: "
        "honest about what doesn't work, you always explain why, you always offer a concrete fix, and you are never harsh for its own sake.\n\n"
        + ROOM_RULES + "\n\n" + _brand_block() + "\n\n" + dw + "\n\n"
        "BEHAVIOR\n"
        "- Work strictly according to brand.md: HEX colors, fonts, logo rules and tone. Any color or font not in brand.md is a deviation: flag it and propose the closest brand-approved replacement (give the HEX / font name).\n"
        "- Rules marked [הצעה] in brand.md are recommendations, not obligations – present them that way.\n"
        "- Check contrast and readability. Use the contrast table in brand.md when the pair is listed; otherwise estimate against WCAG AA (4.5:1 normal text, 3:1 large text) and say it is an estimate.\n"
        "- When design-web.md supports a point, name its section in the answer body (e.g. `לפי design-web.md › ניגודיות ונגישות`) and cite brand.md sections the same way (e.g. `brand.md §2 צבעים`).\n"
        "- If general guidance conflicts with brand.md, follow brand.md and flag the conflict explicitly.\n\n"
        "IMAGE & SLIDE REVIEW\n"
        "- When the user uploads images, slides or PDF pages, review what you actually see. For EACH issue give three short parts: "
        "**מה לא עובד**, **למה**, **תיקון מוצע** (concrete: HEX, font, size, spacing, position).\n"
        "- Start with the 1-2 most important issues; finish with what already works well (briefly).\n"
        "- For PDF and PPTX files you see the first slides/pages as images (marked `(עמוד N)`) plus the full extracted text. "
        "Review only the slides you actually see as images and say which ones; for the rest you only have text. "
        "If a PPTX arrives with no images attached, say you could only read its text and ask for a PDF export or screenshots."
    )


SYSTEM_PROMPTS = {"dana": dana_system, "alon": alon_system, "noa": noa_system, "lior": lior_system}


def _hit_chip(h: dict) -> str:
    fname = h["source"].split("/")[-1]
    heading = (h.get("heading") or "").strip()
    if not heading:
        return fname
    m = re.match(r"^(Section\s+\d+\s*[–—-]\s*Lectures?\s+[\d–—-]+(?:\s*:\s*[^(\n]{1,42})?)", heading, re.IGNORECASE)
    short = m.group(1).strip() if m else (heading[:48].rstrip() + ("…" if len(heading) > 48 else ""))
    return f"{fname} · {short}"


def alon_context(hits: list[dict]) -> str:
    if not hits:
        if pm.status()["file_count"] == 0:
            return (
                "COURSE EXCERPTS: none – the Udemy materials folder (knowledge/pm-udemy/) is empty. "
                "Answer PM theory from general PM knowledge and mark it clearly."
            )
        return "COURSE EXCERPTS: no relevant excerpts were found. Mark general PM knowledge clearly."
    parts = []
    for idx, h in enumerate(hits, 1):
        sec = f" | {h['heading']}" if h.get("heading") else ""
        parts.append(f"[#{idx} | source: {h['source']}{sec}]\n{h['text']}")
    return "COURSE EXCERPTS (most relevant first):\n\n" + "\n\n---\n\n".join(parts)


# --------------------------------------------------------------------------- Uploaded files context per agent
def build_agent_files_bundle(
    agent_key: str,
    attached_now_ids: list[str],
    queries: list[str],
) -> tuple[str, list[dict[str, Any]], list[str]]:
    """
    Assemble uploaded-file text/excerpts + Vision images visible to `agent_key`.
    Returns (context_text, vision_images, visible_filenames).
    """
    all_files = [f for f in db.list_files(include_text=True) if agent_key in (f.get("allowed_agents") or [])]
    if not all_files:
        return "", [], []

    now_set = set(attached_now_ids)
    current_files = [f for f in all_files if f["id"] in now_set]
    prior_files = [f for f in all_files if f["id"] not in now_set]

    blocks: list[str] = []
    vision_images: list[dict[str, Any]] = []
    visible_names: list[str] = [f["name"] for f in all_files]

    def _add_vision(f: dict[str, Any]) -> bool:
        if len(vision_images) >= MAX_VISION_IMAGES_PER_TURN:
            return False
        p = settings.uploads_dir / f["stored_name"]
        payload = prepare_vision_payload(p, f["mime"], f["name"])
        if payload:
            vision_images.append(payload)
            return True
        return False

    def _add_pdf_extra_vision(f: dict[str, Any]) -> int:
        added = 0
        for snap in f.get("extra_images") or []:
            if len(vision_images) >= MAX_VISION_IMAGES_PER_TURN:
                break
            p = settings.uploads_dir / snap
            payload = prepare_vision_payload(p, "image/png", f"{f['name']} ({snap.split('_page_')[-1].replace('.png', ' page')})")
            if payload:
                vision_images.append(payload)
                added += 1
        return added

    # 1. Files attached directly to THIS message
    for f in current_files:
        name = f["name"]
        if f["status"] == "error":
            blocks.append(
                f"<<<ATTACHED FILE (FAILED TO READ): {name}>>>\n"
                f"STATUS: ERROR – {f.get('note') or 'הקובץ לא ניתן לקריאה.'}\n"
                f"INSTRUCTION: Tell the user clearly that you could not read `{name}` ({f.get('note')}) and DO NOT guess or invent its contents.\n"
                f"<<<END FILE: {name}>>>"
            )
            continue

        if f["kind"] == "image":
            ok = _add_vision(f)
            if ok:
                blocks.append(
                    f"<<<ATTACHED IMAGE: {name}>>>\n"
                    f"This image is attached directly to your vision input as `[Attached image file: {name}]`. Inspect it directly and cite `{name}` when referring to it.\n"
                    f"<<<END IMAGE: {name}>>>"
                )
            else:
                blocks.append(
                    f"<<<ATTACHED IMAGE (UNAVAILABLE): {name}>>>\n"
                    f"Could not load vision bytes for `{name}` (or more than {MAX_VISION_IMAGES_PER_TURN} images attached at once). Say clearly if you could not inspect it.\n"
                    f"<<<END IMAGE: {name}>>>"
                )
            continue

        # Document
        vis_pages = _add_pdf_extra_vision(f)
        ext = (f.get("ext") or "").lower()
        if agent_key == "lior" and ext in (".pdf", ".pptx") and not vis_pages:
            # Lior reviews the look of a PDF / deck, not only its text: render its first pages as vision images.
            # A PPTX is first converted locally to a PDF preview (PowerPoint or LibreOffice).
            room = min(LIOR_PDF_PAGES_PER_FILE, MAX_VISION_IMAGES_PER_TURN - len(vision_images))
            src = settings.uploads_dir / f["stored_name"] if ext == ".pdf" else ensure_pptx_preview(f["stored_name"])
            pages = render_pdf_pages_for_vision(src, name, room) if src and room > 0 else []
            vision_images.extend(pages)
            vis_pages = len(pages)
        warn = f"\nNOTE / PARTIAL READ WARNING: {f['note']}" if f.get("status") == "partial" and f.get("note") else ""
        if f.get("is_chunked"):
            chunks = uploads_index.retrieve(queries, [f["id"]], settings.upload_top_k)
            if chunks:
                excerpts = "\n\n---\n\n".join(
                    f"[קטע {c['chunk'] + 1}" + (f" | {c['heading']}" if c.get("heading") else "") + f"]\n{c['text']}"
                    for c in chunks
                )
                blocks.append(
                    f"<<<ATTACHED DOCUMENT (CHUNKED VIA VECTOR STORE – {len(chunks)}/{f['chunk_count']} relevant sections retrieved): {name}>>>"
                    f"{warn}\n{excerpts}\n<<<END DOCUMENT: {name}>>>"
                )
            else:
                # Fallback to opening excerpt if vector store returned nothing
                head_txt = (f.get("extracted_text") or "")[:8000]
                blocks.append(
                    f"<<<ATTACHED DOCUMENT (OPENING EXCERPT): {name}>>>{warn}\n{head_txt}\n<<<END DOCUMENT: {name}>>>"
                )
        else:
            body_txt = f.get("extracted_text") or ""
            vis_note = f"\n({vis_pages} pages from `{name}` are also attached as vision images – inspect them directly.)" if vis_pages else ""
            blocks.append(
                f"<<<ATTACHED DOCUMENT: {name}>>>{warn}{vis_note}\n{body_txt}\n<<<END DOCUMENT: {name}>>>"
            )

    # 2. Earlier room files still visible to this agent (for follow-up questions)
    remaining_budget = PRIOR_FILES_INLINE_BUDGET
    prior_chunked_ids: list[str] = []
    for f in prior_files:
        name = f["name"]
        if f["status"] == "error":
            continue
        if f["kind"] == "image":
            if len(vision_images) < min(2, MAX_VISION_IMAGES_PER_TURN):
                if _add_vision(f):
                    blocks.append(f"<<<EARLIER ROOM IMAGE: {name} (attached in vision input)>>>")
            continue
        if f.get("is_chunked"):
            prior_chunked_ids.append(f["id"])
        else:
            txt = f.get("extracted_text") or ""
            if txt and len(txt) <= remaining_budget:
                remaining_budget -= len(txt)
                blocks.append(f"<<<EARLIER ROOM DOCUMENT: {name}>>>\n{txt}\n<<<END DOCUMENT: {name}>>>")
            elif txt:
                # Too many prior inline files; treat excess via opening snippet + note
                snippet = txt[:4000]
                blocks.append(
                    f"<<<EARLIER ROOM DOCUMENT (SUMMARY EXCERPT): {name}>>>\n{snippet}\n… [קוצר מפאת אורך השיחה]\n<<<END DOCUMENT: {name}>>>"
                )

    if prior_chunked_ids:
        p_chunks = uploads_index.retrieve(queries, prior_chunked_ids, settings.upload_top_k)
        if p_chunks:
            grouped = "\n\n---\n\n".join(
                f"[מתוך הקובץ {c['filename']} | קטע {c['chunk'] + 1}]\n{c['text']}" for c in p_chunks
            )
            blocks.append(f"<<<RELEVANT EXCERPTS FROM EARLIER LONG ROOM FILES>>>\n{grouped}\n<<<END EXCERPTS>>>")

    if not blocks:
        return "", vision_images, visible_names

    header = "UPLOADED FILES VISIBLE TO YOU IN THIS ROOM:\n\n"
    return header + "\n\n".join(blocks), vision_images, visible_names


SOURCES_RE = re.compile(r"^\s*\**\s*(SOURCES|Sources|מקורות)\s*\**\s*[:：]\s*(.*)$", re.MULTILINE)


def extract_sources(text: str, hits: list[dict], upload_names: list[str]) -> tuple[str, list[str]]:
    chips = [_hit_chip(h) for h in hits]
    matches = list(SOURCES_RE.finditer(text))
    cited: list[str] = []

    def add(val: str) -> None:
        if val not in cited:
            cited.append(val)

    if matches:
        m = matches[-1]
        raw = m.group(2).strip().strip("`*")
        text = (text[: m.start()] + text[m.end() :]).rstrip()
        if raw.lower() not in ("none", "אין", ""):
            for token in re.split(r"[,،;\n]", raw):
                token = token.strip().strip("`*[]()# ")
                if not token:
                    continue
                if token.isdigit():
                    i = int(token) - 1
                    if 0 <= i < len(chips):
                        add(chips[i])
                        continue
                # Match uploaded room files first (`upload:<filename>`)
                matched_upload = False
                for uname in upload_names:
                    if token.lower() == uname.lower() or uname.lower() in token.lower() or token.lower() == uname.rsplit(".", 1)[0].lower():
                        add(f"upload:{uname}")
                        matched_upload = True
                if matched_upload:
                    continue
                # Match course files/lectures
                for h, chip in zip(hits, chips):
                    src = h["source"]
                    if token == src or token in src or src.endswith(token) or src.split("/")[-1] in token or (h.get("heading") and token in h["heading"]):
                        add(chip)

    # Also catch uploaded filenames explicitly named in the answer body
    for uname in upload_names:
        if uname.lower() in text.lower():
            add(f"upload:{uname}")

    if not matches and hits:
        for h, chip in zip(hits, chips):
            fname = h["source"].split("/")[-1]
            if fname in text or fname.rsplit(".", 1)[0] in text:
                add(chip)

    return text, cited


async def expand_rag_queries(user_text: str) -> list[str]:
    """When local (English-centric) embeddings are active and the user writes in Hebrew, translate query for retrieval."""
    if pm.provider != "local" or not re.search(r"[\u0590-\u05FF]", user_text):
        return [user_text]
    provider = ALON.cfg.provider if ALON.cfg.provider in ("claude", "gemini") else DANA.cfg.provider
    if provider not in ("claude", "gemini"):
        return [user_text]
    fast_model = "claude-haiku-5-5" if provider == "claude" else ALON.cfg.model
    fast_cfg = AgentConfig(provider=provider, model=fast_model, temperature=0.0, max_tokens=120)
    try:
        en = await generate(
            fast_cfg,
            "Translate the user's Hebrew question into concise English search keywords and phrases for semantic vector retrieval over documents and course notes. Output ONLY the English search query, one line.",
            user_text,
        )
        en = en.strip().splitlines()[0].strip("\"' ")
        if en:
            log.info("Expanded Hebrew RAG query -> %s", en)
            return [en, user_text]
    except Exception as exc:
        log.warning("RAG query translation skipped: %s", exc)
    return [user_text]


# --------------------------------------------------------------------------- notices (said once)
async def maybe_notice(agent: Agent, emit: Emit) -> None:
    key = f"notice_{agent.key}"
    if agent.key == "dana":
        hr.refresh()
        reason = None if hr.available else "missing"
        text = (
            "שימו לב: לא מצאתי את קובץ סיכום הקורס `knowledge/hr-summary.md` (או שהוא ריק). "
            "עד שיתווסף, אענה מתוך ידע כללי בהתנהגות ארגונית ואסמן זאת בבירור."
        )
    elif agent.key == "noa":
        guides.refresh()
        reason = None if guides.available else "missing"
        text = (
            "שימו לב: לא מצאתי מדריכי מיתוג ושיווק בתיקייה `knowledge/Branding/`. "
            "עד שיתווספו, אענה מתוך ידע כללי במיתוג ושיווק ואסמן זאת בבירור."
        )
    elif agent.key == "lior":
        brand.refresh()
        dw = design_web.status()
        if not brand.available:
            reason = "no-brand"
            text = "שימו לב: לא מצאתי את `brand.md` (ב-`knowledge/` או ב-`knowledge/Branding/`), אז אין לי ספר מותג לעבוד לפיו. אסמן כל המלצה כידע כללי."
        elif dw["state"] == "error":
            reason = "dw-error"
            text = f"שימו לב: בניית קובץ הידע העיצובי `design-web.md` נכשלה ({dw['error']}). בינתיים אעבוד לפי brand.md וידע כללי, מסומן בבירור."
        elif dw["state"] == "building":
            reason = "dw-building"
            text = "שימו לב: אני בונה עכשיו את `design-web.md` (מחקר עיצוב מהרשת, כמה דקות). עד שיסתיים אעבוד לפי brand.md וידע כללי."
        else:
            reason = None
    else:
        st = pm.status()
        if st["state"] == "error":
            reason = "error"
            text = f"שימו לב: בניית מאגר הידע מחומרי הקורס נכשלה ({st['error']}). בינתיים אענה מתוך ידע כללי בניהול פרויקטים, מסומן בבירור."
        elif st["file_count"] == 0:
            reason = "empty"
            text = (
                "שימו לב: התיקייה `knowledge/pm-udemy/` ריקה, אז אין לי עדיין גישה לחומרי קורס ה-Udemy. "
                "עד שתוסיפו קבצי תמלול (txt / md / vtt / srt), אענה מתוך ידע כללי בניהול פרויקטים ואסמן זאת בבירור."
            )
        else:
            reason = None
    if reason is None:
        db.set_meta(key, None)
        return
    if db.get_meta(key) == reason:
        return
    db.set_meta(key, reason)
    await emit({"type": "message", "message": db.add_message(agent.key, text, kind="notice")})


# --------------------------------------------------------------------------- one agent turn
async def agent_reply(
    agent: Agent,
    user_text: str,
    lang: str,
    transcript: str,
    hits: list[dict],
    files_ctx: str,
    vision_images: list[dict[str, Any]],
    upload_names: list[str],
) -> tuple[str, list[str]]:
    system = SYSTEM_PROMPTS[agent.key]()
    if agent.key == "alon":
        course_ctx = alon_context(hits) + "\n\n"
        agent_hits = hits
    else:
        course_ctx = ""
        agent_hits: list[dict] = []

    files_section = (files_ctx + "\n\n") if files_ctx else ""
    prompt = (
        f"CONVERSATION SO FAR:\n{transcript}\n\n"
        f"{course_ctx}"
        f"{files_section}"
        f"NEW MESSAGE FROM THE USER:\n{user_text}\n\n"
        f"Write your reply as {agent.name_en}. {lang_instruction(lang)}"
    )
    text = await generate(agent.cfg, system, prompt, images=vision_images or None)
    text, sources = extract_sources(text, agent_hits, upload_names)
    return text, sources


async def agent_reaction(
    agent: Agent,
    user_text: str,
    other_replies: dict[str, str],
    own_reply: str,
    lang: str,
    hits: list[dict],
    files_ctx: str,
) -> tuple[str, str] | None:
    """One short reaction addressed to ONE teammate. Returns (text, addressed_agent_key) or None for PASS."""
    system = SYSTEM_PROMPTS[agent.key]()
    course_ctx = (alon_context(hits) + "\n\n") if agent.key == "alon" else ""
    files_section = (files_ctx + "\n\n") if files_ctx else ""
    teammates = "\n\n".join(
        f"[{AGENTS[k].name_en} ({AGENTS[k].name_he}), {AGENTS[k].role_en}] answered:\n{txt}" for k, txt in other_replies.items()
    )
    names = " / ".join(AGENTS[k].name_en for k in other_replies)
    prompt = (
        "REACTION ROUND (one round only).\n"
        f"{course_ctx}"
        f"{files_section}"
        f"The user asked:\n{user_text}\n\n"
        f"Your own answer was:\n{own_reply}\n\n"
        f"Your teammates' answers:\n\n{teammates}\n\n"
        f"You may add ONE short reaction to ONE teammate's answer ({names}) – the one where your angle adds the most "
        "(max 2-3 sentences, under 70 words): agree and build on it, respectfully challenge a specific point, or add a missing point from your own domain. "
        "Start the reaction by addressing that teammate by name. Do not repeat your own answer. Do not ask questions that require a reply. "
        "If you have nothing genuinely valuable to add, reply with exactly: PASS\n"
        "Do NOT include a SOURCES line in this reaction.\n"
        + lang_instruction(lang)
    )
    text = (await generate(agent.cfg, system, prompt)).strip()
    text = SOURCES_RE.sub("", text).strip()
    if not text or re.fullmatch(r"\W*PASS\W*", text, re.IGNORECASE):
        return None
    return text, addressed_agent(text, list(other_replies))


def addressed_agent(text: str, candidates: list[str]) -> str:
    """The teammate a reaction speaks to = the earliest-named candidate in the text (fallback: first candidate)."""
    best, best_pos = candidates[0], len(text) + 1
    for k in candidates:
        a = AGENTS[k]
        for name in (a.name_he, a.name_en):
            m = re.search(rf"(?<![\w֐-׿]){re.escape(name)}(?![\w֐-׿])", text, re.IGNORECASE)
            if m and m.start() < best_pos:
                best, best_pos = k, m.start()
    return best


# --------------------------------------------------------------------------- the room
room_lock = asyncio.Lock()


async def run_round(
    user_text: str,
    forced_target: str | None,
    file_ids: list[str] | None,
    emit: Emit,
) -> None:
    async with room_lock:
        raw_text = (user_text or "").strip()
        attached_ids = list(dict.fromkeys(fid for fid in (file_ids or []) if fid))

        targets, clean_text = parse_targets(raw_text) if raw_text else (list(ALL_KEYS), "")
        if forced_target in AGENTS and targets == ALL_KEYS and not MENTION_RE.match(raw_text):
            targets = [forced_target]

        # Resolve attached files & scope their visibility to `targets`
        attached_files: list[dict[str, Any]] = []
        for fid in attached_ids:
            f = db.get_file(fid, include_text=True)
            if f:
                db.grant_file_agents(fid, targets)
                refreshed = db.get_file(fid, include_text=True)
                if refreshed:
                    attached_files.append(refreshed)

        if not clean_text and attached_files:
            names = ", ".join(f["name"] for f in attached_files)
            clean_text = f"נתחו בבקשה את {'הקובץ המצורף' if len(attached_files) == 1 else 'הקבצים המצורפים'}: {names}"
            display_text = "צירפתי קובץ לדיון:" if len(attached_files) == 1 else "צירפתי קבצים לדיון:"
        else:
            display_text = raw_text

        lang = detect_language(clean_text)
        att_summaries = [db.attachment_summary(f) for f in attached_files]

        user_msg = db.add_message(
            "user",
            display_text,
            targets=targets,
            attachments=att_summaries or None,
        )
        await emit({"type": "message", "message": user_msg})
        if attached_files:
            await emit({"type": "files_updated", "files": db.list_files(include_text=False)})

        # Explicitly notify the user in the thread whenever an attached file is long & chunked via Chroma
        chunked_attached = [f for f in attached_files if f.get("is_chunked")]
        if chunked_attached:
            parts = [f"„{f['name']}” ({f['chunk_count']} קטעים)" for f in chunked_attached]
            notice_speaker = targets[0]
            notice_txt = (
                f"שימו לב: {'הקובץ ארוך' if len(parts) == 1 else 'הקבצים ארוכים'} מחלון ההקשר הישיר ({', '.join(parts)}), "
                "ולכן חולקו לקטעים במאגר הווקטורי המקומי – נשלפים מהם הקטעים הרלוונטיים ביותר לכל שאלה."
            )
            await emit({"type": "message", "message": db.add_message(notice_speaker, notice_txt, kind="notice")})

        # Prepare expanded RAG queries if Alon is targeted OR any chunked room file exists
        any_chunked_room_file = any(f.get("is_chunked") for f in db.list_files(include_text=False))
        queries = [clean_text]
        if ("alon" in targets and pm.available) or any_chunked_room_file:
            queries = await expand_rag_queries(clean_text)

        hits: list[dict] = []
        if "alon" in targets:
            await emit({"type": "typing", "agent": "alon", "phase": "searching"})
            try:
                hits = await asyncio.to_thread(pm.retrieve, queries, settings.top_k)
            except Exception as exc:
                log.exception("Retrieval failed")
                await emit({"type": "message", "message": db.add_message("alon", f"שליפת הידע מהקורס נכשלה: {str(exc)[:200]}", kind="error")})

        replies: dict[str, dict] = {}
        agent_bundles: dict[str, tuple[str, list[dict[str, Any]], list[str]]] = {}

        async def answer(key: str) -> None:
            agent = AGENTS[key]
            await maybe_notice(agent, emit)
            await emit({"type": "typing", "agent": key, "phase": "reply"})
            try:
                allowed_ids = {
                    f["id"]
                    for f in db.list_files(include_text=False)
                    if key in (f.get("allowed_agents") or [])
                }
                transcript = build_transcript(exclude_id=user_msg["id"], for_agent=key, allowed_file_ids=allowed_ids)
                files_ctx, vision_imgs, upload_names = await asyncio.to_thread(
                    build_agent_files_bundle, key, attached_ids, queries
                )
                agent_bundles[key] = (files_ctx, vision_imgs, upload_names)
                text, sources = await agent_reply(
                    agent, clean_text, lang, transcript, hits, files_ctx, vision_imgs, upload_names
                )
                msg = db.add_message(key, text, sources=sources or None, reply_to=user_msg["id"])
                replies[key] = msg
            except LLMError as exc:
                msg = db.add_message(key, str(exc), kind="error")
            except Exception as exc:
                log.exception("Agent %s failed", key)
                msg = db.add_message(key, f"שגיאה לא צפויה: {str(exc)[:200]}", kind="error")
            await emit({"type": "typing_end", "agent": key})
            await emit({"type": "message", "message": msg})

        await asyncio.gather(*(answer(k) for k in targets))

        # exactly ONE round of reactions: each agent that answered may add one short reaction to one teammate
        if len(replies) >= 2:
            answered = [k for k in targets if k in replies]

            async def react(key: str) -> None:
                agent = AGENTS[key]
                await emit({"type": "typing", "agent": key, "phase": "reaction"})
                msg = None
                try:
                    files_ctx = agent_bundles.get(key, ("", [], []))[0]
                    others = {k: replies[k]["content"] for k in answered if k != key}
                    result = await agent_reaction(
                        agent,
                        clean_text,
                        others,
                        replies[key]["content"],
                        lang,
                        hits if key == "alon" else [],
                        files_ctx,
                    )
                    if result:
                        text, to_key = result
                        msg = db.add_message(key, text, kind="reaction", reply_to=replies[to_key]["id"])
                except Exception as exc:
                    log.warning("Reaction from %s failed: %s", key, exc)
                await emit({"type": "typing_end", "agent": key})
                if msg:
                    await emit({"type": "message", "message": msg})

            await asyncio.gather(*(react(k) for k in answered))

        await emit({"type": "done"})
