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
- **Bounded delay, not a false path.** Every crossing gets a maximum delay of
  min(T_src, T_dst) that ignores the clock skew, from the launch register
  to the first stage (`_lmcdc_s1`) or to the capture register
  (`_lmcdc_dst`), and a minimum delay of 0 where the tool needs one.
- **Skew.** Vivado (`set_bus_skew`) and Quartus (`set_max_skew`) bound the
  skew between the bits of every multi-bit launch register to
  min(T_src, T_dst). Libero and Diamond have no register-to-register skew
  constraint: their [0, min(T)] window bounds the skew to min(T), a
  conservative bound.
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

- `set_max_delay -datapath_only` min(T_src, T_dst) from the registers of
  every other clock to the `D` pins of each `_lmcdc_s1` group (with
  `ASYNC_REG`) and each `_lmcdc_dst` group;
- `set_bus_skew` min(T_src, T_dst) from each multi-bit `_lmcdc_src` group to
  the first stages and capture registers it drives, per destination clock;
- `set_false_path -to` the `CLR` and `PRE` pins of the `_lmcdc_rst` stages.

`::lmcdc::log` lists the applied constraints, one entry per command, and
the file prints them with the prefix `LMCDC:`.

## Intel Quartus Prime

Add `quartus/lm_util_cdc.sdc` after the SDC file that defines the clocks
(the Timing Analyzer reads SDC files in the order of the assignments):

```tcl
set_global_assignment -name SDC_FILE clocks.sdc
set_global_assignment -name SDC_FILE lm_util_cdc.sdc
```

It applies the same constraints as the Vivado file, with `set_max_delay`
and `set_min_delay 0` (Quartus has no `-datapath_only`), `set_max_skew`,
and `set_false_path -to` the `clrn` and `prn` pins of the `_lmcdc_rst`
stages. The applied constraints appear as `LMCDC:` info messages.

## Microchip Libero SoC

Copy `libero/lm_util_cdc.sdc` into the project and edit it:

1. keep the sections of the roles that the design uses (table above);
2. in section `s1`, repeat the two lines for every clock that launches into
   `_lmcdc_s1` registers: `<src_clock>` is that clock and `<max_delay_ns>`
   is min(T_src, T_dst), with the shortest destination period when the
   clock crosses into several domains;
3. in section `dst`, set `<max_delay_ns>` to the smallest min(T_src, T_dst)
   of the `_lmcdc_src` to `_lmcdc_dst` crossings.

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

**GSR inference.** With Diamond's default GSR inference, Map may implement
the clear of one reset synchronizer through the global set/reset network
(the map report names the GSR reset signal). The assertion stays
asynchronous and the release still goes through the stages, but TRACE does
not time the GSR network. The synthesis cases turn GSR inference off when
they check the TRACE paths.

## Verification

`tools/synth/run_vendor_synth.py` loads these files in the cases
`cdc_bits`, `cdc_reset` and `cdc_reset_related_block_from` on Vivado,
Quartus, Libero and Diamond (Synplify Pro and LSE): the procedural files
must apply exactly the expected list of constraints, the templates are
filled in as a consumer would, and every exception must be listed (scored
by TRACE) and not ignored or overridden. See `tools/synth/README.md`.
