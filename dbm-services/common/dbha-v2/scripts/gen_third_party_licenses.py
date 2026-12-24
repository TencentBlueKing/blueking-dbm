#!/usr/bin/env python3
# MIT License
#
# Copyright (c) 2023 腾讯蓝鲸
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
"""Generate and verify third-party license notices for dbha-v2 release artifacts."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys
from typing import Dict, Iterable, List, Sequence, Tuple

LICENSE_PREFIXES = (
    "LICENSE",
    "LICENCE",
    "COPYING",
    "NOTICE",
    "PATENTS",
    "COPYRIGHT",
)

TARGETS: Dict[str, Dict[str, object]] = {
    "dbha-cli": {
        "output": "docs/licenses/dbha-cli.THIRD_PARTY_LICENSES",
        "title": "dbha-cli third-party licenses",
        "summary": "dbha-cli is distributed under the MIT License of the blueking-dbm project.",
        "packages": ["./cmd/cli"],
        "goos_list": ["linux"],
    },
    "dbha-server": {
        "output": "docs/licenses/dbha-server.THIRD_PARTY_LICENSES",
        "title": "dbha-v2 server package third-party licenses",
        "summary": (
            "The dbha-v2 server package (dbha-admin, dbha-analysis, dbha-receiver, dbha-cli, "
            "dbha-cluster, dbha-bwmgr) is distributed under the MIT License of the blueking-dbm project."
        ),
        "packages": [
            "./cmd/admin",
            "./cmd/analysis",
            "./cmd/receiver",
            "./cmd/cli",
            "./tools/cmd/cluster",
            "./tools/cmd/bwmgr",
        ],
        "goos_list": ["linux"],
    },
    "dbha-probe": {
        "output": "docs/licenses/dbha-probe.THIRD_PARTY_LICENSES",
        "title": "dbha-probe third-party licenses",
        "summary": (
            "dbha-probe (Linux and Windows release packages) is distributed under the MIT License "
            "of the blueking-dbm project."
        ),
        "packages": ["./cmd/probe"],
        "goos_list": ["linux", "windows"],
    },
}


def list_modules(module_root: Path, packages: Sequence[str], goos_list: Sequence[str]) -> List[Tuple[str, str, Path]]:
    """Return sorted (path, version, dir) for all non-main Go modules linked by packages."""
    modules: Dict[Tuple[str, str], Path] = {}
    fmt = "{{with .Module}}{{if not .Main}}{{.Path}}\t{{.Version}}\t{{.Dir}}{{end}}{{end}}"
    for goos in goos_list:
        env = os.environ.copy()
        env["GOOS"] = goos
        env["GOARCH"] = "amd64"
        cmd = ["go", "list", "-deps", "-f", fmt, *packages]
        out = subprocess.check_output(cmd, cwd=module_root, env=env, text=True)
        for line in out.splitlines():
            if not line.strip():
                continue
            path, version, mod_dir = line.split("\t", 2)
            modules[(path, version)] = Path(mod_dir)
    return [(p, v, d) for (p, v), d in sorted(modules.items(), key=lambda item: (item[0][0].lower(), item[0][1]))]


def find_license_files(mod_dir: Path) -> List[Path]:
    """Return sorted top-level license and notice files in a module directory."""
    if not mod_dir.is_dir():
        return []
    found: List[Path] = []
    for entry in sorted(mod_dir.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_file():
            continue
        upper = entry.name.upper()
        if upper.endswith(".GO"):
            continue
        if any(upper.startswith(prefix) for prefix in LICENSE_PREFIXES):
            found.append(entry)
    return found


def extract_source_header(mod_dir: Path) -> Tuple[str, str]:
    """Fallback for sub-modules without a root LICENSE file: read the first Go license header."""
    for go_file in sorted(mod_dir.rglob("*.go")):
        raw = go_file.read_text(encoding="utf-8", errors="replace")
        if raw.startswith("/*"):
            end = raw.find("*/")
            if end != -1:
                header = raw[: end + 2].strip()
                if "Copyright" in header or "License" in header:
                    rel = go_file.relative_to(mod_dir).as_posix()
                    return rel, header
        elif raw.startswith("//"):
            lines: List[str] = []
            for line in raw.splitlines():
                if line.startswith("//"):
                    lines.append(line)
                else:
                    break
            header = "\n".join(lines).strip()
            if "Copyright" in header or "License" in header:
                rel = go_file.relative_to(mod_dir).as_posix()
                return rel, header
    raise RuntimeError(f"no license file or source license header found in {mod_dir}")


def render_notice(title: str, summary: str, modules: Iterable[Tuple[str, str, Path]]) -> str:
    """Render the consolidated third-party license text."""
    lines: List[str] = [
        title,
        "",
        summary,
        "It links the third-party Go modules listed below. Each module's license and",
        "NOTICE texts are reproduced in full as required by their licenses.",
        "Regenerate after dependency changes: python3 scripts/gen_third_party_licenses.py",
        "",
    ]
    sep = "=" * 80
    for mod_path, version, mod_dir in modules:
        lines.append(sep)
        lines.append(f"Module: {mod_path} {version}")
        lines.append(sep)
        lic_files = find_license_files(mod_dir)
        if lic_files:
            for lic in lic_files:
                raw = lic.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
                content = "\n".join(line.rstrip() for line in raw.split("\n")).rstrip()
                lines.append(f"--- {lic.name} ---")
                lines.append(content)
                lines.append("")
        else:
            rel, header = extract_source_header(mod_dir)
            lines.append(f"--- Source header ({rel}) ---")
            lines.append(header)
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify that committed license files match current Go module dependencies.",
    )
    parser.add_argument(
        "--target",
        choices=sorted(TARGETS.keys()),
        action="append",
        help="Limit generation/check to specific target(s). Default: all targets.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str]) -> int:
    args = parse_args(argv)
    module_root = Path(__file__).resolve().parent.parent
    selected = args.target or list(TARGETS.keys())
    stale: List[str] = []

    for name in selected:
        cfg = TARGETS[name]
        out_path = module_root / str(cfg["output"])
        packages = list(cfg["packages"])  # type: ignore[arg-type]
        goos_list = list(cfg["goos_list"])  # type: ignore[arg-type]
        modules = list_modules(module_root, packages, goos_list)
        rendered = render_notice(str(cfg["title"]), str(cfg["summary"]), modules)

        if args.check:
            current = out_path.read_text(encoding="utf-8") if out_path.exists() else ""
            if current != rendered:
                stale.append(str(cfg["output"]))
            else:
                print(f"OK: {cfg['output']} ({len(modules)} modules)")
        else:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(rendered, encoding="utf-8")
            print(f"Wrote {cfg['output']} ({len(modules)} modules)")

    if stale:
        print("Stale or missing third-party license files:", ", ".join(stale), file=sys.stderr)
        print("Run: python3 scripts/gen_third_party_licenses.py", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
