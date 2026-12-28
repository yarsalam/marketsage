"""Content-addressed evidence capture and immutable evidence registry."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
from types import MappingProxyType
from typing import Iterable, Mapping

from .contracts import EvidenceReference, SourceKind


class EvidenceError(Exception):
    """Base exception for evidence validation failures."""


class EvidenceNotFoundError(EvidenceError):
    pass


class EvidenceChangedError(EvidenceError):
    pass


class EvidenceHashMismatchError(EvidenceError):
    pass


class DuplicateEvidenceError(EvidenceError):
    pass


@dataclass(frozen=True)
class CapturedEvidence:
    reference: EvidenceReference
    byte_size: int


def _file_fingerprint(stat_result: object) -> tuple[int, int, int, int]:
    return (
        stat_result.st_dev,
        stat_result.st_ino,
        stat_result.st_size,
        stat_result.st_mtime_ns,
    )


def _resolve_file_path(path: Path | str) -> Path:
    if not isinstance(path, (str, Path)):
        raise TypeError("path must be str or pathlib.Path")

    try:
        return Path(path).expanduser().resolve(strict=True)
    except FileNotFoundError as exc:
        raise EvidenceNotFoundError(f"Evidence file not found: {path}") from exc
    except (OSError, RuntimeError, ValueError) as exc:
        raise EvidenceError(f"Cannot resolve evidence path {path}: {exc}") from exc


def _hash_stable_file(path: Path) -> tuple[str, int]:
    digest = sha256()
    total = 0

    try:
        if not path.is_file():
            raise EvidenceError(f"Evidence path is not a regular file: {path}")

        with path.open("rb") as stream:
            before = _file_fingerprint(os.fstat(stream.fileno()))

            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                total += len(chunk)

            after = _file_fingerprint(os.fstat(stream.fileno()))

        current = _file_fingerprint(path.stat())
    except EvidenceError:
        raise
    except FileNotFoundError as exc:
        raise EvidenceNotFoundError(f"Evidence file disappeared: {path}") from exc
    except OSError as exc:
        raise EvidenceError(f"Cannot read evidence file {path}: {exc}") from exc

    if before != after or after != current or total != after[2]:
        raise EvidenceChangedError(
            f"Evidence file changed while being hashed: {path}"
        )

    return digest.hexdigest(), total


def capture_file(
    *,
    evidence_id: str,
    path: Path | str,
    source_kind: SourceKind,
    publisher: str,
    retrieved_at: datetime | None = None,
) -> CapturedEvidence:
    """Hash the actual file bytes and create a reference from that content."""
    resolved = _resolve_file_path(path)
    digest, size = _hash_stable_file(resolved)

    reference = EvidenceReference(
        evidence_id=evidence_id,
        source_kind=source_kind,
        locator=str(resolved),
        sha256=digest,
        retrieved_at=retrieved_at or datetime.now(timezone.utc),
        publisher=publisher,
    )
    return CapturedEvidence(reference=reference, byte_size=size)


def verify_file(
    reference: EvidenceReference,
    path: Path | str,
) -> CapturedEvidence:
    """Verify that a local file still matches a previously captured reference."""
    if not isinstance(reference, EvidenceReference):
        raise TypeError("reference must be an EvidenceReference")

    resolved = _resolve_file_path(path)

    if str(resolved) != reference.locator:
        raise EvidenceHashMismatchError(
            "Resolved file path does not match the evidence locator"
        )

    digest, size = _hash_stable_file(resolved)

    if digest != reference.sha256:
        raise EvidenceHashMismatchError(
            f"Evidence content hash mismatch for {reference.evidence_id}"
        )

    return CapturedEvidence(reference=reference, byte_size=size)


class EvidenceRegistry:
    """Immutable registry keyed by evidence_id."""

    __slots__ = ("_references", "_sealed")

    def __setattr__(self, name: str, value: object) -> None:
        if getattr(self, "_sealed", False):
            raise AttributeError("EvidenceRegistry is immutable")
        object.__setattr__(self, name, value)

    def __init__(
        self,
        references: Iterable[EvidenceReference] = (),
    ) -> None:
        items: dict[str, EvidenceReference] = {}

        for reference in references:
            if not isinstance(reference, EvidenceReference):
                raise TypeError("Registry accepts only EvidenceReference objects")
            if reference.evidence_id in items:
                raise DuplicateEvidenceError(
                    f"Duplicate evidence_id: {reference.evidence_id}"
                )
            items[reference.evidence_id] = reference

        self._references: Mapping[str, EvidenceReference] = (
            MappingProxyType(items)
        )
        self._sealed = True

    def __len__(self) -> int:
        return len(self._references)

    def __contains__(self, evidence_id: str) -> bool:
        return evidence_id in self._references

    def get(self, evidence_id: str) -> EvidenceReference:
        try:
            return self._references[evidence_id]
        except KeyError as exc:
            raise EvidenceNotFoundError(
                f"Unknown evidence_id: {evidence_id}"
            ) from exc

    def all(self) -> tuple[EvidenceReference, ...]:
        return tuple(self._references.values())

    def add(self, reference: EvidenceReference) -> "EvidenceRegistry":
        if reference.evidence_id in self._references:
            raise DuplicateEvidenceError(
                f"Duplicate evidence_id: {reference.evidence_id}"
            )
        return EvidenceRegistry((*self._references.values(), reference))

    def verify_local_file(
        self,
        evidence_id: str,
        path: Path | str,
    ) -> CapturedEvidence:
        return verify_file(self.get(evidence_id), path)
