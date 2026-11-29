# Studio development checkpoint

Branch: `studio/platform`; worktree: `/workspace/biosignal-worktrees/studio`.
The parent integration branch owns merging and pushing. This worktree does not
modify shared CLI routing, package declarations or the original dashboard.

Implemented: strict versioned workflow model, reviewed built-in scientific nodes,
typed DAG validation/execution, runtime unit/rate/modality contracts, finite PSD
contracts, source-bound framed fingerprints, bounded detached LRU caching,
cooperative cancellation/deadlines, explicit trusted registry, CSV root and
pre-allocation count limits, JSON/Python export, no-overwrite standalone CLI,
functional Streamlit editor/inspection/report exports, synthetic benchmark and
working example workflows.

Independent foundation review found nested mapping hash ambiguity and acceptance
of overflowed PSDs. Both were fixed and regression-tested. Definition fingerprints
now distinguish callable source/identity; plugin authors still own hidden-state
revision discipline. CSV count preflight now occurs before full pandas allocation.

Latest focused verification: **26 passed, no skips** using the Studio worktree
with the engine worktree appended to `biosignal_lab.__path__` for integration.
The engine is not copied into or modified by this workstream. The suite exercises
AppTest execution, metadata-preserving engine filters/resampling, node contracts,
malformed imports, code-generation escaping, failure retry, bounded cache,
cancellation, source traversal, CSV limits and numeric overflow. Parent must
rerun against the final merged package. Critical Ruff checks passed before the
last additional regression cases; rerun before integration.

The first synthetic timing run preceded framed fingerprints and remains in the
ignored local-results directory. The fresh framed-source report is
`SYNTHETIC_EXECUTION_FRAMED.json`. These are two synthetic runs, not performance
claims about clinical data or physical acquisition hardware. Python allocator
peaks are not process RSS.

Next exact actions:

1. Commit this implementation for parent integration and rerun full merged tests.
2. Integrate the website agent's separately owned static visual editor, verify
   iframe protocol, desktop/mobile interactions, and package-data inclusion.
3. Add real simulated acquisition and subject-grouped AI nodes using completed
   Live/AI APIs, with integration tests and actual measured output, before exposing
   them in the registry. No placeholder acquisition or model nodes exist.
4. Assess remaining editor and v0.8 acceptance requirements honestly; parallel
   scheduling, durable execution and all advanced node families remain incomplete.

## Resumed integration follow-up

Commit `668b690` contains the first runtime/application implementation. Commit
`ddf9fbd` moves component declaration into an importable module so unified
`st.Page` navigation works and adds the acknowledged single-flight event protocol.
The parent integrates the website agent's separately tested canvas files.

Implemented real Live/AI nodes: `live_simulate`, `ai_demo`, `epoch_features`,
`ai_evaluate`, `ai_train`, `ai_model_json`, and `ai_predict`. Optional modules are
checked before registration. The two new templates execute actual simulated
acquisition to original analysis/report and actual grouped evaluation to portable
training/inference. No physical-device or unimplemented deep-learning nodes are
exposed. Epoch extraction rejects cross-subject overlap in the same samples.
CSV preflight additionally rejects row-width mismatches (preventing pandas inferred
indices) and duplicate/empty headers; four independent-review regressions cover it.

Focused integration suite after these changes: **34 passed, no skips** with the
completed Engine/Live/AI worktrees added to the package import path. This is not
final merged-branch validation; the parent must repeat it after integration.
Critical Ruff checks passed. Synthetic integration artifact
`SYNTHETIC_LIVE_AI.json` records actual 4-node virtual acquisition plus analysis
(1,000 samples) and 5-node AI workflow (32 synthetic trials, 4 held-out subject
folds). Observed single-run elapsed times were about 0.219 s and 1.212 s,
respectively. Python allocator peaks were about 1.42 MB and 23.43 MB. These are
single local synthetic observations, not physiological, end-to-end hardware,
throughput-distribution or process-RSS claims.

