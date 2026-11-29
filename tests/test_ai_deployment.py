"""Actual CPU equivalence, narrow graph trust, resource and metadata boundaries."""
from hashlib import sha256
import json
import shutil
import subprocess
import sys
from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("sklearn")
torch = pytest.importorskip("torch")
onnx = pytest.importorskip("onnx")
pytest.importorskip("onnxruntime")

from biosignal_lab.ai import TemporalModel, train_temporal
from biosignal_lab.ai.demo import synthetic_epoch_dataset
from biosignal_lab.ai.neural import _network
from biosignal_lab.ai import deployment


def _metadata(data):
    return {"sfreq": data.sfreq, "unit": data.unit, "channels": data.channels,
            "reference": data.reference}


@pytest.fixture(scope="module")
def bundles(tmp_path_factory):
    root = tmp_path_factory.mktemp("onnx-fixtures")
    data = synthetic_epoch_dataset(seed=11, n_subjects=4, trials_per_subject=6)
    result = {}
    for architecture in ("temporal_conv1d_v1", "eegnet_v1"):
        native, report = train_temporal(data, architecture=architecture, max_epochs=3, seed=11)
        directory = root / architecture
        manifest = deployment.export_onnx(native, directory, data.X[-6:], input_samples=500)
        result[architecture] = (directory, native, data, manifest, report)
    return result


@pytest.mark.parametrize("architecture", ["temporal_conv1d_v1", "eegnet_v1"])
def test_real_trained_models_match_native_probabilities_and_labels(bundles, architecture):
    path, native, data, manifest, training = bundles[architecture]
    deployed = deployment.load_onnx(path)
    X = data.X[-6:]
    actual = deployed.predict_proba(X, **_metadata(data))
    expected = native.predict_proba(X, batch_size=1, **_metadata(data))
    np.testing.assert_allclose(actual, expected, rtol=deployment.RTOL, atol=deployment.ATOL)
    np.testing.assert_array_equal(deployed.predict(X, **_metadata(data)), native.predict(X, **_metadata(data)))
    assert manifest["verification"]["epochs"] == 6 and manifest["verification"]["passed"]
    assert training["epochs_executed"] >= 1
    assert 0 < deployed.intermediate_estimated_bytes <= deployment.INTERMEDIATE_BYTES_LIMIT
    copied = deployed.manifest
    copied["channels"].reverse()
    copied["unit"] = "changed"
    np.testing.assert_array_equal(actual, deployed.predict_proba(X, **_metadata(data)))
    with pytest.raises(FileExistsError):
        deployment.export_onnx(native, path, X, input_samples=500)


def test_runtime_rejects_semantic_shape_complex_and_nonfinite_inputs(bundles):
    path, _, data, _, _ = bundles["eegnet_v1"]
    model = deployment.load_onnx(path)
    for key, value in [("unit", "mV"), ("sfreq", data.sfreq + 1),
                       ("channels", tuple(reversed(data.channels))), ("reference", "different")]:
        metadata = dict(_metadata(data), **{key: value})
        with pytest.raises(ValueError, match="must match"):
            model.predict_proba(data.X[:1], **metadata)
    for X in [data.X[:1, :, :-1], data.X[:1].astype(complex),
              np.full((1, 4, 500), np.nan), np.broadcast_to(data.X[:1], (65, 4, 500))]:
        with pytest.raises(ValueError):
            model.predict_proba(X, **_metadata(data))


def _copy(bundles, tmp_path, architecture="temporal_conv1d_v1"):
    source = bundles[architecture][0]
    target = tmp_path / "modified"
    shutil.copytree(source, target)
    return target


def _rewrite_contract(directory, manifest):
    manifest.pop("contract_sha256", None)
    manifest["contract_sha256"] = sha256(deployment._canonical(manifest)).hexdigest()
    (directory / "manifest.json").write_bytes(deployment._canonical(manifest))


def _mutate_graph(directory, mutation):
    path = directory / "model.onnx"
    graph = onnx.load_model_from_string(path.read_bytes())
    mutation(graph)
    raw = graph.SerializeToString(deterministic=True)
    path.write_bytes(raw)
    manifest = json.loads((directory / "manifest.json").read_text())
    manifest["onnx_sha256"] = sha256(raw).hexdigest()
    _rewrite_contract(directory, manifest)


