# AGM AG32 L100 demo board

`led3_blink.v` drives the active-low LED3 on package pin 32. At a 10 MHz fabric
clock it changes state every 2,500,000 clocks, giving a 250 ms on time and a
250 ms off time. The counter uses the device's zero-at-configuration register
state.

```sh
agamemnon build examples/ag32_demo_chaser/led3_blink.v \
  --uarch --device AGRV2KL100 --freq 10 \
  --pcf examples/ag32_demo_chaser/led3_blink_L100.pcf \
  --research-unsafe --require-clean-selectors --no-native-clock-enable \
  -o build/ag32-demo-led3-oss.bin
```

This Yosys, nextpnr, and AGaMEMnon build was observed blinking LED3 on the demo
board when loaded into SRAM. The flags above reproduce that experiment.

## Four-LED chaser

From the checkout root, with Yosys and the AGRV2K nextpnr overlay configured as
described in [Installation](../../docs/INSTALLATION.md), run:

```sh
python3 examples/ag32_demo_chaser/build_chaser.py -o build/l100-demo-chaser.bin
```

The helper applies the experimental route patch to a temporary copy of the
chip database, builds for `AGRV2KL100`, and saves the bitstreams and routed
netlist. The shared chip database retains its existing L48 routes.

| Board LED | Package pin | Output terminal |
| --- | --- | --- |
| D1 | 34 | `X18Y13_RMUX16 → X18Y13_IOMUX01` |
| D2 | 33 | `X18Y13_RMUX08 → X18Y13_IOMUX02` |
| D3 | 32 | `X18Y13_RMUX00 → X18Y13_IOMUX03` |
| D4 | 31 | `X19Y13_RMUX08 → X19Y13_IOMUX00` |

The four pads lit independently in a constant-low SRAM test. The final
chaser was observed stepping D1 → D2 → D3 → D4 on the same board from SRAM.
The divider advances every 2²¹ fabric clocks, about 210 ms at 10 MHz. The
chaser starts from the fabric's configuration reset and requires no button
input. The route overlay covers this board example under the research policy.

The SRAM-tested uncompressed image has SHA-256
`a6c1f22487ea87867a3848c0d263b15c7df749b23c0097141a32f438efbfa802`.
