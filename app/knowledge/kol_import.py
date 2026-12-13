from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field, field_validator, model_validator


class RawKOLPost(BaseModel):
    author: str
    text: str
    created_at: datetime | None = None
    url: str | None = None
    likes: int = 0
    reposts: int = 0
    replies: int = 0
    views: int = 0
    symbols: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    source: str = "x"

    @field_validator("created_at", mode="before")
    @classmethod
    def _parse_created_at(cls, value):
        if value in (None, ""):
            return None
        if isinstance(value, datetime):
            return value
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed

    @model_validator(mode="after")
    def _populate_symbols(self):
        if not self.symbols:
            self.symbols = extract_symbols_from_text(self.text)
        else:
            self.symbols = [normalize_symbol(symbol) for symbol in self.symbols]
        self.tags = [tag.strip() for tag in self.tags if tag and tag.strip()]
        return self


def normalize_symbol(symbol: str) -> str:
    return symbol.strip().upper().replace("-", "").replace("/", "")


def extract_symbols_from_text(text: str) -> list[str]:
    symbols: set[str] = set()
    for token in text.replace(",", " ").replace(".", " ").split():
        cleaned = token.strip().upper()
        if cleaned.endswith("USDT") and 5 <= len(cleaned) <= 20:
            symbols.add(normalize_symbol(cleaned))
        if cleaned.startswith("$") and len(cleaned) > 1:
            symbols.add(normalize_symbol(cleaned[1:]))
    return sorted(symbols)


def from_legacy_text(text: str, author: str = "unknown", source: str = "text") -> RawKOLPost:
    symbols = extract_symbols_from_text(text)
    return RawKOLPost(author=author, text=text, symbols=symbols, source=source)


def load_posts(path: Path, input_format: str = "auto") -> list[RawKOLPost]:
    mode = path.suffix.lower().lstrip(".") if input_format == "auto" else input_format
    if mode == "json":
        return _load_json_posts(path)
    if mode in {"md", "txt"}:
        return _load_text_posts(path)
    return [from_legacy_text(path.read_text(encoding="utf-8"), source="legacy_text")]


def _load_json_posts(path: Path) -> list[RawKOLPost]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        payload = payload.get("posts", [])
    posts: list[RawKOLPost] = []
    for item in payload:
        if isinstance(item, str):
            posts.append(from_legacy_text(item))
            continue
        if isinstance(item, dict):
            text = str(item.get("text", "")).strip()
            author = str(item.get("author", "unknown"))
            symbols = item.get("symbols") or extract_symbols_from_text(text)
            posts.append(
                RawKOLPost(
                    author=author,
                    text=text,
                    created_at=item.get("created_at"),
                    url=item.get("url"),
                    likes=int(item.get("likes", 0) or 0),
                    reposts=int(item.get("reposts", 0) or 0),
                    replies=int(item.get("replies", 0) or 0),
                    views=int(item.get("views", 0) or 0),
                    symbols=[str(symbol).upper() for symbol in symbols],
                    tags=[str(tag) for tag in item.get("tags", [])] if item.get("tags") else [],
                    source=str(item.get("source", "x")),
                )
            )
    return posts


def _load_text_posts(path: Path) -> list[RawKOLPost]:
    posts: list[RawKOLPost] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        if "|" in text:
            posts.append(_parse_pipe_line(text))
        else:
            posts.append(from_legacy_text(text))
    return posts


def _parse_pipe_line(line: str) -> RawKOLPost:
    parts = [part.strip() for part in line.split("|")]
    author = parts[0] or "unknown"
    created_at = parts[1] if len(parts) > 2 else None
    return RawKOLPost(author=author, created_at=created_at, text=parts[-1], source="text")
