"""No device, credentials or private test driver required."""

import gzip
import hashlib
import io
import json
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from daily_ci.pipeline import PACKAGE
from operator_bench import read, write
from operator_daily.board import completed, stage
from operator_daily.bridge import package, unpack, validate_request
from operator_daily.collect import check_suite
from operator_daily.common import (
    BOARD,
    DRIVER,
    FILES,
    IMAGE,
    PIPESIM_SHA256,
    SOC,
    cases,
    choose,
)
from operator_daily.device import idle


class OperatorDailyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.day = "20261207"
        self.selected = choose("MsStaticQuant", cases())
        (self.key,) = self.selected
        self.archive = self.folder / PACKAGE
        with tarfile.open(self.archive, "w:gz") as tar:
            member = tarfile.TarInfo(
                "p/tool/ascendc_ops/mslite_llm_ops_kirin_ubuntu_x86_64.run"
            )
            member.size = 3
            tar.addfile(member, io.BytesIO(b"run"))
        self.build = {
            "commit": "d" * 40,
            "sha256": hashlib.sha256(self.archive.read_bytes()).hexdigest(),
            "source_url": "https://repo.mindspore.cn/test/" + PACKAGE,
        }
        write(
            self.folder / "package.json",
            {
                "platforms": [SOC],
                "image": IMAGE,
                "driver": DRIVER,
                "system": "Test",
                "run_sha256": hashlib.sha256(b"run").hexdigest(),
                "archive_sha256": self.build["sha256"],
            },
        )
        case = self.selected[self.key]
        record = {
            "operator": case["operator"],
            "nodeid": case["pytest_nodeid"],
            "omc_sha256": "a" * 64,
        }
        sub = self.folder / self.key
        write(
            sub / "capture.json",
            dict(
                record,
                params=case["ut_params"],
                ut_sha256="b" * 64,
                started="2026-12-09T23:00:00+00:00",
                hot=[["07:00:00", 15, 35]] * 10,
            ),
        )
        wave = gzip.compress(b"$var wire 1 abc test $end\n")
        digest = hashlib.sha256(wave).hexdigest()
        (sub / "wave.vcd.gz").write_bytes(wave)
        write(
            sub / "summary.json",
            dict(
                record,
                kernel_sha256="1" * 64,
                tiling_sha256="2" * 64,
                model_sha256=PIPESIM_SHA256,
                engine="pipesim",
                frontend="binary",
                ticks_per_us=1200,
                stop_reason="full",
                disassembly_sha256="3" * 64,
                vcd_gz_sha256=digest,
                cycles=50,
                scope="full",
                lanes={"CUBE": [12, 1]},
            ),
        )
        for name in FILES[:-1]:
            kind = "service" if name == "instructions.json.gz" else "pipesim.service"
            events = [dict(ph="X", cat=kind, ts=0, dur=0.01)]
            doc = {
                "traceEvents": events,
                "otherData": {
                    "scope": "full",
                    "cycles": 50,
                    "vcd_sha256": digest,
                    "engine": "pipesim",
                    "kernel_sha256": "1" * 64,
                    "model_sha256": PIPESIM_SHA256,
                    "ticks_per_us": 1200,
                },
            }
            (sub / name).write_bytes(gzip.compress(json.dumps(doc).encode()))
        self.board = self.folder / "board"
        write(
            self.board / "catalog.json",
            {
                "schema_version": 1,
                "operators": {},
                "platforms": {SOC: "Kirin 9030"},
                "scope": "model-daily",
            },
        )
        write(self.board / "models.json", read(BOARD / "models.json"))
        for path in (BOARD / "runs").glob(
            f"*/{SOC}/daily-20261206-474e8cc6-*-{SOC}.json"
        ):
            write(self.board / path.relative_to(BOARD), read(path))
        download = patch("operator_daily.board.download", return_value=self.archive)
        download.start()
        self.addCleanup(download.stop)

    def import_case(self, **kw):
        return stage(
            self.board, self.folder, self.day, self.build, "MsStaticQuant", **kw
        )

    def test_one_release_and_explicit_retest(self):
        files, missing = self.import_case()
        self.assertFalse(missing)
        result = read(self.board / files[1])
        self.assertEqual(result["date"], "2026-12-07")
        self.assertEqual(result["measured_date"], "2026-12-10")
        self.assertNotIn("排序指令", result["cases"][0]["trace"]["source"])
        self.assertEqual(completed(self.board, self.day, self.build), {"MsStaticQuant"})
        self.assertEqual(self.import_case(), ([], []))
        files2, _ = self.import_case(force_id="43-2")
        self.assertNotEqual(files[1], files2[1])
        self.assertEqual(read(self.board / files[1]), result)

    def test_show_generic_sort_timing_on_affected_capture(self):
        path = self.folder / self.key / "summary.json"
        write(path, {**read(path), "generic_sort_timing": True})
        files, _ = self.import_case()
        trace = read(self.board / files[1])["cases"][0]["trace"]
        self.assertIn("排序指令按通用向量时序估算", trace["source"])

    def test_reject_mismatch(self):
        for name, field, value in (
            ("capture", "hot", []),
            ("summary", "omc_sha256", "0" * 64),
            ("summary", "vcd_gz_sha256", "0" * 64),
            ("capture", "params", {}),
        ):
            path = self.folder / self.key / (name + ".json")
            data = read(path)
            write(path, {**data, field: value})
            with self.assertRaises(ValueError):
                self.import_case()
            write(path, data)
        with self.assertRaises(ValueError):
            write(
                self.folder / "package.json",
                {**read(self.folder / "package.json"), "run_sha256": "0" * 64},
            )
            self.import_case()
        self.assertFalse(read(self.board / "catalog.json")["operators"])

    def test_window_and_overlap(self):
        from dataclasses import make_dataclass

        from operator_daily.pipesim_trace import crop, dependency_window

        span = make_dataclass("Span", ["issue", "start", "end"])
        result = make_dataclass("Result", ["cycles", "spans"])
        trace = result(40000, [span(0, 0, 12), span(29000, 29010, 40000)])
        self.assertEqual(crop(trace, False).spans[-1].end, 32000)
        self.assertEqual(crop(trace, True), result(29000, trace.spans[:1]))
        send = dict(op="set", src="mte3", dst="mte1", id=4)
        wait = dict(send, op="wait")
        self.assertEqual(
            dependency_window([send, send, wait]), ([send], "overlapping_set")
        )
        self.assertEqual(dependency_window([send, wait, send])[1], None)
        with self.assertRaises(ValueError):
            dependency_window([wait])

    def test_shared_perfetto_boundaries(self):
        from operator_daily.pipesim_trace import perfetto_clock

        rows = [
            dict(ph="M"),
            dict(ph="X", args=dict(start=8, end=334), dur=326 / 1200),
            dict(ph="X", args=dict(start=334, end=410), dur=76 / 1200),
            dict(ph="X", args=dict(start_cycle=2, end_cycle=3), dur=1 / 1200),
        ]
        perfetto_clock(rows, 1200)
        self.assertEqual(rows[0], {"ph": "M"})
        self.assertAlmostEqual(rows[1]["ts"] + rows[1]["dur"], rows[2]["ts"])
        self.assertEqual(rows[1]["args"]["end"], 334)
        self.assertEqual(rows[3]["ph"], "i")
        self.assertNotIn("dur", rows[3])

    def test_reject_foreign_trace(self):
        path = self.folder / self.key / "signals.json.gz"
        doc = json.loads(gzip.decompress(path.read_bytes()))
        doc["otherData"]["kernel_sha256"] = "a" * 64
        path.write_bytes(gzip.compress(json.dumps(doc).encode()))
        with self.assertRaisesRegex(ValueError, "Mismatched"):
            self.import_case()

    def test_no_partial_cases_or_private_files(self):
        (self.folder / self.key / "runner.log").write_text("private")
        dest = self.folder / "staged"
        unpack(package(self.folder, self.selected), self.selected, dest)
        self.assertFalse((dest / self.key / "runner.log").exists())
        files, missing = stage(
            self.board, self.folder, self.day, self.build, "MsMatmulS8S8"
        )
        self.assertFalse(files)
        self.assertIn("vit", missing[0])
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as z:
            z.writestr("../unexpected", b"bad")
        with self.assertRaises(ValueError):
            unpack(stream.getvalue(), self.selected, dest)

    def test_request_and_schedule(self):
        for operator in ("../bad", "UT", "MsNew"):
            with self.assertRaises(ValueError):
                validate_request(
                    {
                        "date": self.day,
                        "operator": operator,
                        "archive": "a" * 64,
                        "run": "42-1",
                    }
                )
        selection = cases()
        self.assertEqual(len(selection), 47)
        self.assertEqual(len({r["operator"] for r in selection.values()}), 13)
        workflow = (ROOT / ".github/workflows/daily-operators.yml").read_text()
        self.assertIn("0 20 * * *", workflow)
        self.assertIn(
            hashlib.sha256(
                (ROOT / "scripts/ci/resilient_checkout.sh").read_bytes()
            ).hexdigest(),
            workflow,
        )
        for row in selection.values():
            self.assertIn("- " + row["operator"] + "\n", workflow)

    def test_skip_and_device_conflict(self):
        xml = self.folder / "suite.xml"
        xml.write_text("<testsuite><testcase><skipped/></testcase></testsuite>")
        with self.assertRaises(ValueError):
            check_suite(xml)
        with patch(
            "operator_daily.device.hdc",
            return_value="phone tcp:9999 tcp:8888 [Forward]",
        ):
            self.assertFalse(idle("phone"))
        with patch(
            "operator_daily.device.hdc", side_effect=["[Empty]", "PID model_run_tool"]
        ):
            self.assertFalse(idle("phone"))
