from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import stat
import struct
import time
from contextlib import contextmanager
from collections.abc import Callable
from pathlib import Path
from typing import Any, Iterator

from pydantic import ValidationError

from signaldart.schemas import (
    CBEvent,
    CBSubmissionSnapshot,
    EventRegistry,
    F5_CANONICAL_PATHS,
    ReplayState,
    WarningCode,
)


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
_RESET_STATE_BACKUP_NAME = "agent_state.reset.json"
_RESET_REGISTRY_BACKUP_NAME = "events.reset.jsonl"
_TRANSACTION_NAMES = (
    _NEXT_STATE_NAME,
    _NEXT_REGISTRY_NAME,
    _PREVIOUS_REGISTRY_NAME,
    _PENDING_NAME,
    _PENDING_NEXT_NAME,
)
_RESET_TRANSACTION_NAMES = (
    _RESET_STATE_BACKUP_NAME,
    _RESET_REGISTRY_BACKUP_NAME,
)
_RESET_NAMES = (
    _STATE_NAME,
    _REGISTRY_NAME,
    *_TRANSACTION_NAMES,
    *_RESET_TRANSACTION_NAMES,
)
_LOCK_DIRECTORY_NAME = ".locks"
_RUN_LOCK_DIRECTORY_NAME = ".run-locks"
_EXPECTED_STATE_UNSET = object()


def _snapshot_path_value(
    snapshot: CBSubmissionSnapshot,
    path: str,
    *,
    json_mode: bool = False,
) -> Any:
    value: Any = snapshot.model_dump(
        mode="json" if json_mode else "python"
    )
    for component in path.split("."):
        value = value[component] if value is not None else None
    return value


def _is_new_document_source(source: Any, submission_id: str) -> bool:
    return (
        source is not None
        and source.source_type == "document_ai"
        and source.source_submission_id == submission_id
        and (
            source.page is not None
            or bool(source.section and source.section.strip())
        )
    )


def _is_document_before_transition(
    current: CBSubmissionSnapshot,
    candidate: CBSubmissionSnapshot,
    *,
    source_submission_id: str,
) -> bool:
    if (
        current.submission_id != candidate.submission_id
        or current.corp_code != candidate.corp_code
        or current.receipt_date != candidate.receipt_date
    ):
        return False

    current_conflicts = {
        conflict.field_path: conflict for conflict in current.conflicts
    }
    new_conflicts = [
        conflict
        for conflict in candidate.conflicts
        if conflict.field_path not in current_conflicts
    ]
    adopted_paths = [
        path
        for path in F5_CANONICAL_PATHS
        if candidate.sources.get(path) != current.sources.get(path)
        and _is_new_document_source(
            candidate.sources.get(path),
            source_submission_id,
        )
    ]
    if not new_conflicts and not adopted_paths:
        return False

    payload = current.model_dump(mode="python")
    presence = dict(current.field_presence)
    sources = dict(current.sources)
    conflicts = dict(current_conflicts)
    raw_values = dict(current.raw_values)
    warnings = list(current.warning_codes)

    for conflict in new_conflicts:
        path = conflict.field_path
        current_source = current.sources.get(path)
        if (
            not current.field_presence[path]
            or current_source is None
            or conflict.structured_candidate.value
            != _snapshot_path_value(current, path, json_mode=True)
            or conflict.structured_candidate.source != current_source
            or not _is_new_document_source(
                conflict.document_candidate.source,
                source_submission_id,
            )
        ):
            return False
        _clear_snapshot_path_payload(
            payload,
            path,
            presence,
            sources,
            raw_values,
        )
        presence[path] = True
        sources.pop(path, None)
        conflicts[path] = conflict
        if (
            WarningCode.STRUCTURED_DOCUMENT_CONFLICT
            not in warnings
        ):
            warnings.append(WarningCode.STRUCTURED_DOCUMENT_CONFLICT)

    for path in sorted(
        adopted_paths,
        key=lambda item: (item != "collateral.exists", item),
    ):
        value = _snapshot_path_value(candidate, path)
        if (
            presence[path]
            or path in conflicts
            or not _set_snapshot_path_payload(payload, path, value)
        ):
            return False
        presence[path] = True
        sources[path] = candidate.sources[path]
        if path not in candidate.raw_values:
            return False
        expected_raw_value = _snapshot_path_value(
            candidate,
            path,
            json_mode=True,
        )
        if (
            path == "counterparty_metadata"
            and value == {}
            and candidate.raw_values.get(path) is None
        ):
            expected_raw_value = None
        if candidate.raw_values.get(path) != expected_raw_value:
            return False
        raw_values[path] = expected_raw_value

    payload["field_presence"] = presence
    payload["sources"] = sources
    payload["conflicts"] = list(conflicts.values())
    payload["raw_values"] = raw_values
    payload["warning_codes"] = warnings
    try:
        expected = CBSubmissionSnapshot.model_validate(payload)
    except (ValidationError, TypeError, ValueError):
        return False
    return expected == candidate


