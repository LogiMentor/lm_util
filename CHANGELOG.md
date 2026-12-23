# Changelog

## v0.2.1 - unreleased

### Added

- `lm_util_cdc_bits`: per-bit multi-flop synchronizer (`g_width`,
  `g_stages`), for levels and quasi-static bits.
- `lm_util_cdc_reset`: reset synchronizer with asynchronous assertion and
  synchronous release (`g_stages`, `g_arst_lvl`; output `rst_n_o`).
- Both units are self-contained (no dependency on other lm_util units),
  have no generic defaults and accept `g_stages` from 2 to 8; the data
  synchronizer stages (`_lmcdc_s1`, `_lmcdc_sn`) have no reset. Their registers carry the reserved
  name tokens `_lmcdc_s1`, `_lmcdc_sn` and `_lmcdc_rst` and one attribute
  block for every supported synthesis tool, including `syn_useioff = false`
  so that no stage is packed into an I/O register.
- LogiMentor CDC constraint files under `constraints/` for Vivado (Tcl),
  Quartus (SDC), Libero (SDC template) and Diamond (LPF template). They
  select registers by the name tokens only, so they keep working after a
  unit is copied and renamed, bound every crossing to min(T) of its clocks
  instead of cutting it, bound the skew of multi-bit launch registers, and
  cut only the asynchronous clear pins of the reset synchronizer stages.
  The Vivado and Quartus files tell input pins from launch registers, take
  every clock of a register into account (generated and multiplexed
  clocks; the smallest period wins) and stop with an `lmcdc:` error that
  names the registers when no clock reaches one; Quartus also bounds the
  crossing nets with `set_net_delay -max`. The Libero template starts at
  the clock pins of the launch registers, so a clock without a crossing
  and a first stage driven by an input pin get no requirement. Diamond has
  no active reset preference: `BLOCK ASYNCPATHS` in the project LPF is
  required, a commented recipe covers related clocks, and GSR inference
  must be off with `lm_util_cdc_reset`. See `constraints/README.md`.
- Coding standard: clock-domain crossing rules R150 to R156 (name tokens,
  copy and rename, attribute set per role, constraint rules with the
  single reset exception, launch registers, stable token contract, one
  constraint file per vendor per design).
- `sim/tb/tb_lm_cdc_pkg.vhd`: seeded random clocks (period, phase,
  jitter) for CDC testbenches; `sim/scripts/run.py --seed` sets the base
  seed.

### Changed

- The RTL in `src/` is valid both in VHDL-93 and in VHDL-2008 and uses only
  the standard IEEE packages (rule R140 of the coding standard; testbenches
  stay VHDL-2008). Three lines changed, with no change in behaviour:
  - `lm_util_pkg` no longer uses `ieee.std_logic_textio`, a Synopsys package
    in VHDL-93 that it did not use;
  - the loop in `f_gray2bin` (`lm_util_pkg`) runs over `v_a'high downto 0`
    instead of `v_a'length - 1 downto 0`, the same range;
  - the `gen_mux` generate of `lm_util_barrel_shifter` declares its range as
    `integer range 0 to 2**k-1`, the same range.

  The last two are syntax only: VHDL-93 does not accept a loop or generate
  bound of universal integer type that is not a literal or an attribute.
- Coding standard: new rule R140 with the VHDL-2008 constructs it excludes
  and their alternatives; R80 no longer recommends `process(all)` for RTL.

### Tools

