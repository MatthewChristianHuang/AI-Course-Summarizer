"""Small, atomic JSON-backed store for the local Flask prototype."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
from typing import Any
from uuid import uuid4


_STORE_LOCK = threading.RLock()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class LocalStore:
    """Persist hierarchy nodes in a single local JSON file."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir.resolve()
        self.uploads_dir = self.data_dir / "uploads"
        self.reports_dir = self.data_dir / "reports"
        self.store_path = self.data_dir / "store.json"
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        if not self.store_path.exists():
            self._write({"nodes": []})

    def _read(self) -> dict[str, Any]:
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
        with _STORE_LOCK:
            nodes = self._read()["nodes"]
            if node_type is not None:
                nodes = [node for node in nodes if node.get("type") == node_type]
            return nodes

    def get_node(self, node_id: str) -> dict[str, Any] | None:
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
        with _STORE_LOCK:
            data = self._read()
            if any(existing.get("_id") == node.get("_id") for existing in data["nodes"]):
                raise ValueError("A node with this identifier already exists.")
            data["nodes"].append(node)
            self._write(data)
            return node

    def update_node(self, node_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        with _STORE_LOCK:
            data = self._read()
            for index, node in enumerate(data["nodes"]):
                if node.get("_id") == node_id:
                    updated = {**node, **updates, "updated_at": utc_now()}
                    data["nodes"][index] = updated
                    self._write(data)
                    return updated
        raise KeyError(f"Node '{node_id}' was not found.")

    @staticmethod
    def new_id() -> str:
        return uuid4().hex

