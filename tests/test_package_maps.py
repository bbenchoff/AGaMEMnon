import csv
import json
import os
import subprocess
import sys
from pathlib import Path

from agamemnon.engine import device
from agamemnon.engine.features.physical_io import q32_top_io


ROOT = Path(__file__).resolve().parents[1]
CHIPDB = ROOT / "agamemnon" / "chipdb"


def _rows(filename):
    with (CHIPDB / filename).open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def test_all_package_maps_match_manifest_and_perimeter():
    manifest = json.loads((CHIPDB / "bondmaps.json").read_text(encoding="utf-8"))
    assert manifest["schema"] == 1
    expected = {
        "AGRV2KL100": ("bondmap_L100.csv", 78, "recovered-unqualified"),
        "AGRV2KL64": ("bondmap_L64.csv", 49, "recovered-unqualified"),
        "AGRV2KL48": ("bondmap_L48.csv", 34, "silicon-qualified"),
        "AGRV2KQ32": ("bondmap_Q32.csv", 26, "recovered-unqualified"),
    }
    for name, (filename, count, qualification) in expected.items():
        entry = manifest["devices"][name]
        assert (entry["file"], entry["physical_pin_count"], entry["qualification"]) == (
            filename, count, qualification
        )
        rows = _rows(filename)
        assert len(rows) == count
        assert len({row["pin"] for row in rows}) == count
        assert len({(row["x"], row["y"], row["z"]) for row in rows}) == count
        for row in rows:
            x, y = int(row["x"]), int(row["y"])
            assert x in (0, 22) or y in (0, 13)
            assert row["pin"] in device.get_device(name).user_pins


def test_device_exposes_qualified_and_recovered_maps():
    for name in device.PACKAGES:
        target = device.get_device(name)
        assert target.bond_map
        assert target.bond_map_qualified is (name == "AGRV2KL48")
        for pin, pad in target.bond_map.items():
            assert target.pin_to_pad(pin) == pad
    # gen_vlog calls this a legal L100 user pin, while alta-agr marks its pad NC_73.
    l100 = device.get_device("AGRV2KL100")
    assert "PIN_73" in l100.user_pins
    assert l100.pin_to_pad("PIN_73") is None


def test_qualified_l48_reference_coordinates_are_unchanged():
    l48 = device.get_device("AGRV2KL48")
    assert l48.pin_to_pad("PIN_2") == (22, 2, 3, "RIGHT")
    assert l48.pin_to_pad("PIN_10") == (20, 13, 1, "TOP")
    assert l48.pin_to_pad("PIN_25") == (0, 4, 0, "LEFT")
    assert l48.pin_to_pad("PIN_46") == (19, 0, 3, "BOTTOM")

def test_q32_top_io_uses_physical_sites_instead_of_l48_pin_numbers():
    q32 = device.get_device("AGRV2KQ32")
    inputs, outputs = q32_top_io(CHIPDB, q32)
    assert inputs[q32.pin_to_pad("PIN_7")[:3]] == 2
    assert inputs[q32.pin_to_pad("PIN_12")[:3]] == 2
    assert inputs[q32.pin_to_pad("PIN_13")[:3]] == 1
    assert q32.pin_to_pad("PIN_10")[:3] not in inputs
    assert q32.pin_to_pad("PIN_13")[:3] in outputs
    assert q32.pin_to_pad("PIN_21")[:3] not in outputs


def test_q32_pcf_binding_rejects_unsupported_output_before_routing(tmp_path):
    design = tmp_path / "design.json"
    design.write_text(json.dumps({"modules": {"top": {"cells": {
        "top.a": {"type": "GENERIC_IOB", "port_directions": {"O": "output"}},
        "top.o": {"type": "GENERIC_IOB", "port_directions": {"I": "input"}},
    }}}}))
    binder = [
        sys.executable, str(ROOT / "agamemnon/engine/pcf_bind_json.py"), str(design),
    ]
    env = dict(os.environ, AGAMEMNON_DEVICE="AGRV2KQ32")

    def bind(pins):
        return subprocess.run(
            binder + [json.dumps(pins), str(CHIPDB)],
            env=env, capture_output=True, text=True,
        )

    result = bind({"a": "PIN_7", "o": "PIN_13"})
    assert result.returncode == 0, result.stderr
    cells = json.loads(design.read_text())["modules"]["top"]["cells"]
    assert cells["top.a"]["attributes"]["NEXTPNR_BEL"] == "X20Y13_IPAD1"
    assert cells["top.o"]["attributes"]["NEXTPNR_BEL"] == "X19Y13_OPAD0"

    result = bind({"a": "PIN_7", "o": "PIN_21"})
    assert result.returncode != 0
    assert "PIN_21 has no Q32 OPAD bitstream encoding" in result.stderr


    result = bind({"o": "PIN_13"})
    assert result.returncode != 0
    assert "Q32 requires a package pin for every I/O: top.a" in result.stderr
