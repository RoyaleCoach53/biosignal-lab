# BioSignal Live: verified simulated research acquisition

The Live package provides finite acquisition building blocks and a local
Streamlit workbench. It has been tested with a deterministic simulator and a
custom TCP protocol over loopback. Optional BrainFlow/LSL/serial software adapters
are described in [adapter verification](adapters.md); native synthetic-board,
local LSL outlet and virtual serial checks have run. No physical board, USB,
OpenBCI or ADS1299 acquisition has been verified. Custom UDP and WebSocket
gateway transports have real local loopback tests; they are not native board
protocols. A bounded background acquisition session supports SDK polling and
explicit cancellation.

Start from the repository root after installing `.[dev,all]`:

```sh
streamlit run live_app.py
python -m pytest tests/live -ra
python benchmarks/live/streaming.py --output local-results/live-benchmark.json
```

The benchmark refuses existing output paths. Use a new name on retries to retain
earlier evidence. The dashboard captures a finite virtual-clock stream without
sleeping or creating background acquisition threads. Changing controls does not
alter an already captured result until **Capture synthetic stream** is pressed.
Select the dropped-block control to exercise sequence-gap detection and filter
reset. Export contains only the contiguous raw run retained after the gap;
the diagnostics retain the dropped-sample count.

## SDK and data contracts

```python
from biosignal_lab.live import StreamInfo, SimulatedDevice, LiveProcessor
from scipy.signal import butter

info = StreamInfo(250, ("C3", "C4"), ("uV", "uV"), clock="simulated_seconds")
source = SimulatedDevice(info, seed=42)
processor = LiveProcessor(info, butter(4, [1, 40], btype="bandpass", fs=250,
                                     output="sos"), window_s=2, warmup_s=1)
for _ in range(20):
    result = processor.process(source.read(50))
source.close()
assert result.psd is not None
```

`StreamInfo` requires a finite positive sampling frequency, unique channel names,
one explicit unit per channel, modality and clock identifier. This API does not
convert units implicitly. Mixed-unit streams remain explicit; a caller must not
interpret every channel's power as uV²/Hz. `SampleBlock` stores a defensive,
read-only float64 copy with channels × samples, one strictly increasing finite
timestamp per sample, and a nonnegative integer `start_sample`. Timestamps are
seconds in the declared clock, not assumed UTC. Empty blocks are not accepted.
The simulator output is chunk-invariant for a fixed seed, frequency and channel
configuration, and is not a physiological truth model.

`RingBuffer(capacity, n_channels, sfreq)` uses a lock around append, snapshot and
diagnostics. Snapshot is a defensive copy. It retains at most the configured
sample capacity. `overwritten_samples` measures old retained samples displaced
by new samples; it is normal sliding-window eviction, not source data loss.
`dropped_samples` counts gaps in source sequence indices. `discontinuities`
also counts timestamp gaps. Timestamp intervals must agree with the nominal
sampling frequency within 5%; this tolerance is a configurable-protocol limit
currently fixed in the implementation, not a metrological specification.
On a discontinuity, the buffer discards the previous contiguous window rather
than joining samples across a gap. Duplicate and overlapping sequence indices,
backwards timestamps, wrong channel counts and malformed rates raise errors.

`LiveProcessor` supports stable, normalized SOS filters from SciPy. State starts
at zero and persists across blocks; a discontinuity resets filter state and the
PSD window. There is no forward/backward filtering, future information, padding,
or automatic delay compensation. `warmup_s` excludes samples from spectral
monitoring but does not guarantee filter settling. Choose an exclusion using
the actual filter's impulse response. A PSD appears only when a complete
post-exclusion contiguous window exists. Welch uses a Hann window, one segment,
constant detrending and density scaling; the result is input-unit²/Hz. The
reported processing duration excludes acquisition, network and display latency.
Flat-channel flags are exact-constant controls, not clinical signal-quality
decisions.
Complex SOS coefficients are rejected before float conversion. Empty or
nonfinite filters, invalid window counts and filtered values outside the safe
real-valued spectral calculation range fail explicitly. A numerical filter
failure invalidates that processor's state; create a fresh processor/session
rather than retrying it as if no samples had been consumed. Sessions enter
`fault` and do not commit the invalid output as a received result.

## Recording and playback