@pytest.mark.parametrize("attack", ["external", "custom_domain", "control_flow", "function",
                                    "unexpected_io", "dynamic_shape", "huge_tensor", "rewire",
                                    "nonfinite_weight", "node_attribute", "producer"])
def test_hostile_models_rejected_before_runtime_even_with_recomputed_hashes(bundles, tmp_path, monkeypatch, attack):
    target = _copy(bundles, tmp_path)

    def mutate(model):
        if attack == "external":
            tensor = model.graph.initializer[0]
            tensor.data_location = onnx.TensorProto.EXTERNAL
            item = tensor.external_data.add()
            item.key, item.value = "location", "../../private.npy"
        elif attack == "custom_domain":
            model.graph.node[0].domain = "untrusted.example"
        elif attack == "control_flow":
            model.graph.node[0].op_type = "Loop"
        elif attack == "function":
            model.functions.add().name = "unreviewed_function"
        elif attack == "unexpected_io":
            model.graph.input.add().CopyFrom(onnx.helper.make_tensor_value_info("other", onnx.TensorProto.STRING, [1]))
        elif attack == "dynamic_shape":
            dimension = model.graph.input[0].type.tensor_type.shape.dim[0]
            dimension.ClearField("dim_value")
            dimension.dim_param = "arbitrary_batch"
        elif attack == "huge_tensor":
            model.graph.initializer[0].dims[0] = 10**9
        elif attack == "rewire":
            model.graph.node[-1].input[0] = "features"
        elif attack == "nonfinite_weight":
            tensor = model.graph.initializer[0]
            values = onnx.numpy_helper.to_array(tensor).copy()
            values.flat[0] = np.inf
            tensor.CopyFrom(onnx.numpy_helper.from_array(values, tensor.name))
        elif attack == "node_attribute":
            model.graph.node[0].attribute.add().CopyFrom(onnx.helper.make_attribute("unexpected", 1))
        else:
            model.producer_name = "arbitrary producer"

    _mutate_graph(target, mutate)
    reached_runtime = []

    def runtime():
        reached_runtime.append(True)
        raise AssertionError("Unvalidated graph reached runtime")

    monkeypatch.setattr(deployment, "_ort", runtime)
    with pytest.raises(ValueError):
        deployment.load_onnx(target)
    assert reached_runtime == []


def test_large_initializer_rejected_before_numpy_tensor_decode(bundles, tmp_path, monkeypatch):
    target = _copy(bundles, tmp_path)
    _mutate_graph(target, lambda model: model.graph.initializer[0].dims.__setitem__(0, 10**9))
    monkeypatch.setattr(onnx.numpy_helper, "to_array", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("unsafe tensor decoded")))
    with pytest.raises(ValueError, match="shape"):
        deployment.load_onnx(target)


def test_contract_and_file_integrity_byte_limits_and_duplicate_json_keys(bundles, tmp_path, monkeypatch):
    target = _copy(bundles, tmp_path)
    manifest_path = target / "manifest.json"
    original = manifest_path.read_bytes()
    manifest = json.loads(original)
    manifest["unit"] = "changed"
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="contract hash"):
        deployment.load_onnx(target)
    manifest_path.write_bytes(original)
    model = target / "model.onnx"
    model.write_bytes(model.read_bytes() + b"tampered")
    with pytest.raises(ValueError, match="SHA-256"):
        deployment.load_onnx(target)
    manifest_path.write_text('{"format":"a","format":"b"}')
    with pytest.raises(ValueError, match="Duplicate"):
        deployment.load_onnx(target)
    manifest_path.write_bytes(original)
    monkeypatch.setattr(deployment, "MANIFEST_LIMIT", 4)
    with pytest.raises(ValueError, match="byte limit"):
        deployment.load_onnx(target)


