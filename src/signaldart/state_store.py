from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from signaldart.schemas import CBEvent, EventRegistry, ReplayState


_CASE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}

_STATE_NAME = "agent_state.json"
_REGISTRY_NAME = "events.jsonl"
_NEXT_STATE_NAME = "agent_state.next.json"
_NEXT_REGISTRY_NAME = "events.next.jsonl"
_PREVIOUS_REGISTRY_NAME = "events.previous.jsonl"
_PENDING_NAME = "commit.pending.json"
_PENDING_NEXT_NAME = "commit.pending.next.json"
_TRANSACTION_NAMES = (
    _NEXT_STATE_NAME,
    _NEXT_REGISTRY_NAME,
    _PREVIOUS_REGISTRY_NAME,
    _PENDING_NAME,
    _PENDING_NEXT_NAME,
)
_RESET_NAMES = (_STATE_NAME, _REGISTRY_NAME, *_TRANSACTION_NAMES)


class StateStoreError(RuntimeError):
    """Base error for replay state persistence."""


class StateValidationError(StateStoreError):
    """The requested case or candidate state violates the state contract."""


class StateCommitError(StateStoreError):
    """A state transaction failed before its commit marker became authoritative."""


class StateRecoveryError(StateStoreError):
    """Committed state could not be paired with its hash-named registry."""


