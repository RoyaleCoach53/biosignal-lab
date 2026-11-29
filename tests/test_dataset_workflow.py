"""Synthetic fixtures test actual WFDB parsing; never real-EMG efficacy evidence."""

from dataclasses import replace
import hashlib
import io
import json
from pathlib import Path

import numpy as np
import pytest
from biosignal_lab.datasets import (
    DatasetFile,
    DatasetRecord,
    DatasetManifest,
    CohortProtocol,
    load_record,
    run_cohort,
)
from biosignal_lab.datasets.cache import (
    DatasetAccessError,
    DatasetIntegrityError,
    fetch_file,
    sha256_file,
)
from biosignal_lab.datasets.physionet import (
    enroll_emgdb,
    identify_license,
    parse_checksums,
    preserve_eeg_manifest,
)


def synthetic_cohort(tmp_path, count=3, known=True):
    wfdb = pytest.importorskip("wfdb")
    cache = tmp_path / "outside-cache"
    root = cache / "synthetic-emg" / "1.0.0"
    root.mkdir(parents=True)
    records = []
    time = np.arange(4000) / 1000
    for i in range(count):
        identity = f"fixture_{i}"
        data = np.column_stack(
            [
                (0.02 + i * 0.01) * np.sin(2 * np.pi * 50 * time),
                (30 + i * 10) * np.sin(2 * np.pi * 80 * time),
            ]
        )
        wfdb.wrsamp(
            identity,
            1000,
            ["mV", "uV"],
            ["SYNTHETIC_A", "SYNTHETIC_B"],
            p_signal=data,
            fmt=["16", "16"],
            adc_gain=[100000, 100],
            baseline=[0, 0],
            comments=["SYNTHETIC generated fixture; no human recording"],
            write_dir=str(root),
        )
        files = tuple(
            DatasetFile(identity + suffix, sha256_file(root / (identity + suffix)), 50000)
            for suffix in [".hea", ".dat"]
        )
        records.append(
            DatasetRecord(
                identity,
                "emg",
                "wfdb",
                files,
                identity,
                f"synthetic_subject_{i}" if known else None,
                "synthetic_session" if known else None,
                "SYNTHETIC fixture identifiers; not human participants",
            )
        )
    manifest = DatasetManifest(
        1,
        "synthetic-emg",
        "1.0.0",
        "https://physionet.org/files/synthetic-fixture/1.0.0/",
        "https://physionet.org/content/synthetic-fixture/1.0.0/",
        "CC0-1.0",
        "https://physionet.org/content/synthetic-fixture/view-license/1.0.0/",
        "Synthetic fixtures generated for software tests; not human recordings",
        "https://physionet.org/files/synthetic-fixture/1.0.0/SHA256SUMS.txt",
        hashlib.sha256(b"synthetic checksum document").hexdigest(),
        tuple(records),
        {"kind": "synthetic_test_fixture"},
        "synthetic_fixture",
    )
    protocol = CohortProtocol(
        "synthetic-only-v1",
        manifest.sha256,
        tuple(record.id for record in records),
        count if known else 0,
        analysis_seconds=4,
        welch_window_s=2,
    )
    return cache, root, manifest, protocol


def test_actual_wfdb_parser_converts_units_and_preserves_private_metadata(tmp_path):
    cache, root, manifest, protocol = synthetic_cohort(tmp_path)
    signal = load_record(manifest, manifest.records[0], cache, seconds=4)
    assert signal.unit == "uV" and signal.sfreq == 1000 and signal.data.shape == (2, 4000)
    np.testing.assert_allclose(
        np.sqrt(np.mean(signal.data**2, axis=1)), np.array([20, 30]) / np.sqrt(2), rtol=0.001
    )
    assert signal.metadata["original_units"] == ["mV", "uV"]
    assert signal.metadata["adc_gain"] == [100000, 100]
    assert signal.metadata["source_comments"] == ["SYNTHETIC generated fixture; no human recording"]
    assert signal.reference is None and signal.channels == ("SYNTHETIC_A", "SYNTHETIC_B")
    assert manifest.subject_groups([record.id for record in manifest.records]) == tuple(
        f"synthetic_subject_{i}" for i in range(3)
    )


