# Vendor Synthesis Smoke Tests

This directory contains a local-only synthesis campaign runner for FPGA vendor
tools. The goal is to verify that selected `lm_util` modules are accepted by
vendor synthesis and that sensitive structures are inferred as intended.

The campaign is not part of GitHub Actions because Vivado, Quartus, Libero and
Diamond are machine-specific and often licensed. The repo stores the test cases and the
runner; each developer or CI machine provides its local tool configuration.

## Files

| Path | Purpose |
| --- | --- |
| `run_vendor_synth.py` | Python runner, standard library only. |
| `cases.toml` | Versioned synthesis cases, structural checks and report hints. |
| `negative/` | Test-only entities for the negative cases; not part of the library. |
| `fixtures/` | Test-only entities for the constraint and Diamond reset cases; not part of the library. |
| `local.example.toml` | Example local tool/part configuration. |

## Quick Start

Copy the example config, edit tool paths and devices, then enable the targets
that exist on the local machine.

```sh
cp tools/synth/local.example.toml tools/synth/local.toml
python tools/synth/run_vendor_synth.py --config tools/synth/local.toml --list
python tools/synth/run_vendor_synth.py --config tools/synth/local.toml --dry-run
python tools/synth/run_vendor_synth.py --config tools/synth/local.toml
```

On Windows PowerShell:

```powershell
Copy-Item tools\synth\local.example.toml tools\synth\local.toml
python tools\synth\run_vendor_synth.py --config tools\synth\local.toml --list
python tools\synth\run_vendor_synth.py --config tools\synth\local.toml --dry-run
python tools\synth\run_vendor_synth.py --config tools\synth\local.toml
```

## Targets and Tool Environment

Each `[[targets]]` entry of the local configuration names a tool kind
(`vivado`, `quartus`, `diamond`, `libero`), its executable and its device
options (see `local.example.toml`). Vendor tools often need their own
environment, and the environments of two vendors may conflict (for example
a preloaded C++ runtime that one tool needs and another rejects). Each
target can therefore set up its own environment, used for that target only:

| Key | Effect |
| --- | --- |
| `env_script` | Shell script sourced (POSIX only) before the tool runs; the environment it leaves is used. |
| `env_unset` | Variables removed from the environment (applied first). |
| `env` | Variables set or replaced (applied last, in order). `~` and `$VAR` are expanded against the environment built so far (after `env_unset`, `env_script` and the previous entries), never against the runner environment; an undefined variable is an error. |
| `exclusive` | `true`: one case at a time on this host, across runner processes (POSIX only). |

Diamond targets are always exclusive: Diamond is commonly licensed for one
user, and a second run started while the first holds the seat fails
("Licensed number of users already reached"). The runner waits on a lock
file instead. The lock file lives in one host-wide directory (`/tmp`, or
`[run] lock_dir`), not in the per-user temporary directory; `lock_dir`
must be an absolute path (`~` is expanded), because a relative one would
give runners started from different directories different locks. Since
the lock file must belong to the user who runs the campaign, two users
cannot share one lock file: each uses a `lock_dir` of their own, which
serializes the runs of one user only. It is opened
without following a symbolic link and must be a regular file with a single
link, owned by the user who runs the campaign (a lock file of another user
is refused: set `[run] lock_dir` to a directory of your own); its mode is
set to 0600 on the verified descriptor. Each vendor command runs in its
own process group and inherits the locked descriptor, which the runner
closes but never unlocks: the lock stays held until the last vendor
process of the case exits, even if the runner is killed. On Ctrl-C,
`SIGTERM` or `SIGHUP` the runner stops and reaps the whole process group
of the running case (`SIGTERM`, then `SIGKILL` after 20 s) before it
writes the summary of the cases run so far; further termination signals
are deferred while the group is stopped, and then ignored. Processes that
a vendor tool leaves behind after a normal exit are stopped too.

Exclusive execution, and with it every Diamond target, is supported on
POSIX hosts only: on Windows such a case ends with status `error`. Windows
has no process-group cleanup either; there the runner stops only the
vendor process it started.

A Diamond target selects the synthesis engine with `synthesis = "synplify"`
or `synthesis = "lse"`; the two are separate flavors (`diamond_synplify`,
`diamond_lse`) that cases can address in `tools` and `expect_*_checks`,
next to the tool kind `diamond`. `strategy = { key = value }` adds Diamond
strategy settings (`prj_strgy set_value`), and a case can add its own with
`diamond_strategy`.

Every result records the host name and the exact tool versions read from
the logs of the case (`host` and `tool_version` in `summary.json`), and
`summary.md` starts with the host, the source and a table of the tool
versions per target. `summary.json` holds a `campaign` record and the
`results`. The record gives the commit of the checkout (`source_commit`,
read before the first case and again after the last one) and whether the
tree was clean both times (`source_clean`: no change and no untracked
file). `citable` is true only for a campaign that ran the tracked
`cases.toml` at one commit from a clean tree, with the normal evaluation,
without interruption and not as a dry run, and in which every case of the
tracked set that applies to each selected target ran exactly once and
passed its declared outcome: a skipped, errored, failed, `review`, missing
or repeated case makes it not citable. `targets` gives the tracked and
passed case counts per target, and `not_citable_because` lists the
reasons. Only a citable campaign may be cited in "Verified on". These results stay local (`vendor_synth_out/` is ignored by Git):
machine host names must not appear in the repository, so a result copied
into a committed file names the machine with a generic label, such as
"LogiMentor reference workstation".

