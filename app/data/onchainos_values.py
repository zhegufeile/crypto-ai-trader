from typing import Any


def normalize_symbol(symbol: str) -> str:
    cleaned = symbol.strip().upper().lstrip("$")
    for quote in ("USDT", "USDC", "USD", "PERP"):
        if cleaned.endswith(quote) and len(cleaned) > len(quote):
            return cleaned[: -len(quote)]
    return cleaned


def to_float(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def optional_float(value: Any) -> float | None:
    if value in (None, "", "null"):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