def _set_snapshot_path_payload(
    payload: dict[str, Any],
    path: str,
    value: Any,
) -> bool:
    parts = path.split(".")
    if len(parts) == 1:
        payload[path] = (
            {}
            if path == "counterparty_metadata" and value is None
            else value
        )
        return True
    root, leaf = parts
    nested = payload.get(root)
    if root == "use_of_proceeds":
        if not isinstance(nested, dict):
            return False
        nested[leaf] = value
        return True
    if root == "collateral":
        if nested is None:
            if leaf != "exists":
                return False
            if value is None:
                payload[root] = None
                return True
            nested = {
                "exists": value,
                "collateral_type": None,
                "amount_krw": None,
                "provider": None,
                "beneficiary": None,
                "release_condition": None,
                "change_reason": None,
            }
            payload[root] = nested
        if not isinstance(nested, dict):
            return False
        nested[leaf] = value
        return True
    return False


def _clear_snapshot_path_payload(
    payload: dict[str, Any],
    path: str,
    presence: dict[str, bool],
    sources: dict[str, Any],
    raw_values: dict[str, Any],
) -> None:
    parts = path.split(".")
    if len(parts) == 1:
        payload[path] = {} if path == "counterparty_metadata" else None
        return
    root, leaf = parts
    nested = payload.get(root)
    if root == "collateral" and leaf == "exists":
        payload[root] = None
        for candidate_path in tuple(presence):
            if candidate_path.startswith("collateral."):
                presence[candidate_path] = False
                sources.pop(candidate_path, None)
                raw_values.pop(candidate_path, None)
        return
    if isinstance(nested, dict):
        nested[leaf] = None