## Results

Results are written below `vendor_synth_out/<timestamp>_<suffix>/` unless
overridden by `--out` or `[run] output_dir`. Each campaign gets a new
directory, created atomically with a unique suffix, so concurrent runs
never share one. The results record the host name and local paths: a
campaign directory inside the repository, and both summary paths in it,
must be ignored by Git (`vendor_synth_out/` is); the runner checks the
actual campaign directory, `summary.json` and `summary.md` against the
ignore rules (negated patterns included) and otherwise removes the new
directory and stops before it writes anything. Each target/case directory contains generated vendor scripts, logs,
reports, and a `case.json` descriptor. The top-level `summary.json` and
`summary.md` collect the run status, result directory, and a short failure note
when the vendor tool exits before reports are produced.

`vendor_synth_out/` is intentionally ignored by Git. These reports are local
evidence for the machine, tool version, license setup, and device family used
for the run. A failed tool startup or synthesis command may only produce
`stdout.log`, `stderr.log`, and vendor logs; utilization, timing, or inferred
resource reports appear only after the corresponding vendor flow completes.

Each case also generates a small VHDL wrapper with fixed generic values and
concrete top-level ports. This avoids relying on different vendor command-line
syntaxes for VHDL generics and prevents the logic from being optimized away as a
no-port design.

## Verified On

Only the five reference targets below have been run, on the LogiMentor
reference workstation (Linux 6.8), in one complete campaign on 2026-12-23
at commit `d7855fc` from a clean tree. `summary.json` of every target
records that commit with `source_clean` and `citable` true, and as many
passed cases as tracked cases. Every case passed on the first run: no
individual case needed a rerun or a retry. The commit that records this
section changes only this file.

Known tool behaviour, not part of the cited campaign: `diamondc`
sometimes crashes (signal 11) in `ncd2vdb` after Map. It happened twice
on 2026-12-20, on different cases, and in a first campaign at commit
`d7855fc` on 2026-12-23 on `diamond-ecp5-lse` / `ccd_resync_4ff`. The
runner fails every case whose tool is terminated by a signal, and that
campaign was not citable on `diamond-ecp5-lse`; the complete campaign
was run again on all five targets.

| Target | Tool versions (from the logs) | Device | Cases |
| --- | --- | --- | ---: |
| `vivado-artix7` | Vivado v2024.1 (64-bit), SW Build 5076996 | `xc7a35tcsg324-1` | 32 |
| `quartus-cyclonev` | Quartus Prime 25.1std.0 Build 1129 SC Lite Edition | `5CSEMA5F31C6` | 37 |
| `diamond-ecp5-synplify` | Diamond 3.14.0.75.2, Synplify Pro V-2023.09L-2 | `LFE5U-25F-6BG381C` | 37 |
| `diamond-ecp5-lse` | Diamond 3.14.0.75.2, LSE 3.14.0.75.2 | `LFE5U-25F-6BG381C` | 36 |
| `libero-polarfire` | Libero SoC 2026.1.0.17, Synplify Pro Y-2026.03M | `MPF100T-FCG484-1` | 26 |

The other targets of `local.example.toml` (`vivado-ultrascale`,
`quartus-max10`) are examples, not verified: the CI dry run only generates
their scripts (as for every target), which shows that the scripts can be
written, not that the tool accepts them or that any check passes. The
MAX 10 results of earlier versions were obtained with Quartus Prime Lite
23.1std and have not been repeated with 25.1std.

## Status Meaning

| Status | Meaning |
| --- | --- |
| `passed` | Tool returned success, every structural check passed and every report hint matched. With `expect_failed_checks`: exactly the declared checks failed, each with a detail that matches its regex as a whole. A `test_corrupt` case: the original reports passed the normal evaluation, exactly the declared checks report the expected `LM_ERROR` and every other check is judged as in a normal run. An `expect_tool_errors` case: the tool exited with the declared ordinary failure status (`expect_tool_status`) and its logs carry exactly the declared error lines. |
| `review` | Structural checks passed (or the case has none) but a report hint regex was not found. Inspect reports manually. |
| `failed` | Tool returned a non-zero exit code or was terminated by a signal (always a failure, whatever the case expects; a status of 128 + N from a shell launcher counts as signal N on POSIX), a structural check failed that the case does not declare, a declared failure has another detail, a report could not be evaluated (`LM_ERROR`), the check report is missing, incomplete or lists a check twice, or a negative case did not fail as declared. |
| `error` | Script generation failed (for example a missing extra file), or a case with checks has none for the tool of the target (restrict it with `tools`). |
| `skipped` | Tool executable was not found: an absolute path that does not exist, or a name not found in the `PATH` of the target environment (a target environment without `PATH` needs an absolute executable; the `PATH` of the runner is never searched). |
| `planned` | Generated in `--dry-run` mode. |

The run exits with a non-zero code when any case is `failed` or `error`.

Vivado intermittently fails on some Windows machines while reading its own
Tcl scripts or `.Xil` scratch files (`couldn't read file ...: No error`, or
`invalid command name "rt-undefined"` inside them). A case that fails this
way is run once more, and the first failure is kept under `retries` in
`summary.json`.

## Structural Checks

Cases may declare synchronizer `chains`, `no_shift_register = true`,
`registers = <n>` and `no_warnings = [<source>, ...]`. These checks never look
at the generated scripts:

- Vivado: after `synth_design`, a Tcl query on the netlist writes
  `reports/lm_checks.txt`. For each chain, the cells whose leaf name is
  `<signal>_reg`, `<signal>_reg[n]` or a packed `<signal>_reg[n]_srl<k>`
  must match the expected count (`chain:<label>:count`), be `FD*` cells
  (`chain:<label>:cell_type`) and carry `ASYNC_REG = TRUE`
  (`chain:<label>:async_reg`). `no_shift_register` requires no `SRL*` cell.
  `registers` requires as many `FD*` cells in the netlist as the case
  declares. `no_warnings` requires that no `WARNING:` or
  `CRITICAL WARNING:` line of `vivado.log` names one of the listed source
  files (matched by file name).
- Quartus: the flow runs Analysis & Synthesis, the Fitter and
  `report_metastability` in the Timing Analyzer, with a generated project
  SDC that holds the case `clocks` and the constraint commands of the
  case; the clocks are declared as asynchronous groups only when the case
  sets `constraint_clock_groups = true`. For
  each chain, the registers listed as synchronization registers must match
  the expected count (`chain:<label>:count`) and be identified as
  `User Specified` (`chain:<label>:synchronizer`), that is through the
  `SYNCHRONIZER_IDENTIFICATION` attribute. `no_shift_register` requires no
  `SHIFT_TAPS` row in the "Registers Packed Into Inferred Megafunctions"
  panel of the Analysis & Synthesis report. `registers` compares the
  `Total registers` row of the Analysis & Synthesis Summary with the case
  value. `no_warnings` requires that no `Warning (<id>)` or
  `Critical Warning (<id>)` message of the Analysis & Synthesis report names
  one of the listed source files.
- Diamond (Synplify Pro or LSE): the flow runs Synthesis, Translate and Map
  (and Place & Route and TRACE when the case has timing checks), then
  `ldbanno -noslice` writes a primitive-level netlist of the mapped design.
  The netlist is traversed from the case top, instance by instance (a
  module that is not instantiated contributes nothing, one instantiated
  twice contributes twice); ldbanno wraps each register primitive in a
  small module, and the register is the primitive of that wrapper. A chain
  register is an `FD1*`/`FL1*` slice flip-flop whose leaf name is the
  signal name with an optional index or the suffix that synthesis adds to
  a bit (`_i0`, `_78`, `_0__70` for LSE; `_0__i2` and `_1[[0__12` for an
  array of vectors). An I/O register fails
  `chain:<label>:cell_type`: an `IFS1*`/`OFS1*` primitive, or any register
  inside an I/O logic block (`<port>_MGIOL`, where the output register is
  an `FD1P3DX`). Synplify names a register packed into an I/O cell
  `<signal>io`, which is matched for that reason. `no_shift_register` requires that the Design Summary of
  the map report counts no SLICE as RAM, no distributed RAM, no shift
  register and no block RAM; `registers` compares its `Number of registers`.
  `no_warnings` reads the Synplify log (`@W:` lines) or the LSE log
  (`WARNING -` lines). LSE names the source file only in analysis warnings;
  its elaboration and optimization warnings name the instance path, so a
  warning naming the case instance (`\inst_dut/`) counts as well.
- Libero (Synplify Pro, PolarFire): the flow runs SYNTHESIZE, and
  PLACEROUTE and VERIFYTIMING when the case has constraint examples. The
  checks read the synthesized netlist `synthesis/lm_synth_top.vm`: a chain
  register is an `SLE` cell (a `RAM*` cell matching the chain fails
  `cell_type`), `registers` counts the `SLE` cells and `no_shift_register`
  requires no `RAM*` cell. `no_warnings` reads the Synplify log.

Every case with `chains` also checks that no synchronizer stage sits in an
I/O register (`chains:no_io_register`), where the routing from the pin or
to the first stage of the next domain is not under the control of the
constraints:

- Vivado: after the other checks, `opt_design` and `place_design`; every
  chain cell must be placed, and none on an `ILOGIC`/`OLOGIC` site (detail
  `placed=<n> io=<cells>`). The placer chooses the I/O registers, so the
  check runs on placed cells.
- Quartus: the `Input Pins` and `Output Pins` panels of the Fitter report
  must say `no` in every `Input Register`, `Output Register` and
  `Output Enable Register` cell (detail
  `registers=<n> io_registers=<n> pins=<pins>`, where `registers` counts
  the chain registers of the metastability report); a value other than
  `yes`/`no` or a missing or cut panel is an `LM_ERROR`.
- Diamond: no chain register is an `IFS1*`/`OFS1*`/`IFD1*`/`OFD1*`
  primitive or lies in an I/O logic block (detail
  `registers=<n> io=<registers>`).
- Libero: the flow also runs PLACEROUTE, timing driven with the case
  clocks and with I/O register combining on (`IOREG_COMBINING`, set after
  synthesis; place and route combines registers into I/O registers only in
  timing-driven mode). The resource table of the place-and-route log, which
  must state `I/O Register Combining : ON`, must count no
  `I/O Register Flip-Flops` (detail `registers=<n> io_registers=<n>`; the
  table gives a count only, so the whole design is checked).

On every tool a chain with no register found fails the check (`placed=0`,
`registers=0`): there is nothing to check.

