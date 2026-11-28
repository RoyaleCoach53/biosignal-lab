"""Generated state histories checked against independent list/sequence models."""
from threading import Event

from hypothesis import given, settings, strategies as st
import numpy as np
import pytest

from biosignal_lab.live import AcquisitionSession, LiveProcessor, RingBuffer, SampleBlock, StreamInfo


@settings(max_examples=80, deadline=None)
@given(capacity=st.integers(1, 64), channels=st.integers(1, 4),
       operations=st.lists(st.tuples(st.integers(1, 50), st.integers(0, 7), st.booleans()),
                           min_size=1, max_size=35))
def test_random_chunks_gaps_and_overflow_match_independent_retained_sample_list(capacity, channels, operations):
    ring = RingBuffer(capacity, channels, 250)
    retained = []
    next_sample = 0
    clock_offset = 100.
    dropped = evicted = discontinuities = 0
    seen = False
    for count, missing, clock_jump in operations:
        first = next_sample + missing
        if clock_jump:
            clock_offset += .25
        if seen and (missing or clock_jump):
            retained.clear()
            dropped += missing
            discontinuities += 1
        indices = list(range(first, first+count))
        times = [index/250 + clock_offset for index in indices]
        values = [[(index+1)*(channel+1) for index in indices] for channel in range(channels)]
        ring.append(SampleBlock(np.array(values), times, first))
        for index, timestamp in zip(indices, times):
            if len(retained) == capacity:
                retained.pop(0)
                evicted += 1
            retained.append((index, timestamp, [(index+1)*(channel+1) for channel in range(channels)]))
        actual = ring.snapshot()
        np.testing.assert_array_equal(actual.data, np.array([sample[2] for sample in retained]).T)
        np.testing.assert_array_equal(actual.timestamps, [sample[1] for sample in retained])
        assert actual.start_sample == retained[0][0] and actual.stop_sample == retained[-1][0]+1
        diagnostics = ring.diagnostics()
        assert diagnostics["dropped_samples"] == dropped
        assert diagnostics["overwritten_samples"] == evicted
        assert diagnostics["discontinuities"] == discontinuities
        next_sample = first+count
        seen = True
    before = ring.snapshot()
    counters = ring.diagnostics()
    with pytest.raises(ValueError, match="out-of-order"):
        ring.append(SampleBlock(np.zeros((channels, 1)), [before.timestamps[-1]+1/250], next_sample-1))
    np.testing.assert_array_equal(ring.snapshot().data, before.data)
    assert ring.diagnostics() == counters


@st.composite
def cancellation_histories(draw):
    chunks = draw(st.lists(st.integers(1, 12), min_size=2, max_size=10))
    completed_chunks = draw(st.integers(1, len(chunks)-1))
    return chunks, completed_chunks, draw(st.integers(1, 30))


@settings(max_examples=35, deadline=None)
@given(history=cancellation_histories())
def test_generated_cancellation_boundary_preserves_committed_sample_marker_clock(history):
    chunks, completed_chunks, capacity = history
    metadata = StreamInfo(250, ("C3", "C4"), ("uV", "uV"), clock="explicit_device_seconds")
    entered, release = Event(), Event()
    prefix = sum(chunks[:completed_chunks])

    class GatedDevice:
        info = metadata

        def __init__(self):
            self.calls = self.cursor = 0
            self.closed = False

        def read(self, n):
            call = self.calls
            if call == completed_chunks:
                entered.set()
                if not release.wait(3):
                    raise RuntimeError("test synchronization failed")
            count = chunks[call]
            indices = np.arange(self.cursor, self.cursor+count)
            result = SampleBlock(np.vstack((indices, -indices)), 500 + indices/250, self.cursor)
            self.cursor += count
            self.calls += 1
            return result

        def close(self):
            self.closed = True

    device = GatedDevice()
    capture = AcquisitionSession(device, LiveProcessor(metadata), max_samples=sum(chunks),
                                 block_samples=max(chunks), buffer_seconds=capacity/250).start()
    try:
        assert entered.wait(2)
        event = capture.add_marker("latest committed before cancellation")
        assert event.sample == prefix-1 and event.timestamp == 500+(prefix-1)/250
        assert event.clock == metadata.clock and event.source == "latest_received_sample"
        with pytest.raises(TimeoutError, match="remains active"):
            capture.stop(.001)
        assert capture.status()["state"] == "running"
    finally:
        release.set()
    assert capture.wait(2)["state"] == "stopped"
    assert capture.status()["received_samples"] == prefix and device.closed
    expected_indices = np.arange(max(0, prefix-capacity), prefix)
    np.testing.assert_array_equal(capture.raw_snapshot().data, np.vstack((expected_indices, -expected_indices)))
    assert capture.markers() == (event,)
    with pytest.raises(ValueError, match="absent, dropped"):
        capture.add_marker("uncommitted sample", sample=prefix)
