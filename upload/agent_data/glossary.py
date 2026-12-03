"""Confirmed personal glossary reads."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg_pool import ConnectionPool

from agent_data.pool import read_transaction
from agent_data.scope import ReadScope, bounded_limit, require_scope


@dataclass(frozen=True, slots=True)
class GlossaryTerm:
    id: int
    user_id: UUID
    term: str
    aliases: tuple[str, ...]
    description: str
    query_hit_count: int
    last_confirmed_at: datetime | None


class GlossaryRepository:
    def __init__(self, pool: ConnectionPool):
        self._pool = pool

    def top_confirmed(self, scope: ReadScope, limit: int = 30) -> list[GlossaryTerm]:
        return self.top_for_question(scope, "", limit=limit)

    def top_for_question(self, scope: ReadScope, question: str, *, limit: int = 30) -> list[GlossaryTerm]:
        return self._ranked_terms(scope, question, limit=limit)

    def meanings_at(self, scope: ReadScope, question: str, as_of: datetime) -> list[GlossaryTerm]:
        return self._ranked_terms(scope, question, as_of=as_of)

    def chat_statements_at(self, scope: ReadScope, as_of: datetime, terms: list[str], kind: str | None):
        with read_transaction(self._pool, scope) as connection:
            return connection.execute(
                "SELECT content, kind, source_date, event_date, expires_at "
                "FROM mirror_ai.chat_memory_history WHERE user_id=%s AND valid_from<=%s "
                "AND (valid_until IS NULL OR valid_until>%s) AND (expires_at IS NULL OR expires_at>%s) "
                "AND (%s::text IS NULL OR kind=%s) AND (%s::text IS NOT NULL OR EXISTS ("
                "SELECT 1 FROM unnest(%s::text[]) t(value) WHERE strpos(lower(content),lower(t.value))>0)) "
                "ORDER BY source_date DESC, valid_from DESC LIMIT 5",
                (scope.user_id, as_of, as_of, as_of, kind, kind, kind, terms),
            ).fetchall()

    def _ranked_terms(self, scope: ReadScope, question: str, *, limit: int = 30,
                      as_of: datetime | None = None) -> list[GlossaryTerm]:
        scope = require_scope(scope)
        limit = bounded_limit(limit, maximum=30, default=30)
        relation = ("mirror_ai.glossary_terms WHERE user_id = %s " if as_of is None else
                    "mirror_ai.glossary_term_history WHERE user_id = %s AND valid_from <= %s "
                    "AND (valid_until IS NULL OR valid_until > %s) ")
        parameters = (scope.user_id,) if as_of is None else (scope.user_id, as_of, as_of)
        with read_transaction(self._pool, scope) as connection:
            rows = connection.execute(
                "SELECT id, user_id, term, aliases, description, query_hit_count, last_confirmed_at "
                f"FROM {relation}"
                "ORDER BY ((term <> '' AND strpos(lower(%s), lower(term)) > 0) OR EXISTS ("
                "SELECT 1 FROM jsonb_array_elements_text(COALESCE(aliases, '[]'::jsonb)) a(value) "
                "WHERE a.value <> '' AND strpos(lower(%s), lower(a.value)) > 0"
                ")) DESC, query_hit_count DESC NULLS LAST, last_confirmed_at DESC NULLS LAST, id ASC "
                "LIMIT %s",
                (*parameters, question, question, limit),
            ).fetchall()
        return [
            GlossaryTerm(
                id=row["id"],
                user_id=row["user_id"],
                term=row["term"],
                aliases=tuple(_string_list(row["aliases"])),
                description=row["description"],
                query_hit_count=row["query_hit_count"] or 0,
                last_confirmed_at=row["last_confirmed_at"],
            )
            for row in rows
        ]


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]
