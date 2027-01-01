"""Verify the routed AND example and the two emitted image formats."""

import json
from pathlib import Path

from agamemnon.cli import _read_fabric_image
from agamemnon.engine.agasc import CRC_OFFSET, crc32_bzip2
from agamemnon.engine.verify_netlist import sim_routed


image = Path(".tmp/and2_Q32.bin")
header, raw, _ = _read_fabric_image(image)
compressed_header, compressed_raw, _ = _read_fabric_image(str(image) + ".comp")
if (compressed_header, compressed_raw) != (header, raw):
    raise SystemExit("Compressed Q32 image decodes to different bytes")
if header.hex() != "402000010000ffff":
    raise SystemExit("Unexpected AGRV2K image header")
if int.from_bytes(raw[CRC_OFFSET:], "big") != crc32_bzip2(header + raw[:CRC_OFFSET]):
    raise SystemExit("Invalid Q32 image CRC")

routed = json.loads(Path(".tmp/and2_Q32_routed.json").read_text(encoding="utf-8"))
top = routed["modules"]["top"]
nets = {bit: name for name, net in top["netnames"].items() for bit in net["bits"]}
a = nets[top["cells"]["$iopadmap$top.a"]["connections"]["O"][0]]
b = nets[top["cells"]["$iopadmap$top.b"]["connections"]["O"][0]]
o = nets[top["cells"]["$iopadmap$top.o"]["connections"]["I"][0]]
truth_table = []
sim_routed(
    None, document=routed, cycles=4,
    pad_stimulus={a: lambda cycle: cycle >> 1, b: lambda cycle: cycle & 1},
    probe=lambda cycle, value: truth_table.append(value(o)),
)
if truth_table != [0, 0, 0, 1]:
    raise SystemExit("Unexpected routed AND truth table: %r" % truth_table)
print("PASS: raw/compressed image equality, AGRV2K header and CRC, routed AND truth table")
