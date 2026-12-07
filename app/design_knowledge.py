"""Knowledge for Noa (branding & marketing) and Lior (visual design).

- brand.md is the USER's file: it is only ever read here, never written, moved or copied.
- design-web.md is GENERATED: Lior's researched design guidance (Hebrew), built with Claude web search
  on first run and rebuilt when the user presses "רענון ידע".
"""
from __future__ import annotations

import datetime as dt
import logging
import os
import re
import threading
from pathlib import Path

from .config import settings
from .knowledge import read_text

log = logging.getLogger("war-room.design")

TEXT_EXT = {".md", ".markdown", ".txt"}


# --------------------------------------------------------------------------- brand.md (read-only)
class BrandFile:
    """Resolves the user's brand.md. The spec names knowledge/brand.md; the file may also live in a subfolder."""

    def __init__(self) -> None:
        root = settings.knowledge_dir
        self.candidates = [
            root / "brand.md",
            root / "Branding" / "brand.md",
            root / "Design" / "brand.md",
            root / "Desgin" / "brand.md",
        ]
        self.path: Path | None = None
        self.text = ""
        self._mtime: float | None = None
        self.duplicates: list[str] = []

    def refresh(self) -> None:
        existing = [p for p in self.candidates if p.exists() and p.stat().st_size > 0]
        self.duplicates = [p.relative_to(settings.root).as_posix() for p in existing]
        if not existing:
            self.path, self.text, self._mtime = None, "", None
            return
        chosen = max(existing, key=lambda p: p.stat().st_mtime)  # newest copy wins
        mtime = chosen.stat().st_mtime
        if chosen != self.path or mtime != self._mtime:
            self.path, self._mtime = chosen, mtime
            self.text = read_text(chosen).strip()
            log.info("brand.md loaded from %s (%s chars)", chosen.relative_to(settings.root), len(self.text))

    @property
    def available(self) -> bool:
        return bool(self.text)

    def status(self) -> dict:
        self.refresh()
        return {
            "available": self.available,
            "file": self.path.relative_to(settings.root).as_posix() if self.path else None,
            "chars": len(self.text),
            "copies": self.duplicates,
        }


# --------------------------------------------------------------------------- Noa: branding & marketing guides
class BrandingGuides:
    """All text files in knowledge/Branding/ except brand.md (which is loaded separately)."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.files: list[str] = []
        self.text = ""
        self._sig: tuple | None = None

    def refresh(self) -> None:
        paths: list[Path] = []
        if self.folder.is_dir():
            for p in sorted(self.folder.rglob("*")):
                if not p.is_file() or p.suffix.lower() not in TEXT_EXT or p.name.lower() == "brand.md":
                    continue
                if any(part.startswith((".", "_")) for part in p.relative_to(self.folder).parts):
                    continue
                if p.stat().st_size > 0:
                    paths.append(p)
        sig = tuple((p.as_posix(), p.stat().st_mtime, p.stat().st_size) for p in paths)
        if sig == self._sig:
            return
        self._sig = sig
        self.files = [p.relative_to(self.folder).as_posix() for p in paths]
        parts = [f"<<<GUIDE FILE: {p.name}>>>\n{read_text(p).strip()}\n<<<END GUIDE FILE: {p.name}>>>" for p in paths]
        self.text = "\n\n".join(parts)
        log.info("Branding guides loaded: %s files, %s chars", len(paths), len(self.text))

    @property
    def available(self) -> bool:
        return bool(self.text)

    def status(self) -> dict:
        self.refresh()
        return {"available": self.available, "files": self.files, "chars": len(self.text)}


# --------------------------------------------------------------------------- Lior: generated design-web.md
DESIGN_TOPICS = [
    ("תורת הצבע ופלטות צבעים", "Color theory and palettes"),
    ("ניגודיות ונגישות (WCAG)", "Contrast and accessibility (WCAG)"),
    ("טיפוגרפיה", "Typography"),
    ("פריסה וגריד", "Layout and grids"),
    ("היררכיה חזותית", "Visual hierarchy"),
    ("ריווח", "Spacing"),
    ("שימוש בלוגו", "Logo usage"),
    ("עיצוב שקפים ומצגות", "Slide and presentation design"),
    ("עיצוב פוסטים לרשתות חברתיות", "Social post design"),
]

RESEARCH_SYSTEM = """You are a senior visual-design researcher building a reference file for a design agent.
Use the web_search tool to research authoritative, CURRENT guidance. Prefer reputable sources such as Material Design (m3.material.io), Apple Human Interface Guidelines, Nielsen Norman Group (nngroup.com), W3C/WCAG (w3.org), Canva Design School, and Adobe design guides.

