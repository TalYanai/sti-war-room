"""API usage & cost meter: tokens and web searches per model, priced from settings.pricing (estimate)."""
from __future__ import annotations

import json
import logging
import threading
from contextvars import ContextVar
from datetime import date
from typing import Any

from .config import settings

log = logging.getLogger("war-room.usage")

USAGE_FILE = settings.data_dir / "usage.json"
# What the current call is for: "chat" calls count toward the "last round" bucket; "summary"/"research" do not.
usage_kind: ContextVar[str] = ContextVar("usage_kind", default="chat")


def _empty() -> dict[str, Any]:
    return {"calls": 0, "input_tokens": 0, "output_tokens": 0, "web_searches": 0, "cost_usd": 0.0, "by_model": {}}


class UsageMeter:
    """Thread-safe counters: this run of the app, today, and all-time (persisted in data/usage.json)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.session = _empty()
        self.last_round = _empty()
        self.persisted: dict[str, Any] = {"day": date.today().isoformat(), "today": _empty(), "total": _empty()}
        try:
            if USAGE_FILE.exists():
                data = json.loads(USAGE_FILE.read_text(encoding="utf-8"))
                if isinstance(data, dict) and "total" in data:
                    self.persisted.update(data)
        except Exception as exc:
            log.warning("Could not read %s: %s", USAGE_FILE, exc)

    @staticmethod
    def price(model: str, input_tokens: int, output_tokens: int, web_searches: int = 0) -> float:
        rates = settings.pricing["models"].get(model)
        cost = 0.0
        if rates:
            cost += input_tokens / 1e6 * rates[0] + output_tokens / 1e6 * rates[1]
        cost += web_searches / 1000 * float(settings.pricing.get("web_search_per_1000", 0))
        return cost

    def record(self, model: str, input_tokens: int, output_tokens: int, web_searches: int = 0, kind: str | None = None) -> None:
        kind = kind or usage_kind.get()
        cost = self.price(model, input_tokens, output_tokens, web_searches)
        with self._lock:
            today = date.today().isoformat()
            if self.persisted.get("day") != today:
                self.persisted["day"] = today
                self.persisted["today"] = _empty()
            buckets = [self.session, self.persisted["today"], self.persisted["total"]]
            if kind == "chat":
                buckets.append(self.last_round)
            for b in buckets:
                b["calls"] += 1
                b["input_tokens"] += int(input_tokens)
                b["output_tokens"] += int(output_tokens)
                b["web_searches"] += int(web_searches)
                b["cost_usd"] += cost
                m = b["by_model"].setdefault(model, {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0})
                m["input_tokens"] += int(input_tokens)
                m["output_tokens"] += int(output_tokens)
                m["cost_usd"] += cost
            try:
                tmp = USAGE_FILE.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.persisted, ensure_ascii=False, indent=1), encoding="utf-8")
                tmp.replace(USAGE_FILE)
            except Exception as exc:
                log.warning("Could not save usage: %s", exc)

    def start_round(self) -> None:
        with self._lock:
            self.last_round = _empty()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps({
                "last_round": self.last_round,
                "session": self.session,
                "today": self.persisted["today"],
                "total": self.persisted["total"],
                "estimate": True,
            }))


meter = UsageMeter()


def record_anthropic_usage(model: str, resp: Any, kind: str | None = None) -> None:
    """Read usage off an Anthropic Messages response (cache tokens count as input)."""
    u = getattr(resp, "usage", None)
    if u is None:
        return
    inp = (getattr(u, "input_tokens", 0) or 0) + (getattr(u, "cache_creation_input_tokens", 0) or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0)
    out = getattr(u, "output_tokens", 0) or 0
    stu = getattr(u, "server_tool_use", None)
    searches = (getattr(stu, "web_search_requests", 0) or 0) if stu is not None else 0
    meter.record(model, inp, out, searches, kind)
