# LogiMentor VHDL Utility Library

[![CI](https://github.com/LogiMentor/lm_util/actions/workflows/ci.yml/badge.svg)](https://github.com/LogiMentor/lm_util/actions/workflows/ci.yml)

Reusable, vendor-independent VHDL utility blocks used across LogiMentor FPGA
designs.

The library is intentionally small and practical: common counters, delays,
clock-domain-crossing helpers, CRC engines, encoders, multiplexers, arbiters,
and package-level helper functions live together in one `lm_util_lib` VHDL
library.

## Repository Layout

| Path | Contents |
| --- | --- |
| `src/` | Synthesizable VHDL sources and `lm_util_pkg.vhd`. |
| `sim/tb/` | VUnit self-checking testbenches. |
| `sim/scripts/run.py` | VUnit regression runner. |
| `docs/user_guide.md` | Module reference, instantiation examples, generic configuration, and compile flows. |
| `docs/LM_VHDL_coding_standard.md` | LogiMentor VHDL coding standard. |
| `tools/synth/` | Local vendor synthesis smoke-test runner. |
| `.github/workflows/ci.yml` | GitHub Actions regression using GHDL and VUnit. |

## Documentation

- [User guide](docs/user_guide.md): module functionality, instantiation
  template, generic configuration notes, simulation flow, synthesis compile
  examples, and local vendor synthesis report generation.
- [Changelog](CHANGELOG.md): release notes and compatibility notes.
- [Vendor synthesis smoke tests](tools/synth/README.md): local Vivado, Quartus,
  Libero and Diamond campaign runner.
- [VHDL coding standard](docs/LM_VHDL_coding_standard.md): style rules used by
  this repository.

## Modules

| Module | Description |
| --- | --- |
| `lm_util_async_reset` | Asynchronous reset assertion with synchronous release. To be deprecated (see below). |
| `lm_util_barrel_shifter` | Configurable barrel shifter / rotator. |
| `lm_util_bitsum` | Population count helper. |
| `lm_util_ccd_resync` | Multi-stage clock-domain resynchronizer. To be deprecated (see below). |
| `lm_util_ccd_switch` | Cross-clock-domain level switch helper. |
| `lm_util_cdc_bits` | Per-bit multi-flop synchronizer for levels and quasi-static bits. |
| `lm_util_cdc_reset` | Reset synchronizer: asynchronous assertion, synchronous release. |
| `lm_util_ccd_sync_bus` | Handshaked bus transfer across clock domains. To be deprecated (see below). |
| `lm_util_ccd_sync_pulse` | Pulse transfer across clock domains. To be deprecated (see below). |
| `lm_util_clock_gen` | Simulation-oriented clock divider/generator. |
| `lm_util_clock_measure` | Frequency measurement helper. |
| `lm_util_clock_mux` | Clock mux using clock-gating style logic. |
| `lm_util_counter` | Configurable counter/watchdog helper. |
| `lm_util_crc_par` | Parallel CRC engine. |
| `lm_util_crc_ser` | Serial CRC engine. |
| `lm_util_debouncer` | Input debouncer. |
| `lm_util_delay` | Fixed delay line. |
| `lm_util_delay_pulse` | Delayed pulse generator. |
| `lm_util_delay_srl` | SRL-style fixed delay line. |
| `lm_util_delay_var` | Variable delay line. |
| `lm_util_edge_detector` | Rising/falling edge detector. |
| `lm_util_encoder` | One-hot to binary encoder. |
| `lm_util_lfsr` | Fibonacci LFSR pseudo-random sequence generator (3 to 168 bits). |
| `lm_util_mux` | Generic multiplexer. |
| `lm_util_mux_or` | OR-combining multiplexer. |
| `lm_util_pri_arbiter` | Fixed-priority arbiter. |
| `lm_util_pulse_stretch` | Pulse stretcher. |
| `lm_util_rr_arbiter` | Round-robin arbiter. |
| `lm_util_tick_gen` | Periodic tick generator. |
| `lm_util_pkg` | Shared constants, types, and utility functions. |

Planned deprecation: `lm_util_ccd_resync`, `lm_util_ccd_sync_bus`,
`lm_util_ccd_sync_pulse` and `lm_util_async_reset` are to be deprecated
(issue "Deprecate lm_util_ccd_* clock-domain-crossing units and
lm_util_async_reset"). `lm_util_ccd_switch` is a single-clock unit and is
not affected. Until then these units are kept unchanged.

## Clock-Domain Crossing Units

The `lm_util_cdc_*` units are self-contained: one file each, with no
dependency on other lm_util units or on `lm_util_pkg`, so that an IP can
copy a single file. Their synchronizer registers carry reserved name tokens
(`_lmcdc_s1`, `_lmcdc_sn`, `_lmcdc_rst`) and one attribute block that every
supported synthesis tool reads (Vivado, Quartus, Synplify Pro for Lattice
and Microchip, LSE); the timing constraints of `constraints/` select the
registers by these tokens only. Copy and rename them as rules R150 to R156
of the [coding standard](docs/LM_VHDL_coding_standard.md) describe: rename
the library, entity and file, keep the token signal names and the
attribute block, and record the origin repository and commit in the
header. A design uses exactly one LogiMentor CDC constraint file per
vendor, also when several IPs embed these units (see
[constraints/README.md](constraints/README.md)).

The generics have no defaults. For `g_stages` (2 to 8), 2 is the normal
choice; use 3 for clock rates near the device limit or a tight MTBF
requirement: each extra stage adds a full destination period of settling
time to the metastability resolution, at the cost of one more cycle of
latency. The data synchronizer stages (`_lmcdc_s1`, `_lmcdc_sn`) have no
reset; they settle within `g_stages` edges of a running clock. The stages
of `lm_util_cdc_reset` (`_lmcdc_rst`) are cleared asynchronously by its
reset input.

### `lm_util_cdc_bits`

Each bit of `src_data_i` crosses into the `clk_dst_i` domain through
`g_stages` flip-flops of its own (`g_width` 1 to 1024).

- Ports: `clk_dst_i`, `src_data_i(g_width-1 downto 0)`,
  `dst_data_o(g_width-1 downto 0)`.
- Latency: `g_stages` destination edges after the input changes, one more
  when the change falls too close to an edge.
- Use it for levels, quasi-static flags and slow single-bit signals. The
  bits are synchronized independently: bits that change together can
  appear on different destination edges, so it is not suitable for a bus
  or a counter. A level must stay stable for at least two destination
  periods to be seen.
- Every bit must come directly from a launch register of the source domain
  that the consumer names `s_<name>_lmcdc_src` and gives the `_lmcdc_src`
  attributes (rule R154), or, for an asynchronous signal from outside the
  FPGA, directly from an input pin; a pin-driven bit gets no delay
  requirement. A design whose bits all come from input pins deletes the
  `s1` section of the Libero template.
- Constraint sections: `s1`.

### `lm_util_cdc_reset`

Asynchronous assertion, synchronous release of a reset in the `clk_i`
domain.

- Generics: `g_stages` (2 to 8), `g_arst_lvl` (active level of `arst_i`).
- Ports: `clk_i`, `arst_i`, `rst_n_o` (active low).
- `rst_n_o` goes low as soon as `arst_i` is active, without a clock edge,
  and goes high on the `g_stages`-th rising edge of `clk_i` after the
  release (one edge later when the release falls too close to an edge).
- `arst_i` may come from a pad or from any clock domain. `rst_n_o` is
  driven by the last stage, a register of the `clk_i` domain, so the
  recovery and removal paths of the logic it resets stay timed.
- Constraint sections: `rst`. The only cut in the constraint files is a
  false path to the asynchronous clear pins of the stages. Diamond needs no
  preference when the project LPF contains `BLOCK ASYNCPATHS`; see
  `constraints/README.md` for related clocks.
- Lattice Diamond: GSR inference must be off (`map_infer_gsr = False`,
  `lse_force_gsr = No`, `syn_force_gsr = False`). With the default
  settings Map can move `arst_i` or `rst_n_o` onto the global set/reset
  network, which TRACE does not time.

## Verification

The regression is based on VUnit and self-checking testbenches. The default
`fast` level is intended for CI; `full` enables broader parameter sweeps.

```sh
python -m pip install -r requirements.txt
python sim/scripts/run.py --level fast --clean --output-path vunit_out
```

To run the extended sweep:

```sh
python sim/scripts/run.py --level full --clean --output-path vunit_out
```

The runner uses GHDL by default and prints the simulator it uses (for GHDL
also the version and backend). Questa runs only in the vendor editions of
Lattice Diamond and Microchip Libero (`--questa lattice`,
`--questa microchip`); any other simulator is rejected. Every simulator is
selected by explicit absolute path in the local file
`tools/local_tools.toml`, never from the `PATH`; the file is required (see
the user guide, Simulation). CI writes such a file for the GHDL it
installs.

The GitHub Actions workflow runs the fast regression with GHDL and uploads the
xUnit report and the test logs as an artifact (the full test output, without
executables, only when the job fails). It also runs `tools/check_lfsr_taps.py`, which
checks that every `lm_util_lfsr` tap set is a primitive polynomial, and
`tools/check_vhdl_std.py`, which checks that `src/` is valid VHDL-93 and
VHDL-2008 (see [VHDL Standard](#vhdl-standard)).

Vendor synthesis smoke tests for Vivado, Quartus, Libero, and Diamond are defined under
`tools/synth/`. They run locally only, using a machine-specific tool/device
configuration, and collect synthesis reports for SRL, CDC, and clocking-sensitive
modules.

## Local Safety Hooks

Install the development dependencies and enable pre-commit before contributing:

```sh
python -m pip install -r requirements-dev.txt
pre-commit install
pre-commit run --all-files
```

The safety hook checks tracked files for generated outputs, private keys,
credential-like assignments, private IPs, machine-local paths, and legacy
internal markers before they reach the public repository.

## VHDL Standard

The synthesizable sources in `src/` are valid both in VHDL-93 and in
VHDL-2008, use only the standard IEEE packages and avoid vendor primitives
(rule R140 of the [coding standard](docs/LM_VHDL_coding_standard.md)). The
VUnit testbenches use VHDL-2008 constructs such as context clauses, and the
regression compiles everything with VHDL-2008.

CI checks the rule with `tools/check_vhdl_std.py`: it analyzes `src/` with
GHDL `--std=93` and `--std=08` (without `-fsynopsys` or `-frelaxed`) and runs
`ghdl --synth` on every entity in both standards, with the generics of
`tools/check_vhdl_std_generics.toml`. GHDL is never taken from the `PATH`:
the check uses the `[ghdl]` installation of `tools/local_tools.toml` (see
the user guide, Simulation); `--ghdl <absolute path>` replaces only its
executable, and `--std 93` checks one standard only. To run it locally:

```sh
python tools/check_vhdl_std.py
```

Some modules rely on portable inference patterns for shift registers, CDC
register chains, or clocking structures. Use the local vendor synthesis smoke
tests to confirm the intended implementation on each FPGA family and tool
version.

## Reset Strategy

Most utility cores use active-low synchronous reset. `lm_util_cdc_reset`
(and the older `lm_util_async_reset`, to be deprecated) is the exception:
it accepts an asynchronous reset input and releases reset synchronously in
the target clock domain.

## License

Licensed under the Apache License, Version 2.0. See `LICENSE`.

Maintained by [LogiMentor](https://www.logimentor.com/).
