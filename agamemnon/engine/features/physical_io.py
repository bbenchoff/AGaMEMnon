"""Physical package-I/O selector loading, preparation, and emission."""

from __future__ import annotations

import collections
import csv
import os
from pathlib import Path
import re
from dataclasses import dataclass, field

from agamemnon.engine.device import get_device

from .mcu_ahb import exact_wire
from .protocol import BitstreamContext, EmissionPhase, FeatureDescriptor, WritableRegion


BITSTREAM_FILES = (
    "pips_io.csv",
    "physical_iob_L48.csv",
    "physical_oepad_L48.csv",
    "physical_i2c1_oe_L48.csv",
    "physical_uart1_oe_L48.csv",
    "physical_uart2_oe_L48.csv",
    "physical_iob_edges_L48.csv",
    "iomux_hop_vendor.csv",
    "padfeed_L48_top.csv",
    "padfeed_L48_left.csv",
    "pad_input_L48.csv",
    # Reference measurement, not a writable region: the fifteen af.exe slot-set
    # oracles on IOTILE (19,13) against a no-pad control from the same flow.
    # io_emit.index_config() reproduces every row exactly, which is what turns
    # the pad CFG_IOMUX config from a six-of-fifteen lookup table into a rule.
    "pad_iomux_slotset_L48.csv",
    # Twelve measured source-dependent pad-feed hop codewords at the (18,13)
    # config tile, decoded from the slot-set oracles. Research data: only the
    # PIN_16/PIN_18 compositions are in the release-qualified graph.
    "pad_feed_hop_codewords_L48.csv",
    # Measured per-pad electrical config bits (CFG_PULL_UP / CFG_OPEN_DRAIN).
    # These sit in the regenerated preamble region, so they are applied in the
    # preamble phase, after preamble.apply() rewrites [0:164].
    "io_pad_electrical_L48.csv",
)

# Complete vendor-routed four-link L48 corridors: the four independent
# left-edge dynamic-OE trunks and the paired link-input reduction corridors.
# The rows are consumed three ways: the architecture graph gains the exact
# OE hops, the C++ packer locks every hop before general placement, and the
# exact route mapper emits each configurable hop's selector codeword.
CORRIDOR_FILES = (
    "pad_oe_L48_left_corridors.csv",
    "pad_input_L48_left_corridors.csv",
)

ARCHITECTURE_FILES = (
    # The qualified pad-output compositions. One silicon-proven approach,
    # source, pad-tile RMUX and IOMUX terminal per listed pad; the architecture
    # admits only these for the pads named, and pads absent from the table are
    # unaffected. It shapes the graph, so it is an architecture input, not a
    # bitstream table.
    "pad_output_qualified_L48.csv",
    "io_pads.csv",
    "io_pads_AGRV2KL48.csv",
    "pad_input_route_L48.csv",
    "padout_L48_left_corridors.csv",
    # Typed ownership/legality authority for the four already-qualified
    # left-output corridors.  It shapes nextpnr resource use but owns no new
    # bitstream selector field.
    "special_routes_l48_left_output.csv",
    "iomux_term_vendor.csv",
)

PACKAGE_FILES = (
    "bondmap_L100.csv",
    "bondmap_L48.csv",
    "bondmap_L64.csv",
    "bondmap_Q32.csv",
)


def _top_input_muxes(chipdb_root, device):
    """Resolve the retained top-edge input presentation to physical pads."""
    table = chipdb_root / "pad_input_L48.csv"
    inputs = {}
    with table.open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            pad = device.pin_to_pad(row["verified_pin"])
            if pad and pad[3] == "TOP":
                inputs[pad[:3]] = int(row["inputmux"])
    return inputs


def q32_top_io(chipdb_root, device):
    """Return the Q32 input and output sites with existing fabric encodings."""
    bonded = {pad[:3] for pad in device.bond_map.values() if pad[3] == "TOP"}
    reference = get_device("AGRV2KL48")
    inputs = {site: mux for site, mux in _top_input_muxes(chipdb_root, reference).items()
              if site in bonded}
    with (chipdb_root / "pad_output_qualified_L48.csv").open(
        newline="", encoding="utf-8"
    ) as stream:
        outputs = {(int(row["pad_x"]), int(row["pad_y"]), int(row["z"]))
                   for row in csv.DictReader(stream)}
    return inputs, outputs & bonded


def _qualified_generic_io_bels(chipdb_root):
    """Reproduce the architecture's paired generic-I/O BEL identities."""

    path = Path(chipdb_root) / "rrg_edges_full.csv"
    if not path.is_file():
        raise SystemExit(
            "physical_io: required generic-I/O graph is missing: %s" % path
        )
    inputs = set()
    outputs = set()
    with path.open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            try:
                if row["src_res"].startswith("InputMUX"):
                    inputs.add(((row["src_x"], row["src_y"]), row["src_res"]))
                if row["dst_res"].startswith("IOMUX"):
                    outputs.add(((row["dst_x"], row["dst_y"]), row["dst_res"]))
            except (KeyError, TypeError):
                raise SystemExit(
                    "physical_io: malformed generic-I/O graph row in %s" % path
                )
    ordered_inputs = sorted(inputs)
    ordered_outputs = sorted(outputs)
    return frozenset(
        "X%sY%s_IO%d" % (ordered_inputs[z][0][0], ordered_inputs[z][0][1], z)
        for z in range(min(len(ordered_inputs), len(ordered_outputs)))
    )


def qualified_output_endpoint_bels(chipdb_root):
    """Return fixed, physically qualified BEL names that accept pad data.

    The native-endpoint protocol reuses ``physical_io``'s normalized physical
    tables and exact generic-I/O pairing instead of duplicating that identity
    logic in the core-emission feature.
    """

    root = Path(chipdb_root)
    specs = (
        ("pad_output_qualified_L48.csv", "OPAD"),
        ("physical_iob_L48.csv", "IOB"),
        ("physical_oepad_L48.csv", "OEPAD"),
    )
    bels = set(_qualified_generic_io_bels(root))
    for filename, kind in specs:
        path = root / filename
        if not path.is_file():
            raise SystemExit(
                "physical_io: required qualified-output table is missing: %s" % path
            )
        with path.open(newline="", encoding="utf-8") as stream:
            for row in csv.DictReader(stream):
                try:
                    x = row["x"] if "x" in row else row["pad_x"]
                    y = row["y"] if "y" in row else row["pad_y"]
                    bels.add("X%sY%s_%s%s" % (x, y, kind, row["z"]))
                except (KeyError, TypeError):
                    raise SystemExit(
                        "physical_io: malformed qualified-output row in %s" % path
                    )
    return frozenset(bels)


