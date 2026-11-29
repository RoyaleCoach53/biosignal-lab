"""Versioned, checksum-pinned research dataset manifests; unknown IDs stay unknown."""

from __future__ import annotations
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
from urllib.parse import urlsplit


def safe_path(value):
    if (
        not isinstance(value, str)
        or not value
        or "\\" in value
        or ":" in value
        or not re.fullmatch(r"[A-Za-z0-9_./-]+", value)
    ):
        raise ValueError("File path must be a nonempty relative POSIX path")
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts) or PurePosixPath(value).is_absolute():
        raise ValueError("Dataset paths cannot be absolute or traverse directories")
    return value


def secure_url(value):
    if not isinstance(value, str):
        raise ValueError("Dataset source URL must be text")
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.port not in {None, 443}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Use a credential-free HTTPS source URL without query/fragment")
    return parsed


@dataclass(frozen=True)
class DatasetFile:
    path: str
    sha256: str
    max_bytes: int = 16_000_000

    def __post_init__(self):
        safe_path(self.path)
        if not isinstance(self.sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", self.sha256):
            raise ValueError("Every file requires an authoritative lowercase SHA-256")
        if (
            isinstance(self.max_bytes, bool)
            or not isinstance(self.max_bytes, int)
            or not 1 <= self.max_bytes <= 512_000_000
        ):
            raise ValueError("File byte limit must be in1..512000000")


@dataclass(frozen=True)
class DatasetRecord:
    id: str
    modality: str
    format: str
    files: tuple[DatasetFile, ...]
    entrypoint: str
    subject: str | None
    session: str | None
    identity_source: str

    def __post_init__(self):
        if not isinstance(self.id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", self.id):
            raise ValueError("A stable simple record ID is required")
        if (
            not isinstance(self.modality, str)
            or not isinstance(self.format, str)
            or self.modality not in {"eeg", "emg"}
            or self.format not in {"edf", "wfdb"}
        ):
            raise ValueError("Dataset runner supports EEG/EMG EDF and WFDB records")
        if not isinstance(self.files, (list, tuple)) or not 1 <= len(self.files) <= 128:
            raise ValueError("Records require1..128 validated files")
        try:
            files = tuple(
                DatasetFile(**item) if isinstance(item, dict) else item for item in self.files
            )
        except TypeError as error:
            raise ValueError("Dataset file fields are missing or unsupported") from error
        if any(not isinstance(item, DatasetFile) for item in files):
            raise ValueError("Every record file must be a validated DatasetFile or object")
        if (
            not files
            or len(files) > 128
            or len({item.path.casefold() for item in files}) != len(files)
        ):
            raise ValueError("Records require a bounded unique file list")
        safe_path(self.entrypoint)
        expected = self.entrypoint if self.format == "edf" else self.entrypoint + ".hea"
        if expected not in {item.path for item in files}:
            raise ValueError("Record entrypoint must be an enrolled file/header")
        for identifier in [self.subject, self.session]:
            if identifier is not None and (
                not isinstance(identifier, str) or not identifier.strip()
            ):
                raise ValueError("Unknown subject/session must be null, never fabricated")
        if not isinstance(self.identity_source, str) or not self.identity_source.strip():
            raise ValueError("Identity provenance is required even when unknown")
        object.__setattr__(self, "files", files)


@dataclass(frozen=True)
class DatasetManifest:
    schema_version: int
    id: str
    version: str
    source_base_url: str
    dataset_url: str
    license_id: str
    license_url: str
    attribution: str
    checksum_source_url: str
    checksum_source_sha256: str
    records: tuple[DatasetRecord, ...]
    license_evidence: dict
    evidence_kind: str = "human_recordings"

    def __post_init__(self):
        if (
            type(self.schema_version) is not int
            or self.schema_version != 1
            or not isinstance(self.id, str)
            or not isinstance(self.version, str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", self.id)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", self.version)
        ):
            raise ValueError("Unsupported manifest schema or unsafe dataset/version ID")
        base = secure_url(self.source_base_url)
        if not base.path.endswith("/"):
            raise ValueError("Source base URL must end in a directory separator")
        for url in [self.dataset_url, self.license_url, self.checksum_source_url]:
            if secure_url(url).hostname != base.hostname:
                raise ValueError("Publisher/license/checksum origins must match the dataset host")
        if (
            not isinstance(self.license_id, str)
            or not isinstance(self.attribution, str)
            or self.license_id not in {"ODC-By-1.0", "CC-BY-4.0", "CC0-1.0"}
            or not self.attribution.strip()
        ):
            raise ValueError(
                "An explicitly reviewed supported license and attribution are required"
            )
        if not isinstance(self.checksum_source_sha256, str) or not re.fullmatch(
            r"[0-9a-f]{64}", self.checksum_source_sha256
        ):
            raise ValueError("Checksum source document SHA-256 is required")
        if not isinstance(self.records, (list, tuple)) or not 1 <= len(self.records) <= 1000:
            raise ValueError("Manifest requires1..1000 validated records")
        try:
            records = tuple(
                DatasetRecord(**item) if isinstance(item, dict) else item for item in self.records
            )
        except TypeError as error:
            raise ValueError("Dataset record fields are missing or unsupported") from error
        if any(not isinstance(item, DatasetRecord) for item in records):
            raise ValueError("Every manifest record must be a validated DatasetRecord or object")
        if (
            not records
            or len(records) > 1000
            or len({item.id.casefold() for item in records}) != len(records)
        ):
            raise ValueError("Manifest requires1..1000 unique enrolled records")
        entrypoints = {(record.format, record.entrypoint.casefold()) for record in records}
        if len(entrypoints) != len(records):
            raise ValueError("One source entrypoint cannot be counted as multiple cohort records")
        seen = {}
        cases = {}
        for record in records:
            for item in record.files:
                if item.path.casefold() in cases and cases[item.path.casefold()] != item.path:
                    raise ValueError("Dataset file paths cannot collide case-insensitively")
                cases[item.path.casefold()] = item.path
                if item.path in seen and seen[item.path] != (item.sha256, item.max_bytes):
                    raise ValueError(
                        "Shared files cannot have conflicting checksums or byte limits"
                    )
                seen[item.path] = (item.sha256, item.max_bytes)
        if (
            not isinstance(self.license_evidence, dict)
            or not isinstance(self.license_evidence.get("kind"), str)
            or self.license_evidence.get("kind")
            not in {
                "publisher_page",
                "preserved_release_manifest",
                "synthetic_test_fixture",
            }
        ):
            raise ValueError("Explicit publisher/release license evidence is required")
        if not isinstance(self.evidence_kind, str) or self.evidence_kind not in {
            "human_recordings",
            "synthetic_fixture",
        }:
            raise ValueError("Evidence kind must distinguish synthetic from human recordings")
        object.__setattr__(self, "records", records)

    def to_dict(self):
        return asdict(self)

    @property
    def sha256(self):
        return hashlib.sha256(
            json.dumps(
                self.to_dict(), sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()
        ).hexdigest()

    def subject_groups(self, record_ids):
        lookup = {record.id: record for record in self.records}
        groups = []
        for identity in record_ids:
            if identity not in lookup or lookup[identity].subject is None:
                raise ValueError(
                    "AI grouping requires published/explicit verified subject IDs for every selected record"
                )
            groups.append(lookup[identity].subject)
        return tuple(groups)

    @classmethod
    def read(cls, path):
        path = Path(path)
        if path.stat().st_size > 2_000_000:
            raise ValueError("Manifest exceeds size limit")
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError("Manifest must be a JSON object")
        try:
            return cls(**value)
        except TypeError as error:
            raise ValueError("Manifest fields are missing or unsupported") from error

    def write(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as output:
            json.dump(self.to_dict(), output, indent=2, allow_nan=False)
            output.write("\n")