Synplify warns (MT420, MT529) about clocks it has to infer, naming the
source file; the runner gives it the case clocks (`create_clock` in a
synthesis constraint file) for that reason. LSE gets none: from an LSE
constraint file it writes preferences of its own into the map input
(`BLOCK ASYNCPATHS`, `BLOCK RESETPATHS` and a `CLKSKEWDIFF` that relates
the clocks), which changes what TRACE times.

### Allowed warnings

The attribute block of a CDC unit carries the attributes of every tool,
and a tool may warn about the ones it does not know. The top-level
`[allowed_warnings]` table of `cases.toml` lists, per tool kind or flavor,
regular expressions of the warnings that `no_warnings` accepts; the check
detail counts them apart and lists the message identifiers of the others
(`warnings=<n> allowed=<n> ids=<id>,...`: `Synth 8-614` for Vivado, `10492`
for Quartus, `CG296` for Synplify, the leading words of the message for
LSE). Quartus warns (10335) about `async_reg`, `shreg_extract`,
`syn_srlstyle` and `syn_useioff`; the other tools accept the attribute
block without a warning.

### Report completeness

Some checks pass when something is absent: no SRL cell, no `SHIFT_TAPS`
row, no register identified other than `User Specified`, no invalid or
ignored exception. Before such a conclusion the runner shows that the
netlist or the report is complete; otherwise the check fails with an
`LM_ERROR` detail and the case fails, a negative case included:

| Check | Evidence required |
| --- | --- |
| Vivado `chain:*`, `no_shift_register`, `registers`, constraint checks | A synthesized design is open and has primitive cells. |
| Vivado `no_warnings` | `vivado.log` starts with the Vivado banner, contains `Synthesis finished with <n> errors, <n> critical warnings and <n> warnings.` and `synth_design completed successfully`, and ends with the exit of Vivado. |
| Vivado `constraints:listed`, `constraints:not_ignored` | The `report_exceptions` strings are not empty and carry the `Exceptions Report` heading; with no ignored rows, the ignored report states `No ignored timing exceptions found.` |
| Quartus `no_shift_register`, `registers`, `no_warnings` | The Analysis & Synthesis report starts with its title, lists the summary and messages panels in the table of contents, contains every panel of the table of contents, has a complete summary panel with a successful status, and ends with the end of processing. If the "Registers Packed Into Inferred Megafunctions" panel is present it must be a complete table (see below); a valid report without that panel, and without it in the table of contents, passes. |
| Quartus `chain:*` | The metastability report has the MTBF summary, as many chains as `Number of Synchronizer Chains Found`, a `Statistics` table, present and complete, for each chain, and each chain has its identification method and as many registers as its chain length. |
| Quartus `constraints:listed`, `constraints:valid` | The exceptions report states that no exceptions were found, or has a complete `Report Exceptions Summary` table. |
| Quartus `constraints:not_ignored` | The ignored-constraints report states `No constraints were ignored.` (pass) or lists ignored SDC commands (fail; the detail names each command with its targets). |
| Quartus `constraints:not_overridden` | As `constraints:listed`; a row whose status contains `overridden` fails, and the detail lists every such row as `<status>: <command> <from> -> <to>`. |
| Quartus `constraints:max_skew_reported` | The max skew report states `Nothing to report.` (fail, `report=empty`) or has a complete `Report Max Skew` table with a `set_max_skew` row. |
| Vivado `constraints:not_overridden` | The methodology report written by `report_methodology -checks {TIMING-24}` is parsed in Python: it must have its title, a summary that names the TIMING-24 check with a violation count, a closed summary table whose TIMING-24 row (if any) gives the same count, and a details section with its underline and one complete record per violation, numbered from 1 (identifier and severity, description, message with the overridden constraint position, related violations). Any violation fails; the detail gives the count and the overridden positions. |
| Diamond `chain:*` | The `ldbanno` netlist exists, is not empty, has the top module and at least one register below it (traversed from the top), and is closed (`endmodule`). Registers inside an I/O logic block (`<port>_MGIOL`), in a wrapper or directly, count as I/O registers. |
| Diamond `registers`, `no_shift_register`, `constraints:valid` | The map report starts with its title, has the Design Summary with every resource line read, reports 0 errors and ends with the run time summary. |
| Diamond `no_warnings` | Synplify: the log has the `#Build: Synplify` line, no `@E:` line and ends with the closing banner. LSE: the log has the version line, no `ERROR -` line and the LSE elapsed time. |
| Diamond constraint and `timing:*` checks | The setup and the hold analysis of the TRACE report are validated on their own: run header, report summary, clock-domain analysis, timing summary with timing errors, score, cumulative slack and coverage, every preference section with its items-scored line, as many listed paths as it scores (up to the item limit) and timing errors that add up to the summary. Both analyses must then agree (run header apart from the speed grade, global preferences, preferences and scores, listed paths within the item limit, clock domains, coverage) and match the final setup-and-hold summary, which must end the report with two complete rules. A cut, spliced or edited report fails every Diamond constraint and timing check. |
| Libero `chain:*`, `registers`, `no_shift_register` | The Synplify netlist exists, is not empty and has the top module with at least one cell, and the Synplify log is complete (as for Diamond). |
| Libero constraint checks | The SmartTime script wrote its check file with every expected check (objects and application of each constraint, and the listing); each missing check fails with an `LM_ERROR`. |
| Every case | `reports/lm_checks.txt` reports every check the case defines; a missing check is an `LM_ERROR`. |

