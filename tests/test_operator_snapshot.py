"""Exercise the API fallback without contacting GitHub or a device."""

import base64
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from operator_daily import action
from operator_daily.snapshot import DATA, blob_id, snapshot


class SnapshotTest(unittest.TestCase):
    def test_bootstrap_digest(self):
        helper = ROOT / "scripts/operator_daily/snapshot.py"
        workflow = (ROOT / ".github/workflows/daily-operators.yml").read_text()
        self.assertIn(hashlib.sha256(helper.read_bytes()).hexdigest(), workflow)

    def test_only_fetch_missing_inputs(self):
        script = b"print(1)"
        catalog = b"{}"
        tree = dict(
            sha="a" * 40,
            tree=[
                dict(path=path, mode="100644", type="blob", sha=blob_id(data))
                for path, data in [
                    ("scripts/operator_daily/action.py", script),
                    (DATA + "catalog.json", catalog),
                    (DATA + "traces/old.gz", b"old"),
                ]
            ],
        )
        request = Mock(
            side_effect=[
                {"tree": {"sha": tree["sha"]}},
                tree,
                dict(encoding="base64", content=base64.b64encode(catalog)),
            ]
        )
        with (
            tempfile.TemporaryDirectory() as temp,
            patch("operator_daily.snapshot.cached_blob", side_effect=[script, None]),
        ):
            root = Path(temp)
            self.assertEqual(
                snapshot(root, "f" * 40, scripts=True, request=request), tree["sha"]
            )
            request.assert_called_with("GET", "/git/blobs/" + blob_id(catalog))
            self.assertEqual(
                (root / "scripts/operator_daily/action.py").read_bytes(), script
            )
            self.assertEqual((root / DATA / "catalog.json").read_bytes(), catalog)
            self.assertFalse((root / DATA / "traces").exists())

    def test_corrupt_download_rejected(self):
        tree = dict(
            sha="a" * 40,
            tree=[
                dict(
                    path=DATA + "models.json", mode="100644", type="blob", sha="b" * 40
                )
            ],
        )
        request = Mock(
            side_effect=[
                {"tree": {"sha": tree["sha"]}},
                tree,
                dict(encoding="base64", content="e30="),
            ]
        )
        with (
            tempfile.TemporaryDirectory() as temp,
            patch("operator_daily.snapshot.cached_blob", return_value=None),
        ):
            with self.assertRaisesRegex(ValueError, "Corrupt"):
                snapshot(Path(temp), "f" * 40, request=request)

    def test_parallel_publish_reloads_catalog_and_reuses_binary(self):
        heads = iter(["first", "second"])
        trees = []
        binaries = []

        def request(method, path, body=None):
            if path == "/git/ref/heads/main":
                return {"object": {"sha": next(heads)}}
            if path == "/git/blobs":
                binaries.append(base64.b64decode(body["content"]))
                return {"sha": blob_id(binaries[-1])}
            if path == "/git/trees":
                trees.append(body)
                return {"sha": "updated"}
            if path == "/git/commits":
                return {"sha": "new"}
            self.assertEqual((method, path), ("PATCH", "/git/refs/heads/main"))
            self.assertFalse(body["force"])
            if len(trees) == 1:
                raise HTTPError("", 409, "race", {}, None)

        def fresh(root, head):
            dest = root / DATA
            (dest / "traces").mkdir(parents=True)
            (dest / "catalog.json").write_text(head)
            (dest / "traces/file.gz").write_bytes(b"\xff\x00")
            return head

        with (
            patch.object(action, "api", request),
            patch.object(action, "snapshot", fresh),
            patch.object(action, "summary"),
            patch.object(
                action, "stage", return_value=(["catalog.json", "traces/file.gz"], [])
            ),
        ):
            action.publish(
                None, {"date": "20261230", "operator": "all"}, {"commit": "1234"}, False
            )
        self.assertEqual(binaries, [b"\xff\x00"])
        self.assertEqual([t["base_tree"] for t in trees], ["first", "second"])
        self.assertEqual(trees[1]["tree"][0]["content"], "second")
