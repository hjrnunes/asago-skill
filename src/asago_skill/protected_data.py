"""Read and validate a protected-data-v1 file before init-custom snapshots it."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from .workspace import InputError

SCHEMA_VERSION = "protected-data-v1"
SNAPSHOT_REL = "protected-data.json"


def load_document(path: Path) -> dict:
    """Return the validated document as plain data (JSON or YAML in, JSON-ready out).

    Uses the artifact generator's own validator when it is installed; the light install
    falls back to checking the schema version and the entry list.
    """
    path = Path(path).expanduser()
    if not path.is_file():
        raise InputError(f"protected-data: {path} is not a readable file")
    try:
        from asago_artifact_generator.protected_data import load_protected_data
    except ImportError:
        load_protected_data = None
    if load_protected_data is not None:
        try:
            load_protected_data(path)
        except ValueError as exc:
            raise InputError(f"protected-data: {exc}") from exc
    suffix = path.suffix.lower()
    if suffix not in (".json", ".yaml", ".yml"):
        raise InputError(f"protected-data: {path} must be a .json, .yaml or .yml file")
    try:
        text = path.read_text(encoding="utf-8")
        document = json.loads(text) if suffix == ".json" else yaml.safe_load(text)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise InputError(f"protected-data: {path} is not readable ({exc})") from exc
    if not isinstance(document, dict) or document.get("schema_version") != SCHEMA_VERSION:
        raise InputError(f"protected-data: schema_version must be {SCHEMA_VERSION!r}")
    entries = document.get("entries")
    if not isinstance(entries, list) or not entries:
        raise InputError("protected-data: entries must be a non-empty list")
    try:
        json.dumps(document)
    except TypeError as exc:
        raise InputError(f"protected-data: {path} is not plain data ({exc})") from exc
    return document
