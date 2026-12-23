# LogiMentor CDC Constraint Files

One timing-constraint file per vendor covers every clock-domain crossing of
the `lm_util_cdc_*` units and of their renamed copies (coding standard,
rules R150 to R156):

| Vendor | File | Form |
| --- | --- | --- |
| AMD Vivado | `vivado/lm_util_cdc.tcl` | Procedural Tcl: finds the clocks of every crossing and computes the values. |
| Intel Quartus Prime | `quartus/lm_util_cdc.sdc` | Procedural SDC: finds the clocks of every crossing and computes the values. |
| Microchip Libero SoC | `libero/lm_util_cdc.sdc` | Template: the consumer keeps the sections of its roles and sets the values. |
| Lattice Diamond | `diamond/lm_util_cdc.lpf` | Template: the consumer keeps the sections of its roles and sets the values. |

The files select registers only by the reserved name tokens of their
signals (`_lmcdc_src`, `_lmcdc_s1`, `_lmcdc_sn`, `_lmcdc_dst`,
`_lmcdc_rst`), never by library, entity, instance or hierarchy names, so
they keep working when a unit is copied into another library and renamed.
The token contract is stable across versions: a design that contains
units copied at different commits uses one file per vendor, the newest.

## Rules

- **Exactly one LogiMentor CDC constraint file per vendor per design**, even
  when several IPs embed `lm_util_cdc_*` units. A second copy duplicates or
  overrides the constraints: Diamond then scores only the last of two equal
  preferences and reports 0 items for the other.
- **No cut between crossed clocks.** No `set_clock_groups`, no
  `set_false_path` and no `BLOCK` between two clocks with `_lmcdc_`
  crossings: Vivado and Quartus let the cut override the bounded delays
  without an error (Vivado reports TIMING-24, Quartus "Fully overridden").
- **Bounded delay, not a false path.** Every crossing from a launch
  register to the first stage (`_lmcdc_s1`) or to the capture register
  (`_lmcdc_dst`) is bounded by min(T) of its clocks, as the table below
  states per vendor.
- **Skew.** Vivado (`set_bus_skew`) and Quartus (`set_max_skew`) bound the
  skew between the bits of every multi-bit launch register to min(T).
  Libero and Diamond have no register-to-register skew constraint: their
  [0, min(T)] window bounds the skew to min(T), a conservative bound.
- **Reset synchronizers.** The only cut is the asynchronous assertion: a
  false path to the clear or preset pins of the `_lmcdc_rst` stages, never
  from their outputs, so the paths between the stages and the recovery and
  removal paths from the last stage stay timed.
- **Launch registers (R154).** The first stage (`_lmcdc_s1`) and the
  capture register (`_lmcdc_dst`) are driven directly by a launch register
  of the source domain, named `s_<name>_lmcdc_src` and carrying the
  attributes of that role. Only a first stage may instead be driven
  directly by an input pin, for an asynchronous signal from outside the
  FPGA; it gets no delay requirement, since the pin has no clock. The
  asynchronous reset input of a reset synchronizer is not a launch: it may
  come from a pad or from a register of any domain.

## What each vendor bounds

T is the period of a clock of the crossing; min(T) is taken over every
clock that reaches the launch register or the destination register, so a
multiplexed clock counts with all its clocks.

| Vendor | Launch register to `_lmcdc_s1` / `_lmcdc_dst` | Bits of one launch register | Reset assertion |
| --- | --- | --- | --- |
| Vivado | `set_max_delay -datapath_only` min(T): the data path delay (clock skew ignored) | `set_bus_skew` min(T) | `set_false_path -to` `CLR`/`PRE` of `_lmcdc_rst` |
| Quartus | `set_max_delay` min(T) and `set_min_delay` 0 (setup and hold window, with clock skew), plus `set_net_delay -max` min(T) on the crossing nets (the routing delay, whatever the skew) | `set_max_skew` min(T) | `set_false_path -to` `clrn`/`prn` of `_lmcdc_rst` |
| Libero | `set_max_delay` and `set_min_delay 0` with `-ignore_clock_latency` from the `CLK` pins of `_lmcdc_src` to the `D` pins: the window [0, value] on the data path | the same window (conservative) | `set_false_path -to` `ALn` of `_lmcdc_rst` |
| Diamond | `MAXDELAY ... MIN 0 DATAPATH_ONLY` from the `_lmcdc_src` cells: the window [0, value] on the data path | the same window (conservative) | none: `BLOCK ASYNCPATHS` and unrelated clocks leave it untimed (below) |

