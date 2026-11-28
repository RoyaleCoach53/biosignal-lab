"""Explicit offline affine clock calibration, never an automatic sync claim."""
from dataclasses import dataclass
from numbers import Real

import numpy as np


@dataclass(frozen=True)
class ClockAlignment:
    scale: float
    offset: float
    residual_rms_s: float
    device_range: tuple[float, float]

    def __post_init__(self):
        scalars = (self.scale, self.offset, self.residual_rms_s)
        if any(isinstance(value, bool) or not isinstance(value, Real) or not np.isfinite(value) for value in scalars) or self.scale <= 0 or self.residual_rms_s < 0:
            raise ValueError("Clock scale must be positive, offset finite and residual nonnegative")
        if not isinstance(self.device_range, (tuple, list)) or len(self.device_range) != 2 or any(isinstance(value, bool) or not isinstance(value, Real) or not np.isfinite(value) for value in self.device_range) or self.device_range[0] >= self.device_range[1]:
            raise ValueError("Clock calibration range must contain two increasing finite values")
        object.__setattr__(self, "device_range", tuple(float(value) for value in self.device_range))

    @classmethod
    def fit(cls, device_times, host_times):
        if np.iscomplexobj(device_times) or np.iscomplexobj(host_times):
            raise ValueError("Complex calibration timestamps are not supported")
        device = np.asarray(device_times, dtype=float)
        host = np.asarray(host_times, dtype=float)
        if device.ndim != 1 or device.size < 3 or host.shape != device.shape or not np.isfinite(device).all() or not np.isfinite(host).all() or np.any(np.diff(device) <= 0) or np.any(np.diff(host) <= 0):
            raise ValueError("At least three increasing finite paired calibration timestamps required")
        # Centering prevents unstable regression on large epoch timestamps.
        try:
            with np.errstate(over="raise", invalid="raise", divide="raise"):
                centered = device - device.mean()
                scale = float(np.dot(centered, host - host.mean()) / np.dot(centered, centered))
                offset = float(host.mean() - scale * device.mean())
                residual = float(np.sqrt(np.mean((host - (device * scale + offset))**2)))
        except FloatingPointError as exc:
            raise ValueError("Clock fit is numerically unstable") from exc
        if not np.isfinite([scale, offset, residual]).all() or scale <= 0:
            raise ValueError("Clock fit is numerically unstable")
        return cls(scale, offset, residual, (float(device[0]), float(device[-1])))

    def transform(self, timestamps, allow_extrapolation=False):
        if np.iscomplexobj(timestamps):
            raise ValueError("Complex timestamps are not supported")
        values = np.asarray(timestamps, dtype=float)
        if not np.isfinite(values).all():
            raise ValueError("Timestamps must be finite")
        if not allow_extrapolation and np.any((values < self.device_range[0]) | (values > self.device_range[1])):
            raise ValueError("Timestamp outside calibration interval; explicit extrapolation required")
        try:
            with np.errstate(over="raise", invalid="raise"):
                result = values * self.scale + self.offset
        except FloatingPointError as exc:
            raise ValueError("Transformed timestamps exceed finite clock range") from exc
        if not np.isfinite(result).all():
            raise ValueError("Transformed timestamps exceed finite clock range")
        return result
