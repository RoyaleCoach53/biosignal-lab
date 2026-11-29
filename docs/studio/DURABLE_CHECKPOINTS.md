# Data-only local workflow recovery

Studio now supports an explicit, local checkpoint store for completed pure-node
outputs. It complements the bounded in-memory LRU. A new process can recover
completed outputs after failure or abrupt process termination, rather than
repeating those scientific calculations. Acquisition, file reads, timestamped
reports and other impure nodes always execute again.

```python
from pathlib import Path
from biosignal_lab.studio import Workflow, Executor, CheckpointStore, builtin_registry

workflow = Workflow.from_json(
    Path("examples/workflows/eeg_quality.json").read_text(encoding="utf-8")
)
# Use a private directory OUTSIDE the Git checkout. Archives contain actual
# recording arrays, labels, metadata and model coefficients when those occur.
store = CheckpointStore("/workspace/private-biosignal-checkpoints/run-001")
result = Executor(builtin_registry(), checkpoint=store).execute(workflow)
print([(n["node"], n["checkpoint_status"]) for n in result.manifest["nodes"]])
```

Run the same code in a new process with the same software, workflow, node
definitions and execution settings. The included EEG template restores five
pure nodes; its timestamped HTML report runs again. `checkpoint_hit` distinguishes
restoration from an ordinary memory-cache hit. Status values are `saved`,
`restored`, `impure`, `unsupported` and `not_enabled`. An unsupported value still
executes and can use the LRU, but its manifest explicitly says it was not
persisted; no restart capability is claimed for that node.

The API is opt-in: `Executor(..., checkpoint=CheckpointStore(path))`. Existing
executors, the UI and CLI do not silently persist recordings. `CheckpointLimits`
can be passed as `CheckpointStore(path, limits=CheckpointLimits(...))`.

## Exact execution and input binding

The store's immutable `checkpoint.json` binds the workflow SHA-256, installed
Python-source SHA-256, dependency versions, every used node's definition and port
contract hash, Python version, processing limits, worker count and a digest of
the configured source root. Changing those settings raises `CheckpointError`;
preserve the old store and choose a new directory. The store is not a migration
format across arbitrary code versions or environments.

Before consulting a node archive, the executor rereads required impure inputs,
checks current scientific input contracts and recomputes the key from current
input contents/metadata, parameters, definition identity and software context.
Changing a CSV file therefore misses the old downstream key and calculates a
new result. Prior archives are preserved under their original content keys.
Restored outputs also pass normal port, unit, modality, rate and shared retained
output checks before admission. Output arrays are detached and read-only.

Each accepted pure-node output is committed before its completed callback. Files
use temporary creation, data fsync and atomic no-replace publication; prior
archives are never overwritten. A conflicting output for an existing pure-node
key fails explicitly. Unix/Windows OS advisory ownership prevents simultaneous
store sessions and releases ownership when a process dies. The existing
one-active-execution-per-LRU rule remains in force. These tests establish
process-restart recovery; storage hardware/power-failure guarantees have not
been independently established.

## Restricted format and resource limits

Each node archive is an uncompressed `ZIP_STORED` container with a strict JSON
manifest and generated raw numeric-array members. The decoder never extracts
files, evaluates Python, loads pickle/joblib, or imports a module named by archive
data. Object tags select only explicitly imported package classes:
`Recording`, `AnalysisConfig`, `AnalysisResults`, engine `Signal`/`Epochs`, AI
`FeatureDataset`/`EpochDataset`, and portable `LinearModel`.

Plain dictionaries with string keys, tuples, lists, finite scalar JSON values,
allowlisted fixed-width numeric arrays, and one-dimensional Unicode label arrays
are supported. Numeric dtypes are boolean, signed/unsigned integers of 1/2/4/8
bytes, float32/64 and complex64/128. Typed scientific constructors require their
actual native field dtypes (float64, int64 events or Unicode labels), preventing
small-dtype archives from expanding silently during conversion. Scientific
metadata/configuration must contain plain JSON containers rather than nested
typed objects/arrays. Nonfinite arrays, float16/extended precision, object or
structured arrays, arbitrary dataclasses/subclasses, custom plugin classes,
multidimensional Unicode arrays and values exceeding the limits are explicitly
unsupported. The current registry's broad algorithm catalogue does not imply
that every conceivable plugin output can be checkpointed.

The complete encoded structure, constructor field schemas and repeated array
references are checked before any array loading/construction. Aggregate budgets
charge conservative owned constructor/admission/cache copies, rather than only
unique stored blobs. An archive with repeated references cannot hide allocations
behind one array-table entry. Default per-record bounds are 64 MB archive bytes,
1 MB JSON, 32 MB per array, 48 MB aggregate array/copy allowance, 4,000,000 values
per array, 128 arrays, depth 48 and 50,000 structural items. Effective usable
scientific payload can be substantially smaller because copies count against the
aggregate allowance. These are application bounds, not a hard process-RSS limit.
The directory defaults to 512 entries and 512 MB; old files are not automatically
deleted to make room. Capacity failures require a new store or deliberate local
maintenance. Interrupted temporary files can remain and count toward capacity.

Before `ZipFile` parses a directory, its byte size and declared member count are
bounded. Compression, encryption, duplicate/unexpected names, ZIP64/multipart
containers and comments are rejected. Shapes/dtypes/byte counts are validated
before NumPy allocation; raw data hashes are checked before decoding. Unicode
label metadata is bounded before allocating its declared dtype. A manifest hash,
per-array SHA-256, current context comparison and restored-output fingerprint
detect corruption and inconsistent data. Corrupt matching entries fail closed
instead of being silently used or reported as successful recovery.

Checksums do not authenticate a cache against a malicious writer who can replace
data and recompute hashes. Keep stores private, outside repositories and on a
filesystem controlled by the researcher. New store files are created privately;
existing root/ancestor symlinks and nonregular entries are rejected. This does not
claim protection from a hostile process concurrently replacing trusted filesystem
ancestors. Never publish checkpoint archives as scientific reports or share
human recordings through them without an explicit privacy decision.

## Verification scope

`tests/studio/test_checkpoints.py` exercises an actual subprocess exit while the
store is owned, then a new process that restores the completed pure recording
without rerunning its instrumented calculation. It also covers fresh-executor
restoration of analysis, engine signals/epochs, Unicode-labeled AI datasets and
portable models; changed workflow/source/software/definitions; changed external
file contents; CRC-valid data corruption; malformed type/allocation metadata;
constructor dtype expansion and repeated-reference budgets; archive member limits;
compressed/path-traversal members; ownership, static symlinks and preservation of
existing user files. It does not establish arbitrary distributed execution,
cross-version migration, physical hardware or independent scientific validation.
