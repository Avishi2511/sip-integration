"""Settings read from the environment."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


class ConfigError(RuntimeError):
    """A required setting is missing or malformed."""


def _split_csv(value: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in value.split(",") if part.strip())


@dataclass(frozen=True)
class Settings:
    secret_key: str
    database_url: str = "sqlite:///./sip_connect.db"
    vobiz_api_base: str = "https://api.vobiz.ai/api/v1"
    vobiz_console_base: str = "https://console.vobiz.ai"
    vobiz_signaling_ips: tuple[str, ...] = field(default_factory=tuple)
    vobiz_low_balance_threshold: float = 1.0
    vapi_api_base: str = "https://api.vapi.ai"
    vapi_eu_api_base: str = "https://api.eu.vapi.ai"
    retell_api_base: str = "https://api.retellai.com"
    elevenlabs_api_base: str = "https://api.elevenlabs.io"
    # Data-residency workspaces use a regional API base; {region} is eu, in, ...
    elevenlabs_residency_api_base: str = "https://api.{region}.residency.elevenlabs.io"
    http_timeout: float = 15.0
    rate_limit: int = 10
    rate_window_seconds: int = 3600
    log_level: str = "INFO"

    @classmethod
    def from_env(cls) -> Settings:
        secret_key = os.environ.get("SIP_CONNECT_SECRET_KEY", "")
        if not secret_key:
            raise ConfigError(
                "SIP_CONNECT_SECRET_KEY is not set; see .env.example for how to generate one."
            )
        env = os.environ.get
        try:
            return cls(
                secret_key=secret_key,
                database_url=env("SIP_CONNECT_DATABASE_URL", cls.database_url),
                vobiz_api_base=env("VOBIZ_API_BASE", cls.vobiz_api_base).rstrip("/"),
                vobiz_console_base=env("VOBIZ_CONSOLE_BASE", cls.vobiz_console_base).rstrip("/"),
                vobiz_signaling_ips=_split_csv(env("VOBIZ_SIGNALING_IPS", "")),
                vobiz_low_balance_threshold=float(
                    env("VOBIZ_LOW_BALANCE_THRESHOLD", str(cls.vobiz_low_balance_threshold))
                ),
                vapi_api_base=env("VAPI_API_BASE", cls.vapi_api_base).rstrip("/"),
                vapi_eu_api_base=env("VAPI_EU_API_BASE", cls.vapi_eu_api_base).rstrip("/"),
                retell_api_base=env("RETELL_API_BASE", cls.retell_api_base).rstrip("/"),
                elevenlabs_api_base=env("ELEVENLABS_API_BASE", cls.elevenlabs_api_base).rstrip("/"),
                elevenlabs_residency_api_base=env(
                    "ELEVENLABS_RESIDENCY_API_BASE", cls.elevenlabs_residency_api_base
                ).rstrip("/"),
                http_timeout=float(env("SIP_CONNECT_HTTP_TIMEOUT", str(cls.http_timeout))),
                rate_limit=int(env("SIP_CONNECT_RATE_LIMIT", str(cls.rate_limit))),
                rate_window_seconds=int(
                    env("SIP_CONNECT_RATE_WINDOW_SECONDS", str(cls.rate_window_seconds))
                ),
                log_level=env("SIP_CONNECT_LOG_LEVEL", cls.log_level).upper(),
            )
        except ValueError as exc:
            raise ConfigError(f"Invalid numeric setting: {exc}") from exc