def _is_immediate_document_enrichment(
    current: CBEvent,
    candidate: CBEvent,
) -> bool:
    prefix_length = len(current.snapshot_history)
    if (
        candidate.event_id != current.event_id
        or candidate.corp_code != current.corp_code
        or candidate.original_submission_id
        != current.original_submission_id
        or len(candidate.snapshot_history) <= prefix_length
        or candidate.submission_ids[:prefix_length]
        != current.submission_ids
        or candidate.snapshot_history[: prefix_length - 1]
        != current.snapshot_history[: prefix_length - 1]
    ):
        return False
    first_appended = candidate.snapshot_history[prefix_length]
    return _is_document_before_transition(
        current.snapshot_history[-1],
        candidate.snapshot_history[prefix_length - 1],
        source_submission_id=first_appended.submission_id,
    )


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
        with self._case_lock(case_id):
            return self._load_unlocked(case_id)

    def _load_unlocked(self, case_id: str) -> tuple[ReplayState, EventRegistry]:
        case_root = self._case_root(case_id)
        if not case_root.exists():
            return ReplayState(case_id=case_id), EventRegistry()
        self._require_real_directory(case_root)

        state_path = case_root / _STATE_NAME
        registry_path = case_root / _REGISTRY_NAME
        previous_path = case_root / _PREVIOUS_REGISTRY_NAME
        if self._recover_reset_transaction(
            case_root=case_root,
            state_path=state_path,
            registry_path=registry_path,
        ):
            return ReplayState(case_id=case_id), EventRegistry()
        transaction_present = any(
            (case_root / name).exists() for name in _TRANSACTION_NAMES
        )

        if not state_path.exists():
            if registry_path.exists() and not transaction_present:
                raise StateRecoveryError(
                    "events.jsonl exists without an authoritative agent_state.json"
                )
            try:
                self._remove_known_files(
                    case_root,
                    (_STATE_NAME, _REGISTRY_NAME, *_TRANSACTION_NAMES),
                    strict=True,
                )
            except StateValidationError as exc:
                raise StateRecoveryError(
                    "could not remove interrupted first-commit state"
                ) from exc
            if any(
                os.path.lexists(os.fspath(case_root / name))
                for name in (_STATE_NAME, _REGISTRY_NAME, *_TRANSACTION_NAMES)
            ):
                raise StateRecoveryError(
                    "interrupted first-commit state could not be removed"
                )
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
        *,
        expected_state: ReplayState | object = _EXPECTED_STATE_UNSET,
    ) -> ReplayState:
        with self._case_lock(case_id):
            return self._commit_unlocked(
                case_id,
                state,
                registry,
                expected_state=expected_state,
            )

    def _commit_unlocked(
        self,
        case_id: str,
        state: ReplayState,
        registry: EventRegistry,
        *,
        expected_state: ReplayState | object,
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
        current_state, current_registry = self._load_unlocked(case_id)
        if expected_state is not _EXPECTED_STATE_UNSET:
            if not isinstance(expected_state, ReplayState):
                raise StateValidationError(
                    "expected_state must be a ReplayState"
                )
            try:
                canonical_expected = ReplayState.model_validate(
                    expected_state.model_dump(mode="python")
                )
            except (ValidationError, TypeError, ValueError) as exc:
                raise StateValidationError(
                    f"invalid expected_state: {exc}"
                ) from exc
            if current_state != canonical_expected:
                raise StateCommitError(
                    "stale commit: authoritative state differs from expected_state"
                )
        self._reject_stale_candidate(
            current_state,
            current_registry,
            committed_state,
            canonical_registry,
        )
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
            state_replaced = state_replaced or self._file_matches_hash(
                state_path,
                _sha256(state_bytes),
            )
            if state_replaced and self._file_matches_hash(
                registry_path,
                registry_hash,
            ):
                self._remove_known_files(case_root, _TRANSACTION_NAMES)
                return committed_state
            if state_replaced:
                raise StateCommitError(
                    "committed state marker has no matching registry after "
                    f"replacement failure: {exc}"
                ) from exc
            registry_replaced = registry_replaced or (
                (
                    had_old_state
                    and old_registry_hash is not None
                    and not self._file_matches_hash(
                        registry_path,
                        old_registry_hash,
                    )
                )
                or (
                    not had_old_state
                    and os.path.lexists(os.fspath(registry_path))
                )
            )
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
        with self._case_lock(case_id):
            self._reset_unlocked(case_id)

    @contextmanager
    def run_lock(self, case_id: str) -> Iterator[None]:
        """Serialize the full Replay pipeline for one case across processes."""

        with self._named_lock(case_id, _RUN_LOCK_DIRECTORY_NAME):
            yield

    def _reset_unlocked(self, case_id: str) -> None:
        case_root = self._case_root(case_id)
        if not case_root.exists():
            return
        self._require_real_directory(case_root)

        current_state, _ = self._load_unlocked(case_id)
        state_path = case_root / _STATE_NAME
        registry_path = case_root / _REGISTRY_NAME
        reset_state_path = case_root / _RESET_STATE_BACKUP_NAME
        reset_registry_path = case_root / _RESET_REGISTRY_BACKUP_NAME
        if current_state.last_completed_stage is None:
            self._remove_known_files(
                case_root,
                (*_TRANSACTION_NAMES, *_RESET_TRANSACTION_NAMES),
            )
            self._remove_case_if_empty(case_root)
            return

        try:
            state_bytes = self._read_regular_file(state_path)
            registry_bytes = self._read_regular_file(registry_path)
            self._write_fsynced(reset_state_path, state_bytes)
            self._write_fsynced(reset_registry_path, registry_bytes)
            self._fsync_directory(case_root)
            self._fault("after_reset_backups")
            self._unlink_if_present(state_path, strict=True)
            self._fault("after_reset_state_unlink")
            self._unlink_if_present(registry_path, strict=True)
        except Exception as exc:
            rollback_error: Exception | None = None
            if (
                not os.path.lexists(os.fspath(state_path))
                and os.path.lexists(os.fspath(registry_path))
                and os.path.lexists(os.fspath(reset_state_path))
            ):
                try:
                    self._replace(reset_state_path, state_path)
                    self._fsync_directory(case_root)
                except Exception as rollback_exc:
                    rollback_error = rollback_exc
            if (
                os.path.lexists(os.fspath(state_path))
                and os.path.lexists(os.fspath(registry_path))
            ):
                self._remove_known_files(case_root, _RESET_TRANSACTION_NAMES)
            detail = str(exc) or exc.__class__.__name__
            if rollback_error is not None:
                detail = f"{detail}; rollback failed: {rollback_error}"
            raise StateValidationError(f"reset failed: {detail}") from exc

        # Both authoritative names are absent: reset is logically committed.
        # Backup cleanup is retryable and must not turn a committed reset into
        # an unrecoverable half-state.
        self._remove_known_files(
            case_root,
            (*_TRANSACTION_NAMES, *_RESET_TRANSACTION_NAMES),
        )
        self._fsync_directory(case_root)
        self._remove_case_if_empty(case_root)

    def _recover_reset_transaction(
        self,
        *,
        case_root: Path,
        state_path: Path,
        registry_path: Path,
    ) -> bool:
        reset_state_path = case_root / _RESET_STATE_BACKUP_NAME
        reset_registry_path = case_root / _RESET_REGISTRY_BACKUP_NAME
        reset_state_exists = os.path.lexists(os.fspath(reset_state_path))
        reset_registry_exists = os.path.lexists(os.fspath(reset_registry_path))
        if not reset_state_exists and not reset_registry_exists:
            return False

        state_exists = os.path.lexists(os.fspath(state_path))
        registry_exists = os.path.lexists(os.fspath(registry_path))
        if state_exists and registry_exists:
            self._remove_known_files(case_root, _RESET_TRANSACTION_NAMES)
            return False

        if (
            not state_exists
            and registry_exists
            and reset_state_exists
        ):
            try:
                self._replace(reset_state_path, state_path)
                self._fsync_directory(case_root)
            except Exception as exc:
                raise StateRecoveryError(
                    "could not roll back interrupted reset"
                ) from exc
            self._remove_known_files(case_root, _RESET_TRANSACTION_NAMES)
            return False

        if (
            not state_exists
            and not registry_exists
        ):
            self._remove_known_files(
                case_root,
                (*_TRANSACTION_NAMES, *_RESET_TRANSACTION_NAMES),
            )
            self._fsync_directory(case_root)
            self._remove_case_if_empty(case_root)
            return True

        raise StateRecoveryError(
            "reset transaction cannot resolve to committed or prior state"
        )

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

    @contextmanager
    def _case_lock(self, case_id: str) -> Iterator[None]:
        with self._named_lock(case_id, _LOCK_DIRECTORY_NAME):
            yield

    @contextmanager
    def _named_lock(
        self,
        case_id: str,
        directory_name: str,
    ) -> Iterator[None]:
        # Validate before constructing any path.
        self._case_root(case_id)
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            self._require_real_directory(self.root)
            lock_root = self.root / directory_name
            lock_root.mkdir(exist_ok=True)
            self._require_real_directory(lock_root)
        except OSError as exc:
            raise StateValidationError("could not create state lock directory") from exc

        descriptor = self._open_lock_file(lock_root / f"{case_id}.lock")
        try:
            self._lock_descriptor(descriptor)
            yield
        finally:
            self._unlock_descriptor(descriptor)
            try:
                os.close(descriptor)
            except OSError:
                pass

    def _open_lock_file(self, path: Path) -> int:
        flags = os.O_RDWR | os.O_CREAT
        flags |= getattr(os, "O_BINARY", 0)
        flags |= getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(path, flags, 0o600)
        except OSError as exc:
            raise StateValidationError("could not open case state lock") from exc
        try:
            opened = os.fstat(descriptor)
            current = os.stat(path, follow_symlinks=False)
            if (
                not stat.S_ISREG(opened.st_mode)
                or opened.st_nlink != 1
                or stat.S_ISLNK(current.st_mode)
                or (opened.st_dev, opened.st_ino)
                != (current.st_dev, current.st_ino)
            ):
                raise StateValidationError(
                    "case state lock must be one real regular file"
                )
            if opened.st_size == 0:
                os.write(descriptor, b"\0")
                os.fsync(descriptor)
            return descriptor
        except Exception:
            try:
                os.close(descriptor)
            except OSError:
                pass
            raise

    def _lock_descriptor(self, descriptor: int) -> None:
        try:
            if os.name == "nt":
                import msvcrt

                contention_errnos = {
                    errno.EACCES,
                    errno.EAGAIN,
                    getattr(errno, "EDEADLK", 36),
                    getattr(errno, "EDEADLOCK", 36),
                }
                while True:
                    try:
                        os.lseek(descriptor, 0, os.SEEK_SET)
                        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
                        break
                    except OSError as exc:
                        if (
                            exc.errno not in contention_errnos
                            and getattr(exc, "winerror", None) != 33
                        ):
                            raise
                        time.sleep(0.1)
            else:
                import fcntl

                fcntl.flock(descriptor, fcntl.LOCK_EX)
        except OSError as exc:
            raise StateCommitError("could not acquire case state lock") from exc

    def _unlock_descriptor(self, descriptor: int) -> None:
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(descriptor, fcntl.LOCK_UN)
        except OSError:
            pass

    def _reject_stale_candidate(
        self,
        current_state: ReplayState,
        current_registry: EventRegistry,
        candidate_state: ReplayState,
        candidate_registry: EventRegistry,
    ) -> None:
        candidate_ids = set(candidate_state.processed_submission_ids)
        candidate_registry_ids = {
            submission_id
            for event in candidate_registry.events
            for submission_id in event.submission_ids
        }
        if not candidate_registry_ids.issubset(candidate_ids):
            raise StateCommitError(
                "candidate registry submissions must be processed"
            )
        if current_state.last_completed_stage is None:
            return
        if (
            current_state.config_hash != candidate_state.config_hash
            or current_state.manifest_hash != candidate_state.manifest_hash
        ):
            raise StateCommitError(
                "candidate state inputs differ from the authoritative state"
            )
        current_ids = set(current_state.processed_submission_ids)
        if not current_ids.issubset(candidate_ids):
            raise StateCommitError(
                "stale state candidate would discard processed submissions"
            )
        if (
            current_state.last_successful_run_at is not None
            and candidate_state.last_successful_run_at is not None
            and candidate_state.last_successful_run_at
            < current_state.last_successful_run_at
        ):
            raise StateCommitError(
                "stale state candidate predates the authoritative state"
            )

        candidate_by_id = {
            event.event_id: event for event in candidate_registry.events
        }
        for current_event in current_registry.events:
            candidate_event = candidate_by_id.get(current_event.event_id)
            if candidate_event is None:
                raise StateCommitError(
                    "stale registry candidate would discard an event"
                )
            prefix_length = len(current_event.snapshot_history)
            candidate_length = len(candidate_event.snapshot_history)
            if candidate_length == prefix_length:
                if candidate_event != current_event:
                    raise StateCommitError(
                        "stale registry candidate would rewrite committed history"
                    )
                continue
            candidate_prefix = candidate_event.snapshot_history[:prefix_length]
            history_is_append_only = (
                candidate_length > prefix_length
                and candidate_prefix == current_event.snapshot_history
            )
            if not history_is_append_only and not (
                candidate_length > prefix_length
                and candidate_event.snapshot_history[
                    prefix_length
                ].submission_id
                in candidate_ids
                and _is_immediate_document_enrichment(
                    current_event,
                    candidate_event,
                )
            ):
                raise StateCommitError(
                    "stale registry candidate would rewrite committed history"
                )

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
                self._unlink_if_present(registry_path, strict=True)
                if os.path.lexists(os.fspath(registry_path)):
                    raise StateRecoveryError(
                        "new registry remained after first-commit rollback"
                    )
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
        if not os.path.lexists(os.fspath(path)):
            return False
        try:
            return _sha256(self._read_regular_file(path)) == expected_hash
        except StateRecoveryError:
            return False

    def _write_fsynced(self, path: Path, payload: bytes) -> None:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        flags |= getattr(os, "O_BINARY", 0)
        flags |= getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        descriptor: int | None = None
        identity: tuple[int, int] | None = None
        completed = False
        try:
            descriptor = os.open(path, flags, 0o600)
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
                raise StateCommitError(
                    f"state temp path is not one regular file: {path.name}"
                )
            identity = (opened.st_dev, opened.st_ino)
            current = os.stat(path, follow_symlinks=False)
            if (
                stat.S_ISLNK(current.st_mode)
                or (current.st_dev, current.st_ino) != identity
            ):
                raise StateCommitError(
                    f"state temp path changed while opening: {path.name}"
                )
            view = memoryview(payload)
            written = 0
            while written < len(view):
                count = os.write(descriptor, view[written:])
                if count <= 0:
                    raise OSError("short state write")
                written += count
            os.fsync(descriptor)
            final_handle = os.fstat(descriptor)
            final_path = os.stat(path, follow_symlinks=False)
            if (
                final_handle.st_nlink != 1
                or stat.S_ISLNK(final_path.st_mode)
                or (final_handle.st_dev, final_handle.st_ino) != identity
                or (final_path.st_dev, final_path.st_ino) != identity
            ):
                raise StateCommitError(
                    f"state temp path changed while writing: {path.name}"
                )
            completed = True
        except FileExistsError as exc:
            raise StateCommitError(
                f"refusing to overwrite existing state temp path: {path.name}"
            ) from exc
        except StateCommitError:
            raise
        except OSError as exc:
            raise StateCommitError(
                f"could not safely write state temp path: {path.name}"
            ) from exc
        finally:
            if descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
            if identity is not None and not completed:
                self._unlink_if_identity(path, identity)

    def _read_regular_file(self, path: Path) -> bytes:
        flags = os.O_RDONLY
        flags |= getattr(os, "O_BINARY", 0)
        flags |= getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(path, flags)
        except OSError as exc:
            raise StateRecoveryError(
                f"cannot open state file {path.name}"
            ) from exc
        try:
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
                raise StateRecoveryError(
                    f"state path is not one regular file: {path.name}"
                )
            current = os.stat(path, follow_symlinks=False)
            if (
                stat.S_ISLNK(current.st_mode)
                or (opened.st_dev, opened.st_ino)
                != (current.st_dev, current.st_ino)
            ):
                raise StateRecoveryError(
                    f"state path changed while opening: {path.name}"
                )
            chunks: list[bytes] = []
            while chunk := os.read(descriptor, 1024 * 1024):
                chunks.append(chunk)
            final = os.fstat(descriptor)
            if final.st_nlink != 1:
                raise StateRecoveryError(
                    f"state path link count changed while reading: {path.name}"
                )
            return b"".join(chunks)
        except StateRecoveryError:
            raise
        except OSError as exc:
            raise StateRecoveryError(f"cannot read state file {path.name}: {exc}") from exc
        finally:
            try:
                os.close(descriptor)
            except OSError:
                pass

    def _require_real_directory(self, path: Path) -> None:
        if path.is_symlink() or not path.is_dir():
            raise StateValidationError(
                f"replay case state path is not a real directory: {path}"
            )

    def _replace(self, source: Path, destination: Path) -> None:
        try:
            metadata = os.stat(source, follow_symlinks=False)
        except OSError as exc:
            raise StateCommitError(
                f"cannot inspect state transaction file: {source.name}"
            ) from exc
        if (
            stat.S_ISLNK(metadata.st_mode)
            or not stat.S_ISREG(metadata.st_mode)
            or metadata.st_nlink != 1
        ):
            raise StateCommitError(
                f"state transaction path is not a regular file: {source.name}"
            )
        if os.name == "nt":
            self._replace_windows_handle_bound(
                source,
                destination,
                expected_inode=metadata.st_ino,
            )
            return

        expected_identity = (metadata.st_dev, metadata.st_ino)
        os.replace(source, destination)
        try:
            promoted = os.stat(destination, follow_symlinks=False)
        except OSError as exc:
            raise StateCommitError(
                f"state replacement destination disappeared: {destination.name}"
            ) from exc
        promoted_identity = (promoted.st_dev, promoted.st_ino)
        if (
            stat.S_ISLNK(promoted.st_mode)
            or not stat.S_ISREG(promoted.st_mode)
            or promoted.st_nlink != 1
            or promoted_identity != expected_identity
        ):
            self._unlink_if_identity(destination, promoted_identity)
            raise StateCommitError(
                f"state replacement source changed: {source.name}"
            )

    def _replace_windows_handle_bound(
        self,
        source: Path,
        destination: Path,
        *,
        expected_inode: int,
    ) -> None:
        import ctypes
        from ctypes import wintypes

        class _ByHandleFileInformation(ctypes.Structure):
            _fields_ = [
                ("file_attributes", wintypes.DWORD),
                ("creation_time", wintypes.FILETIME),
                ("last_access_time", wintypes.FILETIME),
                ("last_write_time", wintypes.FILETIME),
                ("volume_serial_number", wintypes.DWORD),
                ("file_size_high", wintypes.DWORD),
                ("file_size_low", wintypes.DWORD),
                ("number_of_links", wintypes.DWORD),
                ("file_index_high", wintypes.DWORD),
                ("file_index_low", wintypes.DWORD),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create_file = kernel32.CreateFileW
        create_file.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        create_file.restype = wintypes.HANDLE
        get_information = kernel32.GetFileInformationByHandle
        get_information.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_ByHandleFileInformation),
        ]
        get_information.restype = wintypes.BOOL
        set_information = kernel32.SetFileInformationByHandle
        set_information.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        set_information.restype = wintypes.BOOL
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        close_handle.restype = wintypes.BOOL

        delete_access = 0x00010000
        read_attributes = 0x00000080
        share_read_write_delete = 0x00000001 | 0x00000002 | 0x00000004
        open_existing = 3
        open_reparse_point = 0x00200000
        file_attribute_directory = 0x00000010
        file_attribute_reparse_point = 0x00000400
        file_rename_information = 3

        handle = create_file(
            os.fspath(source.absolute()),
            delete_access | read_attributes,
            share_read_write_delete,
            None,
            open_existing,
            open_reparse_point,
            None,
        )
        invalid_handle = ctypes.c_void_p(-1).value
        if handle == invalid_handle:
            error = ctypes.WinError(ctypes.get_last_error())
            raise StateCommitError(
                f"cannot open state transaction handle: {source.name}"
            ) from error

        try:
            before = _ByHandleFileInformation()
            if not get_information(handle, ctypes.byref(before)):
                error = ctypes.WinError(ctypes.get_last_error())
                raise StateCommitError(
                    f"cannot inspect state transaction handle: {source.name}"
                ) from error
            before_inode = (
                before.file_index_high << 32
            ) | before.file_index_low
            if (
                before.file_attributes
                & (file_attribute_directory | file_attribute_reparse_point)
                or before.number_of_links != 1
                or before_inode != expected_inode
            ):
                raise StateCommitError(
                    f"state transaction handle changed: {source.name}"
                )

            destination_bytes = os.fspath(destination.absolute()).encode(
                "utf-16-le"
            )
            pointer_size = ctypes.sizeof(ctypes.c_void_p)
            root_offset = 8 if pointer_size == 8 else 4
            length_offset = root_offset + pointer_size
            name_offset = length_offset + 4
            rename_buffer = ctypes.create_string_buffer(
                name_offset + len(destination_bytes) + 2
            )
            struct.pack_into("<I", rename_buffer, 0, 1)
            struct.pack_into(
                "<Q" if pointer_size == 8 else "<I",
                rename_buffer,
                root_offset,
                0,
            )
            struct.pack_into(
                "<I",
                rename_buffer,
                length_offset,
                len(destination_bytes),
            )
            rename_buffer[
                name_offset : name_offset + len(destination_bytes)
            ] = destination_bytes
            if not set_information(
                handle,
                file_rename_information,
                rename_buffer,
                len(rename_buffer),
            ):
                error = ctypes.WinError(ctypes.get_last_error())
                raise StateCommitError(
                    f"state handle replacement failed: {source.name}"
                ) from error

            after = _ByHandleFileInformation()
            if not get_information(handle, ctypes.byref(after)):
                error = ctypes.WinError(ctypes.get_last_error())
                raise StateCommitError(
                    f"cannot verify state replacement handle: {source.name}"
                ) from error
            after_inode = (after.file_index_high << 32) | after.file_index_low
            if (
                after_inode != expected_inode
                or after.number_of_links != 1
            ):
                raise StateCommitError(
                    f"state handle replacement changed identity: {source.name}"
                )
        finally:
            close_handle(handle)

        try:
            destination_metadata = os.stat(
                destination,
                follow_symlinks=False,
            )
        except OSError as exc:
            raise StateCommitError(
                f"state replacement destination disappeared: {destination.name}"
            ) from exc
        if (
            destination_metadata.st_ino != expected_inode
            or stat.S_ISLNK(destination_metadata.st_mode)
            or not stat.S_ISREG(destination_metadata.st_mode)
            or destination_metadata.st_nlink != 1
        ):
            raise StateCommitError(
                f"state handle replacement changed identity: {source.name}"
            )

    def _fault(self, point: str) -> None:
        if self._fault_injector is not None:
            self._fault_injector(point)

    def _remove_known_files(
        self,
        case_root: Path,
        names: tuple[str, ...],
        *,
        strict: bool = False,
    ) -> None:
        for name in names:
            self._unlink_if_present(case_root / name, strict=strict)

    def _unlink_if_present(self, path: Path, *, strict: bool = False) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            if strict:
                raise StateValidationError(
                    f"could not remove state path: {path.name}"
                ) from exc
            # Cleanup files are non-authoritative. A later load/reset retries them.
            pass

    def _unlink_if_identity(
        self,
        path: Path,
        identity: tuple[int, int],
    ) -> None:
        try:
            current = os.stat(path, follow_symlinks=False)
        except OSError:
            return
        if (current.st_dev, current.st_ino) != identity:
            return
        try:
            path.unlink()
        except OSError:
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
