from __future__ import annotations

import re

ANON_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,32}$")
_LINK_RE = re.compile(r"start=([A-Za-z0-9_-]{1,64})")


def extract_code(raw: str) -> str | None:
    """از متن کاربر، شناسه ناشناس را در می‌آورد (لینک کامل یا فقط شناسه)."""
    raw = (raw or "").strip()
    match = _LINK_RE.search(raw)
    if match:
        return match.group(1)
    return raw if ANON_ID_RE.match(raw) else None
