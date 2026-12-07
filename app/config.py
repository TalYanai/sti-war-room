"""Configuration loading: config.yaml + .env."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

AGENT_KEYS = ("dana", "alon", "noa", "lior")  # room members, in display order

DEFAULT_MODELS = {
    "gemini": "gemini-2.5-flash",
    "claude": "claude-sonnet-5-5",
    "mock": "mock",
}


@dataclass
class AgentConfig:
    provider: str = "gemini"
    model: str = ""
    temperature: float = 0.6
    max_tokens: int = 6000

    def __post_init__(self) -> None:
        self.provider = (self.provider or "gemini").strip().lower()
        if self.provider == "anthropic":
            self.provider = "claude"
        if not self.model:
            self.model = DEFAULT_MODELS.get(self.provider, "")


@dataclass
class Settings:
    host: str = "127.0.0.1"
    port: int = 8765
    open_browser: bool = True
    history_window: int = 30
    dana: AgentConfig = field(default_factory=AgentConfig)
    alon: AgentConfig = field(default_factory=AgentConfig)
    noa: AgentConfig = field(default_factory=AgentConfig)
    lior: AgentConfig = field(default_factory=AgentConfig)
    design_research_max_searches: int = 24
    embedding_provider: str = "gemini"
    embedding_model: str = "gemini-embedding-001"
    top_k: int = 5
    chunk_size: int = 1400
    chunk_overlap: int = 200
    upload_max_mb: int = 25
    upload_direct_chars: int = 24000
    upload_top_k: int = 5
    # USD per 1M tokens (input, output) per model + per 1,000 web searches. Editable in config.yaml `pricing:`.
    pricing: dict = field(default_factory=lambda: {
        "models": {
            "claude-sonnet-5-5": [2.00, 10.00],
            "claude-haiku-5-5": [0.10, 0.50],
            "claude-opus-5-5": [4.00, 20.00],
        },
        "web_search_per_1000": 10.00,
    })

    # paths
    root: Path = ROOT
    hr_file: Path = ROOT / "knowledge" / "hr-summary.md"
    pm_dir: Path = ROOT / "knowledge" / "pm-udemy"
    knowledge_dir: Path = ROOT / "knowledge"
    branding_dir: Path = ROOT / "knowledge" / "Branding"
    design_web_file: Path = ROOT / "knowledge" / "design-web.md"
    data_dir: Path = ROOT / "data"
    uploads_dir: Path = ROOT / "uploads"

    @property
    def upload_max_bytes(self) -> int:
        return self.upload_max_mb * 1024 * 1024

    @property
    def gemini_key(self) -> str:
        return os.getenv("GEMINI_API_KEY", "").strip()

    @property
    def anthropic_key(self) -> str:
        k = os.getenv("ANTHROPIC_API_KEY", "").strip()
        if k.startswith("usr-"):
            k = "sk-ant-" + k
        return k


def load_settings() -> Settings:
    cfg_path = ROOT / "config.yaml"
    raw: dict = {}
    if cfg_path.exists():
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}

    server = raw.get("server", {}) or {}
    agents = raw.get("agents", {}) or {}
    rag = raw.get("rag", {}) or {}
    chat = raw.get("chat", {}) or {}
    uploads = raw.get("uploads", {}) or {}

    def agent(name: str) -> AgentConfig:
        a = agents.get(name, {}) or {}
        return AgentConfig(
            # Default to Claude so an agent missing from config.yaml still works with ANTHROPIC_API_KEY
            provider=str(a.get("provider", "claude")),
            model=str(a.get("model", "") or ""),
            temperature=float(a.get("temperature", 0.6)),
            max_tokens=int(a.get("max_tokens", 6000)),
        )

    s = Settings(
        host=str(server.get("host", "127.0.0.1")),
        port=int(server.get("port", 8765)),
        open_browser=bool(server.get("open_browser", True)),
        history_window=int(chat.get("history_window", 30)),
        dana=agent("dana"),
        alon=agent("alon"),
        noa=agent("noa"),
        lior=agent("lior"),
        design_research_max_searches=int((agents.get("lior", {}) or {}).get("research_max_searches", 24)),
        embedding_provider=str(rag.get("embedding_provider", "gemini")).lower(),
        embedding_model=str(rag.get("embedding_model", "gemini-embedding-001")),
        top_k=int(rag.get("top_k", 5)),
        chunk_size=int(rag.get("chunk_size", 1400)),
        chunk_overlap=int(rag.get("chunk_overlap", 200)),
        upload_max_mb=int(uploads.get("max_mb", 25)),
        upload_direct_chars=int(uploads.get("direct_chars", 24000)),
        upload_top_k=int(uploads.get("top_k", 5)),
    )
    price_cfg = raw.get("pricing", {}) or {}
    for model, pair in (price_cfg.get("models", {}) or {}).items():
        try:
            s.pricing["models"][str(model)] = [float(pair[0]), float(pair[1])]
        except (TypeError, ValueError, IndexError):
            pass
    if "web_search_per_1000" in price_cfg:
        s.pricing["web_search_per_1000"] = float(price_cfg["web_search_per_1000"])
    s.data_dir.mkdir(parents=True, exist_ok=True)
    s.pm_dir.mkdir(parents=True, exist_ok=True)
    s.uploads_dir.mkdir(parents=True, exist_ok=True)
    return s


settings = load_settings()
