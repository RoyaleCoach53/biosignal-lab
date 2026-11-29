"""Opt-in licensed/pinned EEG/EMG enrollment and immutable cohort analysis reports."""

from __future__ import annotations
import argparse
from pathlib import Path
from . import (
    DatasetManifest,
    CohortProtocol,
    enroll_emgdb,
    preserve_eeg_manifest,
    run_cohort,
)


def _source_candidates():
    # Source checkouts and source distributions can carry the frozen benchmark;
    # installed wheels do not. Never assume a fixed number of package parents.
    current = Path.cwd().resolve()
    yield current
    yield from current.parents
    yield from Path(__file__).resolve().parents


def _source_root(explicit=None):
    candidates = [Path(explicit).resolve()] if explicit is not None else _source_candidates()
    for candidate in candidates:
        if (candidate / "pyproject.toml").is_file() and all(
            (candidate / "benchmarks/real_world" / name).is_file()
            for name in ("manifest.json", "protocol.json", "validate.py")
        ):
            return candidate
    raise ValueError(
        "Frozen EEG source is not included in the installed wheel. Use a trusted BioSignal Lab source checkout and --source-root PATH (or --source MANIFEST for preserve-eeg)."
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    emg = commands.add_parser(
        "enroll-emg", help="Fetch official license/RECORDS/SHA256SUMS/headers, never waveforms"
    )
    emg.add_argument("--version", default="1.0.0")
    emg.add_argument("--record", action="append")
    emg.add_argument("--output", type=Path, required=True)
    eeg = commands.add_parser(
        "preserve-eeg",
        help="Adapt frozen9record enrollment without editing original evidence/protocol",
    )
    eeg.add_argument(
        "--source",
        type=Path,
        help="Explicit preserved manifest; required when no source checkout is available",
    )
    eeg.add_argument("--source-root", type=Path, help="Trusted repository/source-distribution root")
    eeg.add_argument("--output", type=Path, required=True)
    protocol = commands.add_parser(
        "declare",
        help="Declare complete cohort, numerical tolerances, counts and CI before running",
    )
    protocol.add_argument("--manifest", type=Path, required=True)
    protocol.add_argument("--output", type=Path, required=True)
    protocol.add_argument("--id", required=True)
    protocol.add_argument("--seconds", type=float, default=60.0)
    protocol.add_argument("--window", type=float, default=2.0)
    run = commands.add_parser(
        "run",
        help="Analyze verified cached recordings; downloads require explicit flags/license acknowledgement",
    )
    run.add_argument("--manifest", type=Path, required=True)
    run.add_argument("--protocol", type=Path, required=True)
    run.add_argument("--cache", type=Path, required=True)
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--download", action="store_true")
    run.add_argument("--accept-license")
    frozen = commands.add_parser(
        "frozen-eeg", help="Run existing unchanged9record EEG protocol; use fresh output path"
    )
    frozen.add_argument(
        "--source-root",
        type=Path,
        help="Trusted repository/source-distribution root containing frozen benchmark",
    )
    frozen.add_argument("--cache", type=Path, required=True)
    frozen.add_argument("--output", type=Path, required=True)
    frozen.add_argument("--download", action="store_true")
    args = parser.parse_args(argv)
    if args.output.exists() or args.output.is_symlink():
        parser.error("Output exists; choose a new path to preserve previous scientific evidence")
    try:
        if args.command == "enroll-emg":
            manifest = enroll_emgdb(version=args.version, record_ids=args.record)
            manifest.write(args.output)
            print(
                f"Enrolled {len(manifest.records)} realEMG records with official checksums/license; no waveforms downloaded"
            )
        elif args.command == "preserve-eeg":
            source = (
                args.source
                if args.source is not None
                else _source_root(args.source_root) / "benchmarks/real_world/manifest.json"
            )
            manifest = preserve_eeg_manifest(source)
            manifest.write(args.output)
            print(
                f"Preserved {len(manifest.records)} checksum-pinned EEG enrollments; original protocol/evidence unchanged"
            )
        elif args.command == "declare":
            manifest = DatasetManifest.read(args.manifest)
            protocol = CohortProtocol(
                args.id,
                manifest.sha256,
                tuple(record.id for record in manifest.records),
                len({record.subject for record in manifest.records if record.subject is not None}),
                analysis_seconds=args.seconds,
                welch_window_s=args.window,
            )
            protocol.write(args.output)
            print(
                f"Declared {len(protocol.record_ids)} records, {protocol.expected_known_subjects} known subjects and fixed numerical/CI policy"
            )
        elif args.command == "run":
            report = run_cohort(
                DatasetManifest.read(args.manifest),
                CohortProtocol.read(args.protocol),
                args.cache,
                args.output,
                download=args.download,
                accepted_license=args.accept_license,
            )
            print(report["evidence_kind"], report["counts"])
            return 0 if report["passed"] else 1
        else:
            import importlib.util

            root = _source_root(args.source_root)
            spec = importlib.util.spec_from_file_location(
                "_biosignal_frozen_eeg_validation", root / "benchmarks/real_world/validate.py"
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            run = module.run

            import os
            import tempfile
            from biosignal_lab.datasets.cache import external_cache

            external_cache(args.cache)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            # The historical runner writes its own destination. Give it a new
            # private path, then exclusively publish without replacing evidence.
            with tempfile.TemporaryDirectory(
                prefix=".frozen-eeg-", dir=args.output.parent
            ) as scratch:
                staged = Path(scratch) / "report.json"
                report = run(args.cache, args.download, staged)
                os.link(staged, args.output)
            return 0 if report["passed"] else 1
    except (ValueError, OSError, RuntimeError) as error:
        parser.exit(1, f"{type(error).__name__}: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