- Vendor synthesis runner (`tools/synth/run_vendor_synth.py`):
  - new targets: Lattice Diamond with Synplify Pro and with LSE (ECP5), and
    Microchip Libero with Synplify Pro (PolarFire), with the same structural
    checks as Vivado and Quartus (synchronizer chains, no shift register,
    register count, no warning) and report completeness checks. Diamond
    cases run one at a time on a host (single-seat license);
  - constraint examples for Libero (`Libero (SDC):`) and Diamond
    (`Diamond (LPF):`): SmartTime checks the objects and lists the
    exceptions; TRACE must score items under every Diamond preference;
  - Vivado and Quartus fail a constraint example that another constraint
    overrides, such as clock groups (Vivado methodology check TIMING-24,
    Quartus exception status `Fully overridden`), and Quartus checks that
    `set_max_skew` is reported;
  - each target can set up its own tool environment (`env_script`,
    `env_unset`, `env`); every result records the host and the tool
    versions read from its logs; `summary.json` and `summary.md` record the
    source commit, whether the tree was clean before the first case and
    after the last one, and whether the campaign may be cited in "Verified
    on" (only a run from a clean tree, uninterrupted and not a dry run, in
    which every tracked case of every selected target ran once and
    passed);
  - warnings that a tool emits for the attributes of another tool can be
    allowed per tool (`[allowed_warnings]` in `cases.toml`);
  - a case declares the complete set of checks expected to fail
    (`expect_failed_checks`), each with a regex that its whole detail must
    match (exact counts, rows and statuses); any other failing check, or a
    declared one with another detail, fails the case, and the description
    gives the cause of every expected failure. A negative report case
    declares the checks its corruption invalidates: the original reports
    must pass the normal evaluation first, exactly these checks must report
    the expected error and every other check is judged as in a normal run.
    A case that expects a tool failure lists the complete set of error
    lines (`expect_tool_errors`, fatal and crash messages included) and
    the ordinary failure status (`expect_tool_status`); a tool terminated
    by a signal fails every case, also when a shell launcher reports it
    as 128 + N, and is never retried;
    a TRACE report must be complete and consistent: the setup and the hold
    analysis are validated on their own (summaries, timing score and
    cumulative slack, every preference with as many listed paths as it
    scores) and against each other and the final setup-and-hold summary,
    so a cut, spliced or edited report is rejected; constraints and
    positive preference checks must score in both analyses; an untimed
    Diamond path needs positive evidence of its declared reason
    (`because`: `BLOCK ASYNCPATHS`, unrelated clocks or a `BLOCK`
    preference) in both analyses, and a path timed in either analysis is
    never untimed; the Quartus project SDC holds the same clocks, groups and
    constraint commands as the constraint check; `[run] lock_dir` must be
    absolute; protected simulator environment names are compared without
    regard to letter case;
  - the Diamond netlist is traversed from the case top, and a synchronizer
    stage in the I/O logic fails its chain check also when its primitive is
    a slice flip-flop type (`FD1P3DX` in `<port>_MGIOL`); `preference_checks`
    check the score of single Diamond preferences;
  - each vendor command runs in its own process group: Ctrl-C, `SIGTERM`
    or `SIGHUP` stop and reap it (further signals deferred, then ignored),
    and the Diamond lock (host-wide, `/tmp` by default, a regular file of
    the running user, no symbolic link) is inherited by the vendor
    processes and never unlocked explicitly; exclusive (Diamond) targets
    run on POSIX hosts only; each campaign writes to a new, unique
    directory which, with both summaries, must be ignored by Git when it
    is inside the repository; a target environment without `PATH` needs
    absolute executables;
  - reference targets: Vivado 2024.1 (Artix-7), Quartus Prime Lite 25.1std
    (Cyclone V, previously MAX 10 with 23.1std), Diamond 3.14 (ECP5),
    Libero SoC 2026.1 (PolarFire);
  - new cases: a two-clock constraint fixture with examples for the four
    vendors, and Diamond cases that record how TRACE treats the asynchronous
    assertion of a reset synchronizer (see `tools/synth/README.md`);
  - cases `cdc_bits`, `cdc_reset`, `cdc_clocks` (generated and
    multiplexed clocks), `cdc_collision` (a wrapper whose instance labels
    contain reserved tokens), `cdc_src_groups` (two multi-bit launch
    groups in different clock domains, one of whose clocks is first
    resolved while the skew bounds are planned), `cdc_reset_fanout` and
    `cdc_reset_related_block_from` load the LogiMentor CDC constraint files
    (`constraint_files`, `constraint_roles`): the Vivado and Quartus files
    must apply exactly the constraints of the case's `constraint_log`,
    group by group with the bit counts, and on the fitted Quartus design
    every `set_net_delay` constraint must carry exactly the declared
    source and destination register pairs (`quartus_net_delays`) with its
    bound and no negative slack; the Libero and Diamond
    templates are filled in as a consumer would, checked like the
    constraint examples, and must constrain exactly the declared endpoint
    registers (`constraint_endpoints`) in both analyses of TRACE and
    SmartTime; the Libero coverage report must list exactly the declared
    pin-driven stages as unconstrained (`unconstrained_pins`), and
    SmartTime must show those input pin paths, and no other, without a
    requirement (N/C) in both analyses (`constraints:input_paths_nc`);
    `neg_cdc_clocks_unresolved` checks the `lmcdc:` error of both files;
  - Diamond cases with a reset synchronizer check that Map uses no GSR
    (`gsr:not_used`); `cdc_reset_fanout_gsr_default` records that with
    Diamond's defaults Map moves the synchronized reset onto GSR and TRACE
    no longer times its recovery paths;
  - every case with synchronizer chains checks that no stage sits in an
    I/O register (`chains:no_io_register`), and fails when it finds no
    chain register to check: Vivado after placement, Quartus in the Fitter
    pin panels, Diamond in the mapped netlist, Libero in the resource
    table of timing-driven place and route with I/O register combining on.
    The deprecated `lm_util_ccd_resync`, `lm_util_ccd_sync_bus` and
    `lm_util_async_reset` fail it with Synplify Pro for Lattice, as
    recorded in their cases.