Libero and Diamond take one consumer value per template section: the
smallest min(T) of the crossings of that section. A first stage driven by
an input pin has no launch register and gets no delay requirement on any
vendor.

## Roles of each unit

| Unit | Roles in the unit | Template sections to keep |
| --- | --- | --- |
| `lm_util_cdc_bits` | `_lmcdc_s1`, `_lmcdc_sn`; the launch register `_lmcdc_src` belongs to the consumer | `s1` |
| `lm_util_cdc_reset` | `_lmcdc_rst` | `rst` |

## AMD Vivado

Add `vivado/lm_util_cdc.tcl` as an unmanaged Tcl constraint file, read after
the file that defines the clocks and used for implementation only:

```tcl
add_files -fileset constrs_1 lm_util_cdc.tcl
set_property used_in_synthesis false [get_files lm_util_cdc.tcl]
set_property processing_order LATE [get_files lm_util_cdc.tcl]
```

In a non-project flow, run `read_xdc -unmanaged lm_util_cdc.tcl` after
`synth_design` and after the clocks. The file applies, per group of
registers (the bits of one signal of one instance):

- `set_max_delay -datapath_only` min(T) from the launch registers to the
  `D` pins of each `_lmcdc_s1` group (with `ASYNC_REG`) and each
  `_lmcdc_dst` group;
- `set_bus_skew` min(T) from each multi-bit `_lmcdc_src` group to the first
  stages and capture registers it drives, per destination clock set;
- `set_false_path -to` the `CLR` and `PRE` pins of the `_lmcdc_rst` stages.

The file first plans every constraint, then applies them. It tells input
ports from launch registers: a first stage driven by an input port is
logged as `input_port` and gets no delay requirement. It stops with an
`lmcdc:` error that names the registers, before applying anything, when no
clock reaches a register of a crossing (for example a clock generated in
the fabric without `create_generated_clock`), when an input port drives an
`_lmcdc_dst` register, or when an `_lmcdc_s1` register has no `ASYNC_REG`.
A register reached by several clocks gets the smallest period of all of
them, and the log names the clock set (`clk_m_a+clk_m_b`); a crossing
between registers of one clock is logged as `same_clock` and left to the
clock constraint. `::lmcdc::log` lists every planned entry, one per
command, and the file prints them with the prefix `LMCDC:`.

## Intel Quartus Prime

Add `quartus/lm_util_cdc.sdc` after the SDC file that defines the clocks
(the Timing Analyzer reads SDC files in the order of the assignments):

```tcl
set_global_assignment -name SDC_FILE clocks.sdc
set_global_assignment -name SDC_FILE lm_util_cdc.sdc
```

It works as the Vivado file, with `set_max_delay` and `set_min_delay 0`
(Quartus has no `-datapath_only`), `set_net_delay -max` min(T) on the
crossing nets, as the Intel FIFOs do, so that the routing delay is bounded
whatever the clock skew, `set_max_skew`, and `set_false_path -to` the
`clrn` and `prn` pins of the `_lmcdc_rst` stages. It finds the clocks of a
register by walking its clock network back to the clock targets
(generated and multiplexed clocks included). An `lmcdc:` error stops the
Fitter, which reads the file as a project SDC file. The applied
constraints appear as `LMCDC:` info messages.

## Microchip Libero SoC

Copy `libero/lm_util_cdc.sdc` into the project and edit it:

1. keep the sections of the roles that the design uses (table above);
2. set `<max_delay_ns>` of each section to the smallest min(T) of its
   crossings: `_lmcdc_src` to `_lmcdc_s1` for `s1`, `_lmcdc_src` to
   `_lmcdc_dst` for `dst`.

