# Architecture

AGaMEMnon is organized as a synthesis front end, a data-driven nextpnr
architecture, a strict bitstream generator, and optional programming tools.

The architecture is evidence-tiered. A resource can be decoded without being
release-admitted, release-admitted without being routable in a particular
composition, and cleanly routed without being functionally qualified on
silicon. The 2026-08-24 campaign exercised all of those cases: 52 no-image
outcomes and 13 clean-image correctness escapes among 105 designs. Read
[STATUS.md](STATUS.md) for support; this document describes mechanisms, not a
broad correctness guarantee.

```text
Verilog
  -> Yosys technology mapping
  -> generated AGRV2K device database
  -> nextpnr Viaduct `agrv2k` backend
  -> routed JSON
  -> strict bitgen
  -> uncompressed and compressed fabric images
```

## Target device

AGRV2K combines an RV32IMAFC microcontroller with an embedded FPGA containing
2,112 LUT4s, 2,112 flip-flops, four 9-Kbit BRAMs, a PLL, global clocks, an MCU
bridge, and a programmable IO ring. The fabric occupies 132 logic tiles plus
IO, BRAM, clock, and MCU-edge tiles.

AGaMEMnon recognizes `AGRV2KL100`, `AGRV2KL64`, `AGRV2KL48`, and
`AGRV2KQ32`. Generated physical bond maps are available for all four. L48 is
exactly cross-checked and silicon-qualified; L100, L64, and Q32 are recovered
from architecture data for inspection and future qualification. Release-strict admits pad-free
fabric builds on all four packages and keeps electrical I/O on L48. The
[Q32 research profile](USAGE.md#experimental-q32-bitstream-in-docker)
presents a subset of top-edge pads through matching fabric coordinates.

## Synthesis

`agamemnon/synth/` contains the Yosys scripts, primitive declarations, and
technology maps. The synthesis path maps ordinary Verilog into AGRV2K LUT,
flip-flop, clock, IO, MCU-edge, carry, and BRAM cells.

Native builds automatically select eligible dedicated-carry chains within
bounded physical footprints; `--no-hard-carry` disables that selection.
See [carry local inputs](internals/CARRY_LOCAL_INPUTS.md) for supported shapes and the
narrower silicon qualification. BRAM inference is accepted only for patterns represented by the
integrated hard-block model; unsupported semantics must use soft logic or fail.

## Chip database

`agamemnon/chipdb/` is the runtime architecture database. It contains:

- 50,046 named routing nodes;
- logic, IO, MCU-edge, carry, clock, and BRAM bel definitions;
- the general and special-block routing graphs;
- physical configuration locations for logic and routing features;
- strict routing-selector tables;
- conduction allowlists and a conservative negative-evidence edge set (the former "isolated dead-edge" label is now known to be a congestion-context artifact; see the reframe docs);
- L100, L64, L48, and Q32 physical pin mappings with qualification metadata;
- conservative cell and wire timing data plus a hash-pinned safe exact subset;
- the from-scratch design-neutral base generator inputs, plus
  `fabric_default.bin` retained as a decode reference and differential anchor.

Large derived tables are normal Git objects; Git LFS is not required. Tables
required by supported builds are included in the wheel. Oversized tables used
only by experimental engine switches remain in the source checkout and can be
selected through `AGAMEMNON_DATA`; they do not inflate the release wheel. The
release package contains no AGM executable or proprietary routed design.

## Device database generation

`agamemnon/engine/arch.py` constructs the active graph from the shipped chip
database. `emit_uarch_db.py` records that graph as flat CSV files consumed by
the C++ nextpnr backend:

| File | Contents |
|---|---|
| `dev_meta.csv` | database metadata and architecture parameters |
| `dev_wires.csv` | wire names, types, and coordinates |
| `dev_bels.csv` | bel names, types, coordinates, and z values |
| `dev_belpins.csv` | bel-pin wiring and direction |
| `dev_pips.csv` | source, destination, type, delay, and location |

The active graph is filtered by package mapping, conduction evidence, clean
selector availability, requested MCU/IO features, BRAM corridors, and carry
mode. Unsupported resources are not exposed to nextpnr.

Graph admission answers whether the architecture can present and encode a
resource. It does not prove aggregate clock/data delivery or a whole design's
physical behavior. Known bad images and affected BRAM profiles retain
`VP-AGM-008` / `VP-AGM-006` refusal gates even though recovered
route/configuration evidence remains in the database. Corrected typed
SPI0/SPI1 MISO paths are admitted for the
[bounded receive contract](SPI_RECEIVE_QUALIFICATION.md); that recovery does
not qualify arbitrary receive modes or routes.

For ordinary routing pips, the emitter first checks the normalized local
source/destination pair against `wire_timing_exact_safe.json`. Its 542 rows are
the public intersection of 576 invariant decoded local patterns and the strict
L48 graph. A missing row is not inferred from geometry: it falls back to
`wire_timing_worst.json`. The companion manifest pins the table hash, records
the 1,152-record evidence denominator, names all 34 annotated pairs absent from
the release graph, and accounts exact versus fallback pips for every source
family. A malformed or uncertified optional exact table is ignored with the
conservative model left active.

Large runtime selector mappings use AGDB schema 1: a magic/version/length
header followed by deterministic zlib-compressed JSON with explicit tuple and
frozenset tags. The bounded loader rejects unknown schema versions, truncated
or trailing payloads, duplicate keys, and unexpected datasets. Unlike the
historical pickle caches, loading AGDB data cannot instantiate Python objects.

## Place and route

The C++ Viaduct backend lives in
`agamemnon/engine/uarch/agrv2k/agrv2k.cc`. It provides:

- LUT/LUT+FF and standalone-FF packing;
- constant and global-clock packing;
- regional, connectivity-aware placement;
- density-controlled retry and route-driven fanout splitting;
- exact MCU lane binding plus global source/BEL matching;
- bounded entry/exit corridor negotiation with re-anchoring, rip-up, swap
  escalation, and history costs for simultaneous MCU bundles;
- characterized L48 physical IO endpoints;
- BRAM packing and slot-exact input binding;
- constructive same-tile and qualified-corridor carry placement;
- conservative timing arcs;
- replay of exact qualification checkpoints.

The normal release entry point is `agamemnon build --uarch`. The CLI isolates
Yosys and nextpnr runtime environments, preflights the nextpnr loader, creates
or reuses the generated database, and runs strict bitgen only after routing.

## Routing trust boundary

A general routed connection selects a two-hot pair in its destination RMUX or
IMUX block. The release tables contain conflict-free physical encodings and
tile-relative encodings that are unanimous across all physical observations.
Conflicting, predicted, or unresolved selectors are not accepted.

The default build also admits *tier-2* edges — those with no conduction
witness at this position but a certain selector codeword (clean-physical,
unanimous-relative, or a zero-counterexample closed form) — and records them
in a per-build `<output>.confidence.json` manifest. Conflicting or unresolved
keys (tier 3) are refused, and `agamemnon build --release-strict` restricts
the build to witnessed tier-1 edges. The three-tier model is specified in
[routing admission](ROUTING_ADMISSION.md).

That statement describes the release graph. The explicit `research-unsafe`
profile additionally loads `selector_conflict_atlas.agdb` (all 74,103
conflicted physical-key distributions), the completed enumerated crossbar,
legacy context/absolute majorities, decoded mesh templates, and trained
predictors. Bitgen labels and counts the source used for every general routing
edge in the mandatory sidecar. It still refuses unresolved edges, and the
negative-evidence blacklist has precedence over every positive or predicted source. That precedence mechanism is unchanged, but the blacklist is now empty after silicon showed the per-edge "dead" verdicts to be congestion-context artifacts. Current production count: 14 of 14 admitted; 0 conservatively blocked as unverified. The eight newest admissions use clock-free direct pad-to-pad witnesses with natural or matched sibling controls and zero selector debt.

Architecture generation and bitgen independently enforce this rule. Passing
nextpnr is therefore insufficient by itself: every configurable routed PIP
must also have a release encoding when the image is generated.

Vendor route tables sometimes cross a real LUT buffer. An
`IMUX -> alta_slice -> OMUX` segment is a logical cell arc, not a routing PIP.
The release graph excludes those rows unless synthesis/packing instantiates
and configures the LUT. This invariant prevents an unused LUT's reset INIT
from masquerading as a transparent wire; the first constant-slave silicon run
exposed exactly that failure on three HRDATA lanes, and the corrected rebuild
qualified all 32 lanes.

Identity route-throughs also require a complete physical footprint, not only
the logical `INIT=0xAAAA` overlay. The release table
`chipdb/route_through_footprints.csv` currently admits four exact site/final-edge
combinations: the two original low-lane x9 readback buffers, the x9 data-bit3
buffer at X14Y4 slice0, and the HADDR11/AddressA12 split at X14Y7 slice3.
Bitgen writes the characterized LUT-input permutation and the
masked IMUX/RMUX fields coherently, and an explicit
`AGRV2K_ROUTE_THROUGH=1` request fails
closed at every uncharacterized site or final edge. Silicon showed the exact
original footprints changing two observed lanes from low to high. The added
readback footprint exposes logical x9 data bit3, and alternating word addresses
0/512 functionally qualify the X14Y7 address footprint. The table remains
exact-site and does not generalize arbitrary transparent LUTs.

The same complete-field rule applies at BRAM input terminals. The exact
`chipdb/bram_address_gnd_terminal_pip_cfg.csv` subset records two GND-fed
AddressA final edges from the silicon-qualified X13Y4 x18 route. Generic
two-bit selector emission omitted three required bits; the complete exact
fields restore the retained qualified image byte-for-byte. No other BRAM
terminal or site is generalized from those rows.

For x9 Port-A emission, X22Y4 `CFG_IOMUX11[9]` is part of the complete
qualified boundary footprint and is emitted automatically. Clone descent
proved it necessary; the complete route-through footprints then restored all
three observed data lanes. `AGAMEMNON_BRAM_HSE_INPUT` remains only as an
explicit experimental override for non-x9 investigation and does not broaden
the qualified subset.

The opt-in four-site x18 read profile also emits that boundary bit
automatically. At X13Y3 and X13Y4 it composes 526 sensitized bus/control hops, seven
complete identity-slice footprints, four control codewords, and site-relative
ROM control into fresh full-depth source builds. Silicon independently observes
all nine word-address lanes and zero errors over 512 words at both sites.
X13Y1 and X13Y2 remain partial with only address bit 8 effective.

## Bitstream generation

`agamemnon/engine/bitgen.py` (compatibility entry `bitgen_seq.py`) converts
routed JSON to the fixed 99,936-byte raw fabric configuration. It synthesizes
the design-neutral base image from scratch (`default_frame.py`,
silicon-qualified: the FCB accepts the exact generated image and rejects the
stale-CRC canvas; `qualification/fabric_base_evidence.jsonl`), clears residual
design-dependent routing and logic fields, applies placed logic, routing,
clock, IO, carry, MCU-edge, and supported BRAM features, regenerates the
complete 164-byte global preamble, then writes the configuration CRC. An
explicit `AGAMEMNON_BASELINE` path may select the shipped
`chipdb/fabric_default.bin` as a decode reference; it is not directly loadable.

Before any selector or feature table is read, bitgen projects the synthesized
top module to ports, cells, parameters, connections, memories, and net
identities while removing nextpnr module settings and module/cell/net
attributes. It hashes that canonical logical graph and checks
`silicon_negatives.py`. Seven retained-negative graphs for
`VP-AGM-001`/`003`/`004`/`005`/`008`/`009` refuse at this boundary, so edits to
BEL placement, route strings, or nextpnr physical annotations cannot bypass the
negative. The exact graph is the boundary; this does not blacklist every FSM,
carry use, input, or dense-state design.

Immediately after the CRC is finalized, bitgen separately hashes the canonical
uncompressed image and checks 17 retained silicon-negative image hashes. A
match refuses before the output file is written, regardless of emission
policy. The build entry removes any stale requested output before preparation,
and the final writer repeats that cleanup as defense in depth. These gates do
not close the associated defects or qualify a changed logical composition.

Declared bit ownership is always enforced. Each feature is bound to the
physical masks derived from its prepared writable regions; an out-of-region
write or a second active feature claim fails the build. Clear-phase writes are
checked against the same declarations but remain initialization rather than an
active claim. Coherent route requests for core-logic and BRAM bits are
delegated to those single semantic owners before emission.

Setting `AGAMEMNON_OWNERSHIP_TRACE` to a JSON output path additionally writes
the last-writer report. It covers every payload bit with compact runs and
attributes writes to baseline, default, PIP, LUT, register mode, BRAM, clock,
IO, or integrity stages. The report remains a side channel: qualified fixtures
are byte-identical with or without it. Its `output_sha256` identifies the
canonical eight-byte header plus decoded payload, not the compressed internal
handoff.

`agamemnon/engine/to_bin.py` adds the eight-byte device header for the
99,944-byte uncompressed SRAM image. `lzw_codec.py` creates the compressed
flash image. See [BITSTREAM_FORMAT.md](BITSTREAM_FORMAT.md).

## Verification

`verify_netlist.py` simulates the placed LUT INIT values, routed LUT and
flip-flop connectivity, carry chains, and MCU read-lane binding. It reports the
reachable observation set and can compare hardware observations for soundness.

`agamemnon.sim.ahb` is the cycle-accurate behavioral oracle for the External
AHB slave boundary. The matching synthesizable test model is shipped as
`agamemnon/sim/ahb_slave_model.v`; both cover address/data phases, byte lanes,
wait states, and error responses.

The real hard boundary has a narrower qualified subset: the combinational
constant-ready/OKAY slave, isolated HADDR[3]/HADDR[5] logic ingress,
default-topology bus-clock delivery at one bus clock per MTIME tick, four exact direct-D sites, an
eight-state counter, a 16-bit long-period LFSR, and GPIO-fed synchronous
reset-to-zero/re-arm are silicon-qualified. One strict sequential register-bank
image integrates that GPIO reset with ID/scratch/counter/W1C state; a waited
variant adds one controlled write wait, exact zero-extended 32-bit reads,
aligned byte/halfword semantics, and fail-closed non-SINGLE burst rejection.
The default exact public32 profile composes canonical ID32 with zero-extended
scratch16/counter3/W1C1. A separately selectable exact derivative replaces its
bit1 self-test hook with MCU GPIO5 DATA0/OUT_EN0 as an independently routed
sustained-level W1C set source; negative, OR-control, and three production runs
preserve the full map and establish set/clear/priority/reset behavior. This is
software-controlled qualification stimulus, not an autonomous or asynchronous
application event. A qualified release status overlay separately accepts one
independently routed HCLK-synchronous pure-fabric scalar set source; the
generic multi-bit/CDC/interrupt application socket, hard MCU_RESETN,
misaligned or signed CPU accesses, higher/full-window decode, and a generic
register-bank generator remain open. See
[MCU_AHB_REGISTER_BANK.md](MCU_AHB_REGISTER_BANK.md).

The separate L48 GPIO5 boundary has two qualified source pairs: output-data
and output-enable lanes 0 and 1, each observed through input lane 2. Its hard
input surface requires explicit terminal-8 selections on all seven inactive
`BBMUXS` groups; zero is not a safe omitted-field default. This policy is
emitted only when one of the exact characterized GPIO5 corridors is routed.

This verifier checks the generated design model. Electrical routing and
hard-block behavior are qualified separately on silicon; their supported
boundary is listed in [STATUS.md](STATUS.md).

That limitation is observed, not hypothetical. Routed evaluators reproduce the
expected logic for the far-site clock/state and 256-bit stress vehicles, while
the corresponding images fail on silicon. Verification is a required
diagnostic layer, never a replacement for board qualification.

## Programming

`agamemnon/program.py` drives a CMSIS-DAP/OpenOCD connection. It supports
device probing, volatile SRAM execution, full-flash backup, main-flash sector
erase, programming, and byte readback verification. The implementation uses
the open flash-controller register sequence, not the vendor flash driver.

The transport uses AGaMEMnon's pinned OpenOCD build: official OpenOCD plus
Gerrit 9590 and a small reviewed repair. `agamemnon install-openocd` installs
and activates the paired binary/source release. See
[PROGRAMMING.md](PROGRAMMING.md).

`agamemnon/uart_program.py` is the independent recovery transport. A Pico 2
controls BOOT0, BOOT1, and NRST and forwards the AG32 mask-ROM protocol on
UART0. Writes require a full backup, reconstruct complete touched sectors, and
verify their complete readback before resetting into flash; this path does not
require OpenOCD or executable code in main flash.
