"""Keep credentials out of logs, API responses and stored diagnostics.

``requests`` exceptions include the full request URL, so printing one used to
write the Polygon ``apiKey`` or the Telegram bot token into the Render logs.
"""
from __future__ import annotations

import os
import re
import sys
from typing import Any, Mapping, Optional, TextIO

MASK = "***REDACTED***"
_SECRET_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|WEBHOOK_URL)$")
_PATTERNS = (
    # apiKey=..., token=..., access_token=..., secret=... in a URL or form body
    (re.compile(r"(?i)\b((?:api_?key|access_?token|token|secret|password|signature)=)[^&\s'\"<>)]+"), r"\1" + MASK),
    # https://api.telegram.org/bot<id>:<token>/method
    (re.compile(r"(/bot)[^/\s'\"]+(?=/)"), r"\1" + MASK),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1" + MASK),
    (re.compile(r"(/trading/webhook/)[^\s'\"]+"), r"\1" + MASK),
)


def _secret_values(env: Mapping[str, str]) -> list[str]:
    values = {v.strip() for k, v in env.items()
              if _SECRET_NAME.search(k.upper()) and len(v.strip()) >= 12
              and v.strip().lower() not in {"true", "false"} and not v.strip().startswith("/")}
    return sorted(values, key=len, reverse=True)


def redact(value: Any, env: Optional[Mapping[str, str]] = None) -> str:
    """Return ``value`` as text with credentials masked."""
    text = str(value)
    for secret in _secret_values(os.environ if env is None else env):
        if secret in text:
            text = text.replace(secret, MASK)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class RedactingStream:
    """Text stream that masks credentials on write; otherwise transparent."""

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream

    def write(self, data: str) -> int:
        self._stream.write(redact(data) if isinstance(data, str) else data)
        return len(data)

    def writelines(self, lines: Any) -> None:
        for line in lines:
            self.write(line)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


def install_stream_redaction() -> None:
    """Mask stdout/stderr for this process. Safe to call more than once.

    Backstop for the many modules that print a raw exception; known leaks are
    also fixed where they occur.
    """
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is not None and not isinstance(stream, RedactingStream):
            setattr(sys, name, RedactingStream(stream))