- Simulation (`sim/scripts/run.py`), the elaboration checks
  (`sim/scripts/check_elab_failures.py`) and the VHDL standard check select
  GHDL and the vendor Questa editions by explicit absolute path in
  `tools/local_tools.toml` (required; nothing is taken from the `PATH`) and
  share one GHDL setup (library directories, version and backend checks,
  also with a `--ghdl` executable override, which checks the exact version
  token and the code-generator line). The `env` tables of the
  configuration may not set `PATH`, the library search path or `VUNIT_*`
  variables, the validated paths are set after them, and `run.py` checks
  that VUnit resolved the validated executable. Questa runs only when
  `vsim -version` succeeds, its first line is the exact banner of Questa
  Lattice OEM Edition or QuestaSim Pro Microchip Edition, and no other
  Questa or ModelSim product banner appears on stdout or stderr; any other
  simulator selection is rejected.
- Unit tests of the runner logic (`tools/tests/`, no vendor tool needed).

### CI

- The vendor synthesis dry run generates the scripts of every case for
  every example target, and the unit tests of `tools/tests/` run in the
  safety job.
- `tools/check_cdc_attrs.py` checks that every `lm_util_cdc_*` unit has
  the same attribute declaration block, that every `_lmcdc_` signal has a
  known role, and that each role carries exactly its attribute set.
- The GHDL jobs write an explicit `[ghdl]` configuration for the installed
  GHDL 6.0.0 (LLVM backend) instead of relying on the `PATH`.
- New job: `tools/check_vhdl_std.py` analyzes `src/` with GHDL `--std=93`
  and `--std=08`, without `-fsynopsys` or `-frelaxed`, and runs
  `ghdl --synth` on every entity in both standards with the generics of
  `tools/check_vhdl_std_generics.toml`. It fails at the first diagnostic
  with the file, the line and the standard.

## v0.2.0 - 2026-10-28

### Breaking Changes

- `lm_util_lfsr` rejects `g_data_w` outside 3..168 at elaboration with
  `severity failure` (`g_data_w must be in range 3 to 168`). Widths 1 and 2
  had no feedback taps and produced a constant zero; 0 failed at the first
  clock edge with an index error and negative widths without a message.
- `lm_util_lfsr` shows the effective seed on `rng_o` while reset is active:
  reset loads `seed_i` like `load_i`. It showed the constant 4327 truncated
  to `g_data_w` bits. The sequence after the release of reset and after a
  load is unchanged (checked against the v0.1.0 unit for every width 3..168
  except 102).
- `lm_util_lfsr` with `g_data_w = 102` uses the taps 102, 99, 97, 96 from
  the table of Ward and Molteno (University of Otago, Electronics Technical
  Report 2012-1). The previous taps, the XAPP052 row 102, 101, 36, 35, are
  not a primitive polynomial (it factors into degrees 3, 34 and 65) and some
  seeds repeated every 7 steps. The 102-bit sequence changes for every seed.
- `lm_util_lfsr` replaces a zero seed, the lock-up state of the XOR
  feedback, with all ones on reset and load. A zero seed kept the register
  at zero.
- `lm_util_lfsr` has no default initial value: before the first edge with
  reset or load `rng_o` is `'U'` in simulation (it was all zeros except bit
  0, then `'U'` after the first edge).
