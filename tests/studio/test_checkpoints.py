"""Actual restart/retry, invalidation, allocation and corruption boundaries."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

import numpy as np
import pytest

from biosignal_lab.studio import (CheckpointStore, CheckpointLimits, CheckpointError, Executor,
                                  Workflow, Node, Connection, builtin_registry, Definition, Port,
                                  NodeExecutionError, Cache)
from biosignal_lab.studio.checkpoint.codec import canonical, sha256


ROOT = Path(__file__).resolve().parents[2]


def demo():
    return Workflow((Node("demo", "simulate", {"duration_s": 2, "n_channels": 1}),))


def execute(workflow, path, **kwargs):
    return Executor(builtin_registry(), checkpoint=CheckpointStore(path), **kwargs).execute(workflow)


def archive(path, node="demo"):
    return next((path / "entries").glob(node + "--*.zip"))


def rewrite(path, change, *, extra=None, compression=zipfile.ZIP_STORED):
    with zipfile.ZipFile(path) as source:
        content = {name: source.read(name) for name in source.namelist()}
    manifest = json.loads(content["manifest.json"])
    change(manifest, content)
    body = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
    manifest["manifest_sha256"] = sha256(canonical(body))
    content["manifest.json"] = canonical(manifest)
    if extra:
        content.update(extra)
    # Fault injection modifies only this test's private checkpoint directory.
    with zipfile.ZipFile(path, "w", compression=compression) as destination:
        for name, raw in content.items():
            destination.writestr(name, raw)


def test_new_executor_restores_recording_analysis_signal_epochs_and_models(tmp_path):
    workflow = Workflow.from_json((ROOT / "examples/workflows/eeg_quality.json").read_text())
    first = execute(workflow, tmp_path / "baseline")
    second = execute(workflow, tmp_path / "baseline")
    assert [node["checkpoint_status"] for node in first.manifest["nodes"]] == ["saved", "saved", "saved", "impure", "saved", "saved"]
    assert [node["checkpoint_hit"] for node in second.manifest["nodes"]] == [True, True, True, False, True, True]
    np.testing.assert_array_equal(first.outputs["demo"]["out"].data_uv, second.outputs["demo"]["out"].data_uv)
    assert not second.outputs["demo"]["out"].data_uv.flags.writeable
    engine = pytest.importorskip("biosignal_lab.engine")
    workflow = Workflow((Node("demo", "simulate", {"duration_s": 4, "n_channels": 2}),
                         Node("signal", "engine_signal", inputs={"recording": Connection("demo")}),
                         Node("epochs", "epochs", {"events": [250, 500], "baseline": [-.2, 0]}, {"signal": Connection("signal")}),
                         Node("average", "epoch_average", inputs={"epochs": Connection("epochs")})))
    execute(workflow, tmp_path / "engine")
    restored = execute(workflow, tmp_path / "engine")
    assert all(node["checkpoint_hit"] for node in restored.manifest["nodes"])
    assert isinstance(restored.outputs["signal"]["out"], engine.Signal)
    assert restored.outputs["epochs"]["out"].data.shape == (2, 2, 251)
    pytest.importorskip("sklearn")
    workflow = Workflow.from_json((ROOT / "examples/workflows/grouped_ai.json").read_text())
    execute(workflow, tmp_path / "ai")
    restored = execute(workflow, tmp_path / "ai")
    assert restored.manifest["nodes"][0]["checkpoint_hit"]  # Unicode labels survive safe JSON encoding.
    assert restored.manifest["nodes"][2]["checkpoint_hit"]  # Explicit allowlisted portable model.
    assert restored.outputs["portable_model"]["out"]["format"] == "biosignal-linear-json"


def test_abrupt_process_restart_recovers_completed_pure_node_without_rerun(tmp_path):
    script = tmp_path / "restart.py"
    script.write_text('''import json, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import numpy as np
from biosignal_lab.models import Recording
from biosignal_lab.studio import *
def source(inputs, parameters, context):
    with Path(sys.argv[3]).open("a") as handle: handle.write("ran\\n")
    return {"out": Recording(np.sin(np.arange(200)/100*2*np.pi*10)[None],100,("A",))}
def interrupted(inputs, parameters, context):
    if sys.argv[4] == "crash": os._exit(17)
    return {"out": {"samples": inputs["signal"].data_uv.shape[1]}}
registry = Registry()
registry.register(Definition("instrumented_pure",{}, {"out":Port("recording")},source,lambda p:None),trusted=True)
registry.register(Definition("interrupt",{"signal":Port("recording")},{"out":Port("json")},interrupted,lambda p:None,pure=False),trusted=True)
workflow = Workflow((Node("source","instrumented_pure"),Node("interrupt","interrupt",inputs={"signal":Connection("source")})))
result = Executor(registry,checkpoint=CheckpointStore(sys.argv[2])).execute(workflow)
print(json.dumps({"checkpoint_hit":result.manifest["nodes"][0]["checkpoint_hit"],"samples":result.outputs["interrupt"]["out"]["samples"]}))
''')
    store, count = tmp_path / "store", tmp_path / "counter.txt"
    command = [sys.executable, str(script), str(ROOT / "src"), str(store), str(count)]
    first = subprocess.run(command + ["crash"], capture_output=True, text=True, timeout=30)
    assert first.returncode == 17 and count.read_text() == "ran\n"
    second = subprocess.run(command + ["resume"], capture_output=True, text=True, timeout=30)
    assert second.returncode == 0, second.stderr
    assert json.loads(second.stdout) == {"checkpoint_hit": True, "samples": 200}
    assert count.read_text() == "ran\n"  # Instrumentation proves the pure computation was not rerun.


def test_changed_workflow_source_software_and_definitions_cannot_restore(tmp_path, monkeypatch):
    import biosignal_lab.studio.runtime as runtime
    store = tmp_path / "store"
    execute(demo(), store)
    before = (store / "checkpoint.json").read_bytes()
    with pytest.raises(CheckpointError, match="context mismatch"):
        execute(Workflow((Node("demo", "simulate", {"seed": 5}),)), store)
    original_source = runtime.source_fingerprint
    monkeypatch.setattr(runtime, "source_fingerprint", lambda: "0" * 64)
    with pytest.raises(CheckpointError, match="context mismatch"):
        execute(demo(), store)
    monkeypatch.setattr(runtime, "source_fingerprint", original_source)
    original_version = runtime.version
    monkeypatch.setattr(runtime, "version", lambda name: "changed-version" if name == "numpy" else original_version(name))
    with pytest.raises(CheckpointError, match="context mismatch"):
        execute(demo(), store)
    monkeypatch.setattr(runtime, "version", original_version)
    registry = builtin_registry()
    from dataclasses import replace
    registry.definitions["simulate"] = replace(registry["simulate"], revision="changed")
    with pytest.raises(CheckpointError, match="context mismatch"):
        Executor(registry, checkpoint=CheckpointStore(store)).execute(demo())
    assert (store / "checkpoint.json").read_bytes() == before


def test_changed_file_inputs_are_reread_and_old_content_keys_are_not_reused(tmp_path):
    source = tmp_path / "signal.csv"
    samples = np.sin(np.arange(200) / 100 * 2 * np.pi * 10)
    np.savetxt(source, samples[:, None], header="A", comments="")
    workflow = Workflow((Node("csv", "csv", {"path": source.name, "sfreq": 100}),
                         Node("psd", "psd", {"window_s": 1}, {"signal": Connection("csv")})))
    store = tmp_path / "store"
    first = execute(workflow, store, source_root=tmp_path)
    original = archive(store, "psd")
    before = original.read_bytes()
    np.savetxt(source, (2 * samples)[:, None], header="A", comments="")
    second = execute(workflow, store, source_root=tmp_path)
    assert not second.manifest["nodes"][1]["checkpoint_hit"]
    np.testing.assert_allclose(second.outputs["psd"]["out"]["power"], first.outputs["psd"]["out"]["power"] * 4, atol=1e-14)
    assert original.read_bytes() == before and len(list((store / "entries").glob("*.zip"))) == 2


def test_crc_valid_blob_corruption_is_rejected_by_sha256(tmp_path):
    execute(demo(), tmp_path / "store")
    def corrupt(manifest, content):
        member = manifest["arrays"][0]["member"]
        raw = content[member]
        content[member] = bytes([raw[0] ^ 1]) + raw[1:]
    rewrite(archive(tmp_path / "store"), corrupt)
    with pytest.raises(NodeExecutionError, match="checksum"):
        execute(demo(), tmp_path / "store")


@pytest.mark.parametrize("mutation,diagnosis", [
    (lambda m: m["arrays"][0].update(shape=[2**50], nbytes=2**53), "value limit"),
    (lambda m: m["arrays"][0].update(dtype="|O"), "dtype"),
    (lambda m: m["identity"].update(node_id="another_node"), "binding mismatch"),
    (lambda m: m["value"]["items"]["out"].update(name="malicious_checkpoint_module"), "Unknown checkpoint object"),
])
def test_declared_allocations_types_and_bindings_are_checked_before_restoration(tmp_path, mutation, diagnosis, monkeypatch):
    store = tmp_path / "store"
    execute(demo(), store)
    rewrite(archive(store), lambda manifest, content: mutation(manifest))
    if diagnosis in {"value limit", "dtype", "binding mismatch"}:
        monkeypatch.setattr(np, "frombuffer", lambda *a, **k: (_ for _ in ()).throw(AssertionError("allocation before validation")))
    with pytest.raises(NodeExecutionError, match=diagnosis):
        execute(demo(), store)
    assert "malicious_checkpoint_module" not in sys.modules


def test_compressed_extra_and_duplicate_archive_members_are_rejected(tmp_path):
    for name, extra, compression in [("compressed", None, zipfile.ZIP_DEFLATED),
                                      ("traversal", {"../../escape": b"no"}, zipfile.ZIP_STORED)]:
        store = tmp_path / name
        execute(demo(), store)
        rewrite(archive(store), lambda m, c: None, extra=extra, compression=compression)
        with pytest.raises(NodeExecutionError, match="compressed|members"):
            execute(demo(), store)
    assert not (tmp_path.parent / "escape").exists()


@pytest.mark.parametrize("attack", ["constructor_dtype", "repeated_constructor_copies"])
def test_typed_constructor_allocations_are_preflighted_before_numpy_allocation(tmp_path, monkeypatch, attack):
    store = tmp_path / "store"
    execute(demo(), store)
    def mutate(manifest, content):
        if attack == "constructor_dtype":
            descriptor = manifest["arrays"][0]
            raw = bytes(4096)
            descriptor.update(dtype="|u1", shape=[1, 4096], nbytes=4096, sha256=sha256(raw))
            content[descriptor["member"]] = raw
        else:
            recording = manifest["value"]["items"]["out"]
            manifest["value"]["items"]["out"] = {"t": "list", "items": [recording] * 50}
    rewrite(archive(store), mutate)
    monkeypatch.setattr(np, "frombuffer", lambda *a, **k: (_ for _ in ()).throw(AssertionError("allocated before typed preflight")))
    maximum = 5000 if attack == "constructor_dtype" else 50000
    limits = CheckpointLimits(max_array_bytes=5000, max_total_array_bytes=maximum)
    with pytest.raises(NodeExecutionError, match="constructor dtype|Expanded checkpoint"):
        Executor(builtin_registry(), checkpoint=CheckpointStore(store, limits=limits)).execute(demo())


def test_array_member_count_is_bounded_before_opening_archive_directory(tmp_path):
    store = tmp_path / "store"
    execute(demo(), store)
    rewrite(archive(store), lambda m, c: None, extra={f"unused-{i}": b"x" for i in range(200)})
    with pytest.raises(NodeExecutionError, match="ZIP directory"):
        execute(demo(), store)


def test_existing_user_files_symlinks_and_active_store_owner_are_preserved(tmp_path):
    directory = tmp_path / "user-files"
    directory.mkdir()
    marker = directory / "important.txt"
    marker.write_text("preserve")
    with pytest.raises(CheckpointError, match="nonempty"):
        execute(demo(), directory)
    assert marker.read_text() == "preserve"
    store = tmp_path / "store"
    identity = {"workflow_sha256": "1" * 64, "source_sha256": "2" * 64,
                "definitions": {}, "dependencies": {}, "execution": {}}
    with CheckpointStore(store).session(identity):
        with pytest.raises(CheckpointError, match="active owner"):
            with CheckpointStore(store).session(identity):
                pass
    if os.name != "nt":
        link = tmp_path / "link"
        link.symlink_to(store, target_is_directory=True)
        with pytest.raises(CheckpointError, match="symlink"):
            CheckpointStore(link)
        ancestor = tmp_path / "ancestor-link"
        ancestor.symlink_to(store, target_is_directory=True)
        with pytest.raises(CheckpointError, match="ancestors"):
            CheckpointStore(ancestor / "new-store")
        assert not (store / "new-store").exists()


def test_unsupported_checkpoint_dtype_is_reported_as_unpersisted_not_fake_recovery(tmp_path):
    registry, calls = builtin_registry(), []
    def half_precision(i, p, c):
        calls.append(1)
        return {"out": {"frequencies": np.array([0., 1., 2.]), "power": np.ones((1, 3), dtype=np.float16),
                        "channels": ("A",), "unit": "uV^2/Hz", "sfreq": 4.}}
    registry.register(Definition("half", {}, {"out": Port("spectrum")}, half_precision, lambda p: None), trusted=True)
    workflow = Workflow((Node("half", "half"),))
    for _ in range(2):
        result = Executor(registry, checkpoint=CheckpointStore(tmp_path / "store")).execute(workflow)
        assert result.manifest["nodes"][0]["checkpoint_status"] == "unsupported"
        assert not result.manifest["nodes"][0]["checkpoint_hit"]
    assert calls == [1, 1]


def test_checkpoint_limits_and_existing_cache_ownership_remain_explicit(tmp_path):
    with pytest.raises(ValueError):
        CheckpointLimits(max_archive_bytes=True)
    with pytest.raises(TypeError):
        Executor(builtin_registry(), checkpoint=tmp_path)
    cache = Cache()
    executor = Executor(builtin_registry(), cache=cache, checkpoint=CheckpointStore(tmp_path / "store"))
    first = executor.execute(demo())
    second = executor.execute(demo())
    assert first.manifest["checkpoint_enabled"] and second.manifest["nodes"][0]["cache_hit"]
    assert second.manifest["nodes"][0]["checkpoint_status"] == "saved"
    assert cache._execution_lock.acquire(blocking=False)
    cache._execution_lock.release()


def test_directory_capacity_never_evicts_previous_records(tmp_path):
    store = tmp_path / "store"
    workflow = Workflow((Node("a", "simulate", {"duration_s": 2, "n_channels": 1}),
                         Node("b", "simulate", {"duration_s": 2, "n_channels": 1, "seed": 2})))
    with pytest.raises(NodeExecutionError, match="store capacity"):
        Executor(builtin_registry(), checkpoint=CheckpointStore(store, limits=CheckpointLimits(max_store_entries=1))).execute(workflow)
    assert len(list((store / "entries").glob("*.zip"))) == 1


def test_header_numeric_type_tampering_and_execution_settings_are_rejected(tmp_path):
    store = tmp_path / "store"
    execute(demo(), store)
    with pytest.raises(CheckpointError, match="context mismatch"):
        execute(demo(), store, max_workers=2)
    metadata = store / "checkpoint.json"
    value = json.loads(metadata.read_text())
    value["identity"]["execution"]["max_workers"] = 1.0  # Equal under Python ==, different typed JSON.
    metadata.write_text(json.dumps(value))
    with pytest.raises(CheckpointError, match="context mismatch"):
        execute(demo(), store)
