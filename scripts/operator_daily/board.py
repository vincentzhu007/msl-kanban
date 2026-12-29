"""Reconstruct public records only from the authenticated run and a verified archive."""

import gzip
import json
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from daily_ci.pipeline import download
from operator_bench import import_results, read, require

from .collect import extract_run
from .common import FILES, SOC, ZONE, cases, choose, provenance, sha, validate_sample


def completed(board, day, build):
    catalog = read(board / "catalog.json")
    require(catalog["scope"] == "model-daily", "Refusing local board")
    done = set()
    for op, platforms in catalog["operators"].items():
        for path in platforms.get(SOC, []):
            data = read(board / path)
            if (
                data["date"].replace("-", "") == day
                and data["commit"] == build["commit"]
                and data["daily"]["archive_sha256"] == build["sha256"]
                and data["cases"]
                and all(
                    c.get("trace", {}).get("engine") == "pipesim" for c in data["cases"]
                )
            ):
                done.add(op)
    return done


def check_trace(folder, sim):
    digest = sha(folder / "wave.vcd.gz")
    require(digest == sim["vcd_gz_sha256"], "Changed VCD")
    for name in FILES[:-1]:
        with gzip.open(folder / name, "rt") as stream:
            doc = json.load(stream)
        meta = doc["otherData"]
        require(
            meta["vcd_sha256"] == digest
            and meta["engine"] == "pipesim"
            and meta["ticks_per_us"] == sim["ticks_per_us"]
            and meta["kernel_sha256"] == sim["kernel_sha256"]
            and meta["model_sha256"] == sim["model_sha256"]
            and meta["cycles"] == sim["cycles"]
            and meta["scope"] == sim["scope"]
            and doc["traceEvents"],
            "Mismatched trace",
        )
        spans = [e for e in doc["traceEvents"] if e["ph"] != "M"]
        last_ns = round(sim["cycles"] * 1000 / sim["ticks_per_us"])
        allowed = (
            {"service", "wait"}
            if name == "instructions.json.gz"
            else {"pipesim.service"}
        )
        if name == "signals.json.gz":
            allowed.add("pipesim.wait")
        require(
            any(e["cat"].endswith("service") for e in spans)
            and all(
                e["cat"] in allowed
                and e["ts"] >= 0
                and (
                    (e["ph"] == "X" and e["dur"] > 0)
                    or (e["ph"] == "i" and e["s"] == "t" and "dur" not in e)
                )
                and (e["ts"] + e.get("dur", 0)) * 1000 <= last_ns + 1e-5
                for e in spans
            ),
            "Invalid PipeSim intervals",
        )


def public_case(key, case, folder):
    sample, sim = read(folder / "capture.json"), read(folder / "summary.json")
    validate_sample(case, sample, sim)
    check_trace(folder, sim)
    measured = (
        datetime.fromisoformat(sample["started"]).astimezone(ZONE).date().isoformat()
    )
    trace = {
        "date": measured,
        "platform": SOC,
        "scope": sim["scope"],
        "cycles": sim["cycles"],
        "lanes": sim["lanes"],
        "kernel_sha256": sim["kernel_sha256"],
        "tiling_sha256": sim["tiling_sha256"],
        "model_sha256": sim["model_sha256"],
        "omc_sha256": sample["omc_sha256"],
        "engine": sim["engine"],
        "frontend": sim["frontend"],
        "ticks_per_us": sim["ticks_per_us"],
        "stop_reason": sim["stop_reason"],
        "disassembly_sha256": sim["disassembly_sha256"],
        "source": "PipeSim · Kirin 9030 · 实测 OMC 二进制回放 · 预测区间，不含启动时间",
        "file": key + "/busy.json.gz",
        "lifecycle": {"file": key + "/signals.json.gz"},
        "instructions": {
            "file": key + "/instructions.json.gz",
            "note": "指令详情中的 issued、start 和 end 分别是预测的发射、开始和结束周期。",
            "cycles": sim["cycles"],
            "scope": sim["scope"],
        },
        "vcd": {"file": key + "/wave.vcd.gz", "sha256": sim["vcd_gz_sha256"]},
    }
    if sim.get("generic_sort_timing"):
        trace["source"] += "。排序指令按通用向量时序估算，尚未单独标定。"
    return {k: v for k, v in case.items() if k != "operator"} | {
        "omc_sha256": sample["omc_sha256"],
        "measured_start": sample["started"],
        "ut_sha256": sample["ut_sha256"],
        "accuracy": {"passed": True, "summary": "实机输出通过该用例的参考值校验。"},
        "runs": [{"round": 1, "warmup": 3, "hot": sample["hot"]}],
        "trace": trace,
    }


def stage(board, folder, day, build, operator, *, force_id=None):
    package = read(folder / "package.json")
    daily = provenance(day, build, package)
    with TemporaryDirectory() as tmp:
        path = Path(tmp)
        extract_run(download(build, path), path / "ops.run")
        require(
            sha(path / "ops.run") == daily["run_sha256"],
            "Daily .run differs from official package",
        )
    selected = choose(operator, cases(board))
    done = completed(board, day, build) if not force_id else set()
    missing = []
    records = []
    paths = []
    for op in sorted({c["operator"] for c in selected.values()} - done):
        group = {k: c for k, c in selected.items() if c["operator"] == op}
        absent = [
            c["id"]
            for k, c in group.items()
            if not (folder / k / "capture.json").is_file()
        ]
        if absent:
            missing.append(op + " " + ", ".join(absent))
            continue
        items = [public_case(k, c, folder / k) for k, c in group.items()]
        run_id = f"daily-{day}-{build['commit'][:8]}-{op}-{SOC}"
        if force_id:
            run_id += "-retest-" + force_id
        elif (board / "runs" / op / SOC / (run_id + ".json")).exists():
            # The archive can be rebuilt on the same day from the same commit.
            run_id += "-" + build["sha256"][:12]
        result = {
            "schema_version": 1,
            "id": run_id,
            "date": daily["release_date"],
            "operator": op,
            "platform": SOC,
            "commit": build["commit"],
            "daily": daily,
            "device": "Mate 80 Pro · SGT-AL00",
            "system": package["system"],
            "mode": "EXTREME",
            "protocol": "BinRunner · 3 次预热 + 10 次实测",
            "statistic": "hot-samples-median",
            "measured_date": items[-1]["trace"]["date"],
            "driver_commit": package["driver"],
            "ddk_image": package["image"],
            "cases": items,
        }
        records.append((result, folder))
    if records:
        import_results(records, board)
        paths.append("catalog.json")
        for result, _ in records:
            paths.append(f"runs/{result['operator']}/{SOC}/{result['id']}.json")
            for c in result["cases"]:
                trace = c["trace"]
                paths.extend(
                    t["file"]
                    for t in (
                        trace,
                        trace["vcd"],
                        trace["lifecycle"],
                        trace["instructions"],
                    )
                )
    return paths, missing