A complete table panel is what Quartus Prime Lite 23.1std and 25.1std write: a border,
the expected column header, a border, at least one data row with as many
cells as the header, and a closing border (the summary panel is a two-column
property table without a header). A border is a whole line made of runs of
`-` between `+`, and every border and row has its separators in the same
columns. Quartus omits a table panel that has no rows, so a present panel
without rows is incomplete. A panel that keeps its title but lost its rows,
its header or its closing border, or has an invalid border, fails with
`LM_ERROR` (cases `neg_report_panel_empty`, `neg_report_panel_header_only`,
`neg_report_panel_unclosed`, `neg_report_panel_invalid_border`). Only the
register packing panel may be absent; a missing summary, exceptions summary
or chain `Statistics` panel is an `LM_ERROR` too (case
`neg_report_statistics_untitled`).

What the completeness check guarantees: a check that concludes an absence
reads a netlist or report that has the structure of a complete, successful
run as the tool versions of the "Verified on" table write it. An empty,
truncated or gutted report, a report in a format the runner does not
recognize, or a check missing from the check report fails the case instead
of passing it.

What it does not guarantee: that the content is the one the tool produced.
A report edited so that it stays structurally complete (for example a
`SHIFT_TAPS` row removed while other rows remain, or the packing panel
removed together with its table-of-contents entry) passes. The check
detects incomplete or damaged reports, not deliberate edits. Other tool
versions may write another format: the runner then reports `LM_ERROR`
rather than a result, and the format has to be checked before it is
accepted. The structural checks do not prove the synthesized function
either; they only show the inference of the checked structures.

### Expected failures and negative cases

A case that must make some checks fail declares the complete set of them
in `expect_failed_checks`, per tool kind or flavor (the flavor entry
wins), each with a regular expression that its whole detail must match:
the evidence of the intended condition, with exact counts, rows and
statuses, not just a failure. For example the fixture clock-group case
expects Quartus `constraints:not_overridden` to list exactly its four
exceptions, each `Fully overridden`, and the LFSR case expects the exact
register count and the exact list of warning identifiers of each tool.
Any failing check that is not declared fails the case, and so does a
declared one whose detail does not match; there are no name-only
allowances. The description of the case gives the cause of every
expected failure (it is written to `case.json`). An expectation that names
a check the tool does not report fails the case, so does a missing check
or an `LM_ERROR`.

Negative cases (`tags = ["negative"]`) use test-only entities under
`negative/` and `fixtures/`, compiled only for their own case through
`extra_files`. To see the checks fail as regular cases:

```powershell
python tools\synth\run_vendor_synth.py --config tools\synth\local.toml --tag negative --ignore-expected-failures
```

The `neg_report_*` cases check the report completeness. They synthesize a
real design, then `test_corrupt` empties, truncates or deletes one report
(after the tool run: a file of the case directory, such as the Quartus
Analysis & Synthesis report or `vivado.log`) or runs the checks without a
design or with an empty ignored-exceptions report (Vivado, inside the
script). Before the corruption the original reports must pass the normal
evaluation (the same checks and completeness validators as a normal run,
kept in `reports/lm_checks_original.txt`; Vivado checks the open design
and the ignored-exceptions report in its script, as
`test_corrupt:original`), and the corrupted report its own completeness
check; a report without the panel to corrupt fails the case with a
`test_corrupt:` message. `test_corrupt.invalidates` declares the checks
that the corruption invalidates: exactly these must report an `LM_ERROR`
that contains `expect_error`, and every other check must pass (or fail as
declared), so an unrelated failure or a missing check fails the case.
`test_corrupt` is meant for negative cases only.

A case that must fail in the vendor tool itself (for example
`neg_cdc_fixture_libero_pin_colon`, an SDC error that stops the Libero
flow) lists in `expect_tool_errors` the regular expressions of the
complete set of error lines of its logs, and in `expect_tool_status` the
ordinary failure exit status of the tool (1 for Libero). Each regex must
match a line, and every error line must match one of them, so an
unrelated fatal error fails the case. Error lines are the lines that
start with an error, fatal error or critical warning in any case
(`Error:`, `ERROR -`, `error:`, `FATAL:`, `Fatal Error`, `LM_ERROR`) and
the lines that report a crash anywhere (segmentation fault, core dump,
abnormal program termination, `Killed` from a shell), compared with
single spaces.

A vendor tool terminated by a signal fails every case. Some vendor tools
start through shell launchers that do not `exec` the real program: a
signal of the program then reaches the runner as exit status 128 + N
(137 for `SIGKILL`, 139 for `SIGSEGV`), which the runner treats as
signal N on POSIX. The termination of each command is classified as soon
as it exits, before any retry: a command terminated by a signal is never
retried. A transient failure (a file that could not be read, for
example) is retried once; the logs of the failed attempt are kept as
`stdout.attempt1.txt` and `stderr.attempt1.txt`, and its message is
recorded in `retries`.

The runner logic itself (evaluation of expected failures, report parsers,
netlist traversal, environment, output directories, lock and termination)
has unit tests that need no vendor tool:

```sh
python -m unittest discover -s tools/tests
```

A Quartus target whose family or device is not installed stops with an
`LM_ERROR` message naming the missing family or device; a missing Vivado part
is reported the same way.

## Constraint Example Checks