Output rules (strict):
- Output ONLY the final Markdown document, written in natural professional Hebrew (technical terms may stay in English).
- Start with the line: # ידע עיצובי מהרשת
- Then exactly these sections, in this order, each as a level-2 heading with its number:
{sections}
- Under each section: 5-10 concrete, practical guidelines (bullets), with numbers where relevant (ratios, sizes, spacing scales, line lengths).
- End each section with a line `**מקורות:**` followed by a bullet list of `[page title](URL)` links.
- Every URL you write MUST be one that appeared in your web_search results in this conversation. Never write a URL from memory. If a section has no retrieved source, research it again rather than inventing one.
- No preamble, no closing remarks outside the document."""

URL_RE = re.compile(r"https?://[^\s<>\"'`\])]+")
MD_LINK_RE = re.compile(r"\[([^\]]*)\]\((https?://[^\s)]+)\)")


def _norm_url(u: str) -> str:
    u = u.strip().rstrip(".,;:")
    u = u.split("#", 1)[0]
    return u.rstrip("/").lower()


class DesignWebKnowledge:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()
        self.state = "idle"  # idle | building | ready | missing | error
        self.error: str | None = None
        self.warning: str | None = None
        self.text = ""
        self._mtime: float | None = None
        self.sections = 0
        self.url_count = 0
        self.last_cost: float | None = None  # USD estimate of the last build in this run of the app

    # ---- loading
    def refresh(self) -> None:
        if not self.path.exists() or self.path.stat().st_size == 0:
            self.text, self._mtime, self.sections, self.url_count = "", None, 0, 0
            if self.state not in ("building", "error"):
                self.state = "missing"
            return
        mtime = self.path.stat().st_mtime
        if mtime != self._mtime:
            self.text = read_text(self.path).strip()
            self._mtime = mtime
            self.sections = len(re.findall(r"^##\s+", self.text, re.MULTILINE))
            self.url_count = len({_norm_url(u) for u in URL_RE.findall(self.text)})
        if self.state not in ("building", "error"):
            self.state = "ready"

    @property
    def available(self) -> bool:
        return bool(self.text)

    def status(self) -> dict:
        self.refresh()
        return {
            "available": self.available,
            "state": self.state,
            "error": self.error,
            "warning": self.warning,
            "sections": self.sections,
            "urls": self.url_count,
            "file": "knowledge/design-web.md",
            "max_searches": settings.design_research_max_searches,
            "last_cost_usd": self.last_cost,
        }

    def section_index(self) -> list[str]:
        return [m.group(1).strip() for m in re.finditer(r"^##\s+(.+)$", self.text, re.MULTILINE)]

    # ---- building
    def start_build(self, only_if_missing: bool = False) -> bool:
        """Kick off a background (re)build. Returns False if one is already running or not needed."""
        if only_if_missing and self.path.exists() and self.path.stat().st_size > 0:
            return False
        if self.state == "building":
            return False
        self.state, self.error, self.warning = "building", None, None
        threading.Thread(target=self._build_safe, daemon=True, name="design-web-builder").start()
        return True

    def _build_safe(self) -> None:
        if not self.lock.acquire(blocking=False):
            return
        try:
            self._build()
            self.state = "ready"
            self.refresh()
        except Exception as exc:
            if isinstance(exc, RuntimeError):  # expected, user-facing problems (e.g. missing API key): no stack trace
                log.warning("design-web.md build failed: %s", exc)
            else:
                log.exception("design-web.md build failed")
            from .llm import friendly_api_error

            self.error = friendly_api_error(str(exc)) or str(exc)[:300]
            self.state = "error"
        finally:
            self.lock.release()

    def _build(self) -> None:
        from anthropic import Anthropic

        from .usage import meter, record_anthropic_usage

        build_cost = 0.0

        if not settings.anthropic_key:
            raise RuntimeError("חסר ANTHROPIC_API_KEY בקובץ ‎.env‎ – אי אפשר לבנות את design-web.md.")
        cfg = settings.lior
        model = cfg.model if cfg.provider == "claude" and cfg.model.startswith("claude") else "claude-sonnet-5-5"
        client = Anthropic(api_key=settings.anthropic_key, timeout=900.0)

        sections = "\n".join(f"  ## {i}. {he} ({en})" for i, (he, en) in enumerate(DESIGN_TOPICS, 1))
        system = RESEARCH_SYSTEM.format(sections=sections)
        tools = [{"type": "web_search_20260209", "name": "web_search", "max_uses": settings.design_research_max_searches}]
        messages: list[dict] = [
            {"role": "user", "content": "Research the topics and write the Hebrew design reference document now."}
        ]

        text_parts: list[str] = []
        retrieved: set[str] = set()
        log.info("Building design-web.md with %s (web search)…", model)
        for _ in range(6):  # initial request + up to 5 pause_turn continuations
            with client.messages.stream(
                model=model, max_tokens=32000, system=system, messages=messages, tools=tools
            ) as stream:
                resp = stream.get_final_message()
            record_anthropic_usage(model, resp, kind="research")
            u = resp.usage
            stu = getattr(u, "server_tool_use", None)
            build_cost += meter.price(
                model,
                (u.input_tokens or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0) + (getattr(u, "cache_creation_input_tokens", 0) or 0),
                u.output_tokens or 0,
                (getattr(stu, "web_search_requests", 0) or 0) if stu is not None else 0,
            )
            self.last_cost = round(build_cost, 4)
            for block in resp.content:
                btype = getattr(block, "type", "")
                if btype == "web_search_tool_result":
                    content = getattr(block, "content", None)
                    if isinstance(content, list):  # success: list of results; error: a single object
                        for r in content:
                            if getattr(r, "url", None):
                                retrieved.add(_norm_url(r.url))
                    else:
                        log.warning("web_search error: %s", getattr(content, "error_code", content))
                elif btype == "text":
                    text_parts.append(block.text)
                    for c in getattr(block, "citations", None) or []:
                        if getattr(c, "url", None):
                            retrieved.add(_norm_url(c.url))
            if resp.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": resp.content})
                continue
            if resp.stop_reason == "refusal":
                raise RuntimeError("המודל סירב לבנות את קובץ הידע (refusal).")
            if resp.stop_reason == "max_tokens":
                log.warning("design-web.md generation hit max_tokens; keeping what was written")
            break

        doc = "".join(text_parts).strip()
        start = doc.find("# ")
        if start > 0:
            doc = doc[start:]
        if not doc or not retrieved:
            raise RuntimeError("לא התקבל מסמך או שלא בוצע חיפוש ברשת (בדקו שחיפוש רשת מופעל בארגון ב-Claude Console).")

        doc, removed = self._strip_unverified_urls(doc, retrieved)
        missing = self._sections_without_source(doc)
        warnings = []
        if removed:
            warnings.append(f"הוסרו {removed} קישורים שלא הופיעו בתוצאות החיפוש")
        if missing:
            warnings.append("סעיפים ללא מקור מאומת: " + ", ".join(missing))
        self.warning = "; ".join(warnings) or None

        header = (
            "<!-- קובץ שנוצר אוטומטית על ידי STI War Room (ליאור). אל תערכו ידנית: הוא נבנה מחדש בלחיצה על \"רענון ידע\".\n"
            f"     נוצר: {dt.datetime.now().strftime('%Y-%m-%d %H:%M')} · מודל: {model} · מקורות מאומתים: {len(retrieved)} -->\n\n"
        )
        tmp = self.path.with_suffix(".md.tmp")
        tmp.write_text(header + doc + "\n", encoding="utf-8")
        os.replace(tmp, self.path)  # atomic: a failed rebuild never destroys the last good file
        log.info("design-web.md written (%s chars, %s retrieved URLs, warning=%s)", len(doc), len(retrieved), self.warning)

    @staticmethod
    def _strip_unverified_urls(doc: str, retrieved: set[str]) -> tuple[str, int]:
        removed = 0

        def fix_link(m: re.Match) -> str:
            nonlocal removed
            if _norm_url(m.group(2)) in retrieved:
                return m.group(0)
            removed += 1
            return "\u0000DROP\u0000"

        doc = MD_LINK_RE.sub(fix_link, doc)

        def fix_bare(m: re.Match) -> str:
            nonlocal removed
            if _norm_url(m.group(0)) in retrieved:
                return m.group(0)
            removed += 1
            return "\u0000DROP\u0000"

        # bare URLs that are not inside a kept markdown link
        out_lines = []
        for line in doc.splitlines():
            if "](" not in line:
                line = URL_RE.sub(fix_bare, line)
            if "\u0000DROP\u0000" in line:
                rest = line.replace("\u0000DROP\u0000", "").strip(" -*•:–")
                if not rest:
                    continue  # the line was only an unverified source
                line = line.replace("\u0000DROP\u0000", "")
            out_lines.append(line)
        return "\n".join(out_lines), removed

    @staticmethod
    def _sections_without_source(doc: str) -> list[str]:
        missing = []
        parts = re.split(r"^##\s+", doc, flags=re.MULTILINE)[1:]
        for part in parts:
            title = part.splitlines()[0].strip()
            if not URL_RE.search(part):
                missing.append(title)
        return missing


brand = BrandFile()
guides = BrandingGuides(settings.branding_dir)
design_web = DesignWebKnowledge(settings.design_web_file)