def qualified_input_endpoint_bels(chipdb_root):
    """Return fixed generic, bidirectional and characterized physical inputs."""

    root = Path(chipdb_root)
    bels = set(_qualified_generic_io_bels(root))
    path = root / "physical_iob_L48.csv"
    if not path.is_file():
        raise SystemExit(
            "physical_io: required qualified-input table is missing: %s" % path
        )
    with path.open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            try:
                bels.add("X%sY%s_IOB%s" % (row["x"], row["y"], row["z"]))
            except (KeyError, TypeError):
                raise SystemExit(
                    "physical_io: malformed qualified-input row in %s" % path
                )
    # Native physical-input identities use IPAD, not the legacy paired IO or
    # bidirectional IOB names. Join only characterized input rows to the L48
    # bond map; do not admit every default top-edge pad exposed by the graph.
    for filename in ("bondmap_L48.csv", "pad_input_L48.csv"):
        if not (root / filename).is_file():
            raise SystemExit("physical_io: required characterized-input table is missing: %s" % filename)
    with (root / "bondmap_L48.csv").open(newline="", encoding="utf-8") as stream:
        bonds = {}
        for row in csv.DictReader(stream):
            pin = row.get("pin")
            if not pin:
                raise SystemExit("physical_io: malformed L48 bond pin")
            if pin in bonds:
                raise SystemExit("physical_io: duplicate L48 bond pin %s" % pin)
            bonds[pin] = row
    with (root / "pad_input_L48.csv").open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            pin = row.get("verified_pin")
            if not pin:
                raise SystemExit("physical_io: malformed characterized input pin")
            if pin == "PIN_HSE":
                continue  # oscillator input, not a package GENERIC_IOB
            bond = bonds.get(pin)
            try:
                x, y = int(row["pad_x"]), int(row["pad_y"])
                if bond is None:
                    raise ValueError("missing bond")
                z = int(bond["z"])
                valid = ((x, y) == (int(bond["x"]), int(bond["y"])) and
                         0 <= z < 4 and
                         ((bond["edge"] == "TOP" and y == 13) or
                          (bond["edge"] == "LEFT" and (x, y) == (0, 4))))
                if not valid:
                    raise ValueError("bond disagreement")
            except (KeyError, TypeError, ValueError):
                raise SystemExit("physical_io: characterized input disagrees with L48 bond map: %s" % pin)
            bels.add("X%dY%d_IPAD%d" % (x, y, z))
    return frozenset(bels)


@dataclass
class PhysicalIoState:
    sets: list = field(default_factory=list)
    clears: list = field(default_factory=list)
    pips: set = field(default_factory=set)
    physical_oe_pip: dict = field(default_factory=dict)
    # Additional pad-mode cells required by an exact dynamic-OE terminal.
    # These are keyed by the physical OE edge, so ordinary static outputs and
    # every other pad remain byte-identical.
    physical_oe_companion: dict = field(default_factory=dict)
    physical_fixed_pip: set = field(default_factory=set)
    iomux_hop: dict = field(default_factory=dict)
    padfeed_exact: dict = field(default_factory=dict)
    # padfeed_exact keys whose codeword is EMPTY and for which no other table
    # owns the hop.  Resolving a route through one of these emits nothing at
    # all while still counting the edge mapped -- see _mark_unowned_padfeeds.
    padfeed_unowned: set = field(default_factory=set)
    padfeed_slots: dict = field(default_factory=dict)
    left_pad_companion: dict = field(default_factory=dict)
    pad_input_edge: dict = field(default_factory=dict)
    io_pad_hops: set = field(default_factory=set)
    io_cells: dict = field(default_factory=dict)
    pad_input_used: set = field(default_factory=set)
    electrical_used: list = field(default_factory=list)


def parse_wire(wire):
    match = re.match(r"X(\d+)Y(\d+)_([A-Za-z]+)(\d+)", wire)
    if not match:
        return None
    return (
        int(match.group(1)), int(match.group(2)),
        match.group(3), int(match.group(4)),
    )


def _resource(resource):
    match = re.fullmatch(r"([A-Za-z]+)(\d+)", resource)
    return match.group(1), int(match.group(2))


def _cells(text):
    return [
        (int(part.split(":")[0]), int(part.split(":")[1]))
        for part in (text or "").split(";") if part
    ]


def _selector_cells(text, x, y, cells, what):
    """Resolve ``CFG_NAME:selection;...`` to physical cells, fail closed."""
    resolved = []
    for part in (text or "").split(";"):
        if not part:
            continue
        cfg, selection_text = part.split(":", 1)
        selection = int(selection_text)
        bit = cells.get((x, y, cfg), {}).get(selection)
        if bit is None:
            raise SystemExit(
                "%s names missing %s sel %d cell at (%d,%d)"
                % (what, cfg, selection, x, y)
            )
        resolved.append(bit)
    return resolved