A case can list published constraint examples in `constraints`: a module
header (`"src/<module>.vhd"`, the commands under its `Vivado (XDC):`,
`Quartus (SDC):`, `Libero (SDC):` and `Diamond (LPF):` headings) or a user
guide block (`"docs/user_guide.md#name"`, the fenced block after a
`<!-- constraints: name -->` marker). Every tool the case runs on must find
an example, unless `constraint_tools` restricts the examples to some tool
kinds. The runner applies them on a timing netlist that defines only the
case clocks (and asynchronous clock groups when
`constraint_clock_groups = true`). For Quartus the project SDC, which the
fitter and the metastability report read, holds the same clocks, groups
and commands, so all three see the same timing. For Vivado and Quartus it checks:

- `constraint:<source>:<n>:objects`: every `get_*` collection of the command
  is non-empty, so a renamed signal is reported instead of silently matching
  nothing;
- `constraint:<source>:<n>:applied`: the command runs without a Tcl error;
- `constraints:listed`: `report_exceptions` lists one exception per
  `set_false_path`/`set_max_delay`/`set_min_delay`/`set_multicycle_path`;
- `constraints:not_ignored`: no exception is ignored
  (Vivado `report_exceptions -ignored`, Quartus `report_sdc -ignored`);
- `constraints:not_overridden`: no exception is overridden by another
  constraint, such as clock groups or a false path (Vivado methodology
  check TIMING-24; Quartus exceptions whose status is `Fully overridden` or
  `Partially overridden`, which `report_sdc -ignored` does not list);
- `constraints:valid` (Quartus): no exception has status `Invalid`;
- `constraints:bus_skew_reported` (Vivado, examples with `set_bus_skew`):
  `report_bus_skew` lists the constraint;
- `constraints:max_skew_reported` (Quartus, examples with `set_max_skew`):
  `report_max_skew` lists a `set_max_skew` row.

For Libero the examples go into the SDC file of Place and Route and Verify
Timing (the SDC of synthesis defines the clocks only); a SmartTime script
then checks `objects` (each collection has objects), `applied` (Libero
stops the flow on an SDC error, so a run that reaches the script applied
every command) and `constraints:listed` (the rows of `list_false_paths`,
`list_max_delays`, `list_min_delays` and `list_multicycle_paths`). The SDC
file names a pin `<cell>/<pin>`; the `<cell>:<pin>` form is an SDC error
(SDC0021, SDC0023, case `neg_cdc_fixture_libero_pin_colon`), while the
SmartTime Tcl API matches `<cell>:<pin>`, so the objects check rewrites the
separator of its own queries.

For Diamond the examples are preferences appended to the LPF of the case
(after a `FREQUENCY` preference per case clock and the case `lpf_lines`):

- `constraint:<source>:<n>:applied`: TRACE lists the preference;
- `constraint:<source>:<n>:scored`: every occurrence of the preference
  scores at least one item. Preferences that cover the same paths are
  scored under the last one only, and the others show `0 items scored`
  (case `neg_cdc_fixture_lpf_overlap`): this is why a design must contain
  exactly one LogiMentor CDC constraint file per vendor;
- `constraints:valid`: the map report shows no preference syntax or
  semantic error.

A Diamond case can also check single paths in the TRACE report:
`timing_untimed` and `timing_timed` list `{ label, from, to }` patterns
(shell wildcards on the source and destination names of the report); a
path listed under a timing preference is timed, a path listed under a
`BLOCK` preference is not. An absent path is not proof that it is
untimed: each `timing_untimed` entry declares in `because` why TRACE
leaves it untimed, and the complete report must state that reason:

| `because` | Evidence in the TRACE report |
|---|---|
| `asyncpaths` | `BLOCK ASYNCPATHS` is among the global preferences in force (a path from a pad). |
| `unrelated` | The clock-domain analysis reports the transfer between the two clock ports of `clocks = [source, destination]` as not reported because the domains are unrelated. |
| `blocked` | A `BLOCK` preference lists the path as blocked. |

Both analyses must agree: a path listed under a timing preference in one
analysis only, or evidence stated in one analysis only, fails the check
with an `LM_ERROR`. A constraint or a positive `preference_checks` entry
must score items in the setup and in the hold analysis (detail
`items_scored=setup:<n> hold:<n>`); a `MAXDELAY ... MIN` preference is
therefore checked for both its maximum and its minimum delay.

`preference_checks` lists preferences of
`lpf_lines` that TRACE must report, `{ label, preference, scored }` with
`scored = "positive"` (every occurrence scores items: applied) or
`"zero"` (present, but every occurrence scores 0 items: overridden), as
check `preference:<label>`.

### CDC constraint files

A case with `constraint_files = true` loads the LogiMentor CDC constraint
files of `constraints/` (see `constraints/README.md`) for the roles in
`constraint_roles` (`s1`, `dst`, `rst`), in addition to its other
constraints:

