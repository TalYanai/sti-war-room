"""Thin async wrappers around Gemini and Claude (with multimodal Vision + offline mock)."""
from __future__ import annotations

import asyncio
import base64
import logging
from typing import Any

from .config import AgentConfig, settings
from .usage import meter, record_anthropic_usage

log = logging.getLogger("war-room.llm")


class LLMError(Exception):
    """Human-readable (Hebrew) error to show in the chat."""


def friendly_api_error(msg: str) -> str | None:
    """Hebrew explanation for common account-level API errors (None if not recognized)."""
    low = msg.lower()
    if "credit balance is too low" in low:
        return "נגמר הקרדיט בחשבון Anthropic. יש להטעין ב-console.anthropic.com ← Plans & Billing, ואז לנסות שוב."
    if "invalid x-api-key" in low or "authentication_error" in low:
        return "מפתח ANTHROPIC_API_KEY בקובץ ‎.env‎ לא תקין. בדקו את המפתח והפעילו מחדש."
    return None


_gemini_client = None
_anthropic_client = None


def _gemini():
    global _gemini_client
    if not settings.gemini_key:
        raise LLMError("חסר GEMINI_API_KEY בקובץ ‎.env‎ – הוסיפו מפתח והפעילו מחדש.")
    if _gemini_client is None:
        from google import genai

        _gemini_client = genai.Client(api_key=settings.gemini_key)
    return _gemini_client


def _anthropic():
    global _anthropic_client
    if not settings.anthropic_key:
        raise LLMError("חסר ANTHROPIC_API_KEY בקובץ ‎.env‎ – הוסיפו מפתח והפעילו מחדש.")
    if _anthropic_client is None:
        from anthropic import AsyncAnthropic

        _anthropic_client = AsyncAnthropic(api_key=settings.anthropic_key)
    return _anthropic_client


async def _call_gemini(cfg: AgentConfig, system: str, prompt: str, images: list[dict[str, Any]] | None = None) -> str:
    from google.genai import types

    client = _gemini()
    if images:
        contents: list[Any] = []
        for img in images:
            contents.append(f"[Attached image file: {img['name']}]")
            contents.append(types.Part.from_bytes(data=img["data"], mime_type=img["media_type"]))
        contents.append(prompt)
    else:
        contents = prompt  # type: ignore[assignment]

    resp = await client.aio.models.generate_content(
        model=cfg.model,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=system,
            temperature=cfg.temperature,
            max_output_tokens=cfg.max_tokens,
        ),
    )
    um = getattr(resp, "usage_metadata", None)
    if um is not None:
        meter.record(cfg.model, getattr(um, "prompt_token_count", 0) or 0, getattr(um, "candidates_token_count", 0) or 0)
    text = (resp.text or "").strip()
    if not text:
        raise LLMError("המודל החזיר תשובה ריקה (ייתכן שנחסמה על ידי מסנני בטיחות או שנגמרו הטוקנים).")
    return text


async def _call_claude(cfg: AgentConfig, system: str, prompt: str, images: list[dict[str, Any]] | None = None) -> str:
    client = _anthropic()
    if images:
        content: Any = []
        for img in images:
            content.append({"type": "text", "text": f"[Attached image file: {img['name']}]"})
            content.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": img["media_type"],
                        "data": base64.b64encode(img["data"]).decode("ascii"),
                    },
                }
            )
        content.append({"type": "text", "text": prompt})
    else:
        content = prompt

    resp = await client.messages.create(
        model=cfg.model,
        max_tokens=cfg.max_tokens,
        system=system,
        messages=[{"role": "user", "content": content}],
    )
    record_anthropic_usage(cfg.model, resp)
    text ="".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
    if not text:
        raise LLMError("המודל החזיר תשובה ריקה.")
    return text


async def _call_mock(cfg: AgentConfig, system: str, prompt: str, images: list[dict[str, Any]] | None = None) -> str:
    """Offline provider for trying the UI without API keys."""
    await asyncio.sleep(0.5)
    if "PASS" in prompt and "REACTION" in prompt:
        return "מסכים/ה עם הנקודה, ואוסיף: כדאי לתאם ציפיות מוקדם ולמדוד התקדמות. (מצב mock)"
    img_note = f"\n\nקיבלתי גם תמונות (Vision): {', '.join(i['name'] for i in images)}." if images else ""
    return (
        "**תשובת דמה (mock).** זהו מצב בדיקה ללא מפתח API."
        + img_note
        + "\n\n- נקודה ראשונה לדוגמה\n- נקודה שנייה לדוגמה"
    )


async def generate(
    cfg: AgentConfig,
    system: str,
    prompt: str,
    images: list[dict[str, Any]] | None = None,
) -> str:
    fn = {"gemini": _call_gemini, "claude": _call_claude, "mock": _call_mock}.get(cfg.provider)
    if fn is None:
        raise LLMError(f"ספק מודל לא מוכר בקובץ config.yaml: {cfg.provider} (אפשרויות: gemini / claude)")

    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            return await fn(cfg, system, prompt, images)
        except LLMError:
            raise
        except Exception as exc:  # network / rate limit / server errors
            last_exc = exc
            msg = str(exc)
            log.warning("LLM call failed (attempt %s): %s", attempt + 1, msg)
            friendly = friendly_api_error(msg)
            if friendly:
                raise LLMError(friendly) from exc
            transient = any(t in msg for t in ("429", "500", "502", "503", "504", "overloaded", "UNAVAILABLE", "RESOURCE_EXHAUSTED", "timeout"))
            if not transient or attempt == 2:
                break
            await asyncio.sleep(1.5 * (attempt + 1))
    detail = str(last_exc)[:300].replace("`", "'")
    raise LLMError(f"שגיאה בפנייה למודל `{cfg.model}`: `{detail}`")
