#!/usr/bin/env python3
"""Attach physical IPAD/OPAD bel constraints to a synthesized generic JSON.

The Python pre-place flow consumes AGAMEMNON_PCF_JSON directly, but a Viaduct
uarch packs before that hook exists.  Encoding the same constraint as the
standard NEXTPNR_BEL cell attribute makes PCF behavior identical in both flows.
"""
import csv
import json
import os
from pathlib import Path
import re
import sys

# Keep direct script entry points working in a clean checkout.  Python otherwise
# puts only this engine directory on sys.path, not the package's repository root.
_PACKAGE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PACKAGE_ROOT not in sys.path:
    sys.path.insert(0, _PACKAGE_ROOT)

from agamemnon.engine.device import get_device
from agamemnon.engine.features.physical_io import q32_top_io


BOND_MAPS = {
    "AGRV2KL100": "bondmap_L100.csv",
    "AGRV2KL64": "bondmap_L64.csv",
    "AGRV2KL48": "bondmap_L48.csv",
    "AGRV2KQ32": "bondmap_Q32.csv",
}


def _fold_output_tbuf_iobs(top):
    """Fold an exact top-output tristate into its synthesized I/O wrapper.

    Yosys lowers ``assign out = enable ? data : 1'bz`` on an ``output`` port
    to a ``$_TBUF_`` feeding the ``I`` pin of the ordinary output
    ``GENERIC_IOB`` produced by iopadmap.  nextpnr has no standalone TBUF BEL:
    the physical operation is the I/O BEL's data and output-enable inputs.

    Only the one-driver/one-consumer form is rewritten.  A shared TBUF output,
    an already-enabled IOB, or any malformed connection is left in place so
    the unsupported cell still makes the build fail closed downstream.
    """
    cells = top.get("cells", {})
    consumers = {}
    for name, cell in cells.items():
        directions = cell.get("port_directions", {})
        for port, bits in cell.get("connections", {}).items():
            if directions.get(port) not in ("input", "inout"):
                continue
            for bit in bits:
                consumers.setdefault(bit, []).append((name, port))

    folded = []
    for tbuf_name, tbuf in list(cells.items()):
        if tbuf.get("type") != "$_TBUF_":
            continue
        connections = tbuf.get("connections", {})
        if any(len(connections.get(port, [])) != 1 for port in ("A", "E", "Y")):
            continue
        data_bit = connections["A"][0]
        enable_bit = connections["E"][0]
        output_bit = connections["Y"][0]
        users = consumers.get(output_bit, [])
        if len(users) != 1:
            continue
        iob_name, port = users[0]
        iob = cells.get(iob_name, {})
        iob_connections = iob.get("connections", {})
        if (port != "I" or iob.get("type") != "GENERIC_IOB"
                or iob_connections.get("I") != [output_bit]
                or "EN" in iob_connections or "O" in iob_connections):
            continue
        iob_connections["I"] = [data_bit]
        iob_connections["EN"] = [enable_bit]
        iob.setdefault("port_directions", {})["EN"] = "input"
        iob.setdefault("attributes", {})["agamemnon_output_tbuf_folded"] = "1"
        del cells[tbuf_name]
        folded.append((tbuf_name, iob_name))
    return folded


