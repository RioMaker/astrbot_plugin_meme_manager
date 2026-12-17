"""Text-only shortlists from this chat and its permitted shared library."""

import re
from collections import OrderedDict
from dataclasses import dataclass, field
from time import monotonic

from .library import Actor, Library
from .media import MemeError

TOOL_NAMES = ("search_chat_memes", "send_chat_meme")
MAX_RESULTS = 6


@dataclass(frozen=True)
class Candidate:
    id: str
    label: str
    category: str
    scene: str


@dataclass
class Turn:
    """Bound to one incoming message, never shared between chat turns."""

    actor: Actor
    enabled: bool = True
    searches: int = 0
    candidates: dict[str, Candidate] = field(default_factory=dict)
    attempted: bool = False


def keywords(query: str) -> list[str]:
    if not isinstance(query, str) or not 1 <= len(query) <= 100:
        raise MemeError("请给出 1 到 5 个简短的情绪或场景关键词。")
    parts = re.split(r"[\s,，、。！!？?；;|/]+", query.casefold())
    terms = list(dict.fromkeys(p for p in parts if p))
    if not 1 <= len(terms) <= 5 or any(len(term) > 20 for term in terms):
        raise MemeError("请提供 1 到 5 个关键词，以空格分隔，每个最多 20 字。")
    return terms


class MemePicker:
    def __init__(self, library: Library):
        self.library = library
        self.sending: set[str] = set()
        self.cooldowns: OrderedDict[str, float] = OrderedDict()

    def available(self, scope: str) -> bool:
        # Store send times so a live interval change applies to pending cooldowns.
        cutoff = monotonic() - self.library.settings.ai_cooldown_seconds
        while self.cooldowns and next(iter(self.cooldowns.values())) <= cutoff:
            self.cooldowns.popitem(last=False)
        return scope not in self.sending and scope not in self.cooldowns

    def finish(self, scope: str):
        self.sending.discard(scope)
        if self.library.settings.ai_cooldown_seconds:
            self.cooldowns[scope] = monotonic()
            if len(self.cooldowns) > 4096:
                self.cooldowns.popitem(last=False)

    def has_candidates(self, scope: str) -> bool:
        with self.library.connect() as db:
            return (
                db.execute(
                    "SELECT 1 FROM memes WHERE scope IN (?,?) AND ai_allowed=1 LIMIT 1",
                    self.library.read_scopes(scope, ai=True),
                ).fetchone()
                is not None
            )

    def search(self, scope: str, query: str) -> list[Candidate]:
        terms = keywords(query)
        ranked = []
        with self.library.connect() as db:
            rows = db.execute(
                """SELECT id, label, category, ai_hint, scope, digest FROM memes
                   WHERE scope IN (?,?) AND ai_allowed=1""",
                self.library.read_scopes(scope, ai=True),
            )
            for number, label, category, hint, source, digest in rows:
                fields = (label.casefold(), category.casefold(), hint.casefold())
                hits = sum(any(term in text for text in fields) for term in terms)
                if not hits:
                    continue
                exact = sum(
                    term in fields or term in fields[0].split() for term in terms
                )
                ranked.append(
                    (
                        hits,
                        exact,
                        source == scope,
                        number,
                        digest,
                        Candidate(str(number), label, category, hint),
                    )
                )
        ranked.sort(reverse=True)
        # A group may have independently collected the same bytes before sharing.
        results = {}
        for *_, digest, candidate in ranked:
            results.setdefault(digest, candidate)
            if len(results) == MAX_RESULTS:
                break
        return list(results.values())

    def original(self, scope: str, candidate: Candidate) -> bytes:
        # An administrator may edit, disable or remove the image after search.
        with self.library.connect() as db:
            match = db.execute(
                """SELECT original FROM memes WHERE scope IN (?,?) AND id=? AND ai_allowed=1
                   AND label=? AND category=? AND ai_hint=?""",
                (
                    *self.library.read_scopes(scope, ai=True),
                    candidate.id,
                    candidate.label,
                    candidate.category,
                    candidate.scene,
                ),
            ).fetchone()
        if not match:
            raise MemeError("候选图片已变化或不可用。本轮请直接文字回复。")
        return match[0]
