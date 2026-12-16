"""Groq rate-limit handling for Whisper uploads.

Kept free of third-party imports so it can be unit-tested without the ML stack.

Groq publishes per-model limits for its Whisper models in four units:
requests per minute (RPM), requests per day (RPD), audio seconds per hour (ASH)
and audio seconds per day (ASD). When a key runs past one of them, Groq answers
HTTP 429 with a message such as::

    Rate limit reached for model `whisper-large-v3-turbo` in organization `org_x`
    service tier `on_demand` on seconds of audio per hour (ASH): Limit 1800,
    Used 1750, Requested 1200. Please try again in 38m12.5s.

The hourly audio limit (ASH) is the one long recordings hit: a 20-minute
section is 1,200 audio seconds, so a key on a 1,800 ASH limit can send one
section and then has to wait for the hour to roll over. Retrying after a few
seconds cannot help, so this module works out how long Groq actually wants us
to wait and whether that wait is worth holding a job open for.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

# Base limits for whisper-large-v3 and whisper-large-v3-turbo as listed on
# https://console.groq.com/docs/rate-limits when checked on 2026-12-16. Each
# organization's exact limits are on its own limits page in the Groq console,
# so these are only used for help text, never to refuse a request.
PUBLISHED_WHISPER_LIMITS = {"rpm": 10, "rpd": 100, "ash": 1800, "asd": 7200}


def _env_seconds(name: str, default: float) -> float:
    try:
        return max(0.0, float(os.getenv(name, str(default))))
    except ValueError:
        return default


# How long one job may sit waiting for Groq's quota to refill before it fails.
MAX_QUOTA_WAIT_SECONDS = _env_seconds("GROQ_MAX_QUOTA_WAIT_SECONDS", 15 * 60)
# Upper bound on separate 429 waits for one upload, so a stuck key cannot loop forever.
MAX_QUOTA_WAITS = 6

_KIND_LABELS = {
    "ash": "audio seconds per hour",
    "asd": "audio seconds per day",
    "rpm": "requests per minute",
    "rpd": "requests per day",
    "tpm": "tokens per minute",
    "tpd": "tokens per day",
}
_KIND_PHRASES = (
    ("ash", r"\(ASH\)|seconds of audio per hour|audio seconds per hour"),
    ("asd", r"\(ASD\)|seconds of audio per day|audio seconds per day"),
    ("rpm", r"\(RPM\)|requests per minute"),
    ("rpd", r"\(RPD\)|requests per day"),
    ("tpm", r"\(TPM\)|tokens per minute"),
    ("tpd", r"\(TPD\)|tokens per day"),
)
_TRY_AGAIN = re.compile(r"try again in\s+((?:\d+(?:\.\d+)?\s*(?:ms|h|m|s)\s*)+)", re.IGNORECASE)
_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)\s*(ms|h|m|s)", re.IGNORECASE)
_NUMBERS = {
    "limit": re.compile(r"Limit\s+(\d+)", re.IGNORECASE),
    "used": re.compile(r"Used\s+(\d+)", re.IGNORECASE),
    "requested": re.compile(r"Requested\s+(\d+)", re.IGNORECASE),
}


@dataclass(frozen=True)
class RateLimit:
    kind: str | None = None
    wait_seconds: float | None = None
    limit: int | None = None
    used: int | None = None
    requested: int | None = None

    @property
    def can_never_fit(self) -> bool:
        """True when one request asks for more than the whole window allows."""
        return self.limit is not None and self.requested is not None and self.requested > self.limit


def parse_duration(text: str) -> float | None:
    """Parse Groq's compact durations such as ``38m12.5s``, ``1h2m``, ``850ms``."""
    total = 0.0
    found = False
    for amount, unit in _DURATION_PART.findall(text or ""):
        found = True
        value = float(amount)
        unit = unit.lower()
        total += value * {"h": 3600, "m": 60, "s": 1, "ms": 0.001}[unit]
    return total if found else None