`save_recording(path, info, block, markers)` writes a new file exclusively and
preserves any existing path, including symlinks. Markers contain an in-range
integer `sample` and a 1–256 character `label`. Data stay in native units and
device timestamps. NPZ archives contain numeric arrays and a JSON metadata
scalar; loading disables pickle, checks archive member names and uncompressed
sizes, validates NPY array headers before allocation, limits recording values
(default ten million), and revalidates all metadata and markers. This is bounded
local file parsing, not a guarantee against all malicious archive variants.
`recording_bytes` supports in-memory exports without disk files.
Metadata and acquisition frames reject duplicate JSON object keys and nonfinite
JSON constants. Complex-valued samples are rejected rather than silently losing
their imaginary component during float conversion.

`PlaybackDevice(path).read(n)` returns up to the requested number of samples and
raises `EOFError` at the end. It preserves original sequence numbers and timestamps
and does not replay in wall-clock time. Readers should call `close()` explicitly.

## Clock calibration and transport

`ClockAlignment.fit(device_times, host_times)` fits scale and offset from at
least three paired increasing measurements and reports residual RMS. Transform
refuses extrapolation outside the observed interval unless explicitly allowed.
Calibration residual is not an upper bound on network jitter or clock error,
and this method does not synchronize an uncalibrated device automatically.
Calibration requires real finite values, a positive scale, nonnegative residual
and a strictly increasing finite range. Complex timestamps are not silently
cast to real. A numerically unstable fit or an overflowing extrapolation raises
an error rather than emitting nonfinite clock timestamps.

`TCPDevice(socket, info, timeout=2, max_bytes=1048576)` is an explicit custom
gateway protocol. Each frame has a four-byte unsigned network-order payload
length followed by UTF-8 JSON with exactly `data`, `timestamps`, `start_sample`.
Use `encode_frame(block)` to generate it. The stream metadata are supplied
out-of-band by the caller and must match the physical source. Reads handle
partial frames, enforce a byte/sample limit, and close the connection on a
malformed frame, timeout or disconnection. There is no automatic reconnect;
create a new device and a fresh processor session deliberately. The adapter is
plaintext, unauthenticated and intended only for trusted local networks or a
caller-managed authenticated encrypted connection. It is not an OpenBCI protocol.

`UDPDevice(connected_socket, info, ...)` uses the same binary frame in one
datagram. It requires an explicit connected peer, rejects malformed/truncated
or oversized packets and closes on timeout. Delivery/order are not guaranteed.
Feed blocks through the ring or processor to detect missing sequence numbers
and reject old/duplicate blocks. Peer addressing is not authentication.

`WebSocketDevice.connect(url, info, ...)` uses the same binary frame per message.
It requires `websockets>=15,<18`, sets bounded receive size and queue length,
disables compression and automatic reconnect, rejects plaintext remote URLs and
embedded URL credentials, and retains default TLS verification for `wss`.
Loopback `ws` is permitted for development. A malformed/oversized/text message,
timeout or disconnection closes the connection. A caller-supplied connection
must enforce equivalent message-allocation limits. Real loopback tests cover
binary transport and actual protocol-level oversized-message rejection; remote
TLS, authentication and multi-host performance have not been exercised.

## Bounded background acquisition

```python
from biosignal_lab.live import AcquisitionSession

# device and processor must describe exactly the same channels/units/clock.
session = AcquisitionSession(device, processor, max_samples=2500,
                             block_samples=50, buffer_seconds=5, pace=True)
session.start()
status = session.wait(timeout=15)
latest_contiguous_window = session.snapshot()
```

The worker owns one device for one finite requested sample count and never
reconnects automatically. `pace=True` provides interruptible nominal pacing for
simulated/playback devices; physical acquisition generally uses `pace=False`.
The ring stays bounded, and status retains only the latest processing report,
sample/block/timeouts counts, elapsed wall time and error class. Arbitrary adapter
exception text is not copied into status. Consecutive empty-read timeouts are
bounded (`max_idle_timeouts=10`), yielding `idle_timeout` rather than spinning
forever. End-of-stream yields `disconnected`; malformed data or adapter errors
yield `fault`. The device is closed in all worker exit paths.

Call `stop(timeout=...)` to request cancellation. Reads must have a finite adapter
timeout; a third-party/native read may still block. If the worker remains active,
stop raises and status continues to say running with `stop_requested=True`; it
does not claim the native call was forcibly cancelled. A completed/stopped
session cannot be restarted. Reconnect with a new device, processor and session.
The dashboard uses finite synchronous capture; it does not leave background
sessions running when a page reruns.

## Sample-clock events, memory observations and recovery