- `lm_util_lfsr` registers are renamed: the state is the signal `s_state`,
  which drives `rng_o`; the process variable `v_rand_tmp` and the output
  register `s_rng_reg` are gone. Timing constraints or debug probes that
  name them must be updated.

### Fixed

- `lm_util_lfsr` no longer reports `NUMERIC_STD.TO_SIGNED: vector truncated`
  on every clock edge with reset active for `g_data_w <= 13`, and Quartus no
  longer warns about an initialized variable in `f_lfsr`.
- `lm_util_pkg`: the comments of `f_int2slv`, `f_nat2slv`, `f_int2sl` and
  `f_slv2sl` describe the functions (they named other functions or wrong
  argument types). No code change.

### Changed

- `lm_util_lfsr` uses `g_data_w` flip-flops instead of `2 * g_data_w`
  (Vivado 2023.1 and Quartus Prime Lite 23.1std, 8 and 64 bits), and no
  longer uses `lm_util_pkg`. Its header and the user guide describe it as a
  Fibonacci LFSR with XOR feedback (it was called xorshift).
- `tools/check_lfsr_taps.py` checks that every `lm_util_lfsr` tap set is a
  primitive polynomial over GF(2) (irreducible, order `2^N - 1`), with the
  factors of `2^N - 1` in a data file that the script verifies; it runs in
  CI. It accepts only the exact form of `f_lfsr` (one XOR of `v_rand` bits
  per width, widths 3..168 in order) and of the shift in `f_lfsr_next`, and
  fails on anything else.
- Vendor synthesis runner: `registers` (flip-flop count) and `no_warnings`
  (no tool warning that names given sources) structural checks, with the
  same report completeness rule as the other checks (Vivado log included),
  and negative cases; new `lfsr_8` and `lfsr_64` cases.
- Test coverage: `tb_vu_lm_util_lfsr` runs with
  `vhdl_assert_stop_level = "warning"` and checks `lm_util_lfsr` against a
  reference model and against a test-only copy of the v0.1.0 unit (widths
  3, 4, 8, 13, 14, 32, 102, 168 in the fast regression, 3..168 in the full
  one), the period `2^N - 1` for widths 3..16 and the 102-bit seed that
  repeated every 7 steps; elaboration checks for the rejected widths.
- `sim/scripts/run.py` uses GHDL when `VUNIT_SIMULATOR` is not set; another
  simulator runs only when the variable names it. VUnit alone took the first
  simulator in the `PATH`, ModelSim before GHDL, and the GHDL flags were
  applied only when the variable was set to `ghdl`. The runner prints the
  simulator it uses and, for GHDL, the version and backend.

### CI

- The VUnit job uploads only `vunit_xunit.xml` and the `output.txt` of each
  test on every run, and the rest of the test output only when the job
  fails, without GHDL executables, objects and compiled libraries; both
  artifacts are kept 7 days. It uploaded the whole `vunit_out` on every run,
  about 400 MB, almost all of it GHDL executables.

## v0.1.0 - 2026-10-18

First tagged version.

### Breaking Changes

- CRC `match_o` is now a held level instead of a one-cycle idle-cleared pulse.
  It clears on reset, `init_i`, or the next checked data update. Designs that
  require a pulse should qualify or edge-detect it at the protocol boundary that
  marks the end of the CRC field.
- `lm_util_bitsum` output `bitsum_o` is now `f_ceil_log2(g_din_w + 1)` bits wide
  (one bit wider for power-of-two input widths), so the all-ones count no
  longer wraps to zero.
- `lm_util_counter` down direction now counts `g_wd_timer-1 .. 0` with reset
  loading `g_wd_timer-1` and the watchdog pulse on 0, symmetric to the up
  direction. Previously it underflowed from 0 through the full register range.
- `lm_util_pulse_stretch` input pulse is defined active high (`g_out_level`
  only sets the output polarity). Stretch mode now adds exactly
  `g_pulse_overlength` cycles after the input falling edge and is retriggered
  by a new rising edge; fixed-length mode produces a pulse also for
  `g_pulse_length = 1` and ignores edges arriving while the window is running.
