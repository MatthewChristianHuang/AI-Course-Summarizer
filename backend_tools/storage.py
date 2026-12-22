"""Storage interface and provider selection for application data."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4


class DataStore(Protocol):
    """Operations required by the Flask app's structured data store."""

    data_dir: Path
    uploads_dir: Path
    reports_dir: Path
    drafts_dir: Path

    def list_nodes(self, node_type: str | None = None) -> list[dict[str, Any]]: ...

    def get_node(self, node_id: str) -> dict[str, Any] | None: ...

    def add_node(self, node: dict[str, Any]) -> dict[str, Any]: ...

    def update_node(
        self,
        node_id: str,
        updates: dict[str, Any],
    ) -> dict[str, Any]: ...

    def delete_nodes(self, node_ids: set[str]) -> list[dict[str, Any]]: ...

    def add_draft(self, draft_id: str, draft: dict[str, Any]) -> None: ...

    def get_draft(self, draft_id: str) -> dict[str, Any] | None: ...

    def delete_draft(self, draft_id: str) -> None: ...

    def list_drafts(self) -> list[tuple[str, dict[str, Any]]]: ...


def new_id() -> str:
    """Return a random 32-character identifier shared by storage adapters."""
    return uuid4().hex


def utc_now() -> str:
    """Return a timezone-aware ISO-8601 timestamp."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def create_store(data_dir: Path) -> DataStore:
    """Select the structured-data provider in one place.

    Uploaded documents and generated reports remain filesystem assets. To add
    another database, implement DataStore and select its adapter here.
    """
    from backend_tools.local_store import LocalStore

    return LocalStore(data_dir)
