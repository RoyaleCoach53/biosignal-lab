"""Opt-in enrollment from official versioned PhysioNet checksum/license sources."""

from __future__ import annotations
import hashlib
from html.parser import HTMLParser
from pathlib import Path
import re
from .cache import fetch_metadata
from .models import DatasetFile, DatasetRecord, DatasetManifest, safe_path


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden = 0
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.text.append(data)


def parse_checksums(content):
    result = {}
    for line in content.decode("utf-8").splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r"([0-9a-fA-F]{64})\s+\*?(.+)", line)
        if not match:
            raise ValueError("Publisher checksum document contains an unsupported line")
        name = match[2].removeprefix("./")
        safe_path(name)
        if name in result:
            raise ValueError("Duplicate publisher checksum path")
        result[name] = match[1].lower()
    if not result:
        raise ValueError("Publisher checksum document is empty")
    return result


def identify_license(content):
    parser = _Text()
    parser.feed(content.decode("utf-8"))
    text = " ".join(parser.text)
    supported = []
    if "Open Data Commons Attribution License" in text and "1.0" in text:
        supported.append("ODC-By-1.0")
    if "Creative Commons Attribution" in text and "4.0" in text:
        supported.append("CC-BY-4.0")
    if ("CC0" in text or "Creative Commons Zero" in text) and "1.0" in text:
        supported.append("CC0-1.0")
    if len(supported) != 1:
        raise ValueError(
            "Publisher license text is unsupported or ambiguous; no license was inferred"
        )
    return supported[0]


def enroll_emgdb(*, version="1.0.0", record_ids=None, max_file_bytes=16_000_000):
    """Fetch only official metadata; enroll real EMG WFDB files using publisher hashes.

    No waveform is downloaded by enrollment. Subject/session IDs are unknown,
    so this convenience sample cannot silently become a subject-level AI cohort.
    """
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Use an explicit numeric dataset version")
    base = f"https://physionet.org/files/emgdb/{version}/"
    page = f"https://physionet.org/content/emgdb/{version}/"
    license_url = f"https://physionet.org/content/emgdb/view-license/{version}/"
    sums_url = base + "SHA256SUMS.txt"
    license_content = fetch_metadata(license_url)
    license_id = identify_license(license_content)
    checksum_content = fetch_metadata(sums_url)
    checksums = parse_checksums(checksum_content)
    listing = fetch_metadata(base + "RECORDS").decode("utf-8")
    official = [line.strip() for line in listing.splitlines() if line.strip()]
    if len(official) != len(set(official)) or not official:
        raise ValueError("Publisher RECORDS is empty or duplicated")
    for identity in official:
        safe_path(identity)
    selected = official if record_ids is None else list(record_ids)
    if (
        not selected
        or len(selected) > 20
        or len(set(selected)) != len(selected)
        or any(identity not in official for identity in selected)
    ):
        raise ValueError("Select1..20 unique record IDs present in official RECORDS")
    records = []
    for identity in selected:
        # WFDB may share data files. Read the small official header to enroll
        # its exact referenced signal files, not filename guesses.
        header_path = identity + ".hea"
        if header_path not in checksums:
            raise ValueError("Official header checksum is missing")
        header = fetch_metadata(base + header_path, max_bytes=200_000)
        if hashlib.sha256(header).hexdigest() != checksums[header_path]:
            raise ValueError("Official header differs from publisher checksum document")
        lines = [
            line
            for line in header.decode("ascii").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        parts = lines[0].split()
        if len(parts) < 4 or "/" in parts[0]:
            raise ValueError("Only regular single-segment WFDB records are supported")
        count = int(parts[1])
        if not 1 <= count <= 64 or len(lines) < count + 1:
            raise ValueError("Unsupported WFDB channel count")
        parent = str(Path(identity).parent).replace("\\", "/")
        paths = {header_path}
        for line in lines[1 : count + 1]:
            filename = line.split()[0]
            safe_path(filename)
            paths.add(filename if parent == "." else parent + "/" + filename)
        if any(path not in checksums for path in paths):
            raise ValueError("A signal file lacks an official checksum")
        records.append(
            DatasetRecord(
                identity.replace("/", "__"),
                "emg",
                "wfdb",
                tuple(DatasetFile(path, checksums[path], max_file_bytes) for path in sorted(paths)),
                identity,
                None,
                None,
                "Subject and visit/session identifiers are not enrolled from clinical record names; unreported IDs remain unknown",
            )
        )
    return DatasetManifest(
        1,
        "physionet-emgdb",
        version,
        base,
        page,
        license_id,
        license_url,
        f"Contains data from PhysioNet Examples of Electromyograms {version}; retain publisher attribution and license.",
        sums_url,
        hashlib.sha256(checksum_content).hexdigest(),
        tuple(records),
        {
            "kind": "publisher_page",
            "url": license_url,
            "sha256": hashlib.sha256(license_content).hexdigest(),
            "record_listing_sha256": hashlib.sha256(listing.encode()).hexdigest(),
        },
    )


def preserve_eeg_manifest(original_path):
    """Adapt the existing frozen nine-record enrollment without changing its file."""
    import json

    path = Path(original_path)
    original_bytes = path.read_bytes()
    original = json.loads(original_bytes)
    records = tuple(
        DatasetRecord(
            item["id"],
            "eeg",
            "edf",
            (DatasetFile(item["path"], item["sha256"]),),
            item["path"],
            f"S{item['subject']:03d}",
            None,
            "Subject ID comes from frozen original publisher record/run enrollment; visit/session ID is not asserted",
        )
        for item in original["records"]
    )
    return DatasetManifest(
        1,
        "physionet-eegmmidb",
        "1.0.0",
        "https://physionet.org/files/eegmmidb/1.0.0/",
        original["dataset_url"],
        original["license"],
        original["license_url"],
        original["attribution"],
        original["checksum_source_url"],
        original["checksum_source_sha256"],
        records,
        {
            "kind": "preserved_release_manifest",
            "source_sha256": hashlib.sha256(original_bytes).hexdigest(),
            "note": "Existing release enrollment preserved; not newly fetched license evidence",
        },
    )