- `lm_util_delay_pulse` and the `lm_util_delay_var` pulse architecture trigger
  on the pulse leading edge, so pulses wider than one clock cycle are delayed
  from their leading edge and an input held active beyond the delay cannot
  retrigger a second output pulse; reset drives the output to the inactive
  level of the configured polarity in every delay configuration. In the
  `lm_util_delay_var` pulse architecture `dv_o` pulses together with the
  delayed output pulse, consistent with the SRL architecture.
- `lm_util_delay_var` with `g_delay_max = 1` and `g_arch_type = C_LM_PULSE`
  follows the pulse architecture: leading-edge trigger, one-cycle output
  pulse with `dv_o`, inactive output level on reset. It was a plain register
  that reset the output to `'0'` and passed a held input through.
- `lm_util_delay_var` rejects any `g_arch_type` other than `C_LM_SRL` and
  `C_LM_PULSE` at elaboration, for every `g_delay_max` (the never-implemented
  "mem" architecture included). Previously `g_delay_max = 1` accepted any
  value.
- `lm_util_ccd_resync` stops elaboration with `severity failure` when
  `g_meta_levels < 2` (was `severity error`, which some flows only report).
  `lm_util_ccd_sync_pulse` now does the same for `g_delay_len < 2`.
- `lm_util_pkg` functions that returned wrong results now return the correct
  ones, which changes the result for callers that relied on the old values:
  - `f_div_ceil_2pwr` returns the next power of two for any ratio; it returned
    non-powers of two once the ceiling ratio needed more than 64 increments
    (ratios above about 128), and returns 1 for a ratio of 1 or less;
  - `f_smallest(t_natural_arr)` returns the smallest element instead of
    always 0, and `natural'high` for an empty array;
  - `f_is_power_of_two` returns `false` for 0 and negative inputs instead of
    failing;
  - `f_string_substr` no longer reports an error for valid substrings (the
    bounds check was inverted);
  - `f_string_format` follows a stated rounding contract: the exact binary
    value of the real is rounded to `precision` digits, exact halves away
    from zero. A literal is first the nearest real, so `9.9995` with
    precision 3 gives `"9.999"` (the real is 9.99949999999999938893...); it
    gave `"10.000"` by rounding the scaled product a second time. With
    precision 0 the result has no decimal point (`"3"` for 2.5); it was the
    truncated integer part followed by a rounding digit (`"2.1"` for 2.7).
    An integer part above `integer'high` or a precision above 9 stops with
    a failure instead of returning a wrong string; a magnitude of `2**31` or
    more is rejected before any intermediate computation. The exact rounding
    assumes IEEE 754 binary64 reals with every operation rounded on its own
    (verified with GHDL 6.0.0 LLVM).

### Fixed

- `lm_util_clock_measure`: the toggle synchronizer third stage sampled the
  first (possibly metastable) stage and the edge detector compared against it;
  the reported frequency missed the window-closing cycle (off by one). A
  reset no longer publishes a stale value: a measurement pending at the
  reset, the ready transition forced by the measured-domain reset (also when
  it arrives after the release because the measured clock is slow or
  stopped) and pre-reset values still in the synchronizer stages are ignored
  until the stages have been reloaded after the release. The synchronizer
  stages carry no reset logic, so synthesis tools see (and time) the whole
  chain.
- `lm_util_delay_var`: `dv_o` is now driven for `g_delay_max = 1` and in the
  pulse architecture (where it pulses with the delayed output); a runtime
  delay of 1 is supported in pulse mode.
- `lm_util_pkg`: `f_div_ceil(time, time)` no longer truncates sub-ns
  remainders; `f_string_format` carries a rounded-up fraction into the
  integer part (0.9995 with precision 3 gives `"1.000"`, it gave
  `"0.1000"`), formats any integer part up to `integer'high` (the value is
  not scaled by `10**precision` as a whole) and no longer rounds twice when
  the scaled fraction lands on a decimal half (`0.0065` with precision 3
  gives `"0.006"`); the unsupported-operation
  guard in `f_vector_tree` can actually fire.
- `lm_util_ccd_sync_bus`: the request edge detector tracks the
  resynchronized request during reset. A request held asserted across the
  input-domain reset release is not detected as a new rising edge, and a
  request whose resynchronized rising edge arrives on the first cycle after
  the release is transferred (it was dropped, so `out_rdy_o` never pulsed).