- Vivado and Quartus: the procedural file is one item,
  `constraint:lm_util_cdc:file:applied` (it loads without a Tcl error)
  and `constraint:lm_util_cdc:file:log`: the list `::lmcdc::log` of the
  constraints it applied must equal `constraint_log.vivado` or
  `constraint_log.quartus` of the case, entry by entry. Each entry names
  the register group (`group=`), the clock sets (`clk_m_a+clk_m_b` for a
  multiplexed clock) and the bit counts (`from=`, `to=`), so the log is
  the exact set of constrained endpoints: a missing, duplicated or
  changed constraint, a wrong value or a wrong count fails. The log is
  compared as a multiset: the order of the entries is irrelevant, and each
  entry counts as many times as it occurs. The order of application
  carries no meaning, because the CDC constraints do not overlap: each
  path from a launch register group to a first-stage or capture group
  gets exactly one set of commands, and the reset false paths end at pins
  that no other command constrains. Input ports
  (`input_port`) and same-clock pairs (`same_clock`) are logged without a
  constraint. A case whose file must stop with an `lmcdc:` error declares
  an empty log and the expected failure of `applied`
  (`neg_cdc_clocks_unresolved`), or, on Quartus, where the error stops the
  Fitter, the expected tool errors (`neg_cdc_clocks_unresolved_quartus`).
  The exceptions of the log count towards `constraints:listed`; Quartus
  reads the file as an `SDC_FILE` after the project SDC. With
  `set_net_delay` in the log, the case declares `quartus_net_delays`: one
  group per `set_net_delay` entry, with its `bound` and its exact
  `"source -> destination"` register pairs, written from the design (level
  names without entities, `/` separators). The groups must agree with the
  log in bound and net count. `constraints:net_delay_met` reads
  `report_net_delay` on the fitted design: each constraint with its bound
  and the source and destination of every net must match one declared
  group exactly, each pair as many times as declared, with no negative
  slack. A pair of the same clock, or one bus bit listed twice in place of
  another, fails even though the bounds and counts are unchanged.
- Libero and Diamond: the template is filled in as a consumer would. The
  runner keeps the sections of the listed roles, and `<max_delay_ns>` is
  the shortest case clock period. The resulting commands are labelled
  `lm_util_cdc:<n>` and checked like constraint examples (`objects`,
  `applied`, `listed`; `applied` and `scored` on Diamond). An unknown
  placeholder or a missing section is an error.
- `constraints:endpoints` (Libero and Diamond, roles `s1` or `dst`): the
  registers constrained by the template must be exactly
  `constraint_endpoints.<key>` of the case (keys `libero`,
  `diamond_synplify`, `diamond_lse`, or `diamond`). On Diamond, the
  destinations listed under the template preferences, in the setup and in
  the hold analysis, with as many listed paths as items scored. On Libero,
  `list_paths` (CSV) between every ordered pair of case clocks
  (`reports/smarttime_cdc_paths.txt`): every path into an `_lmcdc_`
  register must start at the `CLK` pin of an `_lmcdc_src` register, with a
  required time equal to the template value in the max analysis and equal
  to the hold time (a 0 ns minimum delay) in the min analysis.
- `constraints:unconstrained` (Libero): the `_lmcdc_` pins that the
  place-and-route constraint coverage report lists as setup and as hold
  unconstrained must be exactly `unconstrained_pins` of the case, such as
  the first stage driven by an input pin, which gets no CDC delay
  requirement (R154).
- `constraints:input_paths_nc` (Libero, roles `s1` or `dst`): the paths
  from input pins into `_lmcdc_` registers, from `list_paths` of every case
  clock (external setup in the max analysis, external hold in the min
  analysis, `reports/smarttime_input_paths.txt`) and from the External
  Setup sets of the timing report, must end exactly at
  `unconstrained_pins`, each with no required time and no slack (N/C).
  Every entry counts: a pin listed twice in one source fails if either
  entry has a required time or a slack, and a numeric slack fails even
  without a required time. The coverage report alone does not show it: with the earlier template, whose
  s1 window started at the case clocks, SmartTime gave the input pin path
  the CDC bound while the coverage report still listed the pin as
  unconstrained (archived in `tools/tests/data/libero/defective_cdc_bits/`).

`clock_lines.vivado` and `clock_lines.quartus` add clock commands after
the case clocks, such as `create_generated_clock` for a clock divided or
multiplexed in the fabric (`cdc_clocks`); such a case lists its tools.
`clock_line_exceptions.<tool>` declares the exception rows these commands
add to `constraints:listed` (Vivado lists a physically exclusive clock
group as one row per direction).

Cases can also restrict themselves to some tools with `tools`, and an
observation case can list checks that must pass in `expect_passed_checks`
next to the ones that must fail.

The regex fields (`expect_*_regex`) are hints on the vendor `.rpt`/`.srr`/`.mrp`
reports only. They can turn a passing case into `review`, never into
`passed`, and are not a substitute for the structural checks.

## Information Reports

Some reports are archived without a check, as information for a reviewer:
the CDC report of Synplify Pro for Libero (`reports/info_synplify_cdc.csv`)
and the SmartTime CDC report (`reports/info_smarttime_cdc.txt`). Their
classification of the crossings is not compared with an expected table.
`summary.md` lists them per case.

## Diamond: Asynchronous Reset Assertion

The cases `diamond_rst_*` (fixture `fixtures/lm_synth_diamond_rst.vhd`)
record how TRACE treats the asynchronous assertion of a reset synchronizer
whose stages carry the `_lmcdc_rst` token, cleared by a pad or by a
register of another clock:

| Case | Setting | Assertion paths into `_lmcdc_rst` | Paths between the stages, recovery from the last stage |
| --- | --- | --- | --- |
| `diamond_rst_default` | Diamond defaults: `BLOCK RESETPATHS; BLOCK ASYNCPATHS;` in the LPF, GSR inference | not timed | timed |
| `diamond_rst_gsr_off` | defaults, GSR inference off | not timed | timed |
| `diamond_rst_gsr_off_no_block` | no `BLOCK` preference, GSR inference off | LSE: the pad path is timed; Synplify: not timed | timed |
| `diamond_rst_related` | defaults and `CLKSKEWDIFF` between the two clocks | the path from the other clock is timed | timed |
| `diamond_rst_related_block_cell` | as above and `BLOCK PATH TO CELL "*_lmcdc_rst*"` (scores items) | not timed | recovery timed; the paths between the stages of both synchronizers are blocked too |
| `diamond_rst_related_block_cell_retime` | as above and a `MAXDELAY` between the stages | not timed | the `MAXDELAY` is reported with 0 items scored: the `BLOCK` wins |

The paths between the stages are checked for each synchronizer
(`rst_stages`, `pad_rst_stages`), and the `BLOCK` and `MAXDELAY` of the
last two cases are checked with `preference_checks`.

Findings:

- Between unrelated clocks TRACE does not time the assertion path from a
  register of the other clock: no preference is needed for it.
- A pad source is removed by `BLOCK ASYNCPATHS`, which Diamond writes in
  the LPF of every new project and Synplify adds to the preferences it
  generates. Without it, an LSE design times the pad path into the reset
  stages.
- Clocks that TRACE relates (a `CLKSKEWDIFF`, or clocks derived from one
  source) make the assertion path from the other clock timed. The only
  rename-robust preference found that removes it is
  `BLOCK PATH TO CELL "*_lmcdc_rst*"`, which also removes the paths
  between the stages; a `MAXDELAY` cannot time those again, and a
  `BLOCK PATH FROM CLKNET ... TO CELL ...` is a syntax error. Diamond
  accepts a pin only as a physical component pin (`BLOCK COMP ... PIN`),
  which is not stable across designs.
- `BLOCK RESETPATHS` does not remove any of these paths.

The LogiMentor Diamond constraint file therefore has no active reset
preference. For related clocks it gives a commented recipe that blocks the
path from the consumer's own reset source only:
`BLOCK PATH FROM CELL "<consumer reset source>" TO CELL "*_lmcdc_rst*";`.
The case `cdc_reset_related_block_from` (fixture
`fixtures/lm_synth_cdc_reset.vhd`, Synplify Pro and LSE) checks that this
preference scores items in both analyses, that the assertion path from the
other clock is blocked, and that the paths between the stages and the
recovery paths stay timed; `cdc_reset` checks the same timed paths with
unrelated clocks and a pad source, where TRACE times no assertion path.

With the default GSR inference, Map can implement the clear of a reset
synchronizer, or its synchronized output, through the global set/reset
network, which TRACE does not time. GSR inference off is therefore
mandatory with `lm_util_cdc_reset` (`constraints/README.md`). Every Diamond
case whose design contains a reset synchronizer (`lm_util_cdc_reset` or
`_lmcdc_rst` stages in its files) checks `gsr:not_used` in the map report:
`Number of GSRs: 0` and no GSR control signal (detail
`gsrs=<n> inferred=<signal>`). `cdc_reset_fanout` (fixture
`fixtures/lm_synth_cdc_reset_fanout.vhd`) drives the asynchronous reset of
64 registers from `rst_n_o`: with GSR inference off the check passes and
TRACE times the recovery paths from the last stage, in setup and hold. The
observation case `cdc_reset_fanout_gsr_default` runs the same design with
Diamond's defaults: Map makes the synchronized reset the GSR control
signal and TRACE times no recovery path any more (its two expected
failures). In `diamond_rst_default` Map takes the pin reset instead.

## Sensitive Cases

The initial campaign focuses on modules where vendor behavior matters:

- `lm_util_delay` and `lm_util_delay_srl`: shift-register/SRL inference.
- `lm_util_delay_var`: SRL and pulse/counter architectures.
- CDC synchronizers (`lm_util_ccd_resync`, `lm_util_ccd_sync_bus`,
  `lm_util_ccd_sync_pulse`, `lm_util_async_reset`, `lm_util_clock_measure`,
  `lm_util_clock_mux`): structural chain checks, tag `cdc`.
- `lm_util_lfsr` (8 and 64 bits): exactly `g_data_w` registers and no tool
  warning naming `src/lm_util_lfsr.vhd`, tag `lfsr`.
- The four-vendor constraint fixture (`cdc_fixture_constraints`) and the
  Diamond reset cases, tag `cdc`.

The CDC units to be deprecated (`lm_util_ccd_*` except `lm_util_ccd_switch`,
and `lm_util_async_reset`; issue "Deprecate lm_util_ccd_* clock-domain-crossing units and lm_util_async_reset") publish Vivado and Quartus
constraint examples only;
their cases check the constraints on those two tools
(`constraint_tools`) and the structure on all four. Synplify Pro for
Lattice packs a synchronizer stage driven by a top-level port into an
input register (`IFS1P3DX`), and a stage that drives a top-level port into
the output register of the I/O logic (`FD1P3DX` in `<port>_MGIOL`); its
message FX164 suggests `syn_useioff`. `chain:<label>:cell_type` fails on
`lm_util_ccd_resync`, `lm_util_ccd_sync_bus` and `lm_util_async_reset`
with that tool, recorded as expected (with the I/O register as evidence)
because these units are not changed. The constraint fixture carries
`syn_useioff = false` on its synchronizer stages.
- Negative cases for each kind of check, tag `negative`.

Add new cases to `cases.toml` when a module gains a vendor-sensitive
implementation or when a bug is found in a specific family/tool combination.
