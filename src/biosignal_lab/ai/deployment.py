"""Optional CPU ONNX bundles for two fixed local research architectures.

The importer accepts only canonical graphs constructed here, not general ONNX.
Size/shape checks and hashes are integrity controls, not an OS sandbox or proof
of the identity, consent, license, or quality of a model's training data.
"""
from __future__ import annotations

import copy
from hashlib import sha256
from importlib.metadata import version
import json
from numbers import Real
from pathlib import Path
import shutil

import numpy as np

from .neural import TemporalModel, _network, _normalize, _torch
from .portable import _real_json_number, _unique_pairs

MODEL_LIMIT = 16 * 1024 * 1024
MANIFEST_LIMIT = 1024 * 1024
TENSOR_VALUES_LIMIT = 2_000_000
TOTAL_TENSOR_VALUES_LIMIT = 4_000_000
INTERMEDIATE_VALUES_LIMIT = 8_000_000
INTERMEDIATE_BYTES_LIMIT = 256 * 1024 * 1024
INPUT_VALUES_LIMIT = 8_000_000
ARCHITECTURES = {"temporal_conv1d_v1", "eegnet_v1"}
RTOL, ATOL = 1e-5, 1e-6


def _onnx():
    try:
        import onnx
    except ImportError as exc:
        raise ImportError("Install biosignal-lab[deployment] for bounded CPU ONNX support") from exc
    return onnx


def _ort():
    try:
        import onnxruntime
    except ImportError as exc:
        raise ImportError("Install biosignal-lab[deployment] for ONNX Runtime CPU inference") from exc
    # Supported process-global opt-out, before constructing any runtime session.
    onnxruntime.disable_telemetry_events()
    return onnxruntime


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _digest_arrays(arrays):
    digest = sha256()
    for name in sorted(arrays):
        array = np.ascontiguousarray(arrays[name])
        header = _canonical({"name": name, "dtype": array.dtype.str, "shape": list(array.shape)})
        digest.update(len(header).to_bytes(8, "big"))
        digest.update(header)
        payload = array.tobytes()
        digest.update(len(payload).to_bytes(8, "big"))
        digest.update(payload)
    return digest.hexdigest()


