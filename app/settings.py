"""Settings from environment variables. Secrets are never logged."""
import ipaddress
import os
from dataclasses import dataclass, field
from pathlib import Path


def _bool(name, default):
    value = os.environ.get(name, "").strip().lower()
    return default if value == "" else value in ("1", "true", "yes", "ja")


def _num(name, default, cast=int):
    value = os.environ.get(name, "").strip()
    return cast(value) if value else default


def _networks(name, default):
    raw = os.environ.get(name, default)
    return [ipaddress.ip_network(p.strip(), strict=False) for p in raw.split(",") if p.strip()]


@dataclass
class Settings:
    data_root: Path = field(default_factory=lambda: Path(os.environ.get("DATA_DIR", "data")))
    config_dir: Path = field(default_factory=lambda: Path(os.environ.get("CONFIG_DIR", "config")))
    practice: bool = field(default_factory=lambda: _bool("OEFENMODUS", False))
    api_key: str = field(default_factory=lambda: os.environ.get("ANTHROPIC_API_KEY_SONNET", "").strip(), repr=False)
    superadmin_username: str = field(default_factory=lambda: os.environ.get("SUPERADMIN_USERNAME", "").strip())
    superadmin_password: str = field(default_factory=lambda: os.environ.get("SUPERADMIN_PASSWORD", "").strip(), repr=False)
    public_host: str = field(default_factory=lambda: os.environ.get("PUBLIC_HOST", "").strip().lower())
    trusted_proxies: list = field(default_factory=lambda: _networks("TRUSTED_PROXIES", "172.16.0.0/12"))
    cookie_secure: bool = field(default_factory=lambda: _bool("COOKIE_SECURE", True))
    ai_model: str = field(default_factory=lambda: os.environ.get("AI_MODEL", "").strip() or "claude-sonnet-5-6")
    ai_effort: str = field(default_factory=lambda: os.environ.get("AI_EFFORT", "").strip() or "medium")
    ai_workers: int = field(default_factory=lambda: _num("AI_CONCURRENCY", 8))
    fetch_workers: int = field(default_factory=lambda: _num("FETCH_CONCURRENCY", 4))
    price_input: float = field(default_factory=lambda: _num("AI_PRICE_INPUT", 2.0, float))
    price_output: float = field(default_factory=lambda: _num("AI_PRICE_OUTPUT", 10.0, float))
    budget_usd: float = field(default_factory=lambda: _num("AI_BUDGET_USD", 0.0, float))

    @property
    def data_dir(self) -> Path:
        # Practice data lives in its own folder, so it can never mix with real scores.
        return self.data_root / "oefening" if self.practice else self.data_root

    @property
    def db_path(self) -> Path:
        return self.data_dir / "blogboek.sqlite"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def restore_dir(self) -> Path:
        return self.data_dir / "restore"

    @property
    def tmp_dir(self) -> Path:
        # Next to the data, because /tmp in the container is small and in memory.
        return self.data_dir / "tmp"

    @property
    def model_label(self) -> str:
        return "oefen-ai" if self.practice else self.ai_model

    def make_dirs(self):
        for path in (self.data_dir, self.uploads_dir, self.backups_dir, self.restore_dir, self.tmp_dir):
            path.mkdir(parents=True, exist_ok=True)


settings = Settings()