`session.add_marker(label, sample=...)` binds an event annotation to the exact
timestamp of an actual retained raw sample. Missing or evicted samples raise an
error. Omitting `sample` explicitly means the latest committed received sample;
it does not estimate when a physiological event or a host button press occurred.
`EventMarker` preserves `sample`, `timestamp`, `clock`, `label` and `source`.
Labels are limited to 256 characters and marker history to `max_markers`
(1–1000). Concurrent marker addition is locked. The marker clock must match
stream metadata and its timestamp must equal the referenced sample exactly;
no interpolation or host/device clock equivalence is assumed.

`session.markers()` returns immutable event objects. Recording archives still
accept the original `{sample, label}` contract; playback promotes these legacy
references to actual recorded timestamps and marks the source
`legacy_sample_reference`. New full-provenance markers survive save/load/replay.
`PlaybackDevice.last_markers` contains only events in its most recent returned
sample interval. Acquisition sessions import these events without retiming them.
Timestamp/clock mismatches, excessive markers or invalid event schemas fail
explicitly. The existing 16,000-byte archive metadata budget may be reached
before the maximum event count; exports fail rather than truncate events.

`session.checkpoint(new_path)` exclusively saves the current bounded contiguous
**raw input window**, including its markers, before causal filtering. It returns
the sample interval and a count of historical markers outside the retained
window. Those older events remain available from `markers()` but cannot be
attached to nonexistent checkpoint samples. This is not a complete long-duration
session log. Recover with `PlaybackDevice(path)`, a new matching `LiveProcessor`
and a new `AcquisitionSession`; active processes, filter state and hardware
connections are not resumed. Cancellation checkpoints include only committed
received samples, never an uncommitted read completed after stop was requested.

`RingBuffer.memory_usage()` reports actual allocated NumPy sample/timestamp
array bytes and retained logical sample-value bytes. Sessions retain separate
bounded raw and processed rings; `session.resource_usage()` sums their exact
array storage, excluding processor windows, filter state, snapshots and Python
objects. The accompanying `process_memory_usage()` reports the **whole current
process** current RSS from Linux procfs and peak RSS from platform-documented
`resource` units (Linux KiB converted to bytes; macOS already bytes). Unsupported
observations remain `null`. RSS includes unrelated modules, threads and native
libraries and must not be called acquisition-only allocation. The measurement
time uses host monotonic seconds, explicitly separate from the device clock.
Procfs and `getrusage` are separate kernel observations with different sampling
and accounting behavior; their values can differ, and no ordering assertion is
imposed or manufactured. An actual source-hashed
[event/recovery/resource run](session-event-resource-results.json) preserves the
observed numbers, exact 24,000-byte two-ring allocation and sample-clock markers.

For a visual live simulation, enable **Animate finite capture in wall time**.
The dashboard updates actual rolling multichannel traces and post-warmup spectra
while pacing the virtual source to its nominal sampling rate. The run remains
finite (3–30 seconds); no hidden acquisition process survives it. This is simulated
wall-clock playback, not measured device-to-display timing or hardware validation.

## Acceptance evidence and remaining gates

Tests compare chunked causal filtering against a single continuous SciPy call,
check known-tone frequency and integrated spectral power, exercise gap resets,
overflow, out-of-order blocks, concurrent snapshots, clock calibration, safe
recording/playback, malicious archive rejection, fragmented TCP loopback frames,
oversized-frame shutdown, real UDP/WebSocket loopback, acquisition worker
completion/cancellation/timeout/failure states and the actual dashboard
capture/export flow.

The benchmark records host CPU, architecture, Python/NumPy/SciPy versions,
sample rate, channel/block counts, CPU timing percentiles and Python allocator
peak. It is synthetic throughput evidence. Tracemalloc does not measure process
RSS or every native allocation. Container scheduling affects timing and there
are no real-time deadline guarantees. Physical acquisition, packet-loss detection
against hardware sequence counters, reconnect stability, hardware timestamp
accuracy, end-to-end latency and human usability remain incomplete gates.

Property-based tests require `hypothesis>=6,<7` in the development environment.
They compare randomized chunking, sequence gaps, timestamp jumps and buffer
overflows against an independent retained-sample list and eviction counter,
including unchanged state after invalid ordering. Separately generated gated
cancellation histories verify that only committed sample indices can receive
markers and that exact device-clock timestamps survive cancellation. These
generated histories are software invariants, not physical acquisition evidence.

The [implementation checkpoint](IMPLEMENTATION_STATUS.md) records software
acceptance evidence and remaining gates. Current source-hashed
[CPU measurements](benchmark-expanded-streaming-results.json) and
[native adapter results](native-adapter-expanded-results.json) preserve actual
outcomes; the original reports remain available as historical source snapshots.