Exact next action: parent cherry-pick the follow-up commit, run the full merged
suite plus actual unified-navigation/browser flows, and retain the external
physical hardware, scientific review and real-user gates as incomplete. Durable
execution, parallel DAG scheduling, plugin compatibility certification and all
requested advanced research node families remain unimplemented.

## Final scientific catalogue and concurrency follow-up

Focused suite now **51 passed, no skips** (3.69 s in this run), including two
actual Streamlit success-to-failure/edit stale-result regressions. Critical Ruff
checks pass. Engine/Live/AI imports were appended from their completed worktrees;
parent must run its final merged-package gate before packaging/publication.

Added actual FFT, complex STFT, density spectrogram, DPSS multitaper PSD, spectral
entropy, band integration, bipolar reference, PLV, bad-channel candidates,
epoch/baseline/ERP, EMG descriptors/activation candidates, explicit-reviewed ICA,
CWT coefficients, subject-grouped CSP/LDA and log-Euclidean covariance nodes.
Large JSON transforms check allocation bounds; wavelet coefficients are never
represented as calibrated PSD. Explicit labeled epoch datasets retain units,
reference and subject/event metadata. No physical hardware or clinical results
are claimed.

Optional parallel execution is complete for reviewed pure definitions, bounded to
four workers; default remains serial. Deterministic topological manifests,
main-thread callbacks/cache/admission, detached read-only output arrays, serial
barriers, 32 MB parallel-input-copy allowance, shared retained-output limits,
per-cache execution ownership and cooperative sibling failure/deadline cancellation
are regression-tested. Internal failures do not mutate the caller's event.
Cleanup joins all workers; native calls cannot be forcibly preempted. Cache reuse
is an in-process retry aid, not durable resumable execution. The earlier
checkpoint statement that all parallel scheduling is incomplete is superseded.

Visual groups/layout use separately validated view-state metadata. Scientific
workflow hashes exclude layout. Failed reruns clear old outputs before attempting
execution, and displayed results must match the current scientific graph hash.

Exact next action: parent integrate this final commit, freeze source, run the
combined packaging/Docker/security/regression gates and publication checks. Do
not expand this workstream before those final combined checks. External physical
hardware, independent methods review and real user evaluation remain incomplete.

## Data-only durable recovery follow-up

Branch `studio/durable-checkpoints` starts at verified integration `8f46265`.
`CheckpointStore` is an explicit SDK option for supported completed pure outputs;
UI/CLI do not automatically write recordings. The original LRU owner lock and
reviewed parallel execution remain intact. Exact workflow/source/dependency/
definition+port contract/Python/execution-limit/worker/source-root identities bind
store sessions, and current content-derived inputs bind every restored node.

Implemented uncompressed immutable JSON/raw-array archives, explicit package-type
allowlist, bounded ZIP preflight, per-array hashes and output fingerprints,
constructor dtype and repeated-reference/copy allocation preflight, static
symlink-ancestor checks, OS crash-released exclusive ownership, capacity limits
and no-replace publication. Unsupported output shapes/types/budgets are reported
as unpersisted, not successful recovery. Private outside-checkout storage is
required by the documented usage contract; caches can contain raw data and labels.
Checksums detect corruption, not malicious rewrites by an authorized filesystem
writer. See `DURABLE_CHECKPOINTS.md` for exact format/limits/unsupported types.

Actual focused verification: **18 checkpoint tests passed** in 4.69 s, including
an abrupt subprocess exit followed by a fresh process restoring a completed pure
node without rerunning its instrumented calculation. Changed source/software/
workflow/definitions/settings and corrupted records reject; changed file content
misses old keys and preserves old records. Constructor uint8-to-float64 expansion
and repeated references reject before NumPy allocation. Entire Studio regression
suite: **69 passed, no skips** in 7.59 s. Critical Ruff and `git diff --check` pass.
These local results do not replace final merged-package/CI validation or establish
cross-version/distributed recovery, physical hardware or independent review.

Exact next action: parent integrate this commit, rerun final combined checks as
needed, and preserve phase-one immutable scientific/package/Docker evidence.