def _hex(value):
    return isinstance(value, str) and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def _bounded_json(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(MANIFEST_LIMIT + 1)
    if len(raw) > MANIFEST_LIMIT:
        raise ValueError("ONNX manifest exceeds byte limit")
    try:
        return json.loads(raw, object_pairs_hook=_unique_pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Nonfinite JSON")))
    except (RecursionError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid bounded ONNX manifest JSON") from exc


def _validate_manifest(value):
    fields = {"format", "schema_version", "architecture", "input_samples", "channels", "classes",
              "sfreq", "unit", "reference", "normalization", "onnx_sha256", "parameters_sha256",
              "native_checkpoint_sha256", "contract_sha256", "verification", "software", "scope"}
    if not isinstance(value, dict) or set(value) != fields or type(value["schema_version"]) is not int or value["schema_version"] != 1 or value["format"] != "biosignal-onnx-cpu-1":
        raise ValueError("Unsupported ONNX bundle schema")
    if not isinstance(value["architecture"], str) or value["architecture"] not in ARCHITECTURES:
        raise ValueError("ONNX supports only fixed local Conv1D and EEGNet architectures")
    minimum = 64 if value["architecture"] == "eegnet_v1" else 16
    if type(value["input_samples"]) is not int or not minimum <= value["input_samples"] <= 8192:
        raise ValueError("ONNX epoch length is outside fixed architecture bounds")
    for name, minimum_count, maximum in [("channels", 1, 128), ("classes", 2, 256)]:
        items = value[name]
        if (not isinstance(items, list) or not minimum_count <= len(items) <= maximum
                or any(not isinstance(item, str) or not 1 <= len(item) <= 1024 for item in items)
                or len(set(items)) != len(items)):
            raise ValueError(f"ONNX {name} require unique bounded JSON strings")
    if not _real_json_number(value["sfreq"]) or value["sfreq"] <= 0:
        raise ValueError("ONNX requires a finite positive sampling frequency")
    if any(not isinstance(value[name], str) or not 1 <= len(value[name]) <= 1024 for name in ("unit", "reference")):
        raise ValueError("ONNX requires explicit bounded unit and reference")
    normalization = value["normalization"]
    if not isinstance(normalization, dict) or set(normalization) != {"mean", "scale"}:
        raise ValueError("Invalid ONNX normalization schema")
    for name in ("mean", "scale"):
        array = normalization[name]
        if not isinstance(array, list) or len(array) != len(value["channels"]) or any(not _real_json_number(item) for item in array):
            raise ValueError("ONNX normalization must contain matching finite JSON numbers")
        if name == "scale" and any(item <= 0 for item in array):
            raise ValueError("ONNX normalization scales must be positive")
    for name in ("onnx_sha256", "parameters_sha256", "native_checkpoint_sha256", "contract_sha256"):
        if not _hex(value[name]):
            raise ValueError(f"Invalid ONNX {name}")
    verification = value["verification"]
    required = {"reference", "rtol", "atol", "epochs", "input_sha256", "max_absolute_probability_error", "passed"}
    if (not isinstance(verification, dict) or set(verification) != required
            or verification["reference"] != "pytorch_cpu" or verification["passed"] is not True
            or verification["rtol"] != RTOL or verification["atol"] != ATOL
            or type(verification["epochs"]) is not int or not 1 <= verification["epochs"] <= 64
            or not _hex(verification["input_sha256"])
            or not _real_json_number(verification["max_absolute_probability_error"])
            or not 0 <= verification["max_absolute_probability_error"] <= ATOL + RTOL):
        raise ValueError("ONNX bundle requires bounded passed export-reference verification")
    if (not isinstance(value["software"], dict) or set(value["software"]) != {"torch", "onnx", "onnxruntime", "numpy"}
            or any(not isinstance(item, str) or not 1 <= len(item) <= 128 for item in value["software"].values())
            or not isinstance(value["scope"], str) or len(value["scope"]) > 2048):
        raise ValueError("Invalid ONNX software/scope metadata")
    if sha256(_canonical({key: item for key, item in value.items() if key != "contract_sha256"})).hexdigest() != value["contract_sha256"]:
        raise ValueError("ONNX manifest contract hash mismatch")


def _weight_shapes(manifest):
    channels, classes, samples = len(manifest["channels"]), len(manifest["classes"]), manifest["input_samples"]
    if manifest["architecture"] == "temporal_conv1d_v1":
        return {"network.0.weight": (16, channels, 15), "network.0.bias": (16,),
                "network.3.weight": (32, 16, 9), "network.3.bias": (32,),
                "network.7.weight": (classes, 32), "network.7.bias": (classes,)}
    weights = {"network.2.weight": (8, 1, 1, 64), "network.4.weight": (16, 1, channels, 1),
               "network.10.weight": (16, 1, 1, 16), "network.11.weight": (16, 16, 1, 1),
               "network.17.weight": (classes, 16 * (samples // 32)), "network.17.bias": (classes,)}
    for index, width in [(3, 8), (5, 16), (12, 16)]:
        for name in ("weight", "bias", "running_mean", "running_var"):
            weights[f"network.{index}.{name}"] = (width,)
    return weights


def _expected_arrays(manifest, weights):
    channels = len(manifest["channels"])
    expected = _weight_shapes(manifest)
    if set(weights) != set(expected):
        raise ValueError("ONNX weights do not match the fixed architecture")
    arrays = {}
    for name, shape in expected.items():
        value = np.asarray(weights[name])
        if value.dtype != np.dtype("float32") or value.shape != shape or not np.isfinite(value).all():
            raise ValueError(f"Invalid fixed architecture weight {name}")
        if name.endswith("running_var") and np.any(value < 0):
            raise ValueError("ONNX BatchNorm variance must be nonnegative")
        arrays[name] = np.ascontiguousarray(value)
    arrays["normalization.mean"] = np.asarray(manifest["normalization"]["mean"], dtype=np.float64).reshape(1, channels, 1)
    arrays["normalization.scale"] = np.asarray(manifest["normalization"]["scale"], dtype=np.float64).reshape(1, channels, 1)
    if manifest["architecture"] == "eegnet_v1":
        arrays["constant.reshape"] = np.array([1, 1, channels, manifest["input_samples"]], dtype=np.int64)
        arrays["constant.pad64"] = np.array([0, 0, 0, 31, 0, 0, 0, 32], dtype=np.int64)
        arrays["constant.pad16"] = np.array([0, 0, 0, 7, 0, 0, 0, 8], dtype=np.int64)
    return arrays


def _make_graph(manifest, arrays):
    """Build a canonical static graph directly; no general exporter or plugins."""
    onnx = _onnx()
    helper, tensor = onnx.helper, onnx.TensorProto
    channels, classes, samples = len(manifest["channels"]), len(manifest["classes"]), manifest["input_samples"]
    nodes = []

    def op(kind, inputs, output, **attributes):
        nodes.append(helper.make_node(kind, inputs, [output], name=output, **attributes))
        return output

    # Reproduce numpy's two float32 rounding points around the float64 division.
    x = op("Sub", ["epochs", "normalization.mean"], "centered64")
    x = op("Cast", [x], "centered32", to=tensor.FLOAT)
    x = op("Cast", [x], "rounded64", to=tensor.DOUBLE)
    x = op("Div", [x, "normalization.scale"], "scaled64")
    x = op("Cast", [x], "normalized32", to=tensor.FLOAT)

    def conv(value, index, kernel, pads, group=1, bias=False):
        inputs = [value, f"network.{index}.weight"]
        if bias:
            inputs.append(f"network.{index}.bias")
        return op("Conv", inputs, f"conv{index}", kernel_shape=kernel, pads=pads,
                  strides=[1] * len(kernel), dilations=[1] * len(kernel), group=group)

    def bn(value, index):
        names = [value] + [f"network.{index}.{part}" for part in ("weight", "bias", "running_mean", "running_var")]
        return op("BatchNormalization", names, f"batchnorm{index}", epsilon=1e-5, momentum=.9, training_mode=0)

    if manifest["architecture"] == "temporal_conv1d_v1":
        x = conv(x, 0, [15], [7, 7], bias=True)
        x = op("Elu", [x], "elu1", alpha=1.)
        x = op("AveragePool", [x], "pool1", kernel_shape=[4], strides=[4], pads=[0, 0], ceil_mode=0, count_include_pad=1)
        x = conv(x, 3, [9], [4, 4], bias=True)
        x = op("Elu", [x], "elu2", alpha=1.)
        x = op("GlobalAveragePool", [x], "pooled")
        dense = 7
    else:
        x = op("Reshape", [x, "constant.reshape"], "expanded", allowzero=0)
        x = op("Pad", [x, "constant.pad64"], "padded64", mode="constant")
        x = bn(conv(x, 2, [1, 64], [0, 0, 0, 0]), 3)
        x = bn(conv(x, 4, [channels, 1], [0, 0, 0, 0], group=8), 5)
        x = op("Elu", [x], "elu1", alpha=1.)
        x = op("AveragePool", [x], "pool1", kernel_shape=[1, 4], strides=[1, 4], pads=[0] * 4, ceil_mode=0, count_include_pad=1)
        x = op("Pad", [x, "constant.pad16"], "padded16", mode="constant")
        x = conv(x, 10, [1, 16], [0] * 4, group=16)
        x = bn(conv(x, 11, [1, 1], [0] * 4), 12)
        x = op("Elu", [x], "elu2", alpha=1.)
        x = op("AveragePool", [x], "pooled", kernel_shape=[1, 8], strides=[1, 8], pads=[0] * 4, ceil_mode=0, count_include_pad=1)
        dense = 17
    x = op("Flatten", [x], "features", axis=1)
    x = op("Gemm", [x, f"network.{dense}.weight", f"network.{dense}.bias"], "logits", alpha=1., beta=1., transB=1)
    op("Softmax", [x], "probabilities", axis=1)
    graph = helper.make_graph(nodes, "biosignal_ai_cpu", [helper.make_tensor_value_info("epochs", tensor.DOUBLE, [1, channels, samples])],
                              [helper.make_tensor_value_info("probabilities", tensor.FLOAT, [1, classes])],
                              initializer=[onnx.numpy_helper.from_array(value, name) for name, value in arrays.items()])
    return helper.make_model(graph, producer_name="biosignal-lab", ir_version=8,
                             opset_imports=[helper.make_opsetid("", 18)])


def _shape_budget(model):
    onnx = _onnx()
    inferred = onnx.shape_inference.infer_shapes(model, strict_mode=True, data_prop=False)
    total = 0
    for value in [*inferred.graph.input, *inferred.graph.value_info, *inferred.graph.output]:
        tensor = value.type.tensor_type
        if not tensor.HasField("shape") or any(not dim.HasField("dim_value") or dim.dim_value <= 0 for dim in tensor.shape.dim):
            raise ValueError("ONNX requires fully static positive intermediate shapes")
        count = 1
        for dim in tensor.shape.dim:
            count *= dim.dim_value
        if count > INTERMEDIATE_VALUES_LIMIT:
            raise ValueError("ONNX intermediate shape exceeds resource budget")
        if tensor.elem_type not in (onnx.TensorProto.FLOAT, onnx.TensorProto.DOUBLE, onnx.TensorProto.INT64):
            raise ValueError("ONNX contains an unsupported intermediate tensor type")
        total += count * (4 if tensor.elem_type == onnx.TensorProto.FLOAT else 8)
    if total > INTERMEDIATE_BYTES_LIMIT:
        raise ValueError("ONNX aggregate static intermediate estimate exceeds resource budget")
    return total


def _validate_proto(raw, manifest):
    onnx = _onnx()
    if len(raw) > MODEL_LIMIT or sha256(raw).hexdigest() != manifest["onnx_sha256"]:
        raise ValueError("ONNX model byte limit or SHA-256 integrity failure")
    try:
        model = onnx.load_model_from_string(raw)
    except Exception as exc:
        raise ValueError("Invalid ONNX protobuf") from exc
    if model.ir_version != 8 or [(item.domain, item.version) for item in model.opset_import] != [("", 18)]:
        raise ValueError("ONNX requires the fixed IR 8 / standard opset 18 contract")
    if model.functions or model.training_info or model.metadata_props or model.graph.sparse_initializer or len(model.graph.node) > 32:
        raise ValueError("ONNX functions, training graphs, metadata, sparse tensors or oversized graphs are unsupported")
    permitted = {"Sub", "Cast", "Div", "Conv", "Elu", "AveragePool", "GlobalAveragePool", "Flatten", "Gemm", "Softmax", "Reshape", "Pad", "BatchNormalization"}
    for node in model.graph.node:
        if node.domain or node.op_type not in permitted or any(attribute.type not in (1, 2, 3, 6, 7) for attribute in node.attribute):
            raise ValueError("ONNX custom domains, control flow and unexpected operators/attributes are forbidden")
    expected_shapes = _weight_shapes(manifest)
    expected_shapes.update({"normalization.mean": (1, len(manifest["channels"]), 1),
                            "normalization.scale": (1, len(manifest["channels"]), 1)})
    if manifest["architecture"] == "eegnet_v1":
        expected_shapes.update({"constant.reshape": (4,), "constant.pad64": (8,), "constant.pad16": (8,)})
    initializers = list(model.graph.initializer)
    if len(initializers) != len(expected_shapes) or {item.name for item in initializers} != set(expected_shapes):
        raise ValueError("ONNX initializer names do not match the fixed architecture")
    arrays, total = {}, 0
    for item in initializers:
        if item.external_data or item.data_location != onnx.TensorProto.DEFAULT:
            raise ValueError("ONNX external tensor data are forbidden")
        if tuple(item.dims) != expected_shapes[item.name]:
            raise ValueError("ONNX initializer shape differs from fixed architecture")
        count = 1
        for dim in item.dims:
            count *= dim
        total += count
        if count > TENSOR_VALUES_LIMIT or total > TOTAL_TENSOR_VALUES_LIMIT:
            raise ValueError("ONNX tensor resource limit exceeded before decoding")
        expected_type = (onnx.TensorProto.DOUBLE if item.name.startswith("normalization.")
                         else onnx.TensorProto.INT64 if item.name.startswith("constant.") else onnx.TensorProto.FLOAT)
        if item.data_type != expected_type:
            raise ValueError("ONNX initializer dtype differs from fixed architecture")
        try:
            values = onnx.numpy_helper.to_array(item)
        except Exception as exc:
            raise ValueError("Invalid ONNX tensor encoding") from exc
        if not np.isfinite(values).all():
            raise ValueError("ONNX tensors must be finite")
        arrays[item.name] = values
    weights = {key: arrays[key] for key in _weight_shapes(manifest)}
    canonical_arrays = _expected_arrays(manifest, weights)
    expected = _make_graph(manifest, canonical_arrays)
    # Exact canonical graph comparison prevents allowed operators from being
    # rewired, attributes changed, or shape-generating arithmetic smuggled in.
    if model.SerializeToString(deterministic=True) != expected.SerializeToString(deterministic=True):
        raise ValueError("ONNX graph does not match the canonical fixed architecture")
    if _digest_arrays(canonical_arrays) != manifest["parameters_sha256"]:
        raise ValueError("ONNX parameter hash mismatch")
    try:
        onnx.checker.check_model(expected, full_check=True)
        estimated = _shape_budget(expected)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("ONNX static shape or model check failed") from exc
    return estimated


def _epochs(epochs, manifest):
    value = np.asarray(epochs)
    if (value.ndim != 3 or not 1 <= value.shape[0] <= 64
            or value.shape[1:] != (len(manifest["channels"]), manifest["input_samples"])
            or value.size > INPUT_VALUES_LIMIT or value.dtype.kind not in "fiu"):
        raise ValueError("ONNX requires 1..64 real epochs with exact trained channel/length shape within resource bounds")
    if not np.isfinite(value).all():
        raise ValueError("ONNX input amplitudes must be finite")
    return value


class OnnxModel:
    """One validated fixed CPU model. Use load_onnx to construct an instance."""

    def __init__(self, manifest, raw):
        _validate_manifest(manifest)
        self.intermediate_estimated_bytes = _validate_proto(raw, manifest)
        self._manifest = copy.deepcopy(manifest)
        ort = _ort()
        options = ort.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
        options.enable_cpu_mem_arena = options.enable_mem_pattern = False
        self._session = ort.InferenceSession(raw, sess_options=options, providers=["CPUExecutionProvider"])
        if self._session.get_providers() != ["CPUExecutionProvider"]:
            raise ValueError("ONNX requires exclusive CPU execution")

    @property
    def manifest(self):
        return copy.deepcopy(self._manifest)

    def predict_proba(self, epochs, *, sfreq, unit, channels, reference):
        if (isinstance(sfreq, bool) or not isinstance(sfreq, Real) or not np.isfinite(sfreq)
                or sfreq != self._manifest["sfreq"] or unit != self._manifest["unit"]
                or not isinstance(channels, (tuple, list)) or list(channels) != self._manifest["channels"]
                or reference != self._manifest["reference"]):
            raise ValueError("ONNX sampling frequency, units, channel order and reference must match the bundle")
        X = _epochs(epochs, self._manifest)
        rows = []
        for epoch in X:
            value = np.ascontiguousarray(epoch[None], dtype=np.float64)
            # Match native rejection before graph operations such as ELU could
            # mask a float32 normalization overflow and return plausible scores.
            _normalize(value, np.asarray(self._manifest["normalization"]["mean"]),
                        np.asarray(self._manifest["normalization"]["scale"]))
            output = self._session.run(["probabilities"], {"epochs": value})[0]
            if (output.shape != (1, len(self._manifest["classes"])) or not np.isfinite(output).all()
                    or np.any(output < 0) or np.any(output > 1 + 1e-6)
                    or not np.allclose(output.sum(axis=1), 1, atol=1e-6, rtol=0)):
                raise ValueError("ONNX produced invalid class probabilities")
            rows.append(output)
        return np.concatenate(rows)

    def predict(self, epochs, **metadata):
        return np.asarray(self._manifest["classes"])[self.predict_proba(epochs, **metadata).argmax(axis=1)]


def load_onnx(directory):
    """Load only a bounded canonical local bundle, never a generic ONNX program."""
    directory = Path(directory)
    manifest = _bounded_json(directory / "manifest.json")
    _validate_manifest(manifest)
    with (directory / "model.onnx").open("rb") as stream:
        raw = stream.read(MODEL_LIMIT + 1)
    return OnnxModel(manifest, raw)


def export_onnx(model: TemporalModel, directory, verification_epochs, *, input_samples=None):
    """Create and verify a NEW CPU bundle; existing output directories are preserved.

    Rebuild the known local architecture from numeric weights, not the supplied
    object's forward method. Verification uses caller-provided representative
    epochs, and compares actual PyTorch/ORT outputs before retaining the bundle.
    """
    if not isinstance(model, TemporalModel):
        raise TypeError("Only local TemporalModel instances are supported")
    destination = Path(directory)
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("ONNX output directory must be new; existing work is preserved")
    samples = model.input_samples if model.architecture == "eegnet_v1" else input_samples
    if type(samples) is not int or not (64 if model.architecture == "eegnet_v1" else 16) <= samples <= 8192:
        raise ValueError("Choose an explicit bounded ONNX epoch length")
    if model.architecture == "eegnet_v1" and input_samples not in (None, samples):
        raise ValueError("EEGNet export length must match its training architecture")
    torch = _torch()
    with torch.random.fork_rng(devices=[]):
        rebuilt_network = _network(len(model.channels), len(model.classes), model.architecture, model.input_samples)
    given, expected = model.network.state_dict(), rebuilt_network.state_dict()
    if set(given) != set(expected):
        raise ValueError("Export weights differ from the fixed local architecture")
    clean = {}
    for name, template in expected.items():
        value = given[name]
        if value.shape != template.shape or value.dtype != template.dtype or not torch.isfinite(value).all():
            raise ValueError("Export requires finite matching local architecture weights")
        clean[name] = value.detach().cpu().clone()
    rebuilt_network.load_state_dict(clean, strict=True)
    rebuilt = TemporalModel(rebuilt_network, model.classes, model.channels, model.sfreq, model.unit,
                             model.reference, model.mean, model.scale, model.architecture, model.input_samples)
    manifest = {"format": "biosignal-onnx-cpu-1", "schema_version": 1, "architecture": rebuilt.architecture,
                "input_samples": samples, "channels": list(rebuilt.channels), "classes": list(rebuilt.classes),
                "sfreq": float(rebuilt.sfreq), "unit": rebuilt.unit, "reference": rebuilt.reference,
                "normalization": {"mean": rebuilt.mean.tolist(), "scale": rebuilt.scale.tolist()},
                "software": {name: version(name) for name in ("torch", "onnx", "onnxruntime", "numpy")},
                "native_checkpoint_sha256": sha256(_canonical(rebuilt.to_dict())).hexdigest(),
                "scope": "Fixed CPU research model; hashes provide integrity, not authentication or clinical validation. Native parser/runtime checks are not an OS sandbox."}
    X = _epochs(verification_epochs, manifest)
    weights = {name: clean[name.removeprefix("network.")].numpy() for name in _weight_shapes(manifest)}
    arrays = _expected_arrays(manifest, weights)
    raw = _make_graph(manifest, arrays).SerializeToString(deterministic=True)
    if len(raw) > MODEL_LIMIT:
        raise ValueError("Exported ONNX exceeds model byte limit")
    metadata = {"sfreq": rebuilt.sfreq, "unit": rebuilt.unit, "channels": rebuilt.channels, "reference": rebuilt.reference}
    reference = rebuilt.predict_proba(X, batch_size=1, **metadata)
    # Only an export-local provisional manifest is used before actual comparison;
    # no artifact containing an unexecuted verification claim is persisted.
    verification = {"reference": "pytorch_cpu", "rtol": RTOL, "atol": ATOL, "epochs": len(X),
                    "input_sha256": _digest_arrays({"epochs": np.asarray(X, dtype=np.float64)}),
                    "max_absolute_probability_error": 0., "passed": True}
    manifest.update(verification=verification, onnx_sha256=sha256(raw).hexdigest(), parameters_sha256=_digest_arrays(arrays))
    manifest["contract_sha256"] = sha256(_canonical(manifest)).hexdigest()
    deployed = OnnxModel(manifest, raw)
    predicted = deployed.predict_proba(X, **metadata)
    if not np.allclose(predicted, reference, rtol=RTOL, atol=ATOL):
        raise ValueError("ONNX export differs from native CPU reference")
    manifest["verification"]["max_absolute_probability_error"] = float(np.max(np.abs(predicted - reference)))
    manifest.pop("contract_sha256")
    manifest["contract_sha256"] = sha256(_canonical(manifest)).hexdigest()
    _validate_manifest(manifest)
    serialized_manifest = _canonical(manifest) + b"\n"
    if len(serialized_manifest) > MANIFEST_LIMIT:
        raise ValueError("ONNX export manifest exceeds byte limit")
    created = False
    try:
        destination.mkdir(parents=True, exist_ok=False)
        created = True
        with (destination / "model.onnx").open("xb") as output:
            output.write(raw)
        with (destination / "manifest.json").open("xb") as output:
            output.write(serialized_manifest)
    except BaseException:
        if created:
            shutil.rmtree(destination)
        raise
    return copy.deepcopy(manifest)