def parse_retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        seconds = float(value.strip())
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


def parse_rate_limit(message: str, retry_after: str | None = None) -> RateLimit:
    """Read the limit type, numbers and wait time out of a Groq 429 response."""
    message = message or ""
    kind = next((key for key, pattern in _KIND_PHRASES if re.search(pattern, message, re.IGNORECASE)), None)
    numbers = {}
    for key, pattern in _NUMBERS.items():
        match = pattern.search(message)
        numbers[key] = int(match.group(1)) if match else None
    wait = None
    match = _TRY_AGAIN.search(message)
    if match:
        wait = parse_duration(match.group(1))
    header_wait = parse_retry_after(retry_after)
    if header_wait is not None:
        wait = max(wait or 0.0, header_wait)
    return RateLimit(kind=kind, wait_seconds=wait, **numbers)


def format_wait(seconds: float) -> str:
    seconds = max(0, round(seconds))
    if seconds < 90:
        return f"about {max(seconds, 1)} seconds"
    minutes = round(seconds / 60)
    if minutes < 90:
        return f"about {minutes} minutes"
    hours = seconds / 3600
    return f"about {hours:.1f} hours"


def format_clock(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}:{minutes:02}:{secs:02}" if hours else f"{minutes}:{secs:02}"


def _audio_amount(seconds: int) -> str:
    if seconds % 3600 == 0:
        hours = seconds // 3600
        return f"{hours} hour{'s' if hours != 1 else ''}"
    if seconds % 60 == 0:
        return f"{seconds // 60} minutes"
    return f"{seconds} seconds"


def describe(info: RateLimit) -> str:
    """A message a person can act on, instead of a bare 'rate limited'."""
    when = f" Try again in {format_wait(info.wait_seconds)}," if info.wait_seconds else " Try again later,"
    fallback = " or switch the transcription provider to Local Whisper."
    if info.kind in ("ash", "asd") and info.can_never_fit:
        window = "hour" if info.kind == "ash" else "day"
        return (
            f"This section needs {_audio_amount(info.requested)} of audio, but this Groq key only allows "
            f"{_audio_amount(info.limit)} per {window}. Use Local Whisper for this recording."
        )
    if info.kind == "ash":
        allowance = f" ({_audio_amount(info.limit)} of audio per hour)" if info.limit else ""
        return f"Groq's hourly audio limit for this key is used up{allowance}.{when}{fallback}"
    if info.kind == "asd":
        allowance = f" ({_audio_amount(info.limit)} of audio per day)" if info.limit else ""
        return f"Groq's daily audio limit for this key is used up{allowance}.{when}{fallback}"
    if info.kind == "rpd":
        allowance = f" ({info.limit} requests per day)" if info.limit else ""
        return f"Groq's daily request limit for this key is used up{allowance}.{when}{fallback}"
    label = _KIND_LABELS.get(info.kind or "", "")
    detail = f" ({label})" if label else ""
    return f"Groq is rate-limiting this key right now{detail}.{when}{fallback}"


def wait_label(info: RateLimit) -> str:
    if info.kind == "ash":
        return "Groq's hourly audio limit is used up"
    if info.kind == "asd":
        return "Groq's daily audio limit is used up"
    if info.kind == "rpd":
        return "Groq's daily request limit is used up"
    return "Groq is rate-limiting this key"


def plan_wait(
    info: RateLimit,
    waited_so_far: float,
    waits_so_far: int,
    fallback_delay: float,
    max_wait: float = MAX_QUOTA_WAIT_SECONDS,
) -> float | None:
    """Seconds to wait before retrying, or None when the job should fail now."""
    if info.can_never_fit or waits_so_far >= MAX_QUOTA_WAITS:
        return None
    wait = info.wait_seconds if info.wait_seconds is not None else fallback_delay
    wait = max(1.0, wait + 1.0)  # Groq's figure is exact; a second of slack avoids an instant second 429.
    if waited_so_far + wait > max_wait:
        return None
    return wait
