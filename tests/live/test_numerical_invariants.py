import warnings

import numpy as np
import pytest

from biosignal_lab.live import AcquisitionSession, ClockAlignment, LiveProcessor, RingBuffer, SampleBlock, StreamInfo


def info():
    return StreamInfo(250, ("C3", "C4"), ("uV", "uV"))


def test_complex_filter_and_clock_inputs_fail_before_lossy_float_conversion():
    coefficients = np.array([[1, 0, 0, 1, -.5, 0]], dtype=complex)
    coefficients[0, 0] += 1j
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(ValueError, match="Complex SOS"):
            LiveProcessor(info(), coefficients)
        with pytest.raises(ValueError, match="Complex calibration"):
            ClockAlignment.fit(np.array([0, 1, 2], dtype=complex), [0, 1, 2])
        alignment = ClockAlignment.fit([0, 1, 2], [10, 11, 12])
        with pytest.raises(ValueError, match="Complex timestamps"):
            alignment.transform([1+1j])


def test_clock_constructor_and_extrapolation_preserve_finite_clock_invariants():
    for scale, offset, residual, interval in ((0, 0, 0, (0, 1)),
                                             (1, np.inf, 0, (0, 1)),
                                             (1, 0, -1, (0, 1)),
                                             (1, 0, 0, (1, 1)),
                                             (1, 0, 0, (0, np.nan))):
        with pytest.raises(ValueError):
            ClockAlignment(scale, offset, residual, interval)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(ValueError, match="finite clock range"):
            ClockAlignment(1e308, 0, 0, (0, 1)).transform([2.], allow_extrapolation=True)
        with pytest.raises(ValueError, match="numerically unstable"):
            ClockAlignment.fit([-1e308, 0, 1e308], [-1e308, 0, 1e308])


def test_invalid_frequency_window_and_filter_output_never_become_valid_live_results():
    for frequency in (True, 250+1j, np.inf):
        with pytest.raises(ValueError):
            StreamInfo(frequency, ("C3", "C4"), ("uV", "uV"))
        with pytest.raises(ValueError):
            RingBuffer(5, 2, frequency)
    for window, warmup in ((True, 0), (1e308, 1), (2, 1e308)):
        with pytest.raises(ValueError):
            LiveProcessor(info(), window_s=window, warmup_s=warmup)
    with pytest.raises(ValueError, match="nonempty"):
        LiveProcessor(info(), sos=np.empty((0, 6)))
    processor = LiveProcessor(info(), sos=[[1e200, 0, 0, 1, 0, 0]])

    class HighGainDevice:
        info = info()
        closed = False

        def read(self, n):
            return SampleBlock(np.ones((2, 4)), np.arange(4)/250, 0)

        def close(self):
            self.closed = True

    device = HighGainDevice()
    capture = AcquisitionSession(device, processor, max_samples=4, block_samples=4).start()
    state = capture.wait(3)
    assert state["state"] == "fault" and state["error_type"] == "ValueError"
    assert state["received_samples"] == 0 and capture.raw_snapshot() is None
    assert capture.markers() == () and device.closed
