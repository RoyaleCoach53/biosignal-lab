"""Declared-cohort real/synthetic interoperability runner with immutable reports."""

from __future__ import annotations
from dataclasses import asdict, dataclass
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import re
import numpy as np
from ..engine import Signal, detrend_signal, emg_features, welch_psd
from .cache import DatasetAccessError, external_cache, fetch_file
from .models import DatasetManifest, safe_path


@dataclass(frozen=True)
class CohortProtocol:
    id: str
    manifest_sha256: str
    record_ids: tuple[str, ...]
    expected_known_subjects: int
    analysis_seconds: float = 60.0
    welch_window_s: float = 2.0
    psd_rtol: float = 1e-7
    psd_atol_uv2_per_hz: float = 1e-10
    max_samples_per_record: int = 20_000_000
    max_cache_bytes: int = 256_000_000
    bootstrap_samples: int = 2000
    bootstrap_seed: int = 42
    confidence_level: float = 0.95
    minimum_ci_subjects: int = 3
    schema_version: int = 1

    def __post_init__(self):
        if (
            type(self.schema_version) is not int
            or self.schema_version != 1
            or not isinstance(self.id, str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", self.id)
            or not isinstance(self.manifest_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", self.manifest_sha256)
        ):
            raise ValueError("Require versioned protocol ID and exact enrolled-manifest SHA-256")
        records = tuple(self.record_ids)
        if not records or len(records) != len(set(records)):
            raise ValueError("Declare each included record exactly once before execution")
        for number in [
            self.analysis_seconds,
            self.welch_window_s,
            self.psd_rtol,
            self.psd_atol_uv2_per_hz,
        ]:
            if not np.isfinite(number) or number <= 0:
                raise ValueError("Finite positive analysis windows/tolerances required")
        if self.welch_window_s > self.analysis_seconds or self.analysis_seconds > 600:
            raise ValueError("Welch window must fit a bounded analysis duration <=600s")
        for number, low, high in [
            (self.expected_known_subjects, 0, len(records)),
            (self.max_samples_per_record, 16, 100_000_000),
            (self.max_cache_bytes, 1, 2_000_000_000),
            (self.bootstrap_samples, 100, 10000),
            (self.bootstrap_seed, 0, 2**32 - 1),
            (self.minimum_ci_subjects, 3, 1000),
        ]:
            if isinstance(number, bool) or not isinstance(number, int) or not low <= number <= high:
                raise ValueError("Protocol resource/count/CI settings exceed bounds")
        if not np.isfinite(self.confidence_level) or not 0 < self.confidence_level < 1:
            raise ValueError("Declare confidence level in(0,1)")
        object.__setattr__(self, "record_ids", records)

    @property
    def sha256(self):
        return hashlib.sha256(
            json.dumps(
                asdict(self), sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()
        ).hexdigest()

    def write(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as output:
            json.dump(asdict(self), output, indent=2, allow_nan=False)
            output.write("\n")

    @classmethod
    def read(cls, path):
        path = Path(path)
        if path.stat().st_size > 200_000:
            raise ValueError("Protocol exceeds size bound")
        return cls(**json.loads(path.read_text()))


def _wfdb_signal(record, root, seconds, max_samples):
    import wfdb

    header_path = root / (record.entrypoint + ".hea")
    if header_path.stat().st_size > 200_000:
        raise ValueError("WFDB header exceeds bound")
    lines = [
        line
        for line in header_path.read_text(encoding="ascii").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    parts = lines[0].split()
    if len(parts) < 4 or "/" in parts[0]:
        raise ValueError("Only single-segment regular WFDB records are supported")
    if parts[0] != Path(record.entrypoint).name:
        raise ValueError("WFDB header record identity differs from enrolled entrypoint")
    channel_count = int(parts[1])
    rate = float(parts[2])
    count = int(parts[3])
    if (
        not 1 <= channel_count <= 64
        or not np.isfinite(rate)
        or not 1 <= rate <= 50000
        or count < 16
        or len(lines) < channel_count + 1
    ):
        raise ValueError("WFDB header has unsupported sample/channel metadata")
    enrolled = {item.path for item in record.files}
    parent = Path(record.entrypoint).parent
    for line in lines[1 : channel_count + 1]:
        fields = line.split()
        if len(fields) < 3:
            raise ValueError("WFDB signal metadata is incomplete")
        specification = re.fullmatch(
            r"(8|16|24|32|61|80|160|212|310|311)(?:x([0-9]+))?(?::(-?[0-9]+))?(?:\+([0-9]+))?",
            fields[1],
        )
        if (
            specification is None
            or int(specification[2] or 1) != 1
            or int(specification[3] or 0) != 0
        ):
            raise ValueError(
                "Mixed-frame/mixed-rate/skewed WFDB signals are unsupported; explicit resampling is required"
            )
        calibration = re.fullmatch(
            r"([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)(?:\((-?[0-9]+)\))?/(V|mV|uV)",
            fields[2],
        )
        if (
            calibration is None
            or not np.isfinite(float(calibration[1]))
            or float(calibration[1]) <= 0
        ):
            raise ValueError(
                "WFDB requires explicit finite positive gain and electrical units; defaults are not inferred"
            )
        name = fields[0]
        safe_path(name)
        related = (parent / name).as_posix()
        if related not in enrolled:
            raise ValueError("WFDB header references an unenrolled signal file")
        if (root / related).is_symlink() or not (root / related).resolve().is_relative_to(
            root.resolve()
        ):
            raise ValueError("WFDB signal references cannot traverse symlinks/outside cache")
        if int(specification[4] or 0) > (root / related).stat().st_size:
            raise ValueError("WFDB byte offset lies beyond enrolled data file")
    limit = min(count, int(np.floor(seconds * rate)))
    if limit * channel_count > max_samples:
        raise ValueError("WFDB requested samples exceed resource limit")
    raw = wfdb.rdrecord(
        str(root / record.entrypoint), sampfrom=0, sampto=limit, physical=True, m2s=False
    )
    if (
        raw.p_signal is None
        or raw.p_signal.shape != (limit, channel_count)
        or not np.isclose(raw.fs, rate, rtol=0, atol=1e-12)
    ):
        raise ValueError("WFDB parser disagrees with preflight sample metadata")
    factors = {"V": 1e6, "mV": 1e3, "uV": 1.0, "µV": 1.0, "μV": 1.0}
    if len(raw.units) != channel_count or any(unit not in factors for unit in raw.units):
        raise ValueError(
            "All WFDB channel amplitude units must be explicit supported electrical units"
        )
    data = raw.p_signal.T * np.array([factors[unit] for unit in raw.units])[:, None]
    metadata = {
        "format": "WFDB",
        "wfdb_version": version("wfdb"),
        "source_record_id": record.id,
        "original_units": list(raw.units),
        "physical_conversion": "WFDB calibration to physical values, then explicitly to uV",
        "calibration_policy": "Explicit gain/unit required; optional baseline/ADC fields follow WFDB format defaults and are retained",
        "source_header_sha256": next(
            item.sha256 for item in record.files if item.path == record.entrypoint + ".hea"
        ),
        "adc_res": list(raw.adc_res),
        "signal_format": list(raw.fmt),
        "byte_offset": list(raw.byte_offset),
        "samps_per_frame": list(raw.samps_per_frame),
        "skew": list(raw.skew),
        "base_time": raw.base_time.isoformat() if raw.base_time is not None else None,
        "base_date": raw.base_date.isoformat() if raw.base_date is not None else None,
        "adc_gain": list(raw.adc_gain),
        "baseline": list(raw.baseline),
        "adc_zero": list(raw.adc_zero),
        "source_comments": list(raw.comments or []),
        "source_samples": count,
        "analysis_samples": limit,
        "subject": record.subject,
        "session": record.session,
        "identity_source": record.identity_source,
        "reference_note": "Reference is not inferred from EMG channel names; see original publisher header",
    }
    return Signal(data, rate, tuple(raw.sig_name), record.modality, "uV", None, metadata)


def load_record(
    manifest,
    record,
    cache,
    *,
    seconds=60.0,
    max_samples=20_000_000,
    download=False,
    accepted_license=None,
):
    if record not in manifest.records:
        raise ValueError("Record must belong to the validated manifest")
    root = external_cache(cache) / manifest.id / manifest.version
    for item in record.files:
        fetch_file(manifest, item, cache, download=download, accepted_license=accepted_license)
    if record.format == "wfdb":
        signal = _wfdb_signal(record, root, seconds, max_samples)
    else:
        from ..engine import load_mne

        signal = load_mne(
            root / record.entrypoint, modality=record.modality, max_samples=max_samples
        )
        stop = min(signal.data.shape[1], int(np.floor(seconds * signal.sfreq)))
        signal = signal.transformed(
            signal.data[:, :stop],
            "declared_first_segment",
            parameters={"start_sample": 0, "stop_sample": stop, "requested_seconds": seconds},
        )
    return signal


def analyze_record(signal, protocol):
    import mne

    processed = detrend_signal(signal, "constant")
    frequencies, power = welch_psd(processed, window_s=protocol.welch_window_s)
    segment = int(round(protocol.welch_window_s * processed.sfreq))
    reference, reference_f = mne.time_frequency.psd_array_welch(
        processed.data * 1e-6,
        sfreq=processed.sfreq,
        n_fft=segment,
        n_per_seg=segment,
        n_overlap=segment // 2,
        window="hann",
        average="mean",
        remove_dc=True,
        verbose="ERROR",
    )
    reference *= 1e12
    same_grid = np.array_equal(frequencies, reference_f)
    error = abs(power - reference)
    limit = protocol.psd_atol_uv2_per_hz + protocol.psd_rtol * abs(reference)
    passed = bool(same_grid and np.all(np.isfinite(reference)) and np.all(error <= limit))
    rms = np.sqrt(np.mean(processed.data**2, axis=1))
    if not np.all(np.isfinite(rms)):
        raise ValueError("Numerical overflow in recording RMS")
    # Reports contain derived summaries, not raw headers, comments, annotations,
    # source channel labels, waveforms or timestamps. Those remain in Signal/cache.
    descriptions = [{"channel_index": i, "rms_uv": float(value)} for i, value in enumerate(rms)]
    if signal.modality == "emg":
        for item, features in zip(descriptions, emg_features(processed)):
            item.update(
                {
                    key: value
                    for key, value in features.items()
                    if key not in {"channel", "amplitude_unit"}
                }
            )
    return {
        "sampling_hz": signal.sfreq,
        "channels": len(signal.channels),
        "analyzed_samples": signal.data.shape[1],
        "analyzed_seconds": signal.duration_s,
        "unit": "uV",
        "processing": {
            "mean_removal": True,
            "highpass": None,
            "lowpass": None,
            "notch": None,
            "re_reference": False,
            "welch_window_s": protocol.welch_window_s,
            "note": "Descriptive interoperability only; not the frozen v0.3 filtered EEG protocol",
        },
        "matched_psd": {
            "passed": passed,
            "same_frequency_grid": same_grid,
            "bins": int(power.size),
            "failing_bins": int(np.count_nonzero(error > limit)),
            "max_abs_error_uv2_per_hz": float(np.max(error)),
            "rtol": protocol.psd_rtol,
            "atol_uv2_per_hz": protocol.psd_atol_uv2_per_hz,
            "independence_limit": "MNE/SciPy may share underlying numerical routines",
        },
        "derived_channels": descriptions,
        "record_mean_rms_uv": float(rms.mean()),
        "passed": passed,
    }


def _confidence(records, protocol):
    policy = {
        "method": "percentile bootstrap of subject means of record/channel mean RMS",
        "confidence_level": protocol.confidence_level,
        "resamples": protocol.bootstrap_samples,
        "seed": protocol.bootstrap_seed,
        "minimum_subjects": protocol.minimum_ci_subjects,
        "interpretation": "Descriptive acquisition-amplitude summary of enrolled convenience cohort, not diagnostic accuracy or population validation",
    }
    if any(item["status"] != "passed" or item["subject"] is None for item in records):
        return {
            **policy,
            "available": False,
            "reason": "Every enrolled record must pass and have a verified subject ID",
        }
    groups = {}
    for item in records:
        groups.setdefault(item["subject"], []).append(item["analysis"]["record_mean_rms_uv"])
    if len(groups) < protocol.minimum_ci_subjects:
        return {
            **policy,
            "available": False,
            "reason": "Insufficient independently identified subjects for declared CI policy",
        }
    values = np.array([np.mean(groups[key]) for key in sorted(groups)])
    rng = np.random.default_rng(protocol.bootstrap_seed)
    estimates = values[
        rng.integers(0, len(values), size=(protocol.bootstrap_samples, len(values)))
    ].mean(axis=1)
    tail = (1 - protocol.confidence_level) / 2
    low, high = np.quantile(estimates, [tail, 1 - tail])
    return {
        **policy,
        "available": True,
        "known_subjects": len(groups),
        "mean_rms_uv": float(values.mean()),
        "lower_uv": float(low),
        "upper_uv": float(high),
    }


def run_cohort(manifest, protocol, cache, output, *, download=False, accepted_license=None):
    if not isinstance(manifest, DatasetManifest):
        raise ValueError("A validated manifest is required")
    output = Path(output)
    if output.exists() or output.is_symlink():
        raise FileExistsError("Existing scientific reports are preserved; select a new output")
    if protocol.manifest_sha256 != manifest.sha256 or set(protocol.record_ids) != {
        record.id for record in manifest.records
    }:
        raise ValueError(
            "Protocol must bind exact manifest and all declared records; amend before changing cohort"
        )
    known = {record.subject for record in manifest.records if record.subject is not None}
    if len(known) != protocol.expected_known_subjects:
        raise ValueError("Known-subject count differs from predeclared protocol")
    files = {item.path: item for record in manifest.records for item in record.files}
    if sum(item.max_bytes for item in files.values()) > protocol.max_cache_bytes:
        raise ValueError(
            "Enrolled worst-case download budget exceeds declared cohort resource limit"
        )
    external_cache(cache)
    lookup = {record.id: record for record in manifest.records}
    records = []
    for identity in protocol.record_ids:
        record = lookup[identity]
        outcome = {
            "record_id": identity,
            "subject": record.subject,
            "session": record.session,
            "modality": record.modality,
            "source_sha256": {item.path: item.sha256 for item in record.files},
        }
        try:
            signal = load_record(
                manifest,
                record,
                cache,
                seconds=protocol.analysis_seconds,
                max_samples=protocol.max_samples_per_record,
                download=download,
                accepted_license=accepted_license,
            )
            result = analyze_record(signal, protocol)
            outcome.update(status="passed" if result["passed"] else "failed", analysis=result)
        except FileNotFoundError:
            outcome.update(
                status="blocked",
                reason="required pinned recording is not cached; download is opt-in",
            )
        except DatasetAccessError:
            outcome.update(
                status="blocked",
                reason="publisher/network/license/checksum access failed; inspect cache and runtime configuration; existing files preserved",
            )
        except Exception as error:
            outcome.update(
                status="failed",
                reason="record parsing/analysis failed",
                exception_type=type(error).__name__,
            )
        records.append(outcome)
    counts = {
        name: sum(item["status"] == name for item in records)
        for name in ["passed", "failed", "blocked"]
    }
    report = {
        "schema_version": 1,
        "scope": "Real-data computational interoperability"
        if manifest.evidence_kind == "human_recordings"
        else "SYNTHETIC FIXTURE ONLY; not real-data evidence",
        "evidence_kind": manifest.evidence_kind,
        "dataset": {
            "id": manifest.id,
            "version": manifest.version,
            "url": manifest.dataset_url,
            "license": manifest.license_id,
            "license_url": manifest.license_url,
            "attribution": manifest.attribution,
        },
        "manifest_sha256": manifest.sha256,
        "protocol_sha256": protocol.sha256,
        "protocol": asdict(protocol),
        "software": {name: version(name) for name in ["numpy", "scipy", "mne"]},
        "expected_records": len(protocol.record_ids),
        "attempted_records": len(records),
        "analyzed_records": sum("analysis" in item for item in records),
        "counts": counts,
        "known_subjects": len(known),
        "records_without_subject_id": sum(record.subject is None for record in manifest.records),
        "records": records,
        "confidence_interval": _confidence(records, protocol),
        "passed": counts["passed"] == len(protocol.record_ids),
        "limitations": [
            "No clinical/physiological ground truth, artifact sensitivity/specificity, or independent review established",
            "No unknown participant/session IDs invented; unannotated EMG does not create supervised AI labels",
            "Existing frozen EEG pilot evidence and processing policies remain separate and unchanged",
            "Human waveforms/headers/comments/annotations are not exported in this report",
        ],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as file:
        json.dump(report, file, indent=2, allow_nan=False)
        file.write("\n")
    return report
