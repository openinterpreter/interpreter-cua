#!/usr/bin/env python3
"""Fail if the cua-driver binary's dependency graph crosses the licence boundary.

Interpreter fork check. For each target triple it runs

    cargo metadata --format-version 1 --locked --filter-platform <triple>

in libs/cua-driver/rust, walks the resolved graph from the `cua-driver`
package along normal and build edges (dev-dependencies never ship), and fails
when:

  (i)   a package's licence expression names FSL, BUSL, SSPL, Elastic, AGPL,
        GPL or LGPL, or is missing; or it is not permissive (MIT, Apache-2.0,
        BSD, ISC, Unicode-3.0, Zlib, 0BSD) and not on the exact allowlist below;
  (ii)  a path dependency's nearest LICENSE file (walking up to the repository
        root) is not MIT, i.e. the crate sits under a directory with its own
        FSL, AGPL or other licence file;
  (iii) cua-perception or ort is in the graph;
  (iv)  a git (or other non-crates.io) dependency is in the graph;
  (v)   cua-telemetry's `teleport-targets` feature is enabled. It embeds
        libs/cua/crates/cua-teleport/src/ux/targets.json, which lies in an
        FSL-1.1-MIT directory.

`cargo metadata` resolves features for the whole libs/cua-driver/rust
workspace with default features, a superset of `cargo build -p cua-driver`, so
(v) is conservative.

`--metadata FILE` checks a saved `cargo metadata` document instead of running
cargo (used by the self-test).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DRIVER_WORKSPACE = ROOT / "libs/cua-driver/rust"
PACKAGE = "cua-driver"
CRATES_IO = "registry+https://github.com/rust-lang/crates.io-index"

# (triple, extra cargo arguments). The Linux release form adds portal-input.
TARGETS = [
    ("x86_64-unknown-linux-gnu", []),
    ("x86_64-unknown-linux-gnu", ["--features", "cua-driver/portal-input"]),
    ("aarch64-apple-darwin", []),
    ("x86_64-pc-windows-msvc", []),
]

# Exactly the non-permissive-only crates found in the driver graph on
# 2026-12-08 (acf253ce). A new one, or a changed licence, fails the check.
ALLOWLIST = {
    ("uniffi", "MPL-2.0"),
    ("uniffi_core", "MPL-2.0"),
    ("uniffi_meta", "MPL-2.0"),
    ("uniffi_pipeline", "MPL-2.0"),
    ("uniffi_macros", "MPL-2.0"),
    ("uniffi_internal_macros", "MPL-2.0"),
    # Not in `cargo build -p cua-driver`: they appear here only because
    # `cargo metadata` unifies workspace features and cua-driver-bindgen turns
    # on uniffi's `cli` feature. Same MPL-2.0 UniFFI family.
    ("uniffi_bindgen", "MPL-2.0"),
    ("uniffi_udl", "MPL-2.0"),
    ("option-ext", "MPL-2.0"),
    ("webpki-roots", "CDLA-Permissive-2.0"),
    ("borrow-or-share", "MIT-0"),
    # BSL-1.0 is the Boost Software License, not the Business Source License.
    ("clipboard-win", "BSL-1.0"),
    ("error-code", "BSL-1.0"),
    ("windows-win", "BSL-1.0"),
}

PERMISSIVE = {
    "MIT",
    "Apache-2.0",
    "Apache-2.0 WITH LLVM-exception",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "0BSD",
    "ISC",
    "Unicode-3.0",
    "Zlib",
}
# SPDX ids or licence names that must never appear. BUSL is the Business
# Source License; BSL-1.0 (Boost) deliberately does not match.
FORBIDDEN = re.compile(r"(?i)(?<![A-Za-z])(FSL|BUSL|SSPL|Elastic|AGPL|LGPL|GPL)")
BANNED_PACKAGES = {"cua-perception", "ort"}
TELEPORT_FEATURE = ("cua-telemetry", "teleport-targets")


def permissive(expr: str) -> bool:
    """Whether the SPDX expression can be satisfied with permissive licences only."""
    text = expr.replace("Apache-2.0 WITH LLVM-exception", "APACHE_LLVM").replace("/", " OR ")
    out = []
    for token in re.findall(r"\(|\)|[A-Za-z0-9.+_-]+", text):
        if token in "()":
            out.append(token)
        elif token == "OR":
            out.append(" or ")
        elif token == "AND":
            out.append(" and ")
        else:
            name = "Apache-2.0 WITH LLVM-exception" if token == "APACHE_LLVM" else token
            out.append(" True " if name in PERMISSIVE else " False ")
    try:
        return bool(out) and bool(eval("".join(out), {"__builtins__": {}}))
    except SyntaxError:
        return False


def nearest_license(directory: Path, root: Path) -> Path | None:
    current = directory.resolve()
    root = root.resolve()
    while True:
        for entry in sorted(current.iterdir()):
            if entry.is_file() and re.match(r"(?i)^(LICEN[CS]E|COPYING)(\.|-|$)", entry.name):
                return entry
        if current == root or current.parent == current:
            return None
        current = current.parent


def is_mit_text(path: Path) -> bool:
    text = path.read_text(encoding="utf-8", errors="replace")
    head = text[:4000]
    if re.search(r"Functional Source License|GNU (AFFERO|LESSER )?GENERAL PUBLIC", head, re.I):
        return False
    return "MIT License" in head and "Permission is hereby granted, free of charge" in text


def driver_graph(meta: dict) -> list[dict]:
    packages = {p["id"]: p for p in meta["packages"]}
    nodes = {n["id"]: n for n in meta["resolve"]["nodes"]}
    roots = [p["id"] for p in meta["packages"] if p["name"] == PACKAGE and p["source"] is None]
    if len(roots) != 1:
        raise SystemExit(f"expected one path package {PACKAGE}, found {len(roots)}")
    seen: set[str] = set()
    stack = roots[:]
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        for dep in nodes[pid]["deps"]:
            kinds = {k.get("kind") for k in dep.get("dep_kinds", [])}
            if kinds & {None, "build"}:
                stack.append(dep["pkg"])
    return [dict(packages[pid], _features=nodes[pid].get("features", [])) for pid in sorted(seen)]


def check(meta: dict, root: Path, label: str) -> list[str]:
    errors = []
    graph = driver_graph(meta)
    for pkg in graph:
        name, version = pkg["name"], pkg["version"]
        who = f"{name} {version}"
        expr = pkg.get("license")
        source = pkg.get("source")
        if name in BANNED_PACKAGES:
            errors.append(f"{label}: {who}: {name} must not be in the driver graph")
        if source is not None and source != CRATES_IO:
            errors.append(f"{label}: {who}: non-crates.io source {source}")
        if not expr:
            errors.append(f"{label}: {who}: no licence expression")
        elif FORBIDDEN.search(expr):
            errors.append(f"{label}: {who}: forbidden licence {expr!r}")
        elif not permissive(expr) and (name, expr) not in ALLOWLIST:
            errors.append(f"{label}: {who}: licence {expr!r} is not permissive and not allowlisted")
        if source is None:
            directory = Path(pkg["manifest_path"]).parent
            found = nearest_license(directory, root)
            if found is None or not is_mit_text(found):
                rel = found.relative_to(root.resolve()) if found else None
                errors.append(f"{label}: {who}: path crate's nearest licence file {rel} is not MIT")
        if (name, TELEPORT_FEATURE[1]) == TELEPORT_FEATURE and TELEPORT_FEATURE[1] in pkg[
            "_features"
        ]:
            errors.append(
                f"{label}: {who}: feature {TELEPORT_FEATURE[1]} is enabled "
                "(embeds an FSL-directory file)"
            )
    path_count = sum(1 for p in graph if p.get("source") is None)
    print(f"{label}: {len(graph)} packages ({path_count} path), {len(errors)} problem(s)")
    return errors


def cargo_metadata(triple: str, extra: list[str]) -> dict:
    cmd = [
        "cargo",
        "metadata",
        "--format-version",
        "1",
        "--locked",
        "--filter-platform",
        triple,
        *extra,
    ]
    out = subprocess.run(cmd, cwd=DRIVER_WORKSPACE, check=True, capture_output=True, text=True)
    return json.loads(out.stdout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--metadata", type=Path, help="check this cargo metadata JSON instead")
    parser.add_argument(
        "--root", type=Path, default=ROOT, help="repository root for licence lookup"
    )
    args = parser.parse_args(argv)

    errors: list[str] = []
    if args.metadata:
        errors += check(json.loads(args.metadata.read_text()), args.root, args.metadata.name)
    else:
        for triple, extra in TARGETS:
            label = triple + ("+" + extra[-1].split("/")[-1] if extra else "")
            errors += check(cargo_metadata(triple, extra), args.root, label)
    for error in errors:
        print(f"error: {error}", file=sys.stderr)
    if errors:
        print("cua-driver licence boundary: FAILED", file=sys.stderr)
        return 1
    print("cua-driver licence boundary: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
