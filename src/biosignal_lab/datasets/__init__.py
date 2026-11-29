"""Explicit-license, checksum-pinned real-data workflows; no automatic downloads."""

from .models import DatasetFile, DatasetRecord, DatasetManifest
from .cache import DatasetAccessError, fetch_file
from .physionet import enroll_emgdb, preserve_eeg_manifest
from .workflow import CohortProtocol, load_record, run_cohort

__all__ = [
    "DatasetFile",
    "DatasetRecord",
    "DatasetManifest",
    "DatasetAccessError",
    "fetch_file",
    "enroll_emgdb",
    "preserve_eeg_manifest",
    "CohortProtocol",
    "load_record",
    "run_cohort",
]
