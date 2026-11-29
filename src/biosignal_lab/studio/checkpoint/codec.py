"""Small allowlisted data codec. No pickle, object arrays, or class-name imports."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields
import hashlib
import json
import math
import re

import numpy as np


class CheckpointError(ValueError):
    """Invalid, inconsistent, or corrupt checkpoint; never silently trusted."""


class CheckpointUnsupported(CheckpointError):
    """An explicitly unsupported value/size can execute without being persisted."""


@dataclass(frozen=True)
class CheckpointLimits:
    max_archive_bytes: int = 64_000_000
    max_metadata_bytes: int = 1_000_000
    max_array_bytes: int = 32_000_000
    max_total_array_bytes: int = 48_000_000
    max_array_values: int = 4_000_000
    max_arrays: int = 128
    max_depth: int = 48
    max_items: int = 50_000
    max_store_entries: int = 512
    max_store_bytes: int = 512_000_000

    def __post_init__(self):
        for field in fields(self):
            value = getattr(self, field.name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{field.name} must be a positive integer")


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def checked_json(raw: bytes, maximum: int):
    if len(raw) > maximum:
        raise CheckpointError("Checkpoint metadata exceeds byte limit")
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise CheckpointError("Duplicate checkpoint JSON keys")
            value[key] = item
        return value
    try:
        return json.loads(raw, object_pairs_hook=unique,
                          parse_constant=lambda _: (_ for _ in ()).throw(CheckpointError("Nonfinite checkpoint number")))
    except CheckpointError:
        raise
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise CheckpointError("Invalid checkpoint JSON") from exc


def classes():
    # Static, reviewed imports only. A tag can never specify a module to import.
    from ...models import Recording, AnalysisConfig, AnalysisResults
    result = {cls.__name__: cls for cls in (Recording, AnalysisConfig, AnalysisResults)}
    try:
        from ...engine.model import Signal
        from ...engine.eeg import Epochs
        result.update(Signal=Signal, Epochs=Epochs)
    except ImportError:
        pass
    try:
        from ...ai.learning import FeatureDataset
        from ...ai.covariance import EpochDataset
        from ...ai.portable import LinearModel
        result.update(FeatureDataset=FeatureDataset, EpochDataset=EpochDataset, LinearModel=LinearModel)
    except ImportError:
        pass
    return result


NUMERIC_DTYPES = {prefix + kind + str(width)
                  for prefix in ("<", ">")
                  for kind, widths in (("i", (2, 4, 8)), ("u", (2, 4, 8)), ("f", (4, 8)), ("c", (8, 16)))
                  for width in widths} | {"|b1", "|i1", "|u1"}
UNICODE = re.compile(r"^[<>]U([1-9][0-9]{0,3})$")


def checked_dtype(text):
    if not isinstance(text, str):
        raise CheckpointError("Array dtype must be an allowlisted string")
    unicode = UNICODE.fullmatch(text)
    if text not in NUMERIC_DTYPES and (unicode is None or int(unicode[1]) > 1024):
        raise CheckpointError("Unsupported checkpoint dtype; object/structured arrays are forbidden")
    return np.dtype(text)


def shape_bytes(shape, dtype, limits):
    if (not isinstance(shape, list) or len(shape) > 4
            or any(type(size) is not int or size < 0 for size in shape)):
        raise CheckpointError("Invalid checkpoint array shape")
    count = math.prod(shape)
    # Check Python integers before any NumPy allocation or shape conversion.
    if count > limits.max_array_values or any(size > limits.max_array_values for size in shape):
        raise CheckpointError("Declared array exceeds value limit")
    size = count * dtype.itemsize
    if size > limits.max_array_bytes:
        raise CheckpointError("Declared array exceeds byte limit")
    return count, size


def unicode_bytes(values, dtype, count):
    width = dtype.itemsize // 4
    if (not isinstance(values, list) or len(values) != count
            or any(not isinstance(value, str) or len(value) > width for value in values)):
        raise CheckpointError("Unicode label values must match declared width/count")
    encoding = "utf-32-le" if dtype.str[0] == "<" else "utf-32-be"
    try:
        return b"".join(value.encode(encoding).ljust(dtype.itemsize, b"\0") for value in values)
    except UnicodeError as exc:
        raise CheckpointError("Invalid Unicode label value") from exc


class Encoder:
    def __init__(self, limits):
        self.limits = limits
        self.arrays = []
        self.blobs = {}
        self.total = 0
        self.items = 0
        self.allowed = classes()

    def encode(self, value, depth=0):
        self.items += 1
        if depth > self.limits.max_depth or self.items > self.limits.max_items:
            raise CheckpointUnsupported("Checkpoint value exceeds structural limits")
        if value is None or type(value) in (str, bool, int):
            return value
        if type(value) is float:
            if not math.isfinite(value):
                raise CheckpointUnsupported("Nonfinite scalar is not checkpoint data")
            return value
        if isinstance(value, np.generic):
            return self.encode(value.item(), depth + 1)
        if isinstance(value, np.ndarray):
            try:
                dtype = checked_dtype(value.dtype.str)
                count, size = shape_bytes(list(value.shape), dtype, self.limits)
            except CheckpointError as exc:
                raise CheckpointUnsupported(str(exc)) from exc
            if len(self.arrays) >= self.limits.max_arrays or self.total + size > self.limits.max_total_array_bytes:
                raise CheckpointUnsupported("Checkpoint arrays exceed aggregate limits")
            index = len(self.arrays)
            descriptor = {"dtype": dtype.str, "shape": list(value.shape), "nbytes": size}
            if dtype.kind == "U":
                if value.ndim != 1:
                    raise CheckpointUnsupported("Only one-dimensional Unicode label arrays are supported")
                if count * (12 * (dtype.itemsize // 4) + 3) > self.limits.max_metadata_bytes:
                    raise CheckpointUnsupported("Unicode labels exceed conservative checkpoint metadata allowance")
                values = value.tolist()
                raw = unicode_bytes(values, dtype, count)
                descriptor.update(encoding="strings", values=values, sha256=sha256(raw))
            else:
                if not np.isfinite(value).all():
                    raise CheckpointUnsupported("Nonfinite numeric arrays are not persisted")
                raw = np.ascontiguousarray(value).tobytes()
                member = f"arrays/{index:04d}.bin"
                descriptor.update(encoding="raw", member=member, sha256=sha256(raw))
                self.blobs[member] = raw
            self.arrays.append(descriptor)
            self.total += size
            return {"t": "array", "index": index}
        for name, cls in self.allowed.items():
            if type(value) is cls:
                return {"t": "object", "name": name,
                        "fields": {field.name: self.encode(getattr(value, field.name), depth + 1)
                                   for field in fields(cls) if field.init}}
        if isinstance(value, Mapping):
            if any(type(key) is not str for key in value):
                raise CheckpointUnsupported("Checkpoint mappings require string keys")
            return {"t": "map", "items": {key: self.encode(item, depth + 1) for key, item in value.items()}}
        if isinstance(value, (tuple, list)):
            return {"t": "tuple" if isinstance(value, tuple) else "list",
                    "items": [self.encode(item, depth + 1) for item in value]}
        raise CheckpointUnsupported(f"Unsupported checkpoint value type: {type(value).__name__}")


class Decoder:
    def __init__(self, descriptors, limits, members):
        if not isinstance(descriptors, list) or len(descriptors) > limits.max_arrays:
            raise CheckpointError("Invalid checkpoint array table")
        self.limits, self.descriptors = limits, descriptors
        self.items = 0
        self.allowed = classes()
        self.arrays = {}
        self.reference_bytes = 0
        expected_members = {"manifest.json"}
        total = 0
        # Validate every declared allocation before reading/constructing any array.
        for index, descriptor in enumerate(descriptors):
            if not isinstance(descriptor, dict):
                raise CheckpointError("Invalid array descriptor")
            encoding = descriptor.get("encoding")
            required = {"dtype", "shape", "nbytes", "sha256", "encoding", "member" if encoding == "raw" else "values"}
            if encoding not in {"raw", "strings"} or set(descriptor) != required:
                raise CheckpointError("Unknown array descriptor fields")
            dtype = checked_dtype(descriptor["dtype"])
            count, size = shape_bytes(descriptor["shape"], dtype, limits)
            if type(descriptor["nbytes"]) is not int or descriptor["nbytes"] != size:
                raise CheckpointError("Declared array byte size mismatch")
            if not isinstance(descriptor["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", descriptor["sha256"]):
                raise CheckpointError("Invalid array checksum")
            total += size
            if total > limits.max_total_array_bytes:
                raise CheckpointError("Declared arrays exceed aggregate byte limit")
            if encoding == "raw":
                name = f"arrays/{index:04d}.bin"
                if dtype.kind == "U" or descriptor["member"] != name or members.get(name) != size:
                    raise CheckpointError("Array member name/size/dtype mismatch")
                expected_members.add(name)
            elif dtype.kind != "U" or len(descriptor["shape"]) != 1:
                raise CheckpointError("String encoding is only for one-dimensional Unicode labels")
            else:
                raw = unicode_bytes(descriptor["values"], dtype, count)
                if sha256(raw) != descriptor["sha256"]:
                    raise CheckpointError("Unicode label checksum mismatch")
        if set(members) != expected_members:
            raise CheckpointError("Unexpected or missing archive members")
        self.total_array_bytes = total

    def preflight(self, value):
        """Check full type tree and expanded copies before allocating arrays.

        Known constructors copy/coerce some fields. Require their actual native
        dtypes and charge repeated references conservatively, including owned
        admission/cache copies, rather than trusting a unique blob table.
        """
        array_fields = {
            "Recording": {"data_uv": ("f", 8)},
            "Signal": {"data": ("f", 8)},
            "AnalysisResults": {name: ("f", 8) for name in
                                ("processed_uv", "frequencies_hz", "psd_uv2_per_hz",
                                 "raw_frequencies_hz", "raw_psd_uv2_per_hz")},
            "Epochs": {"data": ("f", 8), "times": ("f", 8), "events": ("i", 8)},
            "FeatureDataset": {"X": ("f", 8), "y": ("U", None), "subjects": ("U", None)},
            "EpochDataset": {"X": ("f", 8), "y": ("U", None), "subjects": ("U", None)},
            "LinearModel": {name: ("f", 8) for name in ("coefficients", "intercept", "mean", "scale")},
        }
        typed_fields = {"AnalysisResults": {"recording": "Recording", "config": "AnalysisConfig"}}
        seen_items = 0
        def array_index(node):
            if not isinstance(node, dict) or set(node) != {"t", "index"} or node.get("t") != "array":
                raise CheckpointError("Typed array field requires an explicit numeric/label array reference")
            index = node["index"]
            if type(index) is not int or not 0 <= index < len(self.descriptors):
                raise CheckpointError("Invalid checkpoint array reference")
            return index
        def walk(node, depth=0, *, plain=False, owned=False):
            nonlocal seen_items
            seen_items += 1
            if depth > self.limits.max_depth or seen_items > self.limits.max_items:
                raise CheckpointError("Checkpoint structure exceeds limits")
            if node is None or type(node) in (str, bool, int):
                return
            if type(node) is float and math.isfinite(node):
                return
            if not isinstance(node, dict):
                raise CheckpointError("Invalid encoded checkpoint value")
            tag = node.get("t")
            if tag == "array" and not plain:
                descriptor = self.descriptors[array_index(node)]
                # Base arrays + references cover constructor/admission/cache
                # copies. Reused IDs are charged every time they occur.
                self.reference_bytes += descriptor["nbytes"] * (4 if owned else 1)
                if self.total_array_bytes + self.reference_bytes > self.limits.max_total_array_bytes:
                    raise CheckpointError("Expanded checkpoint array copies exceed aggregate byte limit")
                return
            if tag in {"list", "tuple", "map"} and set(node) == {"t", "items"}:
                items = node["items"]
                if tag == "map" and isinstance(items, dict):
                    for child in items.values():
                        walk(child, depth + 1, plain=plain, owned=owned)
                    return
                if tag != "map" and isinstance(items, list):
                    for child in items:
                        walk(child, depth + 1, plain=plain, owned=owned)
                    return
            if tag == "object" and not plain and set(node) == {"t", "name", "fields"}:
                name, values = node["name"], node["fields"]
                if not isinstance(name, str) or name not in self.allowed:
                    raise CheckpointError("Unknown checkpoint object tag; dynamic imports are forbidden")
                expected = {field.name for field in fields(self.allowed[name]) if field.init}
                if not isinstance(values, dict) or set(values) != expected:
                    raise CheckpointError("Checkpoint object fields do not match current allowlisted schema")
                for key, child in values.items():
                    if key in array_fields.get(name, {}):
                        if name == "AnalysisResults" and key.startswith("raw_") and child is None:
                            continue
                        descriptor = self.descriptors[array_index(child)]
                        dtype = checked_dtype(descriptor["dtype"])
                        kind, width = array_fields[name][key]
                        if dtype.kind != kind or (width is not None and dtype.itemsize != width):
                            raise CheckpointError(f"Unsafe constructor dtype conversion in {name}.{key}")
                        walk(child, depth + 1, owned=True)
                    elif key in typed_fields.get(name, {}):
                        if not isinstance(child, dict) or child.get("t") != "object" or child.get("name") != typed_fields[name][key]:
                            raise CheckpointError("Invalid nested scientific checkpoint object")
                        walk(child, depth + 1, owned=True)
                    else:
                        # Metadata/configuration must be plain JSON containers;
                        # no nested typed objects or hidden NumPy copies.
                        walk(child, depth + 1, plain=True, owned=True)
                return
            raise CheckpointError("Unknown/malformed checkpoint tag or non-JSON scientific metadata")
        walk(value)

    def load_arrays(self, read_member):
        for index, descriptor in enumerate(self.descriptors):
            dtype = checked_dtype(descriptor["dtype"])
            if descriptor["encoding"] == "raw":
                raw = read_member(descriptor["member"], descriptor["nbytes"])
                if len(raw) != descriptor["nbytes"] or sha256(raw) != descriptor["sha256"]:
                    raise CheckpointError("Checkpoint array checksum/size mismatch")
            else:
                raw = unicode_bytes(descriptor["values"], dtype, math.prod(descriptor["shape"]))
            array = np.frombuffer(raw, dtype=dtype).reshape(descriptor["shape"]).copy()
            if dtype.kind != "U" and not np.isfinite(array).all():
                raise CheckpointError("Nonfinite checkpoint numeric array")
            array.setflags(write=False)
            self.arrays[index] = array

    def decode(self, value, depth=0):
        self.items += 1
        if depth > self.limits.max_depth or self.items > self.limits.max_items:
            raise CheckpointError("Checkpoint structure exceeds limits")
        if value is None or type(value) in (str, int, bool):
            return value
        if type(value) is float:
            if not math.isfinite(value):
                raise CheckpointError("Nonfinite checkpoint scalar")
            return value
        if not isinstance(value, dict):
            raise CheckpointError("Invalid encoded checkpoint value")
        tag = value.get("t")
        if tag == "array" and set(value) == {"t", "index"}:
            index = value["index"]
            if type(index) is not int or index not in self.arrays:
                raise CheckpointError("Invalid checkpoint array reference")
            return self.arrays[index]
        if tag in {"list", "tuple"} and set(value) == {"t", "items"} and isinstance(value["items"], list):
            items = [self.decode(item, depth + 1) for item in value["items"]]
            return tuple(items) if tag == "tuple" else items
        if tag == "map" and set(value) == {"t", "items"} and isinstance(value["items"], dict):
            return {key: self.decode(item, depth + 1) for key, item in value["items"].items()}
        if tag == "object" and set(value) == {"t", "name", "fields"}:
            name = value["name"]
            if not isinstance(name, str) or name not in self.allowed:
                raise CheckpointError("Unknown checkpoint object tag; dynamic imports are forbidden")
            cls = self.allowed[name]
            expected = {field.name for field in fields(cls) if field.init}
            if not isinstance(value["fields"], dict) or set(value["fields"]) != expected:
                raise CheckpointError("Checkpoint object fields do not match current allowlisted schema")
            try:
                return cls(**{key: self.decode(item, depth + 1) for key, item in value["fields"].items()})
            except (TypeError, ValueError, OverflowError) as exc:
                raise CheckpointError(f"Invalid checkpoint {name} data") from exc
        raise CheckpointError("Unknown or malformed checkpoint value tag")
