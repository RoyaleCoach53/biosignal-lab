"""Immutable, bounded per-node archives and crash-released store ownership."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import re
import struct
import stat
import tempfile
import zipfile

from .codec import (CheckpointError, CheckpointLimits, CheckpointUnsupported,
                    Encoder, Decoder, canonical, checked_json, sha256)


HEX = re.compile(r"^[0-9a-f]{64}$")
NODE_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")


def _read_bounded(path, maximum):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > maximum:
        raise CheckpointError("Checkpoint file is not regular or exceeds byte limit")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        raw = handle.read(maximum + 1)
    if len(raw) > maximum:
        raise CheckpointError("Checkpoint file exceeds byte limit")
    return raw


def _sync_directory(path):
    if os.name != "nt":
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _publish_no_replace(temporary, destination):
    try:
        os.link(temporary, destination)
        _sync_directory(destination.parent)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def _owner_lock(path):
    """OS advisory lock is released even if the owner process exits abruptly."""
    if path.is_symlink():
        raise CheckpointError("Checkpoint ownership lock cannot be a symlink")
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags, 0o600), "r+b") as handle:
        if os.fstat(handle.fileno()).st_size == 0:
            handle.write(b"0")
            handle.flush()
        if os.name == "nt":
            import msvcrt
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise CheckpointError("Checkpoint store already has an active owner") from exc
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise CheckpointError("Checkpoint store already has an active owner") from exc
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _archive_preflight(path, limits):
    """Bound ZIP directory size/count before ZipFile constructs its entry table."""
    if path.is_symlink() or not path.is_file():
        raise CheckpointError("Checkpoint archive must be a regular file")
    size = path.stat().st_size
    if not 22 <= size <= limits.max_archive_bytes:
        raise CheckpointError("Checkpoint archive exceeds byte limit or is truncated")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    handle = os.fdopen(os.open(path, flags), "rb")
    try:
        handle.seek(-22, os.SEEK_END)
        record = handle.read(22)
        signature, disk, directory_disk, disk_count, count, directory_size, directory_offset, comment = struct.unpack("<4s4H2LH", record)
        if (signature != b"PK\x05\x06" or disk or directory_disk or comment or disk_count != count
                or not 1 <= count <= limits.max_arrays + 1
                or directory_size > limits.max_metadata_bytes
                or directory_offset + directory_size != size - 22
                or directory_offset == 0xFFFFFFFF):
            raise CheckpointError("Unsupported or oversized ZIP directory; comments/ZIP64/multipart are forbidden")
        handle.seek(0)
        return handle
    except BaseException:
        handle.close()
        raise


class CheckpointStore:
    """Opt-in local recovery store, bound to one exact scientific execution context.

    Use a private directory controlled by the researcher. Checksums detect
    corruption; they do not authenticate a store modified by a malicious writer.
    """
    def __init__(self, path, *, limits: CheckpointLimits | None = None):
        self.path = Path(path).absolute()
        self.limits = limits or CheckpointLimits()
        self._check_ancestors()

    def _check_ancestors(self):
        if any(path.is_symlink() for path in (self.path, *self.path.parents)):
            raise CheckpointError("Checkpoint root and existing ancestors cannot be symlinks")

    @contextmanager
    def session(self, identity):
        required = {"workflow_sha256", "source_sha256", "dependencies", "definitions", "execution"}
        if not isinstance(identity, dict) or set(identity) != required:
            raise CheckpointError("Invalid checkpoint execution identity")
        for key in ("workflow_sha256", "source_sha256"):
            if not isinstance(identity[key], str) or not HEX.fullmatch(identity[key]):
                raise CheckpointError("Execution identity needs exact SHA-256 hashes")
        if not isinstance(identity["dependencies"], dict) or not isinstance(identity["definitions"], dict):
            raise CheckpointError("Execution identity needs dependency/definition hashes")
        identity_bytes = canonical(identity)
        if len(identity_bytes) > self.limits.max_metadata_bytes:
            raise CheckpointError("Execution identity exceeds metadata limit")
        self._check_ancestors()
        self.path.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.path.is_symlink() or not self.path.is_dir():
            raise CheckpointError("Checkpoint root must be a directory")
        with _owner_lock(self.path / ".owner.lock"):
            context_sha = sha256(identity_bytes)
            expected = {"schema_version": 1, "format": "biosignal-studio-checkpoint",
                        "identity": identity, "identity_sha256": context_sha}
            header = self.path / "checkpoint.json"
            if header.exists() or header.is_symlink():
                actual = checked_json(_read_bounded(header, self.limits.max_metadata_bytes), self.limits.max_metadata_bytes)
                if (not isinstance(actual, dict) or set(actual) != set(expected)
                        or type(actual.get("schema_version")) is not int or canonical(actual) != canonical(expected)):
                    raise CheckpointError("Checkpoint context mismatch: workflow/source/software/definitions changed; use a new store")
            else:
                unknown = [item for item in self.path.iterdir() if item.name != ".owner.lock"]
                if unknown:
                    raise CheckpointError("Refusing to initialize a nonempty directory without checkpoint metadata")
                descriptor, name = tempfile.mkstemp(prefix=".pending-header-", dir=self.path)
                temporary = Path(name)
                try:
                    with os.fdopen(descriptor, "wb") as handle:
                        handle.write(canonical(expected))
                        handle.flush()
                        os.fsync(handle.fileno())
                    _publish_no_replace(temporary, header)
                finally:
                    temporary.unlink(missing_ok=True)
            entries = self.path / "entries"
            entries.mkdir(exist_ok=True, mode=0o700)
            if entries.is_symlink() or not entries.is_dir():
                raise CheckpointError("Checkpoint entries must be a regular directory")
            journal = Journal(entries, context_sha, self.limits)
            journal.capacity()
            yield journal


class Journal:
    def __init__(self, entries, context_sha, limits):
        self.entries, self.context_sha, self.limits = entries, context_sha, limits

    def capacity(self, *, extra_bytes=0, extra_entries=0):
        count, size = extra_entries, extra_bytes
        for path in self.entries.iterdir():
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise CheckpointError("Checkpoint entry directory contains a nonregular file")
            count += 1
            size += info.st_size
            if count > self.limits.max_store_entries or size > self.limits.max_store_bytes:
                raise CheckpointError("Checkpoint store capacity reached; preserve it and choose a new private store")
        if count > self.limits.max_store_entries or size > self.limits.max_store_bytes:
            raise CheckpointError("Checkpoint store capacity reached; preserve it and choose a new private store")

    def _binding(self, node_id, key, binding):
        if not isinstance(node_id, str) or not NODE_ID.fullmatch(node_id) or not isinstance(key, str) or not HEX.fullmatch(key):
            raise CheckpointError("Invalid checkpoint node ID/cache key")
        expected = {"context_sha256": self.context_sha, "node_id": node_id, "cache_key": key,
                    "binding": binding}
        canonical(expected)
        return expected, self.entries / f"{node_id}--{key}.zip"

    def load(self, node_id, key, binding):
        expected, path = self._binding(node_id, key, binding)
        if not path.exists() and not path.is_symlink():
            return None
        try:
            with _archive_preflight(path, self.limits) as handle, zipfile.ZipFile(handle) as archive:
                infos = archive.infolist()
                members = {info.filename: info.file_size for info in infos}
                if (len(members) != len(infos) or "manifest.json" not in members
                        or any(info.compress_type != zipfile.ZIP_STORED or info.flag_bits & 1
                               or info.compress_size != info.file_size for info in infos)
                        or members["manifest.json"] > self.limits.max_metadata_bytes):
                    raise CheckpointError("Duplicate/compressed/encrypted/oversized checkpoint archive members")
                def read_member(name, size):
                    with archive.open(name) as source:
                        raw = source.read(size + 1)
                    if len(raw) != size:
                        raise CheckpointError("Checkpoint member exceeds/mismatches declared size")
                    return raw
                raw = read_member("manifest.json", members["manifest.json"])
                manifest = checked_json(raw, self.limits.max_metadata_bytes)
                required = {"schema_version", "format", "identity", "value", "arrays", "output_sha256", "manifest_sha256"}
                if (not isinstance(manifest, dict) or set(manifest) != required
                        or type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1
                        or manifest["format"] != "biosignal-studio-node"):
                    raise CheckpointError("Unknown checkpoint archive schema")
                checksum = manifest["manifest_sha256"]
                body = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
                if checksum != sha256(canonical(body)) or manifest["identity"] != expected:
                    raise CheckpointError("Checkpoint manifest checksum or execution binding mismatch")
                decoder = Decoder(manifest["arrays"], self.limits, members)
                decoder.preflight(manifest["value"])
                decoder.load_arrays(read_member)
                value = decoder.decode(manifest["value"])
                from ..runtime import fingerprint, _readonly_arrays
                if fingerprint(value) != manifest["output_sha256"]:
                    raise CheckpointError("Restored output fingerprint mismatch")
                _readonly_arrays(value)
                return value
        except CheckpointError:
            raise
        except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile, struct.error, OverflowError, RecursionError) as exc:
            raise CheckpointError("Cannot read valid checkpoint archive") from exc

    def save(self, node_id, key, binding, value):
        expected, destination = self._binding(node_id, key, binding)
        from ..runtime import fingerprint
        output_sha = fingerprint(value)
        if destination.exists() or destination.is_symlink():
            previous = self.load(node_id, key, binding)
            if fingerprint(previous) != output_sha:
                raise CheckpointError("Checkpoint conflict: a pure node produced different output for the same context/key")
            return
        encoder = Encoder(self.limits)
        encoded = encoder.encode(value)
        try:
            preflight = Decoder(encoder.arrays, self.limits,
                                {"manifest.json": 0, **{member: len(blob) for member, blob in encoder.blobs.items()}})
            preflight.preflight(encoded)
        except CheckpointError as exc:
            raise CheckpointUnsupported(str(exc)) from exc
        body = {"schema_version": 1, "format": "biosignal-studio-node", "identity": expected,
                "value": encoded, "arrays": encoder.arrays, "output_sha256": output_sha}
        manifest = {**body, "manifest_sha256": sha256(canonical(body))}
        raw = canonical(manifest)
        if len(raw) > self.limits.max_metadata_bytes:
            raise CheckpointUnsupported("Encoded checkpoint metadata exceeds byte limit")
        # Account conservatively for stored local/central ZIP headers and names.
        estimate = len(raw) + sum(len(blob) for blob in encoder.blobs.values()) + 1024 * (len(encoder.blobs) + 1)
        if estimate > self.limits.max_archive_bytes:
            raise CheckpointUnsupported("Encoded checkpoint archive exceeds byte limit")
        self.capacity(extra_bytes=estimate, extra_entries=1)
        descriptor, name = tempfile.mkstemp(prefix=".pending-", suffix=".zip", dir=self.entries)
        temporary = Path(name)
        try:
            with os.fdopen(descriptor, "w+b") as handle:
                with zipfile.ZipFile(handle, "w", compression=zipfile.ZIP_STORED, allowZip64=False) as archive:
                    archive.writestr("manifest.json", raw)
                    for member, blob in encoder.blobs.items():
                        archive.writestr(member, blob)
                handle.flush()
                os.fsync(handle.fileno())
            _publish_no_replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
