"""Kirin 9030 PipeSim replay. Preserve the simulator clock and native instruction spans."""

import gzip
import hashlib
import json
from dataclasses import replace

LIMIT = 32000


def archive(path, data):
    payload = gzip.compress(data, compresslevel=6, mtime=0)
    path.write_bytes(payload)
    return hashlib.sha256(payload).hexdigest()


def perfetto_clock(events, ticks_per_us):
    """Quantize shared cycle boundaries once. Chrome JSON uses µs, Perfetto uses ns."""
    for event in events:
        if event["ph"] != "X":
            continue
        args = event["args"]
        suffix = "_cycle" if "start_cycle" in args else ""
        start = round(args["start" + suffix] * 1000 / ticks_per_us)
        end = round(args["end" + suffix] * 1000 / ticks_per_us)
        event["ts"] = start / 1000
        if start == end:
            # A sub-ns operation must not cover the next instruction. Preserve
            # its original cycle range and PC as a thread-local instant.
            event.update(ph="i", s="t")
            del event["dur"]
        else:
            event["dur"] = (end - start) / 1000


def crop(result, partial):
    # Do not extrapolate the duration of truncated programs. Later instructions
    # might start inside the drain of the last captured instruction.
    stop = min(LIMIT, result.cycles)
    if partial:
        stop = min(stop, max(span.issue for span in result.spans))
    if stop <= 0:
        raise ValueError("Empty PipeSim window")
    spans = [
        replace(span, end=min(span.end, stop))
        for span in result.spans
        if span.start < stop and span.end > span.start
    ]
    return replace(result, cycles=stop, spans=spans)


def encode(result, output):
    from litepipesim.core.waveform import union
    from litepipesim.platforms.kirin9030.engine import PIPES, TICKS_US
    from litepipesim.platforms.kirin9030.export import chrome, vcd

    output.mkdir(parents=True, exist_ok=True)
    wave = output / "wave.vcd"
    vcd(result, wave)
    checksum = archive(output / "wave.vcd.gz", wave.read_bytes())
    wave.unlink()
    raw = output / "wave.json"
    chrome(result, raw)
    events = json.loads(raw.read_bytes())["traceEvents"]
    raw.unlink()
    by_pipe = {idx: {"service": [], "wait": []} for idx in range(len(PIPES))}
    for event in events:
        if event["ph"] == "X":
            args = event["args"]
            by_pipe[event["tid"]][event["cat"]].append((args["start"], args["end"]))
    lanes = {}
    service = []
    combined = []
    for idx, pipe in enumerate(PIPES):
        for kind in ("service", "wait"):
            intervals = union(by_pipe[idx][kind])
            if kind == "service":
                lanes[pipe.upper()] = [sum(b - a for a, b in intervals), len(intervals)]
            if not intervals:
                continue
            tid = idx * 2 + int(kind == "wait")
            name = pipe.upper() + " " + kind.upper()
            track = [
                dict(ph="M", pid=1, tid=tid, name="thread_name", args={"name": name}),
                dict(
                    ph="M",
                    pid=1,
                    tid=tid,
                    name="thread_sort_index",
                    args={"sort_index": tid},
                ),
            ]
            for begin, end in intervals:
                track.append(
                    dict(
                        ph="X",
                        pid=1,
                        tid=tid,
                        cat="pipesim." + kind,
                        name=name,
                        ts=begin / TICKS_US,
                        dur=(end - begin) / TICKS_US,
                        args={
                            "start_cycle": begin,
                            "end_cycle": end,
                            "cycles": end - begin,
                        },
                    )
                )
            combined.extend(track)
            if kind == "service":
                service.extend(track)
    if not service:
        raise ValueError("No service intervals in PipeSim capture")
    meta = dict(
        engine="pipesim",
        cycles=result.cycles,
        ticks_per_us=TICKS_US,
        vcd_sha256=checksum,
    )
    return checksum, lanes, meta, [service, combined, events]


def dependency_window(events):
    """Stop before overlapping reuse of a signal ID, unsupported by L311 PipeSim."""
    pending = set()
    for i, event in enumerate(events):
        if event["op"] in ("set", "wait"):
            key = event["src"], event["dst"], event.get("id", 0)
            if event["op"] == "wait":
                if key not in pending:
                    raise ValueError("Unmatched WAIT")
                pending.remove(key)
            elif key in pending:
                return events[:i], "overlapping_set"
            else:
                pending.add(key)
    return events, None


def simulate(binary, case, output, identity):
    from litepipesim.binary import capture_binary
    from litepipesim.platforms.kirin9030 import source
    from litepipesim.source.isa import decode

    meta, traces = capture_binary("9030", binary, case)
    if meta["block_dim"] != 1 or not traces[0]:
        raise ValueError("L311 requires a single active core")
    counts = meta["scalar_stream_counts"][0]
    partial = bool(counts.get("WINDOW_LIMIT"))
    if not partial and counts.get("END") != 1:
        raise ValueError("Unfinished PipeSim stream")
    stream = traces[0]
    # decode replaces sort instructions with generic VEC events in place.
    generic_sort_timing = any(r["op"] in ("vbs", "vmrgsort4") for r in stream)
    decode(meta, traces)
    cube = any(r["op"] in ("mad_s8s4", "mad_s8s8", "mad") for r in stream)
    commands, reason = dependency_window(list(source.lower(stream, mixed=cube)))
    partial = partial or bool(reason)
    events = source.fold_ready_tokens(commands, returned=[], unused=[], prefix=partial)
    # Pipeline time excludes launch. The SDK duration always comes from the phone.
    result = source.simulate(events, profile=source.BOARD, launch_us=0, trace=True)
    window = crop(result, partial)
    scope = "prefix" if partial or window.cycles < result.cycles else "full"
    checksum, lanes, info, tracks = encode(window, output)
    info.update(
        scope=scope,
        kernel_sha256=identity["kernel_sha256"],
        model_sha256=identity["model_sha256"],
    )
    for filename, rows in zip(("busy", "signals", "instructions"), tracks):
        perfetto_clock(rows, info["ticks_per_us"])
        payload = dict(traceEvents=rows, displayTimeUnit="ns", otherData=info)
        archive(
            output / (filename + ".json.gz"),
            json.dumps(payload, separators=(",", ":")).encode(),
        )
    summary = dict(
        identity,
        **info,
        frontend="binary",
        lanes=lanes,
        vcd_gz_sha256=checksum,
        disassembly_sha256=meta["disassembly_sha256"],
        captured=len(stream),
        generic_sort_timing=generic_sort_timing,
        stop_reason=(reason or "capture_limit")
        if window.cycles < LIMIT and partial
        else scope,
    )
    (output / "summary.json").write_text(json.dumps(summary))
    return summary
