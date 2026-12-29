"""Shared release, selection and evidence contracts for the operator board."""

import hashlib
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from daily_ci.pipeline import PACKAGE, discover
from operator_bench import read, require

SOC = "kirin9030"
ZONE = timezone(timedelta(hours=8))
IMAGE = "sha256:bc6ca12aea0c1db5193be768c7c89cde472754d90472f0a8b34547e94b477cc4"
PIPESIM_SHA256 = "887e31efad2e3d3cbcf03cd6712ad2c0647f08f72729f154b70c9dad158f1e99"
DRIVER = "a50e803363ad2544426257b0588d89bc5667235b"
FIXTURE_SHA = "979ad985c3db49f5bae704848f927886493f625f4087bf686002d76cce7cc67f"
FILES = ("busy.json.gz", "signals.json.gz", "instructions.json.gz", "wave.vcd.gz")
BOARD = Path(__file__).resolve().parents[2] / "kanban/operator-data"


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def release(day):
    require(re.fullmatch(r"[0-9]{8}", day), "Use YYYYMMDD")
    date = datetime.strptime(day, "%Y%m%d").date()
    require(date <= datetime.now(ZONE).date(), "Future release")
    build = discover(day)
    if not build:
        raise FileNotFoundError(f"No official Daily available for {day}")
    return build


def cases(board=BOARD):
    # Treat the first published model mapping as immutable test definitions.
    # Never copy its measurements, binaries, traces, version or device identity.
    allowed = {
        (op["operator"], case_id)
        for model in read(board / "models.json")["models"]
        for stage in model["stages"]
        for step in stage["steps"]
        for op in step["operators"]
        for case_id in op.get("cases", {}).get(SOC, [])
    }
    selection = {}
    for path in sorted(
        (board / "runs").glob(f"*/{SOC}/daily-20261206-474e8cc6-*-{SOC}.json")
    ):
        record = read(path)
        op = record["operator"]
        for case in record["cases"]:
            require((op, case["id"]) in allowed, "Not a model case")
            key = hashlib.sha256(case["pytest_nodeid"].encode()).hexdigest()[:16]
            require(key not in selection, "Duplicate pytest node")
            selection[key] = {
                "operator": op,
                **{
                    k: case[k]
                    for k in (
                        "id",
                        "group",
                        "label",
                        "spec",
                        "pytest_nodeid",
                        "model_step",
                        "ut_params",
                    )
                },
            }
    require(selection, "No model test definitions")
    return selection


def choose(operator, definitions):
    result = {
        k: v
        for k, v in definitions.items()
        if operator == "all" or v["operator"] == operator
    }
    require(result, "Unknown operator")
    return result


def validate_sample(case, sample, sim):
    for record in (sample, sim):
        require(
            record["operator"] == case["operator"]
            and record["nodeid"] == case["pytest_nodeid"],
            "Wrong operator or test",
        )
    require(sample["params"] == case["ut_params"], "UT parameters changed")
    require(
        sample["omc_sha256"] == sim["omc_sha256"],
        "PipeSim did not replay the measured OMC",
    )
    require(
        sim["engine"] == "pipesim"
        and sim["frontend"] == "binary"
        and sim["model_sha256"] == PIPESIM_SHA256
        and sim["ticks_per_us"] == 1200,
        "Expected the pinned L311 binary simulator",
    )
    for digest in (
        sim["disassembly_sha256"],
        sample["omc_sha256"],
        sample["ut_sha256"],
        sim["kernel_sha256"],
        sim["tiling_sha256"],
        sim["model_sha256"],
        sim["vcd_gz_sha256"],
    ):
        require(re.fullmatch("[0-9a-f]{64}", digest), "Missing evidence digest")
    require(
        len(sample["hot"]) == 10
        and all(
            math.isfinite(v) and v > 0
            for _, sdk, wall in sample["hot"]
            for v in (sdk, wall)
        ),
        "Need 10 valid SDK and RunSync measurements",
    )
    require(
        sim["lanes"]
        and 0 < sim["cycles"] <= 32000
        and sim["scope"] in ("prefix", "full")
        and all(0 <= n <= sim["cycles"] and k >= 0 for n, k in sim["lanes"].values()),
        "Invalid PipeSim trace",
    )
    require(
        datetime.fromisoformat(sample["started"]).tzinfo, "Missing capture timezone"
    )


def provenance(day, build, package):
    require(SOC in package["platforms"], "Platform unavailable in this Daily")
    require(package["archive_sha256"] == build["sha256"], "Wrong Daily archive")
    require(
        package["image"] == IMAGE and package["driver"] == DRIVER,
        "Unapproved driver or DDK",
    )
    return {
        "release_date": datetime.strptime(day, "%Y%m%d").date().isoformat(),
        "commit": build["commit"],
        "archive_url": build["source_url"].removesuffix(PACKAGE),
        "archive": PACKAGE,
        "archive_sha256": build["sha256"],
        "run_sha256": package["run_sha256"],
        "packaged_platforms": package["platforms"],
    }
