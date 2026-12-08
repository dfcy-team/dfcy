"""Deterministic compatibility fingerprints for OSS migration prerequisites.

This module is deliberately pure: callers supply already-collected schema and
source hashes. It performs no database, filesystem, network, or runtime probes.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any


FORMAT = "migration-compatibility.v1"
TABLES = (
    "supply_chain_replenishmentcalculationrow",
    "supply_chain_replenishmentcalculationjob",
    "influencers_tiktokvideosyncevidence",
    "supply_chain_paymentvoucher",
)
CODE_PATHS = (
    "apps/supply_chain/django_evidence.py",
    "apps/supply_chain/evidence_codec.py",
    "apps/supply_chain/job_evidence.py",
    "apps/supply_chain/raw_adapter.py",
    "apps/supply_chain/snapshot_payload.py",
    "apps/supply_chain/payment_voucher_storage.py",
    "apps/supply_chain/payment_voucher_migration.py",
    "apps/influencers/evidence_oss_migration.py",
)
ALIASES = {
    "PAYMENT_VOUCHER_STORAGE_ALIAS": "raw_oss",
    "TIKTOK_VIDEO_EVIDENCE_STORAGE_ALIAS": "raw_oss",
}
_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")
_ITEM_REQUIRED = {
    "columns": {"name", "type", "nullable", "collation"},
    "indexes": {"name", "columns", "unique"},
    "foreign_keys": {
        "name", "columns", "referenced_table", "referenced_columns",
        "update_rule", "delete_rule",
    },
    "triggers": {"name", "timing", "event", "statement_sha256"},
}


def _json_value(value: Any, where: str = "value") -> None:
    """Reject values JSON cannot represent deterministically."""
    if value is None or type(value) in (str, bool, int):
        return
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError(f"non-finite number at {where}")
        return
    if type(value) is list:
        for i, item in enumerate(value):
            _json_value(item, f"{where}[{i}]")
        return
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError(f"non-string object key at {where}")
            _json_value(item, f"{where}.{key}")
        return
    raise ValueError(f"non-JSON value at {where}")


def _canonical(value: Any) -> str:
    _json_value(value)
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _normalize_schema(schema: Any) -> dict[str, dict[str, list[dict[str, Any]]]]:
    if type(schema) is not dict:
        raise ValueError("schema must be an object keyed by table name")
    missing = sorted(set(TABLES) - schema.keys())
    if missing:
        raise ValueError("missing required tables")
    normalized: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for table in TABLES:
        table_data = schema[table]
        if type(table_data) is not dict or set(table_data) != set(_ITEM_REQUIRED):
            raise ValueError(f"invalid schema sections for {table}")
        normalized[table] = {}
        for section, required in _ITEM_REQUIRED.items():
            items = table_data[section]
            if type(items) is not list:
                raise ValueError(f"{table}.{section} must be a list")
            seen: set[str] = set()
            copied: list[dict[str, Any]] = []
            for item in items:
                if type(item) is not dict or not required.issubset(item):
                    raise ValueError(f"invalid item in {table}.{section}")
                name = item.get("name")
                if type(name) is not str or not name:
                    raise ValueError(f"invalid name in {table}.{section}")
                if name in seen:
                    raise ValueError(f"duplicate name in {table}.{section}")
                seen.add(name)
                _json_value(item, f"{table}.{section}.{name}")
                copied.append(item.copy())
            copied.sort(key=_canonical)
            normalized[table][section] = copied
    # Ignore unrelated tables, while still rejecting non-JSON values supplied
    # for the relevant tables above.
    return normalized


def _normalize_code(code_sha256: Any) -> dict[str, str]:
    if type(code_sha256) is not dict:
        raise ValueError("code_sha256 must be an object keyed by source path")
    missing = sorted(set(CODE_PATHS) - code_sha256.keys())
    if missing:
        raise ValueError("missing required source paths")
    result: dict[str, str] = {}
    for path in CODE_PATHS:
        digest = code_sha256[path]
        if type(digest) is not str or not _HEX64.fullmatch(digest):
            raise ValueError(f"invalid SHA-256 for {path}")
        result[path] = digest.lower()
    return result


def _normalize_aliases(aliases: Any) -> dict[str, str]:
    if type(aliases) is not dict or aliases != ALIASES:
        raise ValueError("aliases must exactly match the required raw_oss aliases")
    _json_value(aliases, "aliases")
    return dict(ALIASES)


def _digest(body: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()


def make_contract(schema: Any, code_sha256: Any, aliases: Any) -> dict[str, Any]:
    """Build a versioned digest from relevant, already-collected metadata."""
    body = {
        "format": FORMAT,
        "schema": _normalize_schema(schema),
        "code_sha256": _normalize_code(code_sha256),
        "aliases": _normalize_aliases(aliases),
    }
    return {**body, "digest": _digest(body)}


def _validate_contract(contract: Any) -> dict[str, Any]:
    if type(contract) is not dict or set(contract) != {
        "format", "schema", "code_sha256", "aliases", "digest"
    }:
        raise ValueError("invalid contract structure")
    if contract["format"] != FORMAT:
        raise ValueError("unsupported contract format")
    body = {
        "format": FORMAT,
        "schema": _normalize_schema(contract["schema"]),
        "code_sha256": _normalize_code(contract["code_sha256"]),
        "aliases": _normalize_aliases(contract["aliases"]),
    }
    digest = contract["digest"]
    if type(digest) is not str or not _HEX64.fullmatch(digest):
        raise ValueError("invalid contract digest")
    if digest.lower() != _digest(body):
        raise ValueError("contract digest does not match its contents")
    return body


def compare_contract(expected: Any, current: Any) -> dict[str, Any]:
    """Compare validated contracts and return counts and identifiers only."""
    left = _validate_contract(expected)
    right = _validate_contract(current)
    changed_tables = [
        table for table in TABLES
        if _canonical(left["schema"][table]) != _canonical(right["schema"][table])
    ]
    changed_code_paths = [
        path for path in CODE_PATHS
        if left["code_sha256"][path] != right["code_sha256"][path]
    ]
    changed_aliases = [
        key for key in ALIASES if left["aliases"][key] != right["aliases"][key]
    ]
    schema_diff_count = len(changed_tables)
    code_diff_count = len(changed_code_paths)
    alias_diff_count = len(changed_aliases)
    return {
        "status": "compatible" if not (schema_diff_count or code_diff_count or alias_diff_count) else "incompatible",
        "schema_diff_count": schema_diff_count,
        "code_diff_count": code_diff_count,
        "alias_diff_count": alias_diff_count,
        "changed_tables": changed_tables,
        "changed_code_paths": changed_code_paths,
    }
