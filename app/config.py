"""Application configuration loaded from environment variables (.env)."""

from dataclasses import dataclass
from functools import lru_cache
import os
from dotenv import load_dotenv


def _env_int(name: str, default: int, min_val: int = 0) -> int:
    """Parse an integer environment variable safely, falling back to `default`."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
    except ValueError:
        return default
    return max(val, min_val)


def _env_csv_set(name: str, lower: bool = False) -> frozenset[str]:
    """Parse a comma-separated environment variable into a frozenset."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return frozenset()
    items = (part.strip() for part in raw.split(","))
    if lower:
        return frozenset(item.lower() for item in items if item)
    return frozenset(item for item in items if item)


@dataclass(frozen=True)
class Settings:
    """Runtime settings for Leadline."""

    cmc_api_key: str
    openrouter_api_key: str
    openrouter_model: str
    cmc_base_url: str
    cmc_ws_url: str
    openrouter_url: str
    cmc_cache_ttl_seconds: int
    trusted_proxies: frozenset[str] = frozenset()
    ws_allowed_origins: frozenset[str] = frozenset()

    @property
    def is_cmc_configured(self) -> bool:
        """Return True when a non-placeholder CoinMarketCap API key is configured."""
        return bool(
            self.cmc_api_key
            and self.cmc_api_key != "your_coinmarketcap_api_key_here"
        )

    @property
    def is_openrouter_configured(self) -> bool:
        """Return True when a non-placeholder OpenRouter API key is configured."""
        return bool(
            self.openrouter_api_key
            and self.openrouter_api_key != "your_openrouter_api_key_here"
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load settings from `.env` and process environment."""
    load_dotenv(override=False)
    return Settings(
        cmc_api_key=os.getenv("CMC_PRO_API_KEY", "").strip(),
        openrouter_api_key=os.getenv("OPENROUTER_API_KEY", "").strip(),
        openrouter_model=os.getenv("OPENROUTER_MODEL", "inclusionai/ling-3.0-flash").strip(),
        cmc_base_url=os.getenv("CMC_BASE_URL", "https://pro-api.coinmarketcap.com").rstrip("/"),
        cmc_ws_url=os.getenv("CMC_WS_URL", "wss://pro-stream.coinmarketcap.com/v1").strip(),
        openrouter_url=os.getenv(
            "OPENROUTER_URL", "https://openrouter.ai/api/v1/chat/completions"
        ).strip(),
        cmc_cache_ttl_seconds=_env_int("CMC_CACHE_TTL_SECONDS", 45, min_val=0),
        trusted_proxies=_env_csv_set("TRUSTED_PROXIES"),
        ws_allowed_origins=_env_csv_set("WS_ALLOWED_ORIGINS", lower=True),
    )
