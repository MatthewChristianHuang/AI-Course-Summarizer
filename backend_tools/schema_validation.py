"""Load and apply the JSON Schemas used by stored nodes and generated outlines."""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError


_SCHEMA_DIRECTORY = Path(__file__).resolve().parent.parent / "schema"
_NODE_SCHEMAS = {
    "SCHOOL": "school_node.schema.json",
    "PROGRAMME": "programme_node.schema.json",
    "COURSE": "course_node.schema.json",
    "LECTURE": "lecture_node.schema.json",
}


def _read_schema(schema_filename: str) -> dict[str, Any]:
    if Path(schema_filename).name != schema_filename:
        raise ValueError(f"Invalid schema filename: {schema_filename}")
    schema_path = _SCHEMA_DIRECTORY / schema_filename
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Could not load schema '{schema_path}': {exc}") from exc
    if not isinstance(schema, dict):
        raise RuntimeError(f"Schema '{schema_path}' must contain a JSON object.")
    return schema


def _validator_for(schema_filename: str) -> Draft202012Validator:
    schema = deepcopy(_read_schema(schema_filename))
    if schema_filename == "lecture_node.schema.json":
        schema["properties"]["parsed_data"]["properties"]["lecture_outline"] = (
            load_json_schema("lecture_summary.schema.json")
        )
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise RuntimeError(
            f"Schema '{schema_filename}' is invalid: {exc.message}"
        ) from exc
    return Draft202012Validator(schema, format_checker=FormatChecker())


def load_json_schema(schema_filename: str) -> dict[str, Any]:
    """Load a schema copy so callers cannot mutate the schema definition."""
    schema = deepcopy(_read_schema(schema_filename))
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise RuntimeError(
            f"Schema '{schema_filename}' is invalid: {exc.message}"
        ) from exc
    return schema


def validate_json_schema(
    instance: Any,
    schema_filename: str,
    description: str,
) -> None:
    """Raise ValueError with paths when an instance fails its JSON Schema."""
    errors = sorted(
        _validator_for(schema_filename).iter_errors(instance),
        key=lambda error: tuple(str(part) for part in error.absolute_path),
    )
    if not errors:
        return

    details = []
    for error in errors[:5]:
        path = "$" + "".join(
            f"[{part}]" if isinstance(part, int) else f".{part}"
            for part in error.absolute_path
        )
        details.append(f"{path}: {error.message}")
    remaining = len(errors) - len(details)
    if remaining:
        details.append(f"{remaining} additional schema error(s)")
    raise ValueError(
        f"{description} failed '{schema_filename}' validation: "
        + "; ".join(details)
    )


def validate_node(node: dict[str, Any]) -> None:
    """Validate a stored node against the schema selected by its type."""
    node_type = node.get("type")
    if not isinstance(node_type, str):
        raise ValueError(f"Unsupported stored node type: {node_type!r}.")
    schema_filename = _NODE_SCHEMAS.get(node_type)
    if schema_filename is None:
        raise ValueError(f"Unsupported stored node type: {node_type!r}.")
    validate_json_schema(node, schema_filename, f"{node_type} node")