class ReplayStateStore:
    """Case-scoped, crash-recoverable persistence for replay state.

    ``agent_state.json`` is the commit marker. A transaction replaces the event
    registry first and replaces the marker last. Until that final replacement,
    the previous marker remains authoritative and its registry is retained in a
    hash-verifiable recovery file.
    """

    def __init__(
        self,
        root: Path,
        *,
        fault_injector: Callable[[str], None] | None = None,
    ) -> None:
        self.root = Path(root)
        self._fault_injector = fault_injector

    def load(self, case_id: str) -> tuple[ReplayState, EventRegistry]:
        case_root = self._case_root(case_id)
        if not case_root.exists():
            return ReplayState(case_id=case_id), EventRegistry()
        self._require_real_directory(case_root)

        state_path = case_root / _STATE_NAME
        registry_path = case_root / _REGISTRY_NAME
        previous_path = case_root / _PREVIOUS_REGISTRY_NAME
        transaction_present = any(
            (case_root / name).exists() for name in _TRANSACTION_NAMES
        )

        if not state_path.exists():
            if registry_path.exists() and not transaction_present:
                raise StateRecoveryError(
                    "events.jsonl exists without an authoritative agent_state.json"
                )
            self._remove_known_files(case_root, (_REGISTRY_NAME, *_TRANSACTION_NAMES))
            self._remove_case_if_empty(case_root)
            return ReplayState(case_id=case_id), EventRegistry()

        state = self._load_committed_state(state_path, case_id)
        expected_hash = state.event_registry_sha256
        assert expected_hash is not None

        if self._file_matches_hash(registry_path, expected_hash):
            registry = self._load_registry(registry_path)
            self._remove_known_files(case_root, _TRANSACTION_NAMES)
            return state, registry

        if self._file_matches_hash(previous_path, expected_hash):
            registry = self._load_registry(previous_path)
            self._replace(previous_path, registry_path)
            self._fsync_directory(case_root)
            self._remove_known_files(case_root, _TRANSACTION_NAMES)
            return state, registry

        raise StateRecoveryError(
            "no registry file matches the committed registry hash in agent_state.json"
        )

    def commit(
        self,
        case_id: str,
        state: ReplayState,
        registry: EventRegistry,
    ) -> ReplayState:
        case_root = self._case_root(case_id)
        registry_bytes, canonical_registry = self._serialize_registry(registry)
        registry_hash = _sha256(registry_bytes)
        committed_state = self._canonicalize_candidate_state(
            case_id,
            state,
            registry_hash,
        )
        state_bytes = self._serialize_state(committed_state)

        # Resolve any prior interruption before beginning a new transaction.
        self.load(case_id)
        case_root.mkdir(parents=True, exist_ok=True)
        self._require_real_directory(case_root)

        state_path = case_root / _STATE_NAME
        registry_path = case_root / _REGISTRY_NAME
        next_state_path = case_root / _NEXT_STATE_NAME
        next_registry_path = case_root / _NEXT_REGISTRY_NAME
        previous_registry_path = case_root / _PREVIOUS_REGISTRY_NAME
        pending_path = case_root / _PENDING_NAME
        pending_next_path = case_root / _PENDING_NEXT_NAME

        had_old_state = state_path.exists()
        old_registry_hash: str | None = None
        if had_old_state:
            old_state = self._load_committed_state(state_path, case_id)
            old_registry_hash = old_state.event_registry_sha256
            assert old_registry_hash is not None
            if not self._file_matches_hash(registry_path, old_registry_hash):
                raise StateRecoveryError(
                    "authoritative registry changed after pre-commit recovery"
                )

        pending_bytes = _canonical_json_bytes(
            {
                "schema_version": "1.0",
                "case_id": case_id,
                "had_old_state": had_old_state,
                "old_registry_sha256": old_registry_hash,
                "new_registry_sha256": registry_hash,
            }
        )

        registry_replaced = False
        state_replaced = False
        try:
            self._write_fsynced(next_registry_path, registry_bytes)
            self._fault("after_events_next")
            self._write_fsynced(next_state_path, state_bytes)
            self._fault("after_state_next")
            self._write_fsynced(pending_next_path, pending_bytes)
            self._replace(pending_next_path, pending_path)
            self._fsync_directory(case_root)
            self._fault("after_pending")

            if had_old_state:
                old_registry_bytes = self._read_regular_file(registry_path)
                assert old_registry_hash is not None
                if _sha256(old_registry_bytes) != old_registry_hash:
                    raise StateRecoveryError(
                        "authoritative registry changed during commit"
                    )
                self._write_fsynced(previous_registry_path, old_registry_bytes)
            else:
                self._unlink_if_present(previous_registry_path)
            self._fault("after_previous")

            self._replace(next_registry_path, registry_path)
            registry_replaced = True
            self._fsync_directory(case_root)
            self._fault("after_registry_replace")
            self._fault("before_state_replace")

            self._replace(next_state_path, state_path)
            state_replaced = True
            self._fsync_directory(case_root)
            # A failure after this point cannot revoke the committed marker.
            try:
                self._fault("after_state_replace")
            except Exception:
                pass
        except Exception as exc:
            if state_replaced:
                self._remove_known_files(case_root, _TRANSACTION_NAMES)
                return committed_state
            rollback_error = self._restore_authoritative_registry(
                registry_path=registry_path,
                previous_registry_path=previous_registry_path,
                expected_hash=old_registry_hash,
                had_old_state=had_old_state,
                registry_replaced=registry_replaced,
            )
            if rollback_error is None:
                self._remove_known_files(case_root, _TRANSACTION_NAMES)
                self._remove_case_if_empty(case_root)
            detail = str(exc) or exc.__class__.__name__
            if rollback_error is not None:
                detail = f"{detail}; rollback failed: {rollback_error}"
            raise StateCommitError(detail) from exc

        self._remove_known_files(case_root, _TRANSACTION_NAMES)
        # Revalidate the exact registry representation returned by the serializer.
        EventRegistry.model_validate(canonical_registry.model_dump(mode="python"))
        return committed_state

    def reset(self, case_id: str) -> None:
        case_root = self._case_root(case_id)
        if not case_root.exists():
            return
        self._require_real_directory(case_root)
        self._remove_known_files(case_root, _RESET_NAMES)
        self._remove_case_if_empty(case_root)

    def _case_root(self, case_id: str) -> Path:
        if (
            not isinstance(case_id, str)
            or not _CASE_ID_PATTERN.fullmatch(case_id)
            or case_id.endswith((".", " "))
            or case_id.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES
        ):
            raise StateValidationError(
                "case_id must be one safe cross-platform path segment"
            )
        return self.root / case_id

    def _canonicalize_candidate_state(
        self,
        case_id: str,
        state: ReplayState,
        registry_hash: str,
    ) -> ReplayState:
        try:
            validated = ReplayState.model_validate(state.model_dump(mode="python"))
        except (ValidationError, TypeError, ValueError) as exc:
            raise StateValidationError(f"invalid replay state: {exc}") from exc
        if validated.case_id != case_id:
            raise StateValidationError("state case_id must match the committed case")
        if (
            validated.last_completed_stage is None
            or not validated.last_completed_stage.strip()
            or validated.last_completed_stage != validated.last_completed_stage.strip()
        ):
            raise StateValidationError("last_completed_stage is required")
        timestamp = validated.last_successful_run_at
        if timestamp is None or timestamp.utcoffset() is None:
            raise StateValidationError(
                "last_successful_run_at must be timezone-aware"
            )
        self._require_sha256("config_hash", validated.config_hash)
        self._require_sha256("manifest_hash", validated.manifest_hash)
        if (
            validated.last_run_id is None
            or not validated.last_run_id.strip()
            or validated.last_run_id != validated.last_run_id.strip()
        ):
            raise StateValidationError("last_run_id is required")
        if len(validated.processed_submission_ids) != len(
            set(validated.processed_submission_ids)
        ):
            raise StateValidationError(
                "processed_submission_ids cannot contain duplicate values"
            )
        if validated.event_registry_path not in (None, _REGISTRY_NAME):
            raise StateValidationError(
                "event_registry_path must be the canonical events.jsonl path"
            )
        if validated.event_registry_sha256 not in (None, registry_hash):
            raise StateValidationError(
                "event_registry_sha256 does not match the candidate registry"
            )

        canonical = validated.model_copy(
            update={
                "processed_submission_ids": sorted(
                    validated.processed_submission_ids
                ),
                "event_registry_path": _REGISTRY_NAME,
                "event_registry_sha256": registry_hash,
            }
        )
        try:
            return ReplayState.model_validate(canonical.model_dump(mode="python"))
        except ValidationError as exc:  # pragma: no cover - defensive revalidation
            raise StateValidationError(f"invalid canonical replay state: {exc}") from exc

    def _load_committed_state(
        self,
        path: Path,
        expected_case_id: str,
    ) -> ReplayState:
        raw = self._read_regular_file(path)
        try:
            decoded = raw.decode("utf-8")
            _strict_json_loads(decoded)
            state = ReplayState.model_validate_json(raw)
        except (UnicodeDecodeError, json.JSONDecodeError, ValidationError) as exc:
            raise StateRecoveryError(f"invalid agent_state.json: {exc}") from exc
        if state.case_id != expected_case_id:
            raise StateRecoveryError(
                "agent_state.json case_id does not match its case directory"
            )
        if (
            state.last_completed_stage is None
            or not state.last_completed_stage.strip()
            or state.last_completed_stage != state.last_completed_stage.strip()
        ):
            raise StateRecoveryError(
                "agent_state.json has no valid last_completed_stage"
            )
        timestamp = state.last_successful_run_at
        if timestamp is None or timestamp.utcoffset() is None:
            raise StateRecoveryError(
                "agent_state.json has no timezone-aware successful-run timestamp"
            )
        if state.event_registry_path != _REGISTRY_NAME:
            raise StateRecoveryError(
                "agent_state.json does not name the canonical registry path"
            )
        self._require_loaded_sha256("event_registry_sha256", state.event_registry_sha256)
        self._require_loaded_sha256("config_hash", state.config_hash)
        self._require_loaded_sha256("manifest_hash", state.manifest_hash)
        if (
            state.last_run_id is None
            or not state.last_run_id.strip()
            or state.last_run_id != state.last_run_id.strip()
        ):
            raise StateRecoveryError("agent_state.json has no valid last_run_id")
        if len(state.processed_submission_ids) != len(
            set(state.processed_submission_ids)
        ):
            raise StateRecoveryError(
                "agent_state.json processed_submission_ids contains duplicates"
            )
        if state.processed_submission_ids != sorted(
            state.processed_submission_ids
        ):
            raise StateRecoveryError(
                "agent_state.json processed_submission_ids is not canonical"
            )
        return state

    def _serialize_registry(
        self,
        registry: EventRegistry,
    ) -> tuple[bytes, EventRegistry]:
        try:
            validated = EventRegistry.model_validate(
                registry.model_dump(mode="python")
            )
            canonical = EventRegistry(
                events=sorted(validated.events, key=lambda event: event.event_id)
            )
        except (ValidationError, TypeError, ValueError) as exc:
            raise StateValidationError(f"invalid event registry: {exc}") from exc
        lines = [
            json.dumps(
                event.model_dump(mode="json"),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            for event in canonical.events
        ]
        encoded = (("\n".join(lines) + "\n") if lines else "").encode("utf-8")
        return encoded, canonical

    def _load_registry(self, path: Path) -> EventRegistry:
        raw = self._read_regular_file(path)
        if not raw:
            return EventRegistry()
        try:
            decoded = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise StateRecoveryError(f"invalid events.jsonl encoding: {exc}") from exc
        events: list[CBEvent] = []
        for line_number, line in enumerate(decoded.splitlines(), start=1):
            if not line:
                raise StateRecoveryError(
                    f"invalid events.jsonl blank line at {line_number}"
                )
            try:
                _strict_json_loads(line)
                events.append(CBEvent.model_validate_json(line))
            except (json.JSONDecodeError, ValidationError) as exc:
                raise StateRecoveryError(
                    f"invalid events.jsonl line {line_number}: {exc}"
                ) from exc
        try:
            return EventRegistry(events=events)
        except ValidationError as exc:
            raise StateRecoveryError(f"invalid events.jsonl registry: {exc}") from exc

    def _serialize_state(self, state: ReplayState) -> bytes:
        return _canonical_json_bytes(state.model_dump(mode="json"))

    def _restore_authoritative_registry(
        self,
        *,
        registry_path: Path,
        previous_registry_path: Path,
        expected_hash: str | None,
        had_old_state: bool,
        registry_replaced: bool,
    ) -> Exception | None:
        if not registry_replaced:
            return None
        try:
            if not had_old_state:
                self._unlink_if_present(registry_path)
                self._fsync_directory(registry_path.parent)
                return None
            assert expected_hash is not None
            if not self._file_matches_hash(previous_registry_path, expected_hash):
                raise StateRecoveryError(
                    "previous registry does not match the authoritative state hash"
                )
            self._replace(previous_registry_path, registry_path)
            self._fsync_directory(registry_path.parent)
            return None
        except Exception as exc:  # retained transaction files allow later recovery
            return exc

    def _require_sha256(self, field: str, value: str | None) -> None:
        if value is None or not _SHA256_PATTERN.fullmatch(value):
            raise StateValidationError(f"{field} must be a lowercase SHA-256 digest")

    def _require_loaded_sha256(self, field: str, value: str | None) -> None:
        if value is None or not _SHA256_PATTERN.fullmatch(value):
            raise StateRecoveryError(
                f"agent_state.json {field} must be a lowercase SHA-256 digest"
            )

    def _file_matches_hash(self, path: Path, expected_hash: str) -> bool:
        if not path.exists():
            return False
        try:
            return _sha256(self._read_regular_file(path)) == expected_hash
        except StateRecoveryError:
            return False

    def _write_fsynced(self, path: Path, payload: bytes) -> None:
        if path.exists() and path.is_symlink():
            raise StateCommitError(f"refusing to replace symlink: {path.name}")
        with path.open("wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())

    def _read_regular_file(self, path: Path) -> bytes:
        if path.is_symlink() or not path.is_file():
            raise StateRecoveryError(f"state path is not a regular file: {path.name}")
        try:
            stat = path.stat()
            if stat.st_nlink != 1:
                raise StateRecoveryError(
                    f"state path has multiple hard links: {path.name}"
                )
            return path.read_bytes()
        except OSError as exc:
            raise StateRecoveryError(f"cannot read state file {path.name}: {exc}") from exc

    def _require_real_directory(self, path: Path) -> None:
        if path.is_symlink() or not path.is_dir():
            raise StateValidationError(
                f"replay case state path is not a real directory: {path}"
            )

    def _replace(self, source: Path, destination: Path) -> None:
        os.replace(source, destination)

    def _fault(self, point: str) -> None:
        if self._fault_injector is not None:
            self._fault_injector(point)

    def _remove_known_files(
        self,
        case_root: Path,
        names: tuple[str, ...],
    ) -> None:
        for name in names:
            self._unlink_if_present(case_root / name)

    def _unlink_if_present(self, path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            # Cleanup files are non-authoritative. A later load/reset retries them.
            pass

    def _remove_case_if_empty(self, case_root: Path) -> None:
        try:
            case_root.rmdir()
        except OSError:
            pass

    def _fsync_directory(self, directory: Path) -> None:
        flags = os.O_RDONLY
        if hasattr(os, "O_DIRECTORY"):
            flags |= os.O_DIRECTORY
        try:
            descriptor = os.open(directory, flags)
        except OSError:
            return
        try:
            os.fsync(descriptor)
        except OSError:
            pass
        finally:
            os.close(descriptor)


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _canonical_json_bytes(value: dict[str, Any]) -> bytes:
    return (
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


def _strict_json_loads(value: str) -> Any:
    def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, item in pairs:
            if key in result:
                raise json.JSONDecodeError(
                    f"duplicate object key: {key}",
                    value,
                    0,
                )
            result[key] = item
        return result

    return json.loads(value, object_pairs_hook=reject_duplicate_keys)
