"""Small, atomic JSON-backed store for the local Flask prototype."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
from typing import Any
from uuid import uuid4

from backend_tools.schema_validation import validate_node


_STORE_LOCK = threading.RLock()


def utc_now() -> str:
    """Utility: Create a timezone-aware UTC timestamp.

    Input: None.
    Output: An ISO-8601 timestamp string."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class LocalStore:
    """Persist hierarchy nodes in a single local JSON file."""

    def __init__(self, data_dir: Path) -> None:
        """Utility: Initialize the JSON store and its local data directories.

        Input: The root data directory path.
        Output: None; creates required folders and an initial store file."""
        self.data_dir = data_dir.resolve()
        self.uploads_dir = self.data_dir / "uploads"
        self.reports_dir = self.data_dir / "reports"
        self.drafts_dir = self.data_dir / "drafts"
        self.store_path = self.data_dir / "store.json"
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        self.drafts_dir.mkdir(parents=True, exist_ok=True)
        if not self.store_path.exists():
            self._write({"nodes": []})

    def _read(self) -> dict[str, Any]:
        """Utility: Read and validate the persisted node collection.

        Input: None; reads the configured store file.
        Output: The decoded store mapping; malformed data raises RuntimeError."""
        try:
            value = json.loads(self.store_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Could not read local data store: {exc}") from exc
        if not isinstance(value, dict) or not isinstance(value.get("nodes"), list):
            raise RuntimeError("Local data store must contain a 'nodes' list.")
        if any(not isinstance(node, dict) for node in value["nodes"]):
            raise RuntimeError("Local data store contains an invalid node.")
        return value

    def _write(self, value: dict[str, Any]) -> None:
        """Utility: Atomically replace the persisted node collection.

        Input: A store mapping.
        Output: None; writes the mapping or raises RuntimeError."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        temporary_path = self.store_path.with_name(
            f".{self.store_path.name}.{uuid4().hex}.tmp"
        )
        try:
            temporary_path.write_text(
                json.dumps(value, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            os.replace(temporary_path, self.store_path)
        except OSError as exc:
            temporary_path.unlink(missing_ok=True)
            raise RuntimeError(f"Could not write local data store: {exc}") from exc

    def list_nodes(self, node_type: str | None = None) -> list[dict[str, Any]]:
        """Utility: Return all stored nodes, optionally filtered by type.

        Input: An optional node type.
        Output: The matching node mappings."""
        with _STORE_LOCK:
            nodes = self._read()["nodes"]
            if node_type is not None:
                nodes = [node for node in nodes if node.get("type") == node_type]
            return nodes

    def get_node(self, node_id: str) -> dict[str, Any] | None:
        """Utility: Find one stored node by identifier.

        Input: A node identifier.
        Output: The matching node mapping or None."""
        with _STORE_LOCK:
            return next(
                (
                    node
                    for node in self._read()["nodes"]
                    if node.get("_id") == node_id
                ),
                None,
            )

    def add_node(self, node: dict[str, Any]) -> dict[str, Any]:
        """Utility: Add a unique node to the store.

        Input: A node mapping.
        Output: The stored node; duplicate IDs raise ValueError."""
        with _STORE_LOCK:
            data = self._read()
            if any(existing.get("_id") == node.get("_id") for existing in data["nodes"]):
                raise ValueError("A node with this identifier already exists.")
            validate_node(node)
            data["nodes"].append(node)
            self._write(data)
            return node

    def update_node(self, node_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        """Utility: Update a stored node and its timestamp.

        Input: A node identifier and fields to update.
        Output: The updated node; a missing ID raises KeyError."""
        with _STORE_LOCK:
            data = self._read()
            for index, node in enumerate(data["nodes"]):
                if node.get("_id") == node_id:
                    updated = {**node, **updates, "updated_at": utc_now()}
                    validate_node(updated)
                    data["nodes"][index] = updated
                    self._write(data)
                    return updated
        raise KeyError(f"Node '{node_id}' was not found.")

    def delete_nodes(self, node_ids: set[str]) -> list[dict[str, Any]]:
        """Utility: Atomically remove a set of hierarchy nodes.

        Input: Identifiers for nodes to delete.
        Output: Removed node mappings; storage errors raise RuntimeError.
        """
        if not node_ids:
            return []
        with _STORE_LOCK:
            data = self._read()
            removed = [
                node for node in data["nodes"] if node.get("_id") in node_ids
            ]
            if not removed:
                return []
            data["nodes"] = [
                node for node in data["nodes"] if node.get("_id") not in node_ids
            ]
            self._write(data)
            return removed

    def add_draft(self, draft_id: str, draft: dict[str, Any]) -> None:
        """Utility: Atomically save an upload draft.

        Input: A validated draft ID and draft mapping.
        Output: None; storage errors raise RuntimeError."""
        with _STORE_LOCK:
            path = self._draft_path(draft_id)
            temporary_path = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
            try:
                temporary_path.write_text(
                    json.dumps(draft, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                os.replace(temporary_path, path)
            except OSError as exc:
                temporary_path.unlink(missing_ok=True)
                raise RuntimeError(f"Could not save lecture draft: {exc}") from exc

    def get_draft(self, draft_id: str) -> dict[str, Any] | None:
        """Utility: Load an upload draft if it exists.

        Input: A validated draft ID.
        Output: The draft mapping or None."""
        with _STORE_LOCK:
            path = self._draft_path(draft_id)
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return None
            except (OSError, json.JSONDecodeError) as exc:
                raise RuntimeError(f"Could not read lecture draft: {exc}") from exc
            if not isinstance(value, dict):
                raise RuntimeError("Lecture draft must contain a JSON object.")
            return value

    def delete_draft(self, draft_id: str) -> None:
        """Utility: Delete an upload draft if it exists.

        Input: A validated draft ID.
        Output: None; storage errors raise RuntimeError."""
        with _STORE_LOCK:
            try:
                self._draft_path(draft_id).unlink(missing_ok=True)
            except OSError as exc:
                raise RuntimeError(f"Could not delete lecture draft: {exc}") from exc

    def list_drafts(self) -> list[tuple[str, dict[str, Any]]]:
        """Utility: Read all valid persisted upload drafts.

        Input: None; reads JSON files from the draft directory.
        Output: Draft identifier/mapping pairs; malformed files raise RuntimeError.
        """
        drafts: list[tuple[str, dict[str, Any]]] = []
        with _STORE_LOCK:
            try:
                paths = list(self.drafts_dir.glob("*.json"))
            except OSError as exc:
                raise RuntimeError(f"Could not list lecture drafts: {exc}") from exc
            for path in paths:
                draft_id = path.stem
                try:
                    self._draft_path(draft_id)
                    value = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError, ValueError) as exc:
                    raise RuntimeError(
                        f"Could not read lecture draft '{path.name}': {exc}"
                    ) from exc
                if not isinstance(value, dict):
                    raise RuntimeError(
                        f"Lecture draft '{path.name}' must contain a JSON object."
                    )
                drafts.append((draft_id, value))
        return drafts

    def _draft_path(self, draft_id: str) -> Path:
        """Utility: Resolve a draft ID to its local JSON file.

        Input: A 32-character hexadecimal draft ID.
        Output: The draft file path; invalid IDs raise ValueError."""
        if len(draft_id) != 32 or any(
            character not in "0123456789abcdef" for character in draft_id.lower()
        ):
            raise ValueError("Invalid lecture draft identifier.")
        return self.drafts_dir / f"{draft_id}.json"

    @staticmethod
    def new_id() -> str:
        """Utility: Generate a new random store identifier.

        Input: None.
        Output: A 32-character hexadecimal identifier."""
        return uuid4().hex