def test_static_resource_budget_checked_before_runtime(bundles, tmp_path, monkeypatch):
    path = bundles["eegnet_v1"][0]
    monkeypatch.setattr(deployment, "INTERMEDIATE_VALUES_LIMIT", 1)
    monkeypatch.setattr(deployment, "_ort", lambda: (_ for _ in ()).throw(AssertionError("resource guard ran too late")))
    with pytest.raises(ValueError, match="resource budget"):
        deployment.load_onnx(path)


def test_native_normalization_overflow_cannot_be_masked_by_elu(tmp_path):
    network = _network(1, 2)
    with torch.no_grad():
        for parameter in network.parameters():
            parameter.zero_()
        network[0].weight.fill_(1)
    model = TemporalModel(network, ("a", "b"), ("channel",), 250., "uV", "explicit", np.zeros(1), np.ones(1))
    deployment.export_onnx(model, tmp_path / "overflow", np.zeros((1, 1, 64)), input_samples=64)
    metadata = {"sfreq": 250., "unit": "uV", "channels": ("channel",), "reference": "explicit"}
    huge_negative = np.full((1, 1, 64), -1e200)
    with pytest.raises(ValueError, match="normalization overflow"):
        model.predict_proba(huge_negative, **metadata)
    with pytest.raises(ValueError, match="normalization overflow"):
        deployment.load_onnx(tmp_path / "overflow").predict_proba(huge_negative, **metadata)


def test_telemetry_supported_opt_out_precedes_session_construction(bundles, monkeypatch):
    import onnxruntime as ort
    events = []

    def disable():
        events.append("disabled")

    def create(*args, **kwargs):
        assert events and events[-1] == "disabled"
        events.append("session")
        return ort.InferenceSession(*args, **kwargs)

    proxy = SimpleNamespace(disable_telemetry_events=disable, SessionOptions=ort.SessionOptions,
                            GraphOptimizationLevel=ort.GraphOptimizationLevel, InferenceSession=create)
    monkeypatch.setitem(sys.modules, "onnxruntime", proxy)
    deployment.load_onnx(bundles["temporal_conv1d_v1"][0])
    assert events == ["disabled", "session"]


def test_export_rebuilds_known_architecture_and_failed_reference_leaves_no_bundle(bundles, tmp_path, monkeypatch):
    _, native, data, _, _ = bundles["temporal_conv1d_v1"]
    # Ignore a caller-overridden forward; export only known local numeric state.
    monkeypatch.setattr(native.network, "forward", lambda *args: (_ for _ in ()).throw(AssertionError("arbitrary forward executed")))
    deployment.export_onnx(native, tmp_path / "rebuilt", data.X[:2], input_samples=500)
    original = deployment.OnnxModel.predict_proba

    def wrong(self, *args, **kwargs):
        value = original(self, *args, **kwargs)
        value[:] = [.01, .99]
        return value

    monkeypatch.setattr(deployment.OnnxModel, "predict_proba", wrong)
    with pytest.raises(ValueError, match="native CPU reference"):
        deployment.export_onnx(native, tmp_path / "failed", data.X[:2], input_samples=500)
    assert not (tmp_path / "failed").exists()


def test_cpu_inference_does_not_import_torch_or_sklearn(bundles):
    from pathlib import Path
    import os
    script = """
import importlib.abc,sys
class BlockOptionalTraining(importlib.abc.MetaPathFinder):
 def find_spec(self, fullname, path=None, target=None):
  if fullname.split('.')[0] in {'torch','sklearn'}:
   raise ModuleNotFoundError('Training dependency intentionally unavailable')
sys.meta_path.insert(0,BlockOptionalTraining())
import numpy as np
from biosignal_lab.ai.deployment import load_onnx
model=load_onnx(sys.argv[1]); metadata=model.manifest
result=model.predict_proba(np.zeros((1,len(metadata['channels']),metadata['input_samples'])),
 sfreq=metadata['sfreq'],unit=metadata['unit'],channels=metadata['channels'],reference=metadata['reference'])
assert result.shape==(1,len(metadata['classes']))
assert 'torch' not in sys.modules and 'sklearn' not in sys.modules
"""
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable, "-c", script, str(bundles["eegnet_v1"][0])],
                            env={**os.environ, "PYTHONPATH": str(root / "src")},
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