def main():
    path, pcf_json, data = sys.argv[1:4]
    if os.path.exists(pcf_json):
        constraints = {}
        with open(pcf_json) as f:
            for raw in f:
                fields = raw.split("#", 1)[0].split()
                if not fields:
                    continue
                if len(fields) != 3 or fields[0] != "set_io":
                    raise SystemExit("pcf_bind_json: unsupported PCF line %r" % raw.rstrip())
                constraints[fields[1]] = fields[2]
    else:
        constraints = json.loads(pcf_json)
    by_pin = {}
    for port, pin in constraints.items():
        if pin in by_pin:
            raise SystemExit("pcf_bind_json: %s is assigned to both %s and %s; one package pin "
                             "carries one port" % (pin, by_pin[pin], port))
        by_pin[pin] = port
    device = get_device(os.environ.get("AGAMEMNON_DEVICE"))
    if not device.bond_map_qualified:
        print("WARN: %s physical map is %s; generated image is not silicon-qualified for this package"
              % (device.name, device.bond_map_qualification), file=sys.stderr)
    bond_name = BOND_MAPS[device.name]
    bond_path = os.path.join(data, bond_name)
    if not os.path.exists(bond_path):
        raise SystemExit("pcf_bind_json: physical bond map for %s is not qualified (%s missing)" %
                         (device.name, bond_name))
    bonds = {}
    with open(bond_path) as f:
        for row in csv.DictReader(f):
            bonds[row["pin"].upper()] = (int(row["x"]), int(row["y"]), int(row["z"]))
    q32_io = q32_top_io(Path(data), device) if device.name == "AGRV2KQ32" else None
    bidir_bonds = {}
    bidir_path = os.path.join(data, "physical_iob_L48.csv")
    if device.name == "AGRV2KL48" and os.path.exists(bidir_path):
        with open(bidir_path) as f:
            for row in csv.DictReader(f):
                bidir_bonds[row["pin"].upper()] = (int(row["x"]), int(row["y"]), int(row["z"]))
    dynamic_output_bonds = {}
    dynamic_output_path = os.path.join(data, "physical_oepad_L48.csv")
    if device.name == "AGRV2KL48" and os.path.exists(dynamic_output_path):
        with open(dynamic_output_path) as f:
            for row in csv.DictReader(f):
                dynamic_output_bonds[row["pin"].upper()] = (
                    int(row["x"]), int(row["y"]), int(row["z"])
                )

    with open(path) as f:
        design = json.load(f)
    modules = design["modules"]
    topname = next((n for n, m in modules.items()
                    if str(m.get("attributes", {}).get("top", "0"))
                    in ("1", "00000000000000000000000000000001")), None)
    if topname is None:
        topname = max(modules, key=lambda n: len(modules[n].get("cells", {})))
    top = modules[topname]
    cells = top["cells"]
    for tbuf_name, iob_name in _fold_output_tbuf_iobs(top):
        print("PCF JSON fold %s -> %s.EN" % (tbuf_name, iob_name))

    # Yosys iopadmap gives an inout top-level port a GENERIC_IOB.O wire even
    # when the design never samples the pad.  Treat O as active only when an
    # actual downstream input (or top-level output) consumes that wire.
    consumed_bits = set()
    for candidate in cells.values():
        directions = candidate.get("port_directions", {})
        for port, direction in directions.items():
            if direction not in ("input", "inout"):
                continue
            consumed_bits.update(
                bit for bit in candidate.get("connections", {}).get(port, [])
                if isinstance(bit, int)
            )
    for port in top.get("ports", {}).values():
        if port.get("direction") == "output":
            consumed_bits.update(
                bit for bit in port.get("bits", []) if isinstance(bit, int)
            )

    def iob_matches(signal):
        """Resolve a scalar PCF name or a Verilog vector bit to its pad cell.

        Yosys iopadmap names ``foo[2:0]`` cells ``foo``, ``foo_1``, and
        ``foo_2`` rather than preserving bracket notation.  Cell-name matching
        therefore cannot bind ordinary PCFs containing ``foo[0]``.  The JSON
        top port and each IOB's PAD connection retain the authoritative bit ID,
        so use that relation for indexed signals.
        """
        exact = [(name, cell) for name, cell in cells.items()
                 if cell.get("type") == "GENERIC_IOB" and name.endswith("." + signal)]
        if exact:
            return exact
        # Yosys names a scalar ``-tinoutpad`` cell ``link[0]`` even though the
        # top-level port and PCF signal are simply ``link``.  Resolve that case
        # through the same authoritative PAD bit relation used for vectors.
        scalar_port = top.get("ports", {}).get(signal)
        if scalar_port is not None and len(scalar_port.get("bits", [])) == 1:
            pad_bit = scalar_port["bits"][0]
            return [(name, cell) for name, cell in cells.items()
                    if cell.get("type") == "GENERIC_IOB"
                    and cell.get("connections", {}).get("PAD") == [pad_bit]]
        match = re.fullmatch(r"(.+)\[(-?\d+)\]", signal)
        if match is None:
            return []
        base, index_text = match.groups()
        port = top.get("ports", {}).get(base)
        if port is None:
            return []
        index = int(index_text)
        offset = int(port.get("offset", 0))
        position = index - offset
        bits = port.get("bits", [])
        if position < 0 or position >= len(bits):
            return []
        pad_bit = bits[position]
        return [(name, cell) for name, cell in cells.items()
                if cell.get("type") == "GENERIC_IOB"
                and cell.get("connections", {}).get("PAD") == [pad_bit]]

    bound = set()
    for signal, pin in constraints.items():
        # PIN_HSE is a dedicated package function, not a general I/O-pad bond.
        # The strict database exposes its already-qualified fabric presentation
        # as CLKIN, so bind that one typed resource explicitly instead of
        # inventing an IOTILE coordinate.  Keep this deliberately L48-only:
        # the other package maps have not been exercised on silicon.
        if pin.upper() == "PIN_HSE":
            if device.name != "AGRV2KL48":
                raise SystemExit("pcf_bind_json: PIN_HSE is not characterized for %s" %
                                 device.name)
            matches = iob_matches(signal)
            if len(matches) != 1:
                raise SystemExit("pcf_bind_json: signal %s matched %d GENERIC_IOB cells" %
                                 (signal, len(matches)))
            name, cell = matches[0]
            ports = cell.get("port_directions", {})
            if ports.get("O") != "output" or ports.get("I") == "input" or ports.get("EN") == "input":
                raise SystemExit("pcf_bind_json: PIN_HSE requires a scalar input signal")
            cell.setdefault("attributes", {})["NEXTPNR_BEL"] = "CLKIN"
            print("PCF JSON bind %s (%s) -> CLKIN [PIN_HSE]" % (signal, name))
            bound.add(name)
            continue
        xyz = bonds.get(pin.upper())
        if xyz is None:
            raise SystemExit("pcf_bind_json: %s is not bonded in %s" % (pin, bond_name))
        matches = iob_matches(signal)
        if len(matches) != 1:
            raise SystemExit("pcf_bind_json: signal %s matched %d GENERIC_IOB cells" % (signal, len(matches)))
        name, cell = matches[0]
        ports = cell.get("port_directions", {})
        parameters = cell.get("parameters", {})

        def parameter_bool(parameter):
            value = parameters.get(parameter)
            if value is None:
                return None
            if isinstance(value, int):
                return value != 0
            text = str(value).strip().lower()
            if text.startswith("0b"):
                text = text[2:]
            if text and set(text) <= {"0", "1"}:
                return "1" in text
            return None

        # Explicit GENERIC_IOB instances retain every declared port direction
        # even when their generate parameters remove the output datapath.  The
        # parameters are therefore the authoritative distinction for an
        # input-only structural cell; treating its consumed O wire plus the
        # merely-declared I/EN pins as bidirectional unnecessarily widens the
        # electrical qualification gate.
        explicit_input_only = (
            parameter_bool("INPUT_USED") is True
            and parameter_bool("OUTPUT_USED") is False
            and parameter_bool("ENABLE_USED") is False
        )
        # Explicit GENERIC_IOB instances retain O's declared direction even
        # when O is unconnected (Yosys records ``"O": []``).  Direction alone
        # therefore misclassifies a data+OE output as bidirectional.  The
        # connection is the actual use-site distinction.
        output_used = any(
            bit in consumed_bits
            for bit in cell.get("connections", {}).get("O", [])
            if isinstance(bit, int)
        )
        is_bidir = (not explicit_input_only
                    and ports.get("O") == "output" and output_used
                    and ports.get("I") == "input"
                    and ports.get("EN") == "input")
        is_dynamic_output = (not explicit_input_only and not output_used
                             and ports.get("I") == "input"
                             and ports.get("EN") == "input")
        characterized_xyz = bidir_bonds.get(pin.upper())
        dynamic_output_xyz = dynamic_output_bonds.get(pin.upper())
        if is_bidir and characterized_xyz is not None:
            if characterized_xyz != xyz:
                raise SystemExit("pcf_bind_json: combined-I/O characterization/bond mismatch for %s" % pin)
            kind = "IOB"
        elif is_dynamic_output and dynamic_output_xyz is not None:
            if dynamic_output_xyz != xyz:
                raise SystemExit(
                    "pcf_bind_json: dynamic-output characterization/bond "
                    "mismatch for %s" % pin
                )
            # iopadmap may leave an unconsumed O wire on an inout top port.
            # The characterized OEPAD BEL deliberately has no readback pin;
            # now that consumption analysis proved this wire unused, erase the
            # phantom connection so generic pack_io does not demand O on the
            # narrower physical BEL.
            if "O" in cell.get("connections", {}):
                cell["connections"]["O"] = []
            kind = "OEPAD"
        elif not is_bidir and characterized_xyz is not None and xyz[0] == 0:
            # The strict L48 database exposes characterized combined IOB sites
            # at the left-edge bonds. Scalar input/output cells use the same
            # physical site; binding them to synthetic IPAD/OPAD names makes
            # nextpnr abort because those separate bels do not exist there.
            if characterized_xyz != xyz:
                raise SystemExit("pcf_bind_json: combined-I/O characterization/bond mismatch for %s" % pin)
            kind = "IOB"
        elif explicit_input_only:
            # The disabled data/enable inputs are still present in Yosys's
            # structural cell interface.  Erase those phantom connections so
            # generic pack_io does not demand nonexistent I/EN pins on the
            # narrower physical IPAD BEL.
            connections = cell.get("connections", {})
            for port in ("I", "EN"):
                if port in connections:
                    connections[port] = []
            kind = "IPAD"
        elif is_bidir:
            if characterized_xyz is None:
                raise SystemExit("pcf_bind_json: bidirectional pin %s is not characterized for %s" %
                                 (pin, device.name))
        elif is_dynamic_output:
            raise SystemExit(
                "pcf_bind_json: dynamic-output pin %s is not characterized for %s"
                % (pin, device.name)
            )
        elif ports.get("O") == "output":
            kind = "IPAD"
        elif ports.get("I") == "input":
            kind = "OPAD"
        else:
            raise SystemExit("pcf_bind_json: cannot determine direction of %s" % signal)
        if q32_io is not None:
            if name in bound:
                raise SystemExit("pcf_bind_json: multiple Q32 constraints for pad %s" % name)
            endpoints = q32_io[0] if kind == "IPAD" else q32_io[1]
            if kind not in ("IPAD", "OPAD") or xyz not in endpoints:
                raise SystemExit(
                    "pcf_bind_json: %s has no Q32 %s bitstream encoding in this profile"
                    % (pin, kind)
                )
        x, y, z = xyz
        bel = "X%dY%d_%s%d" % (x, y, kind, z)
        cell.setdefault("attributes", {})["NEXTPNR_BEL"] = bel
        print("PCF JSON bind %s (%s) -> %s" % (signal, name, bel))
        bound.add(name)

    if q32_io is not None:
        unbound = sorted(name for name, cell in cells.items()
                         if cell.get("type") == "GENERIC_IOB" and name not in bound)
        if unbound:
            raise SystemExit("pcf_bind_json: Q32 requires a package pin for every I/O: %s"
                             % ", ".join(unbound))

    with open(path, "w") as f:
        json.dump(design, f)
    print("pcf_bind_json: bound %d I/O cell(s)" % len(bound))


if __name__ == "__main__":
    main()
