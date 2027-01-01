#!/usr/bin/env python3
"""Build the board-tested L100 chaser with an isolated experimental chipdb."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from agamemnon.cli import CHIPDB
from agamemnon.engine.bitgen import verify_research_knowledge_manifest


EXAMPLE = Path(__file__).resolve().parent
ROUTES = EXAMPLE / "l100_demo_routes.patch"
ROUTE_TABLES = {
    "io_pads.csv",
    "iomux_term_vendor.csv",
    "pad_output_qualified_L48.csv",
    "padfeed_L48_top.csv",
    "iomux_hop_vendor.csv",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-o", "--output", type=Path,
                        default=Path("build/l100-demo-chaser.bin"))
    args = parser.parse_args()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)

    base = Path(CHIPDB)
    verify_research_knowledge_manifest(base)
    with TemporaryDirectory(prefix="agamemnon-l100-chaser-") as work:
        chipdb = Path(work) / "chipdb"
        shutil.copytree(base, chipdb)
        subprocess.run(["patch", "-s", "-F", "0", "-p1", "-i", str(ROUTES)],
                       cwd=chipdb, check=True)

        inventory = chipdb / "research_knowledge_manifest.json"
        manifest = json.loads(inventory.read_text(encoding="utf-8"))
        for entry in manifest["datasets"]:
            name = Path(entry["path"]).name
            if name in ROUTE_TABLES:
                data = (chipdb / name).read_bytes()
                entry.update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
        inventory.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        verify_research_knowledge_manifest(chipdb)

        env = dict(os.environ, AGAMEMNON_DATA=str(chipdb),
                   AGAMEMNON_DEVDB=str(Path(work) / "devdb"))
        subprocess.run([
            sys.executable, "-m", "agamemnon.cli", "build",
            str(EXAMPLE / "led_chaser.v"), "--uarch", "--device", "AGRV2KL100",
            "--freq", "10", "--pcf", str(EXAMPLE / "led_chaser_L100.pcf"),
            "--research-unsafe", "--require-clean-selectors", "--no-native-clock-enable",
            "--write-routed", str(output.with_suffix(".routed.json")), "-o", str(output),
        ], env=env, check=True)


if __name__ == "__main__":
    main()
