"""Cursor pagination for list endpoints: `{data, next_cursor, has_more}`.

The cursor is opaque to clients. For the prototype it encodes an offset into the sorted
result (as the mock does); every list query orders by a unique key last, so pages are
stable while the data doesn't change.
"""

import base64
import binascii
import json
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel
from sqlalchemy import Select
from sqlalchemy.orm import Session

from .problems import ProblemError

DEFAULT_LIMIT = 25
MAX_LIMIT = 100


def escape_like(text: str) -> str:
    """Escape `text` for a LIKE pattern that uses backslash as the escape character."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def encode_cursor(offset: int) -> str:
    raw = json.dumps({"o": offset}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def decode_cursor(cursor: str) -> int:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        offset = json.loads(base64.urlsafe_b64decode(padded))["o"]
    except (binascii.Error, ValueError, KeyError, TypeError) as exc:
        raise ProblemError(
            400, "invalid_cursor", "Invalid cursor", "Pass the next_cursor from a previous page."
        ) from exc
    if not isinstance(offset, int) or offset < 0:
        raise ProblemError(
            400, "invalid_cursor", "Invalid cursor", "Pass the next_cursor from a previous page."
        )
    return offset


def paginate(
    session: Session,
    stmt: Select[Any],
    *,
    limit: int,
    cursor: str | None,
    convert: Callable[[Any], BaseModel],
) -> dict[str, Any]:
    """Run `stmt` for one page. `convert` gets an entity (one selected column) or a row."""
    offset = decode_cursor(cursor) if cursor else 0
    paged = stmt.offset(offset).limit(limit + 1)
    if len(stmt.column_descriptions) == 1:
        rows: list[Any] = list(session.scalars(paged))
    else:
        rows = list(session.execute(paged))
    has_more = len(rows) > limit
    return {
        "data": [convert(row).model_dump(mode="json") for row in rows[:limit]],
        "next_cursor": encode_cursor(offset + limit) if has_more else None,
        "has_more": has_more,
    }
