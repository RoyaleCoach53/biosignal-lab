# Licensed, checksum-pinned EEG and EMG workflows

The `biosignal_lab.datasets` package and installable
`python -m biosignal_lab.datasets.cli` interface provide actual EDF/WFDB loading, immutable
cohort reports and opt-in downloads. It preserves the frozen v0.3 nine-record EEG
protocol and its existing evidence. The new general runner performs descriptive
mean-removed signal/PSD interoperability checks; it does not replace that filtered
EEG protocol or establish clinical, physiological or AI accuracy.

The required optional WFDB dependency is `wfdb>=4.1,<5`; the EEG and PSD checks
also need MNE. In an existing development environment:

```sh
python -m pip install "wfdb>=4.1,<5"
```

## Enroll the official small EMG dataset

The enrollment command is intended for the versioned PhysioNet **Examples of
Electromyograms** dataset. It retrieves the publisher license page, `RECORDS`,
`SHA256SUMS.txt` and the small WFDB headers. It does not download waveforms.
Records are discovered from official `RECORDS`, and each header and its exact
referenced data files must have publisher SHA-256 checksums. Missing checksums,
unsupported/ambiguous license text and unsupported header structures fail.

```sh
python tools/dataset_workflow.py enroll-emg --version 1.0.0 --output local-results/emg-enrollment-v1.json
python tools/dataset_workflow.py declare --manifest local-results/emg-enrollment-v1.json --id emg-interoperability-v1 --seconds 60 --window 2 --output local-results/emg-protocol-v1.json
```

A manifest binds dataset/version, original source URLs, exact file hashes, byte
limits, license/attribution and license/checksum-source evidence. Subject and
session identifiers remain `null` when not authoritatively enrolled. Clinical
record names do not become participant IDs, training labels or diagnostic truth.
The protocol declares every included record, known-subject count, processing
window, numerical tolerances, memory/download limits and confidence-interval
policy **before** analysis. Cohort or tolerance changes require a new protocol
bound to the amended manifest.

Review the actual license ID, terms and attribution in the successful enrollment.
Only then use that exact ID with `--accept-license` and opt in to waveform download:

```sh
python tools/dataset_workflow.py run --manifest local-results/emg-enrollment-v1.json --protocol local-results/emg-protocol-v1.json --cache ../biosignal-human-data --output local-results/emg-run-v1.json --download --accept-license ODC-By-1.0
```

`ODC-By-1.0` above is an example acknowledgement, not a claim about an inaccessible
license page. The command requires agreement with the license actually detected
from the publisher. Omit `--download` to require already cached, verified files.
No secret or paid service is required by these open-data workflows. A successful
metadata enrollment is not proof that waveform downloading or analysis succeeded.

### Current external access limit

The attempted official dataset and checksum endpoints returned a proxy tunnel
`403 Forbidden` in this environment. No EMG enrollment or recording checksum has
been invented, no human EMG recording was retrieved, and no real-EMG result is
claimed. An additive `physionet.org` environment draft change is separate from
runtime access; retry enrollment after that setting is applied. The executable
workflow and parser/security checks were tested with explicitly synthetic WFDB
fixtures generated locally by WFDB 4.3.1. Those fixtures are not human evidence.

## Reuse the frozen nine-record EEG protocol

Run the existing unchanged protocol against its original outside-repository
cache. Use a fresh output path; add `--download` only when intentionally retrieving
the checksum-pinned official subset:

```sh
python tools/dataset_workflow.py frozen-eeg --cache ../biosignal-human-data --output local-results/frozen-eeg-new-run.json
```

This delegates to `benchmarks/real_world/validate.py`; it leaves the original
manifest, processing settings, numerical tolerances and published reports intact.
To reuse the original nine enrollments in the separate general interoperability
workflow, create a derived manifest and declare a distinct protocol:

```sh
python tools/dataset_workflow.py preserve-eeg --output local-results/eeg-enrollment-v1.json
python tools/dataset_workflow.py declare --manifest local-results/eeg-enrollment-v1.json --id eeg-descriptive-interop-v1 --output local-results/eeg-descriptive-protocol-v1.json
```