Sections `s1` and `dst` start at the `CLK` pins of the `_lmcdc_src` launch
registers, never at a clock: a clock that launches no crossing gets no
requirement, and neither does a first stage driven by an input pin. In a
design whose first stages are all driven by input pins (no `_lmcdc_src`
register at all), delete section `s1`: its `-from` collection would be
empty, which SmartTime reports as an SDC error. The pin-driven stages then
appear as unconstrained pins in the constraint coverage report of place
and route, which is expected.

Link it after the clock constraints for place and route and for timing
verification (`create_links -sdc`, `organize_tool_files` for
`PLACEROUTE` and `VERIFYTIMING`). Pins are written `<cell>/<pin>`: the
`<cell>:<pin>` form is an SDC error that stops place and route.

## Lattice Diamond

Copy the preferences of `diamond/lm_util_cdc.lpf` into the project LPF, or
add the file to the implementation, and edit it:

1. keep the sections of the roles that the design uses (table above);
2. set `<max_delay_ns>` to the smallest min(T_src, T_dst) of the crossings
   of each section.

The project LPF must contain `BLOCK ASYNCPATHS;`, which Diamond writes in
every new project: without it, LSE times the path from a reset pad into the
`_lmcdc_rst` stages. With it, reset synchronizers need no preference: TRACE
does not time a reset pad, and it does not time paths between unrelated
clocks.

**Related clocks.** When the reset source is a register of a clock that
TRACE relates to the clock of the synchronizer (same source, a
`CLKSKEWDIFF` or clocks of one PLL), TRACE times the assertion path into
the first stage. Block it from the consumer's own reset source only:

```text
BLOCK PATH FROM CELL "<consumer reset source>" TO CELL "*_lmcdc_rst*";
```

This removes only the assertion path; the paths between the stages and the
recovery paths stay timed. `BLOCK PATH TO CELL "*_lmcdc_rst*"` alone would
also remove the paths between the stages, and a later `MAXDELAY` cannot
time them again.

**GSR inference must be off** in every Diamond design that uses
`lm_util_cdc_reset`. With Diamond's default settings, Map may move a reset
onto the global set/reset network (GSR): the pin reset of a synchronizer,
or its synchronized output to the downstream registers. TRACE does not time
the GSR network, so the recovery and removal paths of that reset are no
longer checked. Set, in the active strategy:

| Strategy setting | Tcl (`prj_strgy set_value`) | Value |
| --- | --- | --- |
| Map Design: Infer GSR | `map_infer_gsr` | `False` (Map option `-noinferGSR`) |
| LSE: Force GSR | `lse_force_gsr` | `No` (default `Auto`) |
| Synplify Pro: Force GSR | `syn_force_gsr` | `False` (the default; never `True` or `Auto`) |

The map report must then show `Number of GSRs: 0` and no "GSR Usage"
section.

## Verification

`tools/synth/run_vendor_synth.py` loads these files in the cases
`cdc_bits`, `cdc_reset`, `cdc_clocks` (generated and multiplexed clocks,
Vivado and Quartus), `cdc_src_groups` (launch groups in two clock
domains, Vivado and Quartus), `cdc_reset_fanout` and `cdc_reset_related_block_from`
(Diamond):

- the procedural files must apply exactly the expected list of constraints,
  group by group with the bit counts, and stop with the expected error when
  a clock cannot be resolved (`neg_cdc_clocks_unresolved`);
- the templates are filled in as a consumer would; TRACE (setup and hold)
  and SmartTime (max and min) must constrain exactly the expected endpoint
  registers, the Libero coverage report must list exactly the expected
  pin-driven stages as unconstrained, and SmartTime must show their input
  pin paths without a requirement (N/C);
- every exception must be listed (scored by TRACE) and not ignored or
  overridden; on Quartus every net delay constraint must cover exactly the
  expected source and destination register pairs and meet its bound;
- Diamond cases with a reset synchronizer must use no GSR.

See `tools/synth/README.md`.
