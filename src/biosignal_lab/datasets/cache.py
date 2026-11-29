"""Explicit opt-in HTTPS retrieval into checksum-verified outside-repository caches."""

from __future__ import annotations
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import urllib.error
import urllib.request
from .models import safe_path, secure_url


class DatasetAccessError(RuntimeError):
    pass


class DatasetIntegrityError(ValueError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, newurl):
        raise DatasetAccessError(
            "Redirected dataset retrieval is not permitted; enroll canonical source URLs"
        )


def sha256_file(path, *, max_bytes=None):
    digest = hashlib.sha256()
    count = 0
    with Path(path).open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            count += len(block)
            if max_bytes is not None and count > max_bytes:
                raise DatasetIntegrityError("Cached file exceeds streaming byte bound")
            digest.update(block)
    return digest.hexdigest()


def external_cache(path):
    path = Path(path).resolve()
    existing = path
    while not existing.exists():
        existing = existing.parent
    if not existing.is_dir():
        raise ValueError("Cache ancestor must be a directory")
    state = subprocess.run(
        ["git", "-C", str(existing), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
    )
    if state.returncode == 0 and state.stdout.strip() == "true":
        raise ValueError("Human dataset caches must be outside all Git checkouts")
    return path


def fetch_metadata(url, *, max_bytes=2_000_000, allowed_hosts=("physionet.org",)):
    parsed = secure_url(url)
    if parsed.hostname not in allowed_hosts:
        raise DatasetAccessError("Source host is not an explicitly approved dataset publisher")
    opener = urllib.request.build_opener(NoRedirect())
    try:
        with opener.open(
            urllib.request.Request(
                url, headers={"User-Agent": "BioSignal-Lab-dataset-enrollment/1"}
            ),
            timeout=30,
        ) as response:
            length = response.headers.get("Content-Length")
            if length and int(length) > max_bytes:
                raise DatasetAccessError("Metadata response exceeds declared byte bound")
            data = response.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise DatasetAccessError("Metadata response exceeds byte bound")
            return data
    except (urllib.error.URLError, urllib.error.HTTPError) as error:
        raise DatasetAccessError(
            "Dataset publisher cannot be reached with current network/access configuration"
        ) from error


def fetch_file(
    manifest,
    item,
    cache,
    *,
    download=False,
    accepted_license=None,
    allowed_hosts=("physionet.org",),
):
    if not any(item == declared for record in manifest.records for declared in record.files):
        raise ValueError("Cache retrieval requires an exact enrolled file and byte bound")
    base = external_cache(cache)
    root = base / manifest.id / manifest.version
    if not root.resolve().is_relative_to(base):
        raise ValueError("Dataset cache directory escapes approved cache root")
    path = root.joinpath(*safe_path(item.path).split("/"))
    for candidate in (path, *path.parents):
        if candidate == base:
            break
        if candidate.is_symlink():
            raise DatasetIntegrityError("Dataset cache entries cannot traverse symlinks")
    resolved = path.resolve()
    if not resolved.is_relative_to(root.resolve()) or path.is_symlink():
        raise ValueError("Cache path escapes the dataset cache or is a symlink")
    if path.exists():
        if (
            not path.is_file()
            or path.stat().st_size > item.max_bytes
            or sha256_file(path, max_bytes=item.max_bytes) != item.sha256
        ):
            raise DatasetIntegrityError(
                "Existing cached file fails checksum/size; it was not overwritten"
            )
        return path
    if not download:
        raise FileNotFoundError("Required pinned dataset file is not cached; download is opt-in")
    if accepted_license != manifest.license_id:
        raise DatasetAccessError(
            "Explicit acknowledgement of the enrolled license is required before download"
        )
    parsed = secure_url(manifest.source_base_url)
    if parsed.hostname not in allowed_hosts:
        raise DatasetAccessError("Dataset source host is not approved")
    # Paths are validated without dot segments; HTTP redirects are disabled.
    url = manifest.source_base_url + item.path
    secure_url(url)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        digest = hashlib.sha256()
        count = 0
        opener = urllib.request.build_opener(NoRedirect())
        with opener.open(
            urllib.request.Request(url, headers={"User-Agent": "BioSignal-Lab-pinned-dataset/1"}),
            timeout=30,
        ) as response:
            length = response.headers.get("Content-Length")
            if length and int(length) > item.max_bytes:
                raise DatasetIntegrityError("Dataset response exceeds byte bound")
            with tempfile.NamedTemporaryFile(
                dir=path.parent, prefix=".download-", delete=False
            ) as output:
                temporary = Path(output.name)
                while block := response.read(min(1024 * 1024, item.max_bytes - count + 1)):
                    count += len(block)
                    if count > item.max_bytes:
                        raise DatasetIntegrityError("Dataset download exceeds byte bound")
                    digest.update(block)
                    output.write(block)
        if digest.hexdigest() != item.sha256:
            raise DatasetIntegrityError(
                "Downloaded bytes differ from publisher checksum; no cache file committed"
            )
        # Publish without replacing a concurrently created or pre-existing file.
        os.link(temporary, path)
        return path
    except (urllib.error.URLError, urllib.error.HTTPError) as error:
        raise DatasetAccessError(
            "Dataset publisher retrieval failed; current network/access may be unavailable"
        ) from error
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