Installed wheel users can run enrollment/declaration/analysis without a checkout.
The frozen historical benchmark itself requires a trusted source checkout or
source distribution: pass `--source-root PATH` to `frozen-eeg`, or an explicit
`--source MANIFEST` to `preserve-eeg`. Missing source files produce a clear error;
the CLI does not invent package-relative repository paths. The source wrapper
`tools/dataset_workflow.py` delegates to this same installable implementation.

The derived manifest records the preserved release-manifest digest. It does not
pretend that license metadata was newly fetched. The general cache layout is
`CACHE/DATASET_ID/VERSION/relative-publisher-path`; the frozen runner retains its
existing cache layout. No old cache file is moved or overwritten automatically.

## Parsing, units and cache boundaries

Human data caches must be outside every Git checkout, including worktrees.
Retrieval accepts verified HTTPS from the explicitly approved publisher, rejects
redirects, enforces streaming byte limits, hashes bytes before publishing the
cache entry and uses exclusive publication. Existing corrupt files are reported
and preserved. Cache paths reject traversal, URL injection and symlink chains.

WFDB headers are preflighted before native parsing: only enrolled local signal
files, regular single-segment records, bounded sample/channel counts, one sample
per frame and zero skew are supported. Mixed-frame/mixed-rate streams require an
explicit separate resampling workflow. Electrical gain and units must be explicit,
finite and positive; unknown calibration is not replaced by guessed units.
Physical WFDB values are converted per channel from `V`, `mV` or `uV` to `uV`.
Original labels, gain, baseline, ADC metadata and comments remain in the loaded
`Signal` and outside-repository source cache. The reference stays unknown when
not supplied by authoritative source metadata. Optional baseline/ADC defaults
follow the WFDB format and are recorded explicitly.

The report intentionally omits raw headers, comments, source channel labels,
annotations, waveforms and timestamps. This is an explicit privacy choice, not
silent metadata loss: source files and in-memory metadata remain available for
local inspection. Reports retain public enrollment IDs/hashes and indexed derived
channel statistics. Review any human-data output before sharing it. Generic
parsers are not a security sandbox; use trusted pinned sources and OS resource
limits for adversarial inputs.

## Outcomes, confidence intervals and AI grouping

Every enrolled record receives a `passed`, `failed` or `blocked` outcome.
`attempted_records` and `analyzed_records` are separate: a missing recording or
network denial does not count as analyzed data. No record is silently excluded.
Success requires all declared records to pass finite-value and matched-setting
MNE Welch checks. MNE and SciPy may share underlying numerical routines; agreement
is interoperability evidence, not fully independent scientific validation.

Reports include RMS and, for EMG, descriptive amplitude/time/spectral features.
They are not artifact labels, fatigue determinations or disease predictions. The
fixed CI policy is a seeded percentile bootstrap over **subject means** of
record/channel mean RMS, with at least three verified subjects and all records
passing. Unknown IDs, insufficient subjects or incomplete records make the CI
explicitly unavailable. This convenience-cohort amplitude summary is not a
population confidence interval for diagnostic accuracy or clinical suitability.

`manifest.subject_groups(record_ids)` provides the identifiers consumed by the
existing subject-disjoint AI interfaces and rejects any unknown subject. Real
supervised training additionally requires authoritative event labels and a
predeclared evaluation protocol. This small unannotated EMG example enrollment
does not manufacture such labels or cross-subject accuracy results.

## Reproduce the software checks

```sh
python -m pytest tests/test_dataset_workflow.py -ra
```

The tests exercise actual synthetic WFDB round trips and unit/gain preservation,
matched PSD calculations, record/failure accounting, declared subject-level CI,
unknown-ID rejection, immutable reports, checksum/size enforcement, opt-in license
acknowledgement and unsafe-header rejection before native parsing. Publisher
metadata responses are mocked only in enrollment unit tests and are clearly
labelled synthetic; they are not recorded as real-data execution evidence.