class PhysicalIoFeature:
    descriptor = FeatureDescriptor(
        feature_id="physical_io",
        options=(
            "AGAMEMNON_PHYSICAL_IO",
            "AGAMEMNON_LEDPADS",
            "AGAMEMNON_PADFEED_TOP",
            "AGAMEMNON_HARDEN_PADFEED",
            "AGAMEMNON_LEFT_PAD_OUT",
        ),
        chipdb_files=BITSTREAM_FILES + ARCHITECTURE_FILES + PACKAGE_FILES +
        CORRIDOR_FILES,
        writable_regions=(
            WritableRegion("cell_map", "pips_io.csv", "byte", "mask"),
            WritableRegion(
                "encoded_sparse_table", "padfeed_L48_top.csv",
                "codeword_bytes", "codeword_masks",
            ),
            WritableRegion(
                "encoded_sparse_table", "padfeed_L48_left.csv",
                "codeword_bytes", "codeword_masks",
            ),
            WritableRegion(
                "encoded_sparse_table", "pad_input_L48.csv",
                "enable_byte", "enable_mask",
            ),
            WritableRegion(
                "measured_bit_table", "io_pad_electrical_L48.csv",
                "raw_byte", "bit",
            ),
        ) + tuple(
            WritableRegion("selector_table", filename)
            for filename in CORRIDOR_FILES
        ),
        phase=EmissionPhase.IO,
        evidence=(
            "qualification/io_evidence.jsonl",
            "qualification/left_edge_output_evidence.jsonl",
            "qualification/bidir_left_quad_evidence.jsonl",
        ),
        maturity="release",
        evidence_tier="individually_qualified",
        architecture=(
            "Construct generic and package-aware pad BELs plus qualified "
            "perimeter corridors."
        ),
        bitstream=(
            "Emit qualified left/top ring-pad IOMUX selectors, dynamic-OE "
            "selectors, pad-feed codewords, and perimeter-input enables."
        ),
    )

    def add_architecture(self, context):
        ctx, Loc, device = context.ctx, context.loc, context.device
        root, shared = context.chipdb_root, context.shared
        wire_name, wires = shared["wire_name"], shared["wires"]

        input_connections = {}
        output_connections = {}
        with (root / "rrg_edges_full.csv").open(
            newline="", encoding="utf-8"
        ) as stream:
            for row in csv.DictReader(stream):
                if row["src_res"].startswith("InputMUX"):
                    input_connections.setdefault(
                        (row["src_x"], row["src_y"]), set()
                    ).add(row["src_res"])
                if row["dst_res"].startswith("IOMUX"):
                    output_connections.setdefault(
                        (row["dst_x"], row["dst_y"]), set()
                    ).add(row["dst_res"])
        inputs = sorted(
            (coordinates, resource)
            for coordinates, resources in input_connections.items()
            for resource in resources
        )
        outputs = sorted(
            (coordinates, resource)
            for coordinates, resources in output_connections.items()
            for resource in resources
        )

        generic_count = 0
        for z in range(min(len(inputs), len(outputs))):
            (input_x, input_y), input_resource = inputs[z]
            (output_x, output_y), output_resource = outputs[z]
            bel = "X%sY%s_IO%d" % (input_x, input_y, z)
            ctx.addBel(
                name=bel, type="GENERIC_IOB",
                loc=Loc(int(input_x), int(input_y), z), gb=False, hidden=False,
            )
            ctx.addBelOutput(
                bel=bel, name="O",
                wire=wire_name(input_x, input_y, input_resource),
            )
            ctx.addBelInput(
                bel=bel, name="I",
                wire=wire_name(output_x, output_y, output_resource),
            )
            generic_count += 1
        print("AGRV2K arch: added %d fully-capable GENERIC_IOB bels "
              "(%d in-conn, %d out-conn)" %
              (generic_count, len(inputs), len(outputs)))

        q32_pads = None
        if device.name == "AGRV2KQ32" and (
            os.environ.get("AGAMEMNON_PHYSICAL_IO") or os.environ.get("AGAMEMNON_LEDPADS")
        ):
            q32_pads = q32_top_io(root, device)

        if os.environ.get("AGAMEMNON_PHYSICAL_IO"):
            default_top_inputmux = {0: 1, 1: 2, 2: 4, 3: 7}
            if q32_pads is not None:
                # L48 pin labels identify source records. Q32 inherits candidate
                # encodings only where its bond lands on the same physical pad.
                inputs_by_pad, _ = q32_pads
            else:
                verified_inputmux = _top_input_muxes(root, device)
                inputs_by_pad = {
                    (x, y, z): verified_inputmux.get((x, y, z), default_top_inputmux[z])
                    for _, (x, y, z, edge) in sorted(device.bond_map.items())
                    if edge == "TOP" and z in default_top_inputmux
                }
            input_count = 0
            for (x, y, z), inputmux in inputs_by_pad.items():
                wire = wire_name(x, y, "InputMUX%02d" % inputmux)
                if wire not in wires:
                    continue
                bel = "X%dY%d_IPAD%d" % (x, y, z)
                ctx.addBel(
                    name=bel, type="GENERIC_IOB",
                    loc=Loc(x, y, 200 + z), gb=False, hidden=False,
                )
                ctx.addBelOutput(bel=bel, name="O", wire=wire)
                input_count += 1
            print("AGRV2K arch: added %d physical top-row INPUT pad bels" %
                  input_count)

            # The four L48 left-edge link inputs have an exact, vendor-routed
            # two-hop corridor table, but the Python architecture historically
            # exposed IPAD bels only for the top row.  The uarch could consume
            # these links while an ordinary PCF build failed immediately on
            # X0Y4_IPADz not existing.  The first row of each corridor is the
            # fixed pad InputMUX -> fabric-boundary RMUX hop; expose that
            # InputMUX as the package pad's output wire.  The second row is
            # added by routing.py and its selector is emitted by the exact
            # corridor resolver.
            left_input_count = 0
            left_input_path = root / "pad_input_L48_left_corridors.csv"
            if device.name == "AGRV2KL48" and not left_input_path.exists():
                raise ValueError(
                    "physical_io requires chipdb/"
                    "pad_input_L48_left_corridors.csv for AGRV2KL48"
                )
            if device.name == "AGRV2KL48":
                with left_input_path.open(newline="", encoding="utf-8") as stream:
                    left_rows = list(csv.DictReader(stream))
                by_link = collections.defaultdict(list)
                for row in left_rows:
                    try:
                        link = int(row["link"])
                    except (KeyError, TypeError, ValueError):
                        raise SystemExit("bad left-edge input corridor link: %r" % row)
                    by_link[link].append(row)
                if set(by_link) != set(range(4)):
                    raise SystemExit(
                        "left-edge input corridors must describe exactly links 0..3"
                    )
                for link in range(4):
                    fixed = [row for row in by_link[link] if not row.get("cell_table")]
                    configurable = [row for row in by_link[link] if row.get("cell_table")]
                    if len(fixed) != 1 or len(configurable) != 1:
                        raise SystemExit(
                            "left-edge input link %d needs one fixed and one configurable row"
                            % link
                        )
                    row, config = fixed[0], configurable[0]
                    identity = (row["pin"], row["target_bel"], row["target_pin"])
                    if identity != (config["pin"], config["target_bel"],
                                    config["target_pin"]):
                        raise SystemExit(
                            "left-edge input link %d rows disagree on pin/target identity"
                            % link
                        )
                    pad = device.pin_to_pad(row["pin"])
                    source = parse_wire(row["src_wire"])
                    boundary = parse_wire(row["dst_wire"])
                    config_source = parse_wire(config["src_wire"])
                    config_destination = parse_wire(config["dst_wire"])
                    target = re.fullmatch(
                        r"X(\d+)Y(\d+)_SLICE(\d+)", row["target_bel"]
                    )
                    try:
                        target_pin = int(row["target_pin"])
                    except (TypeError, ValueError):
                        target_pin = -1
                    if (pad is None or source is None or boundary is None
                            or config_source is None or config_destination is None
                            or target is None):
                        raise SystemExit(
                            "bad left-edge input corridor identity for %s" % row["pin"]
                        )
                    x, y, z, edge = pad
                    target_x, target_y, target_z = (int(value) for value in target.groups())
                    if (edge != "LEFT" or z != link or (x, y) != (0, 4)
                            or source != (0, 4, "InputMUX", 2 * link)
                            or boundary != config_source
                            or config_destination != (
                                target_x, target_y, "IMUX", 4 * target_z + target_pin)
                            or (target_x, target_y) != (1, 4)
                            or target_pin not in range(4)):
                        raise SystemExit(
                            "left-edge input corridor for %s disagrees with the L48 bond map"
                            % row["pin"]
                        )
                    wire = row["src_wire"]
                    if wire not in wires:
                        raise SystemExit(
                            "left-edge input corridor source wire %s is absent" % wire
                        )
                    bel = "X%dY%d_IPAD%d" % (x, y, z)
                    ctx.addBel(
                        name=bel, type="GENERIC_IOB",
                        loc=Loc(x, y, 200 + z), gb=False, hidden=False,
                    )
                    ctx.addBelOutput(bel=bel, name="O", wire=wire)
                    left_input_count += 1
            print("AGRV2K arch: added %d physical L48 left-edge INPUT pad bels" %
                  left_input_count)

            bidirectional_count = 0
            table = root / "physical_iob_L48.csv"
            if device.name == "AGRV2KL48" and not table.exists():
                raise ValueError(
                    "physical_io requires chipdb/physical_iob_L48.csv for AGRV2KL48"
                )
            if device.name == "AGRV2KL48":
                with table.open(newline="", encoding="utf-8") as stream:
                    for row in csv.DictReader(stream):
                        x, y, z = int(row["x"]), int(row["y"]), int(row["z"])
                        output_wire = wire_name(
                            x, y, "InputMUX%02d" % int(row["inputmux"])
                        )
                        input_wire = wire_name(
                            x, y, "IOMUX%02d" % int(row["data_iomux"])
                        )
                        enable_wire = wire_name(
                            x, y, "IOMUX%02d" % int(row["oe_iomux"])
                        )
                        if not all(
                            wire in wires
                            for wire in (output_wire, input_wire, enable_wire)
                        ):
                            continue
                        bel = "X%dY%d_IOB%d" % (x, y, z)
                        ctx.addBel(
                            name=bel, type="GENERIC_IOB",
                            loc=Loc(x, y, 300 + z), gb=False, hidden=False,
                        )
                        ctx.addBelOutput(bel=bel, name="O", wire=output_wire)
                        ctx.addBelInput(bel=bel, name="I", wire=input_wire)
                        ctx.addBelInput(bel=bel, name="EN", wire=enable_wire)
                        bidirectional_count += 1
            print("AGRV2K arch: added %d characterized physical L48 BIDIR pad bels" %
                  bidirectional_count)

            dynamic_output_count = 0
            table = root / "physical_oepad_L48.csv"
            if device.name == "AGRV2KL48" and not table.exists():
                raise ValueError(
                    "physical_io requires chipdb/physical_oepad_L48.csv for AGRV2KL48"
                )
            if device.name == "AGRV2KL48":
                with table.open(newline="", encoding="utf-8") as stream:
                    for row in csv.DictReader(stream):
                        x, y, z = int(row["x"]), int(row["y"]), int(row["z"])
                        input_wire = wire_name(
                            x, y, "IOMUX%02d" % int(row["data_iomux"])
                        )
                        enable_wire = wire_name(
                            x, y, "IOMUX%02d" % int(row["oe_iomux"])
                        )
                        if not all(wire in wires for wire in (input_wire, enable_wire)):
                            continue
                        bel = "X%dY%d_OEPAD%d" % (x, y, z)
                        ctx.addBel(
                            name=bel, type="GENERIC_IOB",
                            loc=Loc(x, y, 400 + z), gb=False, hidden=False,
                        )
                        ctx.addBelInput(bel=bel, name="I", wire=input_wire)
                        ctx.addBelInput(bel=bel, name="EN", wire=enable_wire)
                        dynamic_output_count += 1
            print("AGRV2K arch: added %d characterized physical L48 dynamic-output pad bels" %
                  dynamic_output_count)

        if os.environ.get("AGAMEMNON_LEDPADS"):
            pad_count = 0
            q32_outputs = q32_pads[1] if q32_pads is not None else None
            with (root / "io_pads.csv").open(
                newline="", encoding="utf-8"
            ) as stream:
                for row in csv.DictReader(stream):
                    x, y, z = row["x"], row["y"], int(row["iomux"])
                    if q32_outputs is not None and (int(x), int(y), z) not in q32_outputs:
                        continue
                    wire = wire_name(x, y, "IOMUX%02d" % z)
                    if wire not in wires:
                        continue
                    bel = "X%sY%s_OPAD%d" % (x, y, z)
                    ctx.addBel(
                        name=bel, type="GENERIC_IOB",
                        loc=Loc(int(x), int(y), 100 + z),
                        gb=False, hidden=False,
                    )
                    ctx.addBelInput(bel=bel, name="I", wire=wire)
                    pad_count += 1
            print("AGRV2K arch: added %d ring-pad OUTPUT bels "
                  "(IOMUX pad wires) + CLKIN" % pad_count)

        # The typed HSE/PLL source exists independently of package outputs.
        # Without a PCF, ordinary clock inputs must still use this canonical
        # source rather than an untyped generic IO alias on the same wire.
        if inputs:
            (clock_x, clock_y), clock_resource = inputs[0]
            ctx.addBel(
                name="CLKIN", type="GENERIC_IOB", loc=Loc(1, 4, 220),
                gb=False, hidden=False,
            )
            ctx.addBelOutput(
                bel="CLKIN", name="O",
                wire=wire_name(clock_x, clock_y, clock_resource),
            )

        shared["io_input_connections"] = input_connections
        shared["io_output_connections"] = output_connections
        shared["io_inputs"] = inputs
        shared["io_outputs"] = outputs
        return generic_count

    def load_exact_pip_fields(self, chipdb_root):
        """Load the exact four-link corridor codewords, keyed like MCU pips.

        Rows without a ``cell_table`` are fixed or independently encoded hops
        retained only for routing continuity; they contribute no selector
        codeword here.
        """
        fields = {}
        for filename in CORRIDOR_FILES:
            path = chipdb_root / filename
            if not path.exists():
                raise ValueError(
                    "physical_io node pinout requires chipdb/%s" % filename
                )
            with path.open(newline="", encoding="utf-8") as stream:
                for row in csv.DictReader(stream):
                    if not row.get("cell_table"):
                        continue
                    key = exact_wire(row["src_wire"]) + exact_wire(row["dst_wire"])
                    value = (
                        row["cell_table"],
                        row["cfg_group"],
                        tuple(
                            int(item) for item in row["clear_selectors"].split(";")
                            if item
                        ),
                        tuple(
                            int(item) for item in row["set_selectors"].split(";")
                            if item
                        ),
                    )
                    if key in fields and fields[key] != value:
                        raise SystemExit(
                            "conflicting exact package-I/O corridor codeword for %s"
                            % (key,)
                        )
                    fields[key] = value
        return fields

    def uses_node_pinout(self, module):
        """True when a routed design needs the exact left-edge corridor tables.

        The four-link node build instantiates a combined ``GENERIC_IOB`` whose
        output-enable (``EN``) is fabric-driven.  Its left-edge OE and link-
        input corridors are emitted through the exact hard-boundary set, which
        is keyed by wire-pair, so an ordinary design that merely routes through
        one of those wires would otherwise pick up the corridor selectors.  The
        shipped SERV images and ordinary top-row pads do not need these fields.
        A plain left-edge input does, so its routed ``X0Y4_IPADz`` BEL also
        selects this exact corridor set without widening unrelated builds.
        """
        for cell in module.get("cells", {}).values():
            if cell.get("type") != "GENERIC_IOB":
                continue
            if cell.get("connections", {}).get("EN"):
                return True
            # A plain left-edge input uses the same exact input corridor as the
            # bidirectional link node.  NEXTPNR_BEL is stable in routed JSON and
            # distinguishes it from ordinary top-row inputs, whose routes must
            # not pick up these supplementary selectors.
            bel = cell.get("attributes", {}).get("NEXTPNR_BEL", "")
            if re.fullmatch(r"X0Y4_IPAD[0-3]", bel):
                return True
        return False

    @staticmethod
    def _mark_unowned_padfeeds(state):
        """Which empty pad-feed rows have no other table to encode their hop.

        ``padfeed_L48_*.csv`` does double duty. Every row names the vendor's
        feeder for a pad slot, which routing.py's ``_PHYS_PAD_TERM`` uses to
        restrict the graph; only SOME rows also carry a harvested codeword. The
        rows without one still land in ``padfeed_exact`` (with an empty value),
        and routing.py short-circuits on the key being PRESENT: it emits the
        empty codeword, counts the edge MAPPED -- so the unmapped gate cannot
        see it -- and skips the general selector path.

        For a pad whose hop is owned elsewhere that is correct and deliberate:
        the left-edge rows are encoded by ``companion_cfg``, and several
        top-edge slots by a ``iomux_hop_vendor.csv`` record. Suppressing the
        general predictor there keeps the exact vendor mechanism in charge.

        For the rest there is no owner at all, and the result is the exact
        failure this table exists to prevent: the pad-feed hop's selector bits
        are never written, the image config-accepts (FCB 0x000f0002), and the
        pin is static. Record those keys so the resolver can refuse instead.
        """
        owned_slots = {
            key[:4] for key, (sets, _clears) in state.iomux_hop.items() if sets
        }
        # A characterized dynamic-OE terminal is also an owner.  Some exact
        # vendor pad-feed hops have an all-zero selector codeword; treating
        # those rows as unowned makes a fully specified OEPAD corridor fail
        # closed even though the physical terminal table owns the edge.
        owned_slots.update(
            (key[4], key[5], key[7], key[3])
            for key in state.physical_oe_pip
        )
        for key, slots in state.padfeed_slots.items():
            if state.padfeed_exact.get(key):
                continue
            # left_pad_companion is keyed by iomux_z alone and only ever
            # populated from padfeed_L48_left.csv, so it may only vouch for the
            # (0,4) pad tile -- a top-edge z0 slot must not match it.
            if any(slot in owned_slots
                   or (slot[:2] == (0, 4) and slot[2] in state.left_pad_companion)
                   for slot in slots):
                continue
            state.padfeed_unowned.add(key)

    def prepare(self, module, chipdb_root, selector_cells, archival_legacy,
                options=None):
        from agamemnon.engine import io_emit

        state = PhysicalIoState()
        state.io_cells = io_emit.CELLS
        self._prepare_electrical(state, chipdb_root, options)

        for filename in ("padfeed_L48_top.csv", "padfeed_L48_left.csv"):
            path = chipdb_root / filename
            if not path.exists():
                raise ValueError(
                    "physical_io requires chipdb/%s; refusing to continue "
                    "without package pad-feed metadata" % filename
                )
            with path.open(newline="", encoding="utf-8") as stream:
                for row in csv.DictReader(stream):
                    source = row["src_res"]
                    family = source.rstrip("0123456789")
                    index = int(source[len(family):])
                    bytes_ = [int(value) for value in row["codeword_bytes"].split(",") if value]
                    masks = [int(value) for value in row["codeword_masks"].split(",") if value]
                    if len(bytes_) != len(masks):
                        raise SystemExit(
                            "%s: pad-feed codeword for RMUX%s@(%s,%s) has %d byte(s) "
                            "and %d mask(s); zip() would silently truncate it to a "
                            "partial codeword"
                            % (filename, row["padfeed_rmux"], row["padtile_x"],
                               row["padtile_y"], len(bytes_), len(masks))
                        )
                    # padtile_y is part of the key. Without it the key named a
                    # COLUMN rather than a tile, and three ordinary mesh edges
                    # in rrg_edges_full.csv collide with it -- RMUX25@(19,12) ->
                    # RMUX00 at y=9, y=11 and y=12 all matched the pad-feed row
                    # for RMUX00@(19,13). Any route using one of them took this
                    # short-circuit and got the pad tile's codeword written at
                    # the wrong tile, while the selector the hop actually needed
                    # was never emitted at all: a config-accepted image with two
                    # things wrong. Every retained qualified artifact already
                    # resolves at the correct pad tile, so narrowing the key
                    # changes no emitted byte.
                    key = (
                        int(row["padtile_x"]), int(row["padtile_y"]),
                        int(row["padfeed_rmux"]),
                        int(row["src_x"]), int(row["src_y"]), family, index,
                    )
                    codeword = list(zip(bytes_, masks))
                    # The key deliberately omits iomux_z: the hop it names is
                    # pad-tile RMUX <- source, which is the same physical edge
                    # whichever pad slot consumes it. So two rows CAN share a key,
                    # and one of them can be an unharvested placeholder with empty
                    # codeword columns (the file doubles as the routing-restriction
                    # table read by routing.py's _PHYS_PAD_TERM, where a row with
                    # no codeword is still meaningful). Plain assignment made the
                    # LAST row win, so the empty (19,13) z2 placeholder erased the
                    # harvested z0 codeword for RMUX00 <- RMUX25@(19,12): the route
                    # then resolved through padfeed_exact, emitted nothing, counted
                    # itself MAPPED -- bypassing the unmapped gate -- and skipped
                    # the general selector path that would have encoded the hop.
                    # Config-accepted image, static pin.
                    state.padfeed_slots.setdefault(key, []).append((
                        int(row["padtile_x"]), int(row["padtile_y"]),
                        int(row["iomux_z"]), int(row["padfeed_rmux"]),
                    ))
                    previous = state.padfeed_exact.get(key)
                    if previous and codeword and previous != codeword:
                        raise SystemExit(
                            "%s: conflicting pad-feed codewords for the same hop "
                            "%s (pad tile x=%s, feeder RMUX%s <- %s%d@(%s,%s)): %s "
                            "vs %s" % (filename, key, row["padtile_x"],
                                       row["padfeed_rmux"], family, index,
                                       row["src_x"], row["src_y"], previous, codeword)
                        )
                    if not (previous and not codeword):
                        state.padfeed_exact[key] = codeword
                    if filename == "padfeed_L48_left.csv" and row.get("companion_cfg"):
                        state.left_pad_companion[int(row["iomux_z"])] = [
                            (row["companion_cfg"], int(selection))
                            for selection in row.get("companion_sels", "").split(",")
                            if selection
                        ]
        print("loaded %d exact package pad-feed codewords" % len(state.padfeed_exact))

        for filename in (
            "physical_iob_L48.csv", "physical_oepad_L48.csv",
            "physical_i2c1_oe_L48.csv",
            "physical_uart1_oe_L48.csv",
            "physical_uart2_oe_L48.csv",
        ):
            path = chipdb_root / filename
            if not path.exists():
                raise ValueError("physical_io requires chipdb/%s" % filename)
            with path.open(newline="", encoding="utf-8") as stream:
                for row in csv.DictReader(stream):
                    x, y = int(row["x"]), int(row["y"])
                    key = (
                        x, y, "RMUX", int(row["oe_rmux"]),
                        x, y, "IOMUX", int(row["oe_iomux"]),
                    )
                    clear_scope = row.get("clear_scope") or "full_field"
                    if clear_scope not in ("full_field", "selector_group"):
                        raise SystemExit(
                            "%s %s has invalid clear_scope %r" %
                            (filename, row["pin"], clear_scope)
                        )
                    value = (
                        int(row["cfg_x"]), int(row["cfg_y"]), row["oe_cfg"],
                        tuple(int(value) for value in row["oe_sels"].split(";") if value),
                        clear_scope,
                    )
                    previous = state.physical_oe_pip.get(key)
                    if previous is not None and previous != value:
                        raise SystemExit(
                            "conflicting physical output-enable codeword for %s" % (key,)
                        )
                    state.physical_oe_pip[key] = value
                    companion = (
                        _selector_cells(
                            row.get("companion_sets"), value[0], value[1],
                            state.io_cells, "%s %s companion_sets" % (filename, row["pin"]),
                        ),
                        _selector_cells(
                            row.get("companion_clears"), value[0], value[1],
                            state.io_cells, "%s %s companion_clears" % (filename, row["pin"]),
                        ),
                    )
                    prior_companion = state.physical_oe_companion.get(key)
                    if (prior_companion is not None and
                            prior_companion != companion):
                        raise SystemExit(
                            "conflicting physical output-enable companion codeword "
                            "for %s" % (key,)
                        )
                    state.physical_oe_companion[key] = companion

        path = chipdb_root / "physical_iob_edges_L48.csv"
        if not path.exists():
            raise ValueError("physical_io requires chipdb/physical_iob_edges_L48.csv")
        with path.open(newline="", encoding="utf-8") as stream:
            for row in csv.DictReader(stream):
                    if row.get("cfg"):
                        continue
                    sf, si = _resource(row["src_res"])
                    df, di = _resource(row["dst_res"])
                    state.physical_fixed_pip.add((
                        int(row["src_x"]), int(row["src_y"]), sf, si,
                        int(row["dst_x"]), int(row["dst_y"]), df, di,
                    ))

        path = chipdb_root / "iomux_hop_vendor.csv"
        if not path.exists():
            raise ValueError("physical_io requires chipdb/iomux_hop_vendor.csv")
        with path.open(encoding="utf-8") as stream:
            rows = csv.DictReader(line for line in stream if not line.lstrip().startswith("#"))
            for row in rows:
                    # The codeword is SOURCE-dependent, so (pad, z, feeder_R) is
                    # not a key: feeder_R=8 into PIN_16 is [0,3] from a loopback
                    # source and [0,4] from RMUX55@(19,9). Rows carrying a source
                    # are keyed with it; rows without one stay as the legacy
                    # any-source fallback, and the consumer prefers an exact
                    # match. Applying the wrong one writes a well-formed codeword
                    # for a mux input the design does not drive.
                    source = None
                    if row.get("src_res"):
                        source = (row["src_res"], int(row["src_x"]), int(row["src_y"]))
                    state.iomux_hop[(
                        int(row["pad_x"]), int(row["pad_y"]),
                        int(row["z"]), int(row["feeder_R"]), source,
                    )] = (_cells(row.get("set_cells")), _cells(row.get("clear_cells")))

        self._mark_unowned_padfeeds(state)

        for net in module.get("netnames", {}).values():
            for token in net.get("attributes", {}).get("ROUTING", "").split(";"):
                if "." in token and "GCLK" not in token:
                    state.pips.add(token)

        for token in state.pips:
            source_text, destination_text = token.split(".", 1)
            source, destination = parse_wire(source_text), parse_wire(destination_text)
            if not source or not destination:
                continue
            companion = state.physical_oe_companion.get(source + destination)
            if companion is not None:
                set_bits, clear_bits = companion
                state.sets.extend(set_bits)
                state.clears.extend(clear_bits)

        left_selectors = {
            (0, 30): (1, 5),
            (1, 6): (8, 11),
            (2, 18): (17, 18),
            (3, 0): (21, 25),
        }
        left_outputs = []
        for token in state.pips:
            source_text, destination_text = token.split(".", 1)
            source, destination = parse_wire(source_text), parse_wire(destination_text)
            if source and destination and source + destination in state.physical_oe_pip:
                continue
            if (source and destination and destination[2] == "IOMUX" and
                    (destination[0], destination[1]) == (0, 4) and source[2] == "RMUX"):
                left_outputs.append((destination[3], source[3]))
                state.io_pad_hops.add((0, 4, destination[3]))

        def _left_cell(cfg, selection, what):
            bit = io_emit.CELLS.get((0, 4, cfg), {}).get(selection)
            if bit is None:
                raise SystemExit(
                    "left-edge pad (0,4): pips_io.csv has no %s sel %d cell (%s); "
                    "refusing to emit a partial ring-pad configuration"
                    % (cfg, selection, what)
                )
            return bit

        for z, feeder in left_outputs:
            selections = left_selectors.get((z, feeder))
            if selections is None:
                # The same shape as the retired pad-ENABLE lookup: an unlisted
                # (slot, feeder) used to `continue`, so the route existed, the
                # image config-accepted (FCB 0x000f0002), and the pin was dead
                # with only an AGAMEMNON_DEBUG line to say so.
                raise SystemExit(
                    "left-edge pad (0,4) slot z%d is driven by pad-tile RMUX%d, "
                    "which has no source-select codeword in the LEFT_IOMUX0_SEL "
                    "table; only %s are characterized. Emitting nothing gives a "
                    "config-accepted image with a STATIC pin, so this fails "
                    "closed instead."
                    % (z, feeder, sorted(left_selectors))
                )
            for selection in selections:
                state.sets.append(
                    _left_cell("CFG_IOMUX0", selection, "z%d source-select" % z)
                )
            for bank in range(4):
                state.clears.append(_left_cell(
                    "CFG_IOMUX%d" % bank, 7 * z + 6, "z%d park/unpark" % z
                ))
            if not archival_legacy:
                for cfg, selection in state.left_pad_companion.get(z, ()):
                    bit = selector_cells.get((0, 4, cfg, selection))
                    if bit is None:
                        raise SystemExit(
                            "left-edge pad (0,4) z%d: no config cell for companion "
                            "field %s sel %d named by padfeed_L48_left.csv; "
                            "refusing to emit an incomplete pad chain"
                            % (z, cfg, selection)
                        )
                    state.sets.append(bit)
        if left_outputs:
            print("IO LED pads (0,4) route-driven z<-R %s -> %d src-sel set + %d enable-clear" %
                  (sorted(left_outputs), len(state.sets), len(state.clears)))

        top_row = collections.defaultdict(list)
        # Which wire actually drives each pad-tile RMUX. The hop codeword depends
        # on it, so it has to come from the route rather than be assumed.
        pad_feed_source = {}
        for token in state.pips:
            source_text, destination_text = token.split(".", 1)
            source, destination = parse_wire(source_text), parse_wire(destination_text)
            if not source or not destination:
                continue
            if destination[2] == "RMUX" and destination[1] == 13 and source[2] == "RMUX":
                pad_feed_source[(destination[0], destination[1], destination[3])] = (
                    "%s%02d" % (source[2], source[3]), source[0], source[1]
                )
            if source + destination in state.physical_oe_pip:
                continue
            if destination[2] == "IOMUX" and destination[1] == 13 and source[2] == "RMUX":
                top_row[(destination[0], destination[1])].append((destination[3], source[3]))
        for (pad_x, pad_y), outputs in top_row.items():
            # The recovered park/unpark rule, not the old six-entry ENABLE
            # lookup. The tile parks every IOMUX index at 7*block + 6; driving an
            # index UNPARKS it and writes two source-select bits, and a pad slot
            # occupies indices z and z+4 at bank,block = divmod(i, 6). Fifteen
            # af.exe slot-set oracles reproduce that exactly, 15/15.
            #
            # Note what is NOT done any more: the whole CFG_IOMUX tile used to be
            # cleared and then rebuilt from ENABLE, which could only express the
            # six harvested slot sets and emitted nothing for the other nine --
            # a clean build with a dead pin. Applying only the required set and
            # clear cells leaves the base frame's park bits where they belong.
            set_bits, clear_bits = io_emit.slot_config_bits(pad_x - 1, pad_y, outputs)
            state.sets += sorted(set_bits)
            state.clears += sorted(clear_bits)
            for z, feeder in outputs:
                # Route-specific companion clears and the source-dependent hop
                # codeword live in the exact hop record, not in the generic rule.
                # Prefer the record for the source our route actually uses.
                routed_source = pad_feed_source.get((pad_x, pad_y, feeder))
                hop_sets, hop_clears = state.iomux_hop.get(
                    (pad_x, pad_y, z, feeder, routed_source), (None, None)
                )
                if hop_sets is None:
                    # Fail closed ONLY where the source is known to matter and
                    # the data exists to say so -- that is, where a
                    # source-keyed record for this pad slot is present. Applying
                    # a codeword harvested from a different source writes a
                    # well-formed selector for a mux input the design does not
                    # drive. Elsewhere the legacy any-source record still
                    # applies, so artifacts qualified before this table gained
                    # source columns pack byte-identically.
                    source_keyed = any(
                        key[:4] == (pad_x, pad_y, z, feeder) and key[4] is not None
                        for key in state.iomux_hop
                    )
                    if source_keyed and routed_source is not None:
                        hop_sets, hop_clears = [], []
                    else:
                        hop_sets, hop_clears = state.iomux_hop.get(
                            (pad_x, pad_y, z, feeder, None), ([], [])
                        )
                state.sets += hop_sets
                state.clears += hop_clears
                state.io_pad_hops.add((pad_x, pad_y, z))
            if os.environ.get("AGAMEMNON_DEBUG"):
                print("  IO top-row pad tile (%d,%d): outs=%s -> %d set / %d clear "
                      "CFG_IOMUX bit(s) @N-1(%d,%d)" %
                      (pad_x, pad_y, sorted(outputs), len(set_bits), len(clear_bits),
                       pad_x - 1, pad_y))
        if top_row:
            print("IO top-row pads: %s (CFG_IOMUX park/unpark rule; feeder CFG_RMUX from route)" %
                  {"%d,%d" % key: sorted(z for z, _ in value)
                   for key, value in top_row.items()})

        path = chipdb_root / "pad_input_L48.csv"
        if not path.exists():
            raise ValueError("physical_io requires chipdb/pad_input_L48.csv")
        with path.open(newline="", encoding="utf-8") as stream:
            for row in csv.DictReader(stream):
                    match = re.fullmatch(r"(CFG_[A-Z0-9]+)\[([0-9, ]+)\]", row["cfg"])
                    if not match:
                        raise SystemExit("bad pad_input_L48.csv cfg: %r" % row["cfg"])
                    key = (
                        int(row["pad_x"]), int(row["pad_y"]), int(row["inputmux"]),
                        int(row["dst_x"]), int(row["dst_y"]), int(row["dst_rmux"]),
                    )
                    # PIN_HSE is a hard CLKIN source, not an ordinary package
                    # IOB.  Its retained top-edge route needs the exact RMUX
                    # codeword below, while the clock-profile emitter owns the
                    # separate hard-HSE input enable.  A literal '-' records
                    # that deliberate empty pad-enable footprint without
                    # falling back to the legacy byte/mask columns.
                    if (row.get("set_cells") or "").strip() == "-":
                        sets = []
                    else:
                        sets = _cells(row.get("set_cells")) or [
                            (int(row["enable_byte"]), int(row["enable_mask"]))
                        ]
                    state.pad_input_edge[key] = (
                        match.group(1),
                        [int(value) for value in match.group(2).split(",")],
                        sets,
                        _cells(row.get("clear_cells")),
                    )
        return state

    def _prepare_electrical(self, state, chipdb_root, options):
        """Resolve requested per-pad electrical fields against the measured table.

        The pull-up/open-drain bits live inside the regenerated [0:164] preamble
        region (measured 2026-08-14 by per-pad set_config image differentials;
        PIN_16 pull-up and PIN_26 open-drain silicon-witnessed).  Emission is
        fail-closed to the exact (pin, field) rows of io_pad_electrical_L48.csv;
        eleven special-function pad sites produced no image change under the
        vendor mechanism and are deliberately absent.
        """
        if options is None:
            return

        def _pins(value):
            return [pin.strip().upper() for pin in (value or "").split(",") if pin.strip()]

        requests = [(pin, "CFG_PULL_UP")
                    for pin in _pins(options.raw("AGAMEMNON_IO_PULLUP"))]
        requests += [(pin, "CFG_OPEN_DRAIN")
                     for pin in _pins(options.raw("AGAMEMNON_IO_OPEN_DRAIN"))]
        if not requests:
            return
        table = {}
        path = chipdb_root / "io_pad_electrical_L48.csv"
        with path.open(newline="", encoding="utf-8") as stream:
            for row in csv.DictReader(stream):
                table[(row["pin"], row["field"])] = (
                    int(row["raw_byte"]), 1 << int(row["bit"])
                )
        for pin, fieldname in requests:
            if (pin, fieldname) not in table:
                raise SystemExit(
                    "io electrical: %s has no measured %s cell in "
                    "io_pad_electrical_L48.csv (fail closed; the special-"
                    "function pad sites accept no such config)" % (pin, fieldname)
                )
            byte, mask = table[(pin, fieldname)]
            state.electrical_used.append((pin, fieldname, byte, mask))

    def clear_bitstream(self, context: BitstreamContext) -> int:
        count = 0
        for byte, mask in context.state.clears:
            if byte < len(context.image):
                context.image[byte] &= (~mask) & 0xFF
                if context.ownership is not None:
                    context.ownership.touch(byte, mask, "IO")
                count += 1
        return count

    def writable_bits(self, state):
        bits = set(state.clears) | set(state.sets)
        for _key, set_bits, clear_bits in state.pad_input_used:
            bits.update(set_bits)
            bits.update(clear_bits)
        for _pin, _field, byte, mask in state.electrical_used:
            bits.add((byte, mask))
        return bits

    def emit_bitstream(self, context: BitstreamContext) -> int:
        count = 0
        for byte, mask in context.state.sets:
            if byte < len(context.image):
                context.image[byte] |= mask
                if context.ownership is not None:
                    context.ownership.touch(byte, mask, "IO")
                count += 1
        return count

    def emit_pad_electrical(self, context: BitstreamContext) -> int:
        """Apply measured per-pad electrical bits after preamble regeneration."""
        for pin, fieldname, byte, mask in context.state.electrical_used:
            context.image[byte] |= mask
            if context.ownership is not None:
                context.ownership.touch(byte, mask, "IO")
        if context.state.electrical_used:
            print("pad electrical fields: %s" % sorted(
                "%s.%s@%d.%d" % (pin, fieldname, byte, mask.bit_length() - 1)
                for pin, fieldname, byte, mask in context.state.electrical_used
            ))
        return len(context.state.electrical_used)

    def emit_pad_inputs(self, context: BitstreamContext) -> int:
        if not context.state.pad_input_used:
            return 0
        sets = {
            bit for _key, set_bits, _clear_bits in context.state.pad_input_used
            for bit in set_bits
        }
        clears = {
            bit for _key, _set_bits, clear_bits in context.state.pad_input_used
            for bit in clear_bits
        }
        for byte, mask in clears:
            context.image[byte] &= ~mask
            if context.ownership is not None:
                context.ownership.touch(byte, mask, "IO")
        for byte, mask in sets:
            context.image[byte] |= mask
            if context.ownership is not None:
                context.ownership.touch(byte, mask, "IO")
        print("pad-input codeword set=%s clear=%s for route(s): %s" % (
            sorted(sets),
            sorted(clears),
            sorted(key for key, _sets, _clears in context.state.pad_input_used),
        ))
        return len(sets) + len(clears)


FEATURE = PhysicalIoFeature()