- `lm_util_clock_measure` publishes the first value after a reset only when a
  complete window has been measured: the first 1 s tick after the reset opens
  the window and the second one closes it (about 2 s after the release). It
  published the partial first window, counted from the reset release, at the
  first tick.
- Constraint examples: the Quartus and Lattice examples of `lm_util_ccd_resync`
  were not valid Tcl (`[0]` outside braces is a command substitution).

### Changed

- CRC checkers compare against the computed residue for transmitted CRC fields
  that include `xorout`.
- The parallel CRC reflected-input mode now reflects bits within each byte
  rather than reversing the whole input word.
- CRC engines support 4- to 64-bit polynomials.
- Synchronizer chains (`lm_util_ccd_resync`, `lm_util_ccd_sync_pulse`,
  `lm_util_async_reset`, `lm_util_clock_measure`, `lm_util_clock_mux`) carry
  synthesis attributes for all supported vendors so the flops stay discrete:
  `async_reg`/`shreg_extract` (Vivado), `syn_preserve`/`syn_srlstyle`
  (Synplify/LSE), and `altera_attribute` synchronizer identification
  (Quartus). The `lm_util_clock_mux` anti-glitch keep intent is expressed per
  tool (`keep` string for Vivado, `syn_keep` for Synplify/LSE and Quartus,
  which turns it into `IGNORE_LCELL_BUFFERS` and
  `REMOVE_REDUNDANT_LOGIC_CELLS` off). The Vivado and Quartus attributes are verified by vendor
  synthesis (Vivado 2023.1, Quartus Prime Lite 23.1std on MAX 10); the
  Synplify Pro / Lattice LSE attributes follow the vendor documentation but
  have not been verified with those tools, nor with Synplify Pro for
  Microchip Libero.
- CDC constraint examples: every CDC module header lists Vivado (XDC) and
  Quartus (SDC) constraints that select registers and pins by internal
  signal names only, so they apply to every instance and survive a library
  or entity rename. The user guide adds an example, the behavior of these
  constraints under asynchronous clock groups as observed with Vivado
  2023.1, and the verification status per tool.
- Vendor synthesis runner (`tools/synth/run_vendor_synth.py`): structural
  checks on the Vivado netlist (each synchronizer stage an `FD*` cell with
  `ASYNC_REG`, no SRL) and on the Quartus reports (chain identified as a
  user-specified synchronizer, no shift-register inference); negative cases
  that must fail each check; loading of the published constraint examples
  with a check for empty collections and ignored exceptions; a clear error
  when the configured Quartus family or device, or the Vivado part, is not
  installed. Report hints no longer scan the generated scripts, and a failed
  check always fails the run. A check that passes when something is absent
  (no SRL, no shift-register packing, no invalid or ignored exception) first
  requires an open, non-empty Vivado netlist or a complete and recognized
  Quartus report; otherwise it fails with an `LM_ERROR`, as does a check
  missing from the check report. A Quartus table panel that a check reads
  (register packing, exceptions summary, chain statistics, synthesis
  summary) must be complete when present: column header, data rows and
  closing border, with whole-line borders aligned with the rows. Only the
  register packing panel may be absent. Negative cases that empty or truncate a report, or gut
  the register packing panel, show it.
- Simulation: the reference simulator is GHDL 6.0.0 (LLVM backend), pinned
  in CI with `ghdl/setup-ghdl`; `vunit_hdl` is pinned to 4.7.1;
  `sim/scripts/check_elab_failures.py` checks that invalid generics and
  inputs that `f_string_format` cannot format stop elaboration with the
  intended message.
- Test coverage: counter down/load modes, pulse_stretch active-low output and
  unit lengths, delay_pulse multi-cycle pulses, delay_var unit delay max and
  pulse delay 1 (also in pulse mode with `g_delay_max = 1`, both pulse
  levels, and inputs held longer than the delay), bitsum power-of-two widths,
  clock_measure steady-state window and reset behavior (reset length and
  phase, slow and stopped measured clock), `f_string_format` (large values,
  carry, sign, precision 0, and exact reference vectors: 1500 in the fast
  and 20000 in the full regression), and a new `lm_util_ccd_sync_bus`
  testbench are now exercised; previously disabled failing configurations
  are re-enabled.
