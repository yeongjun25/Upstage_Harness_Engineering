"""Validated, case-scoped JSON cache used by optional AI adapters.

The cache deliberately stores only the application's validated payload, never a
provider response.  A record is treated as a miss when any byte-level or schema
check fails; corrupt records are left untouched for inspection.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeVar

from jsonschema import ValidationError as JsonSchemaValidationError
from jsonschema import validate as validate_json_schema
from pydantic import BaseModel, ValidationError

from .schemas import WarningCode


ModelT = TypeVar("ModelT", bound=BaseModel)
_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9_.-]+$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class CacheLookup:
    """A cache payload and the non-fatal warnings produced while reading it."""

    payload: BaseModel | None
    warning_codes: tuple[WarningCode, ...] = ()


def canonical_json_bytes(value: Any) -> bytes:
    """Encode JSON deterministically before hashing or writing it."""
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def payload_sha256(payload: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


class ValidatedJsonCache:
    """Small file cache with a fixed Replay case namespace layout."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def cache_path(self, case_id: str, namespace: str, cache_key: str) -> Path:
        self._require_safe_segment(case_id, "case_id")
        self._require_safe_segment(namespace, "namespace")
        if not _SHA256.fullmatch(cache_key):
            raise ValueError("cache_key must be a lowercase SHA-256 hex digest")
        cases_root = (self.root / "replay" / "cases").resolve()
        case_segment = case_id
        case_root = (cases_root / case_segment).resolve()
        namespaces_root = (case_root / "ai_cache").resolve()
        namespace_root = (namespaces_root / namespace).resolve()
        path = (namespace_root / f"{cache_key}.json").resolve()
        if len(os.fspath(path)) >= 260:
            case_segment = (
                "h-"
                + hashlib.sha256(case_id.encode("utf-8")).hexdigest()[:32]
            )
            case_root = (cases_root / case_segment).resolve()
            namespaces_root = (case_root / "ai_cache").resolve()
            namespace_root = (namespaces_root / namespace).resolve()
            path = (namespace_root / f"{cache_key}.json").resolve()
        if case_root.parent != cases_root:
            raise ValueError("case_id resolves outside the Replay cases root")
        if namespace_root.parent != namespaces_root:
            raise ValueError("namespace resolves outside the case cache root")
        if path.parent != namespace_root:
            raise ValueError("cache key resolves outside its namespace")
        return path

    def read(
        self,
        case_id: str,
        namespace: str,
        cache_key: str,
        schema_version: str,
        adapter_version: str,
        model_type: type[ModelT],
        *,
        json_schema: dict[str, Any] | None = None,
        expected_submission_id: str | None = None,
    ) -> CacheLookup:
        """Return a fully revalidated model or a non-fatal cache miss."""
        path = self.cache_path(case_id, namespace, cache_key)
        if not path.is_file():
            return CacheLookup(None)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("cache record must be an object")
            payload = raw.get("payload")
            if not isinstance(payload, dict):
                raise ValueError("cache payload must be an object")
            if raw.get("cache_key") != cache_key:
                raise ValueError("cache key metadata mismatch")
            if raw.get("schema_version") != schema_version:
                raise ValueError("schema version metadata mismatch")
            if raw.get("adapter_version") != adapter_version:
                raise ValueError("adapter version metadata mismatch")
            if raw.get("payload_sha256") != payload_sha256(payload):
                raise ValueError("payload digest mismatch")
            validated_at = datetime.fromisoformat(str(raw.get("validated_at")))
            if validated_at.tzinfo is None or validated_at.utcoffset() is None:
                raise ValueError("validated_at must be timezone aware")
            validate_json_schema(instance=payload, schema=json_schema or model_type.model_json_schema())
            # JSON parsing is intentional here: strict exchange models accept
            # enum/date/Decimal values in their JSON representation, while a
            # Python-mode validation would incorrectly reject those strings.
            model = model_type.model_validate_json(canonical_json_bytes(payload))
            if expected_submission_id is not None and getattr(model, "submission_id", None) != expected_submission_id:
                raise ValueError("cached submission_id does not match request")
            return CacheLookup(model)
        except (OSError, ValueError, TypeError, json.JSONDecodeError, ValidationError, JsonSchemaValidationError):
            return CacheLookup(None, (WarningCode.AI_CACHE_INVALID,))

    def write(
        self,
        case_id: str,
        namespace: str,
        cache_key: str,
        schema_version: str,
        adapter_version: str,
        payload: BaseModel,
        *,
        json_schema: dict[str, Any] | None = None,
    ) -> bool:
        """Atomically persist an already-valid internal payload.

        A pre-existing corrupt file is intentionally not replaced: it is evidence
        of an invalid cache and must not become indistinguishable from a good one.
        """
        serialized = payload.model_dump(mode="json")
        validate_json_schema(
            instance=serialized,
            schema=json_schema or type(payload).model_json_schema(),
        )
        # Revalidate after JSON conversion so Decimal/date behaviour cannot bypass
        # the same contract used by cache reads.
        type(payload).model_validate_json(canonical_json_bytes(serialized))
        path = self.cache_path(case_id, namespace, cache_key)
        record = {
            "cache_key": cache_key,
            "schema_version": schema_version,
            "adapter_version": adapter_version,
            "payload_sha256": payload_sha256(serialized),
            "validated_at": datetime.now(timezone.utc).isoformat(),
            "payload": serialized,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".cache-",
            suffix=".tmp",
            dir=path.parent,
        )
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(canonical_json_bytes(record))
                stream.flush()
                os.fsync(stream.fileno())
            try:
                # A hard-link publish creates the destination atomically and
                # fails if *anything* already occupies it.  Unlike replace(),
                # this cannot overwrite corrupt evidence or a concurrent writer.
                os.link(temporary_name, path)
            except FileExistsError:
                expected_submission_id = getattr(payload, "submission_id", None)
                existing = self.read(
                    case_id,
                    namespace,
                    cache_key,
                    schema_version,
                    adapter_version,
                    type(payload),
                    json_schema=json_schema,
                    expected_submission_id=expected_submission_id,
                )
                return existing.payload == payload
        finally:
            if os.path.exists(temporary_name):
                os.unlink(temporary_name)
        return True

    @staticmethod
    def _require_safe_segment(value: str, name: str) -> None:
        if value in {".", ".."} or not _SAFE_SEGMENT.fullmatch(value):
            raise ValueError(f"{name} contains an unsafe path segment")