def test_cohort_runner_reports_every_record_and_predeclared_subject_ci(tmp_path):
    cache, root, manifest, protocol = synthetic_cohort(tmp_path)
    output = tmp_path / "report.json"
    result = run_cohort(manifest, protocol, cache, output)
    assert result["evidence_kind"] == "synthetic_fixture" and "SYNTHETIC" in result["scope"]
    assert result["counts"] == {"passed": 3, "failed": 0, "blocked": 0} and result["passed"]
    assert (
        result["confidence_interval"]["available"]
        and result["confidence_interval"]["known_subjects"] == 3
    )
    assert all(record["analysis"]["matched_psd"]["passed"] for record in result["records"])
    rendered = output.read_text()
    assert (
        "SYNTHETIC_A" not in rendered
        and "source_comments" not in rendered
        and "SYNTHETIC generated fixture" not in rendered
    )
    assert result["protocol_sha256"] == protocol.sha256
    with pytest.raises(FileExistsError):
        run_cohort(manifest, protocol, cache, output)
    assert output.read_text() == rendered


def test_unknown_subject_ids_cannot_turn_into_ai_groups_or_confidence_intervals(tmp_path):
    cache, root, manifest, protocol = synthetic_cohort(tmp_path, count=1, known=False)
    with pytest.raises(ValueError, match="subject IDs"):
        manifest.subject_groups([manifest.records[0].id])
    result = run_cohort(manifest, protocol, cache, tmp_path / "unknown-report.json")
    assert (
        result["passed"]
        and result["known_subjects"] == 0
        and result["records_without_subject_id"] == 1
    )
    assert not result["confidence_interval"]["available"]


def test_absent_and_corrupt_records_are_distinct_and_no_record_is_silently_excluded(tmp_path):
    cache, root, manifest, protocol = synthetic_cohort(tmp_path)
    (root / "fixture_0.dat").unlink()
    (root / "fixture_1.dat").write_bytes(b"corrupt")
    result = run_cohort(manifest, protocol, cache, tmp_path / "failures.json")
    assert not result["passed"] and result["attempted_records"] == result["expected_records"] == 3
    assert result["counts"] == {"passed": 1, "failed": 1, "blocked": 1}
    assert (root / "fixture_1.dat").read_bytes() == b"corrupt"
    assert not result["confidence_interval"]["available"]


def test_manifest_and_protocol_mutation_require_upfront_amendment(tmp_path):
    cache, root, manifest, protocol = synthetic_cohort(tmp_path)
    changed = replace(manifest, version="2.0.0")
    with pytest.raises(ValueError, match="exact manifest"):
        run_cohort(changed, protocol, cache, tmp_path / "stale.json")
    with pytest.raises(ValueError, match="all declared"):
        run_cohort(
            manifest,
            replace(protocol, record_ids=protocol.record_ids[:1], expected_known_subjects=1),
            cache,
            tmp_path / "subset.json",
        )
    with pytest.raises(ValueError, match="Known-subject"):
        run_cohort(
            manifest,
            replace(protocol, expected_known_subjects=1),
            cache,
            tmp_path / "wrong-count.json",
        )
    path = tmp_path / "manifest.json"
    manifest.write(path)
    assert DatasetManifest.read(path).sha256 == manifest.sha256
    with pytest.raises(FileExistsError):
        manifest.write(path)


@pytest.mark.parametrize(
    "replacement",
    [
        "../outside.dat 16 1000/mV 16 0 0 0 0 channel",
        "/tmp/outside.dat 16 1000/mV 16 0 0 0 0 channel",
        "outside.dat 16 1000/mV 16 0 0 0 0 channel",
        "fixture_0.dat 16x2 1000/mV 16 0 0 0 0 channel",
        "fixture_0.dat 16:1 1000/mV 16 0 0 0 0 channel",
        "fixture_0.dat 16 0/mV 16 0 0 0 0 channel",
        "fixture_0.dat 16 1000 16 0 0 0 0 channel",
    ],
)
def test_untrusted_wfdb_header_is_rejected_before_native_parser(tmp_path, monkeypatch, replacement):
    wfdb = pytest.importorskip("wfdb")

    cache, root, manifest, protocol = synthetic_cohort(tmp_path, count=1)
    header = root / "fixture_0.hea"
    lines = header.read_text().splitlines()
    lines[1] = replacement
    header.write_text("\n".join(lines) + "\n")
    record = manifest.records[0]
    files = tuple(
        replace(item, sha256=sha256_file(header)) if item.path.endswith(".hea") else item
        for item in record.files
    )
    record = replace(record, files=files)
    manifest = replace(manifest, records=(record,))

    def forbidden(*a, **k):
        raise AssertionError("Native parser must not read an unsafe header")

    monkeypatch.setattr(wfdb, "rdrecord", forbidden)
    with pytest.raises(ValueError):
        load_record(manifest, record, cache, seconds=4)


