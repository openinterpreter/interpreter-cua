"""Self-test for check_cua_driver_licence_boundary.py (stdlib unittest).

Run: python3 .github/scripts/tests/test_check_cua_driver_licence_boundary.py
"""

from __future__ import annotations

import contextlib
import copy
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / ".github/scripts/check_cua_driver_licence_boundary.py"
FIXTURE = Path(__file__).parent / "fixtures/cua_driver_licence_boundary_agpl.json"

spec = importlib.util.spec_from_file_location("licence_boundary", SCRIPT)
boundary = importlib.util.module_from_spec(spec)
spec.loader.exec_module(boundary)

MIT = (
    "MIT License\n\nCopyright (c) 2025 Example\n\n"
    "Permission is hereby granted, free of charge, to any person obtaining a copy\n"
)
FSL = "# Functional Source License, Version 1.1, MIT Future License\n"


class LicenceBoundaryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "LICENSE.md").write_text(MIT)
        (self.root / "libs/cua-driver/rust/crates/cua-driver").mkdir(parents=True)
        self.meta = json.loads(FIXTURE.read_text().replace("@ROOT@", str(self.root)))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_check(self, meta: dict) -> tuple[int, str]:
        path = self.root / "metadata.json"
        path.write_text(json.dumps(meta))
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = boundary.main(["--metadata", str(path), "--root", str(self.root)])
        return code, err.getvalue()

    def without_agpl(self) -> dict:
        meta = copy.deepcopy(self.meta)
        meta["resolve"]["nodes"][0]["deps"] = [
            d for d in meta["resolve"]["nodes"][0]["deps"] if d["pkg"] != "copyleft-reg"
        ]
        return meta

    def test_agpl_fixture_fails(self) -> None:
        code, err = self.run_check(self.meta)
        self.assertEqual(code, 1)
        self.assertIn("copyleft-model 0.1.0: forbidden licence 'AGPL-3.0-only'", err)
        # The GPL crate is a dev-dependency only and must not be reported.
        self.assertNotIn("dev-only", err)

    def test_clean_graph_passes(self) -> None:
        code, err = self.run_check(self.without_agpl())
        self.assertEqual(code, 0, err)

    def test_boost_is_not_business_source(self) -> None:
        meta = self.without_agpl()
        meta["packages"][1].update(name="clipboard-win", license="BSL-1.0")
        self.assertEqual(self.run_check(meta)[0], 0)
        meta["packages"][1].update(name="other-crate")
        code, err = self.run_check(meta)
        self.assertEqual(code, 1)
        self.assertIn("'BSL-1.0' is not permissive and not allowlisted", err)
        meta["packages"][1].update(license="BUSL-1.1")
        self.assertIn("forbidden licence 'BUSL-1.1'", self.run_check(meta)[1])

    def test_missing_licence_git_source_and_banned_crates_fail(self) -> None:
        meta = self.without_agpl()
        meta["packages"][1].update(
            name="ort", license=None, source="git+https://example.invalid/ort"
        )
        code, err = self.run_check(meta)
        self.assertEqual(code, 1)
        self.assertIn("ort 1.0.0: ort must not be in the driver graph", err)
        self.assertIn("non-crates.io source git+https://example.invalid/ort", err)
        self.assertIn("ort 1.0.0: no licence expression", err)

    def test_path_crate_under_fsl_directory_fails(self) -> None:
        (self.root / "libs/cua-driver/LICENSE").write_text(FSL)
        code, err = self.run_check(self.without_agpl())
        self.assertEqual(code, 1)
        self.assertIn("nearest licence file libs/cua-driver/LICENSE is not MIT", err)

    def test_teleport_targets_feature_fails(self) -> None:
        meta = self.without_agpl()
        meta["packages"][1].update(name="cua-telemetry", license="MIT")
        meta["resolve"]["nodes"][1]["features"] = ["teleport-targets"]
        code, err = self.run_check(meta)
        self.assertEqual(code, 1)
        self.assertIn("feature teleport-targets is enabled", err)


if __name__ == "__main__":
    unittest.main()
