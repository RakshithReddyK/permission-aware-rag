from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Document:
    """A parsed source document. `text` has one paragraph per line."""

    source_id: str
    version: int
    title: str
    text: str
    source_url: str
    effective_on: date | None
    version_ended_on: date | None
    categories: frozenset[str]
    source_downloaded_on: date | None = None
