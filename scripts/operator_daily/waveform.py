"""Export the observed BUSY and issue/retirement signal levels from native VCD."""

import gzip
import hashlib
import json
import re
from collections import Counter, defaultdict

SIGNAL = re.compile(r"(scalar|mte[123]|fixp|cube)_(cubecore\d+|veccore\d+)(?:_su)?_(busy|pop|retire)$")
VECTOR = re.compile(r"(veccore\d+)_(busy|pop|retire)$")
PHASES = ["busy", "pop", "retire"]
UNITS = ["CUBE", "MTE2", "MTE1", "FIXP", "MTE3", "VEC", "RVEC", "SCALAR"]


def track(name):
    m = SIGNAL.fullmatch(name)
    if m:
        return m[2], m[1].upper(), m[3]
    m = VECTOR.fullmatch(name)
    if m:
        return m[1], "VEC", m[2]
    if name == "rvec_veccore0_rvec_busy":
        return "veccore0", "RVEC", "busy"


def save(p, obj):
    p.write_bytes(
        gzip.compress(
            json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode(), compresslevel=4, mtime=0
        )
    )


def export(t, w, log_dir, out):
    out.mkdir(exist_ok=True, parents=True)
    cyc = t["cycles"]
    sig = {}
    opened = {}
    intervals = defaultdict(list)
    tick = 0
    with w.open("rb") as src, gzip.GzipFile(str(out / "wave.vcd.gz"), "wb", compresslevel=6, mtime=0) as sink:
        header_date = False
        for line in src:
            if line.startswith(b"$date"):
                header_date = True
            if header_date:
                if b"$end" in line:
                    header_date = False
                continue
            if line[:1] == b"#":
                try:
                    tick = int(line[1:])
                except ValueError:
                    break
                if tick > cyc:
                    break
            sink.write(line)
            if line.startswith(b"$var"):
                f = line.split()
                if f[2] == b"1":
                    a = track(f[4].decode())
                    if a:
                        sig[f[3]] = (*a, f[4].decode())
            elif line[:1] in (b"0", b"1"):
                s = sig.get(line[1:].strip())
                if s and line[0] == 49:
                    opened.setdefault(s, tick)
                elif s and s in opened:
                    start = opened.pop(s)
                    if start < tick:
                        intervals[s].append((start, tick))
    for s, start in opened.items():
        if start < cyc:
            intervals[s].append((start, cyc))
    overview = []
    all_events = []
    totals = {}
    for i, s in enumerate(sorted(intervals, key=lambda x: (x[0], UNITS.index(x[1]), PHASES.index(x[2])))):
        core, unit, phase, name = s
        tid = i + 1
        label = unit + " " + phase.upper() + " · " + core
        events = [
            {"ph": "M", "name": "thread_name", "pid": 1, "tid": tid, "args": {"name": label}},
            {"ph": "M", "name": "thread_sort_index", "pid": 1, "tid": tid, "args": {"sort_index": tid}},
        ]
        for a, b in intervals[s]:
            events.append(
                {
                    "ph": "X",
                    "name": unit + " " + phase,
                    "cat": "camodel." + phase,
                    "pid": 1,
                    "tid": tid,
                    "ts": a,
                    "dur": b - a,
                    "args": {"signal": name, "start_cycle": a, "end_cycle": b},
                }
            )
        if phase == "busy":
            overview.extend(events)
            totals[unit + " · " + core] = [sum(b - a for a, b in intervals[s]), len(intervals[s])]
        all_events.extend(events)
    if not overview or not any(e.get("cat") == "camodel.retire" for e in all_events):
        raise ValueError("missing signal edges")

    if tick < cyc and t["scope"] == "prefix":
        raise ValueError("Truncated CAModel prefix")
    vcd_sha256 = hashlib.sha256((out / "wave.vcd.gz").read_bytes()).hexdigest()
    other = {
        "timeDomain": "camodel_cycle",
        "display": "1 trace unit = 1 simulated cycle",
        "scope": t["scope"],
        "cycles": cyc,
        "vcd_sha256": vcd_sha256,
    }
    for f, e in [("busy", overview), ("signals", all_events)]:
        save(out / (f + ".json.gz"), {"traceEvents": e, "otherData": other})
    (out / "summary.json").write_text(json.dumps(dict(**t, lanes=totals, vcd_gz_sha256=vcd_sha256)))
    limit = cyc
    counts = Counter()
    events = []
    lanes = {}
    for p in sorted(log_dir.glob("core0.*.instr*dump")):
        phase = "pop" if "popped" in p.name else "retire"
        core = p.name.split(".")[1]
        with p.open("rb") as f:
            for line in f:
                m = re.search(rb"^\[\w+\]\s*\[(\d+)\]\s+\(PC: ([^)]*)\)\s+(\w+)", line)
                if not m:
                    continue
                tick = int(m[1])
                if tick >= limit:
                    break
                unit = m[3].decode()
                label = f"{core} · {unit} {phase}"
                tid = lanes.setdefault(label, len(lanes) + 1)
                events.append(
                    {
                        "name": unit + " " + phase,
                        "ph": "i",
                        "s": "t",
                        "cat": phase,
                        "pid": 1,
                        "tid": tid,
                        "ts": tick,
                    }
                )
                counts[phase] += 1
    if not counts["pop"] or not counts["retire"]:
        raise ValueError("Missing instructions")
    meta = [
        {"name": "thread_name", "ph": "M", "pid": 1, "tid": tid, "args": {"name": label}}
        for label, tid in lanes.items()
    ]
    save(out / "instructions.json.gz", {"traceEvents": meta + events, "otherData": other})