def test_cache_symlink_and_inside_checkout_are_rejected(tmp_path):
    cache, root, manifest, protocol = synthetic_cohort(tmp_path, count=1)
    target = root / "fixture_0.dat"
    outside = tmp_path / "outside.dat"
    target.rename(outside)
    try:
        target.symlink_to(outside)
    except OSError:
        pytest.skip("OS does not permit symlink creation")
    with pytest.raises(ValueError, match="symlink"):
        load_record(manifest, manifest.records[0], cache, seconds=4)
    with pytest.raises(ValueError, match="Git checkouts"):
        load_record(
            manifest,
            manifest.records[0],
            Path(__file__).resolve().parents[1] / "local-results" / "forbidden-cache",
        )


class Response(io.BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.headers = {}


def test_download_requires_optin_license_and_verifies_before_atomic_publish(tmp_path, monkeypatch):
    from biosignal_lab.datasets import cache as module

    cache, root, manifest, protocol = synthetic_cohort(tmp_path, count=1)
    item = manifest.records[0].files[1]
    path = root / item.path
    content = path.read_bytes()
    path.unlink()
    calls = []

    class Opener:
        def open(self, *a, **k):
            calls.append(True)
            return Response(content)

    monkeypatch.setattr(module.urllib.request, "build_opener", lambda *a: Opener())
    with pytest.raises(FileNotFoundError):
        fetch_file(manifest, item, cache)
    with pytest.raises(DatasetAccessError):
        fetch_file(manifest, item, cache, download=True)
    assert not calls
    assert (
        fetch_file(manifest, item, cache, download=True, accepted_license="CC0-1.0").read_bytes()
        == content
    )
    assert len(calls) == 1
    assert not list(root.glob(".download-*"))


def test_download_checksum_and_expanded_size_fail_without_cache_artifact(tmp_path, monkeypatch):
    from biosignal_lab.datasets import cache as module

    cache, root, manifest, protocol = synthetic_cohort(tmp_path, count=1)
    item = manifest.records[0].files[1]
    path = root / item.path
    path.unlink()

    class Opener:
        def open(self, *a, **k):
            return Response(b"wrong-data")

    monkeypatch.setattr(module.urllib.request, "build_opener", lambda *a: Opener())
    with pytest.raises(DatasetIntegrityError):
        fetch_file(manifest, item, cache, download=True, accepted_license="CC0-1.0")
    small = replace(item, max_bytes=2)
    small_record = replace(
        manifest.records[0],
        files=tuple(
            small if entry.path == item.path else entry for entry in manifest.records[0].files
        ),
    )
    small_manifest = replace(manifest, records=(small_record,))
    with pytest.raises(DatasetIntegrityError):
        fetch_file(small_manifest, small, cache, download=True, accepted_license="CC0-1.0")
    assert not path.exists() and not list(root.glob(".download-*"))


def test_official_emg_enrollment_parses_source_license_headers_and_checksums(tmp_path, monkeypatch):
    from biosignal_lab.datasets import physionet as module

    cache, root, fixture, protocol = synthetic_cohort(tmp_path, count=1)
    # Simulated publisher metadata tests enrollment mechanics; these are not real
    # publisher responses and are never published as real-data execution evidence.
    checksums = "\n".join(
        f"{sha256_file(path)}  {path.name}" for path in sorted(root.iterdir()) if path.is_file()
    ).encode()

    def source(url, **kwargs):
        if "view-license" in url:
            return b"<main>Open Data Commons Attribution License v1.0</main>"
        if url.endswith("SHA256SUMS.txt"):
            return checksums
        if url.endswith("RECORDS"):
            return b"fixture_0\n"
        if url.endswith("fixture_0.hea"):
            return (root / "fixture_0.hea").read_bytes()
        raise AssertionError("No waveform is fetched while enrolling metadata")

    monkeypatch.setattr(module, "fetch_metadata", source)
    enrolled = enroll_emgdb(record_ids=["fixture_0"])
    assert enrolled.license_id == "ODC-By-1.0" and enrolled.records[0].subject is None
    assert {item.sha256 for item in enrolled.records[0].files} == {
        item.sha256 for item in fixture.records[0].files
    }
    assert enrolled.license_evidence["kind"] == "publisher_page"


def test_frozen_eeg_enrollment_is_preserved_not_rewritten():
    source = Path(__file__).resolve().parents[1] / "benchmarks/real_world/manifest.json"
    before = source.read_bytes()
    manifest = preserve_eeg_manifest(source)
    assert source.read_bytes() == before and len(manifest.records) == 9
    assert len(set(manifest.subject_groups([record.id for record in manifest.records]))) == 3
    assert all(record.session is None for record in manifest.records)


@pytest.mark.parametrize(
    "path",
    [
        "../data.dat",
        "/etc/passwd",
        "a/../data.dat",
        "a%2f../data.dat",
        "a\\data.dat",
        "data.dat?redirect=x",
    ],
)
def test_dataset_paths_reject_traversal_and_url_injection(path):
    with pytest.raises(ValueError):
        DatasetFile(path, "0" * 64)


def test_unsupported_or_ambiguous_publisher_license_and_bad_checksums_fail():
    with pytest.raises(ValueError):
        identify_license(b"Unspecified license")
    with pytest.raises(ValueError):
        identify_license(
            b"Open Data Commons Attribution License1.0 Creative Commons Attribution4.0"
        )
    with pytest.raises(ValueError):
        parse_checksums(b"not-a-checksum data.dat")
    with pytest.raises(ValueError):
        parse_checksums(("a" * 64 + " ../data.dat").encode())


def test_frozen_eeg_cli_keeps_original_protocol_and_failure_exit_status(tmp_path):
    import importlib.util

    root = Path(__file__).resolve().parents[1]
    path = root / "tools/dataset_workflow.py"
    spec = importlib.util.spec_from_file_location("dataset_workflow_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    protocol = root / "benchmarks/real_world/protocol.json"
    before = protocol.read_bytes()
    output = tmp_path / "uncached-frozen-eeg.json"
    result = module.main(
        ["frozen-eeg", "--cache", str(tmp_path / "empty-cache"), "--output", str(output)]
    )
    report = json.loads(output.read_text())
    assert (
        result == 1
        and not report["passed"]
        and len(report["failures"]) == 9
        and not report["records"]
    )
    assert protocol.read_bytes() == before
    assert not list(tmp_path.glob(".frozen-eeg-*"))


def test_cache_retrieval_cannot_bypass_enrolled_byte_limit(tmp_path):
    cache, root, manifest, protocol = synthetic_cohort(tmp_path, count=1)
    declared = manifest.records[0].files[1]
    with pytest.raises(ValueError, match="exact enrolled"):
        fetch_file(manifest, replace(declared, max_bytes=declared.max_bytes + 1), cache)
    with pytest.raises(DatasetIntegrityError, match="streaming byte"):
        sha256_file(root / declared.path, max_bytes=2)


def test_manifest_rejects_duplicate_records_and_conflicting_shared_file_budgets(tmp_path):
    cache, root, manifest, protocol = synthetic_cohort(tmp_path, count=2)
    first, second = manifest.records
    with pytest.raises(ValueError, match="source entrypoint"):
        replace(manifest, records=(first, replace(first, id="another-id")))
    shared = first.files[1]
    changed = replace(
        second, files=(second.files[0], replace(shared, max_bytes=shared.max_bytes + 1))
    )
    with pytest.raises(ValueError, match="byte limits"):
        replace(manifest, records=(first, changed))


def test_installable_dataset_cli_works_without_repository_for_explicit_manifest(
    tmp_path, monkeypatch
):
    from biosignal_lab.datasets import cli

    cache, root, manifest, protocol = synthetic_cohort(tmp_path, count=1)
    source = tmp_path / "manifest.json"
    manifest.write(source)
    target = tmp_path / "declared.json"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_source_candidates", lambda: iter(()))
    assert (
        cli.main(
            ["declare", "--manifest", str(source), "--id", "wheel-cohort", "--output", str(target)]
        )
        == 0
    )
    assert CohortProtocol.read(target).manifest_sha256 == manifest.sha256
    with pytest.raises(SystemExit) as error:
        cli.main(["preserve-eeg", "--output", str(tmp_path / "no-source.json")])
    assert error.value.code == 1 and not (tmp_path / "no-source.json").exists()
    with pytest.raises(SystemExit) as error:
        cli.main(
            ["frozen-eeg", "--cache", str(cache), "--output", str(tmp_path / "no-source-run.json")]
        )
    assert error.value.code == 1 and not (tmp_path / "no-source-run.json").exists()


def test_manifest_json_types_fail_with_clear_schema_errors(tmp_path):
    cache, root, manifest, protocol = synthetic_cohort(tmp_path, count=1)
    for changes in [
        dict(schema_version=True),
        dict(id=[]),
        dict(version=3),
        dict(source_base_url=[]),
        dict(license_id=[]),
        dict(attribution=None),
        dict(checksum_source_sha256=3),
        dict(records=[None]),
        dict(license_evidence={"kind": []}),
    ]:
        with pytest.raises(ValueError):
            replace(manifest, **changes)
    for changes in [
        dict(files=[None]),
        dict(files=[{"unknown": 3}]),
        dict(modality=[]),
        dict(format=[]),
    ]:
        with pytest.raises(ValueError):
            replace(manifest.records[0], **changes)
    with pytest.raises(ValueError):
        replace(protocol, schema_version=True)
    bad = tmp_path / "nonobject.json"
    bad.write_text("[]")
    with pytest.raises(ValueError, match="JSON object"):
        DatasetManifest.read(bad)
