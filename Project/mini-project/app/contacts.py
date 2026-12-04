"""Shared address books with deterministic addresses for console-only delivery."""

import asyncio
import hashlib
import unicodedata
from typing import Protocol

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from pydantic import EmailStr, TypeAdapter


class Contacts(Protocol):
    async def sync(self, name: str, email: str | None) -> tuple[str, dict[str, str]]: ...


def normalize_name(name: str) -> tuple[str, str]:
    """Return a consistent match key and a readable display name."""
    display = " ".join(unicodedata.normalize("NFKC", name).split())
    if not display or len(display) > 100:
        raise ValueError("Recipient name must contain 1–100 characters.")
    return display.casefold(), display


def fallback_email(name_key: str) -> str:
    """Use a reserved example domain; never infer a real person's address."""
    digest = hashlib.sha256(name_key.encode("utf-8")).hexdigest()[:16]
    return f"contact-{digest}@example.com"


def validated_email(email: str | None) -> str | None:
    return str(TypeAdapter(EmailStr).validate_python(email)) if email is not None else None


class MemoryContacts:
    """Address book for isolated tests; application mode uses PostgreSQL."""

    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self._contacts: dict[str, tuple[str, str]] = {}
        self._lock = asyncio.Lock()
        for name, email in (initial or {}).items():
            key, display = normalize_name(name)
            self._contacts[key] = (display, validated_email(email) or fallback_email(key))

    async def setup(self) -> None:
        pass

    async def sync(self, name: str, email: str | None) -> tuple[str, dict[str, str]]:
        key, display = normalize_name(name)
        explicit_email = validated_email(email)
        async with self._lock:
            existing = self._contacts.get(key)
            resolved = explicit_email or (existing[1] if existing else fallback_email(key))
            self._contacts[key] = (display, resolved)
            snapshot = {value[0]: value[1] for _, value in sorted(self._contacts.items())}
            return resolved, snapshot


class PostgresContacts:
    """Persistent address book shared between graph threads."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool

    async def setup(self) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS voice_mail_contacts (
                    name_key TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    email TEXT NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )

    async def sync(self, name: str, email: str | None) -> tuple[str, dict[str, str]]:
        key, display = normalize_name(name)
        explicit_email = validated_email(email)
        candidate = explicit_email or fallback_email(key)
        async with (
            self.pool.connection() as conn,
            conn.transaction(),
            conn.cursor(row_factory=dict_row) as cursor,
        ):
            await cursor.execute(
                """
                INSERT INTO voice_mail_contacts (name_key, display_name, email)
                VALUES (%s, %s, %s)
                ON CONFLICT (name_key) DO UPDATE SET
                    display_name = EXCLUDED.display_name,
                    email = CASE WHEN %s THEN EXCLUDED.email
                                 ELSE voice_mail_contacts.email END,
                    updated_at = CURRENT_TIMESTAMP
                RETURNING email
                """,
                (key, display, candidate, explicit_email is not None),
            )
            row = await cursor.fetchone()
            if row is None:
                raise RuntimeError("Address book update returned no recipient.")
            await cursor.execute(
                "SELECT display_name, email FROM voice_mail_contacts ORDER BY name_key"
            )
            snapshot = {
                contact["display_name"]: contact["email"] for contact in await cursor.fetchall()
            }
            return row["email"], snapshot
