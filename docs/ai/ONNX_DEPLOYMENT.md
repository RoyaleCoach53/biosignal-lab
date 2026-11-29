# Bounded CPU ONNX deployment

The optional deployment module exports and executes the existing local temporal
Conv1D and compact EEGNet research models. It does not load arbitrary ONNX
programs, Python checkpoints, custom operators or plugins. There are no bundled
pretrained weights, external model downloads, GPU providers, quantization,
microcontroller, TensorFlow Lite or edge-hardware claims.

Install `python -m pip install -e '.[deployment]'` for inference. Export and
reference verification additionally need the existing `neural` extra and a
suitable official PyTorch build. The tested machine used torch 2.15.0+cpu,
onnx 1.23.2 and onnxruntime 1.32.0. CPU inference is tested in a fresh process
where importing torch and scikit-learn is explicitly blocked.

## Export and run a real trained model

```python
from biosignal_lab.ai import train_temporal
from biosignal_lab.ai.demo import synthetic_epoch_dataset
from biosignal_lab.ai.deployment import export_onnx, load_onnx

dataset = synthetic_epoch_dataset(seed=42, n_subjects=4, trials_per_subject=8)
native, training_report = train_temporal(
    dataset, architecture='eegnet_v1', seed=42, max_epochs=8, patience=3, batch_size=8,
)
# Choose representative epochs explicitly. The demo's last subject is held out.
verification_epochs = dataset.X[-8:]
manifest = export_onnx(native, 'my-new-onnx-bundle', verification_epochs)
deployed = load_onnx('my-new-onnx-bundle')
probabilities = deployed.predict_proba(
    verification_epochs, sfreq=dataset.sfreq, unit=dataset.unit,
    channels=dataset.channels, reference=dataset.reference,
)
```

For variable-length native Conv1D, export requires `input_samples=500` or another
explicit 16..8192-sample length. An exported ONNX bundle has a fixed epoch length
for either architecture. EEGNet export must match its 64..8192-sample training
length. Inference requires matching rate, unit, channel order and reference; it
never silently resamples, reorders channels or converts units.

Export rebuilds one known local architecture from finite, shape-checked numeric
weights. It does not invoke a supplied object's arbitrary `forward` method or
use a general-purpose graph/plugin exporter. Standard ONNX operators implement
the actual convolutions, pooling, ELU, EEGNet inference BatchNorm, dense layer and
softmax. Training-only dropout and weight constraints are not inference nodes.
Float64 centering/division and explicit float32 rounding reproduce the native
NumPy normalization; network arithmetic is float32. The public ONNX input is a
single raw-amplitude float64 epoch, output is float32 class probabilities.

Before retaining a new bundle, export executes PyTorch and ONNX Runtime on the
provided 1..64 representative epochs. Probabilities must agree with `rtol=1e-5`
and `atol=1e-6`. It records the actual maximum absolute difference, input hash and
software versions. Verification is specific to those inputs; it is not a proof
for every amplitude, numerical boundary, CPU, backend version or dataset.
The native float32-normalization overflow guard also runs before inference, so
ELU cannot mask an invalid cast and return a plausible probability vector.

## Bundle schema and trust boundary

`model.onnx` and `manifest.json` are created in a new directory. Existing files,
directories and dangling symlinks are preserved. An export-reference failure
retains no success bundle. No human recordings are embedded or uploaded.

Schema `biosignal-onnx-cpu-1` records architecture, fixed input length, ordered
classes/channels, frequency, amplitude unit, reference, normalization, dependency
versions, ONNX SHA-256, framed parameter hash and a canonical manifest hash.
`native_checkpoint_sha256` is the exported model's numeric JSON lineage digest;
the native checkpoint itself is not bundled. Hashes detect accidental corruption
or changes relative to a known digest. They are **not signatures or proof of
authorship, consent, dataset license, scientific quality or model authenticity**.
An attacker able to replace the entire bundle can recompute hashes and lie about
training history, units or verification. Obtain models through a trusted channel.

Before constructing an ONNX Runtime session, loading enforces:

- Manifest ≤1 MiB, model ≤16 MiB, strict keys/types, finite numeric metadata and
  contract/file hashes. Duplicate JSON keys and unknown schemas fail.
- Standard opset 18 / IR 8 only, at most 32 nodes, no custom domains, control flow,
  functions, training graphs, sparse initializers or external tensor references.
- Exact architecture initializer names, shapes and dtypes before tensor decoding;
  ≤2,000,000 values per initializer and ≤4,000,000 across them.
- Entire parsed model equality with a rebuilt canonical fixed architecture.
  Rewiring otherwise allowed operators, changing attributes, adding inputs,
  dynamic dimensions or metadata are rejected. Other exporters' graphs are
  intentionally unsupported even if mathematically similar.
- Static positive intermediate dimensions, ≤8,000,000 values per intermediate and
  ≤256 MiB aggregate static tensor estimate. These checks execute before runtime.

ONNX Runtime receives validated **bytes**, not a model URL or a filename that can
resolve external weights. `CPUExecutionProvider` is the only provider. Intra-op
and inter-op thread limits are one, graph optimization is disabled, and native
CPU arenas/memory-pattern reuse are disabled. Input requests contain 1..64 finite
real epochs, at most 8,000,000 values, processed individually at fixed batch size
one. Outputs must be finite, nonnegative, correctly shaped and sum to one.

These restrictions narrow graph behavior and bound encoded/static data. They do
not form an OS sandbox, establish a hard process-RSS cap, protect against unknown
protobuf/runtime vulnerabilities, or promise cancellation inside a native call.
Native convolution workspaces and other modules can allocate additional memory.
Use process isolation and OS limits for adversarial service deployments. No such
service or untrusted upload endpoint is introduced here.

## Native telemetry initialization

The implementation calls the supported
`onnxruntime.disable_telemetry_events()` immediately after backend import and
before any inference session. This is a process-global opt-out. It does not
disable or alter system IDs, change system configuration, hide native logs or
invent an environment variable.

On the tested runtime, a fresh process emitted this local initialization warning
before the supported API could take effect:

```text
[W:onnxruntime:Default, telemetry_1ds.cc:613 operator()] Failed to persist telemetry device ID; using an in-memory identifier
```

No identifier value was printed. The warning is retained. It demonstrates native
environment/device-ID initialization, not an observed telemetry delivery. The
supported opt-out runs before sessions/events initiated by this module, but this
does not establish that native import performed no initialization. Other code in
the same process can also change process-global runtime settings. The module
contains no network client, remote model lookup or external-data download path;
network packet auditing was not performed as part of this check.

## Reproduction and limitations

Run `python -m pytest -ra tests/test_ai_deployment.py`. Tests execute both actual
trained architectures through CPU ONNX Runtime, compare probabilities/labels,
exercise metadata mismatches and native overflow behavior, and reject tampered
models before any runtime is created, including recomputed-digest attacks.

The [source-bound CPU reference report](ONNX_CPU_REFERENCE.json) was generated at
commit `26f61aa` on the recorded AMD EPYC CPU. It trains each architecture for at
most eight epochs, with two simulated training subjects, one validation subject
and one held-out subject (eight test epochs). Conv1D and EEGNet had synthetic
holdout accuracies 0.875 and 0.75 respectively; these are not physiological scores
and were not tuned to produce a passing accuracy claim. Deployment equivalence
passed for both, with maximum absolute probability differences 5.96e-8 and
2.98e-8. Model files were 24,213 and 10,230 bytes.

Over 50 warm single-epoch observations with one CPU thread, median native/ONNX
latencies were 0.258710/0.188189 ms for Conv1D and 0.504796/0.217087 ms for EEGNet.
These timings include the SDK's metadata checks and normalization, and ONNX's
native-overflow preflight. They exclude startup, file loading and acquisition;
they are environment-specific observations, not a deployment throughput guarantee.

Synthetic demonstration scores do not measure EEG motor imagery, EMG gestures,
disease or any physiological task. No GPU, mobile, Raspberry Pi, microcontroller,
quantization or cross-device result is established. Real task cohorts,
independent scientific review, calibration and deployment-specific performance
validation remain separate incomplete requirements.
