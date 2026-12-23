## VHDL Coding Standard

## 1. Scope

This coding standard applies to:

* Synthesizable RTL (default)
* Behavioral models (explicitly marked)
* Testbenches (explicitly marked)

The goal is to produce readable, consistent, review-friendly VHDL with predictable synthesis and simulation behavior.

---

## 2. Guidelines

### 2.1 Naming & Style

* **G10** Use lowercase letters for all HDL keywords and names, except constant names.
* **G20** Clock signal names shall use a consistent prefix: `clk_*`.
* **G30** Reset signal names shall use a consistent prefix: `rst_*`. Default reset is **active-low synchronous**, e.g. `rst_n_i`.
* **G40** Names should be less than 20 characters long.
* **G50** Input ports shall be named `<name>_i`.
* **G60** Output ports shall be named `<name>_o`.
* **G70** Input/output ports shall be named `<name>_io`.
* **G80** Generics shall be named `g_<name>`.
* **G90** Signals shall be named `s_<name>`.
* **G100** Variables shall be named `v_<name>`.
* **G110** Architectures shall be named `a_<name>`.
  * Typical usage: `a_rtl` (synthesizable), `a_behav` (behavioral), `a_tb` (testbench)
* **G120** Types shall be named `t_<name>`.
* **G130** Constants shall be named `C_<name>` and shall be written in uppercase.
* **G140** Functions shall be named `f_<name>`.
* **G150** Procedures shall be named `p_<name>`.
* **G160** Each instance shall be labeled `inst_<name>`.
* **G170** Use `(x downto 0)` for VHDL buses.
* **G180** Use `(0 to x)` for VHDL arrays.
* **G190** Use **named association** for generic and port mappings; positional association is forbidden.
* **G200** Each process shall be labeled `proc_<name>`.
* **G210** Each generate block shall be labeled `gen_<name>`.
* **G220** Indentation shall be set to **2 spaces**.
* **G230** Put entity and architecture, or package and package body, in the same file.
* **G240** Format each source file with aligned assignments and consistent code beautification.
* **G250** Each source file shall have an appropriate header at the top of the file.

### 2.2 File Header Template

```vhdl
--=============================================================================
-- Module Name : <module_name>
-- Library     : -
-- Project     : -
-- Company     : LogiMentor Srl
-------------------------------------------------------------------------------
-- Description:
--  <functional description>
--  <clock/reset assumptions>
--  <interface notes>
-------------------------------------------------------------------------------
```

---

## 3. Rules

### 3.1 Language & Synthesis Rules

* **R10** Use IEEE types only. Use `std_logic`, `std_logic_vector`, `signed`, and `unsigned` from `ieee.numeric_std`. Do not use `bit` or `bit_vector`. Enumerated types are allowed for FSMs.
* **R20** Functions shall reference only arguments and local variables. Avoid multiple exit points and multiple return statements.
* **R30** Avoid embedded synthesis commands, except `synthesis translate_off/on`.
* **R40** Avoid hard-coded numeric literals and vector dimensions. Use generics for architectural parameters. Use package constants for complex modules.
* **R50** Avoid mixing positive-edge and negative-edge triggered flip-flops. Avoid gating, inverting, or multiplexing clock signals unless explicitly required.
* **R60** FSMs shall be coded using a **single clocked process** and an enumerated state type.
* **R70** Do not use delay constants in RTL code.
* **R80** Sensitivity lists shall be complete and shall not contain unnecessary signals. In RTL list the signals explicitly: `process(all)` is VHDL-2008 only (see R140) and is allowed in testbenches.
* **R90** Prefer signals over variables for synthesizable logic.
* **R100** Avoid default initialization. When an initial value is required, use a reset.
* **R110** Avoid latch inference.
* **R120** Outputs of hierarchical blocks shall be registered whenever possible. Avoid combinational outputs.
* **R130** Structural and behavioral descriptions shall not be mixed in the same file as much as possible.
* **R140** The RTL of reusable libraries (`src/` of lm_util and the units copied from other IP) and the synthesis test tops shall be valid both in VHDL-93 and in VHDL-2008: they shall analyze with GHDL `--std=93` and `--std=08` without `-fsynopsys` or `-frelaxed`. Use only the standard IEEE packages (`std_logic_1164`, `numeric_std`, `math_real`) and `std.textio`; Synopsys packages (`std_logic_arith`, `std_logic_unsigned`, `std_logic_signed`, `std_logic_textio`) are forbidden. Do not use as identifiers the words that VHDL-2008 reserves (`context`, `force`, `release`, `parameter`, `default` and the PSL words `assume`, `assume_guarantee`, `cover`, `fairness`, `property`, `restrict`, `restrict_guarantee`, `sequence`, `strong`, `vmode`, `vprop`, `vunit`). Testbenches and reference models may use VHDL-2008. `tools/check_vhdl_std.py` checks `src/` in CI.

  Common VHDL-2008 constructs excluded by R140, with an alternative valid in both standards:

  | VHDL-2008 only | Valid in VHDL-93 and VHDL-2008 |
  | --- | --- |
  | `process(all)` | `process(a_i, b_i, s_sel)`, every signal read |
  | Reading an `out` port: `cnt_o <= cnt_o + 1;` | Internal signal: `s_cnt <= s_cnt + 1;` and `cnt_o <= s_cnt;` |
  | Matching operators: `if (a ?= b) = '1' then`, `case?`, `select?` | `if a = b then`; decode don't-care bits explicitly |
  | Implicit condition: `if valid_i then` | `if valid_i = '1' then` |
  | Unary reduction: `and v`, `or v`, `xor v` | `f_vector_and(v)`, `f_vector_or(v)`, `f_vector_xor(v)` from `lm_util_pkg` |
  | Conditional assignment in a process: `s <= a when sel = '1' else b;` | `if sel = '1' then s <= a; else s <= b; end if;` |
  | `if ... generate` with `elsif`/`else`, `case ... generate` | One `if ... generate` per condition, with complementary conditions |
  | Loop or generate bound of non-literal universal integer type: `for i in v'length - 1 downto 0`, `for j in 0 to 2**k - 1 generate` | `for i in v'range`; `for i in v'high downto 0` when `v` is declared `(n - 1 downto 0)`; `for j in integer range 0 to 2**k - 1 generate` |
  | Sized bit-string literal: `8x"0F"` | `x"0F"` or `std_logic_vector(to_unsigned(15, 8))` |
  | `std_ulogic_vector` and `std_logic_vector` used interchangeably | `std_logic_vector` only (R10) |
  | `to_string`, `to_hstring`, `context` declarations, `/* */` comments | Testbenches only; in RTL, `--` comments and the `lm_util_pkg` string helpers |

### 3.2 Clock Domain Crossing Rules

These rules let a unit be copied and renamed into another library while one
constraint file per vendor keeps covering every crossing. They apply to the
`lm_util_cdc_*` units and to any design that uses their constraint files
(`constraints/` of lm_util).

* **R150** Every register of a clock-domain crossing carries exactly one reserved name token, as the suffix of its signal name `s_<name>_lmcdc_<role>`:

  | Token | Register |
  | --- | --- |
  | `_lmcdc_src` | Launch register in the source domain. |
  | `_lmcdc_s1` | First synchronizer stage: its D input comes from another clock domain. |
  | `_lmcdc_sn` | Further synchronizer stages after `_lmcdc_s1`. |
  | `_lmcdc_dst` | Multi-bit capture register in the destination domain, loaded with an enable from a synchronized control. |
  | `_lmcdc_rst` | Reset-synchronizer stages: their asynchronous clear or preset comes from another domain or a pad. |

  `_lmcdc_` is reserved: a token signal contains it exactly once, and no other identifier of a design that uses the CDC constraint files contains it, whatever its kind (signal, port, constant, type, instance, label, process, generate, entity, architecture, package or library). The constraint files select by these names, so an instance or wrapper named `inst_lmcdc_rst` would put its own registers into a selection. `tools/check_cdc_attrs.py` checks every file of `src/`.
* **R151** Copying and renaming a CDC unit changes only library, entity, file, architecture and instance names. Token signals keep their names, roles and attributes. Token registers are plain signals (`std_logic`, `std_logic_vector` or an array of `std_logic_vector`), never record fields or ports.
* **R152** Every token register carries the complete attribute set of its role, written in the source as VHDL attributes; each tool reads the ones it knows and ignores the others. The declarations are the same in every unit and `tools/check_cdc_attrs.py` checks in CI that every token signal of `src/lm_util_cdc_*.vhd` has exactly the set of its role:

  | Role | Vivado | Quartus (`altera_attribute`) | Synplify Pro and LSE |
  | --- | --- | --- | --- |
  | `_lmcdc_s1` | `async_reg "TRUE"`, `shreg_extract "no"`, `iob "FALSE"` | `SYNCHRONIZER_IDENTIFICATION FORCED`, `AUTO_SHIFT_REGISTER_RECOGNITION OFF`, `DONT_MERGE_REGISTER ON`, `PRESERVE_REGISTER ON` | `syn_preserve true`, `syn_srlstyle "registers"`, `syn_allow_retiming false`, `syn_replicate false`, `syn_useioff false` |
  | `_lmcdc_sn` | as `_lmcdc_s1` | as `_lmcdc_s1` without `SYNCHRONIZER_IDENTIFICATION` | as `_lmcdc_s1` |
  | `_lmcdc_rst` | as `_lmcdc_s1` | as `_lmcdc_s1` with `SYNCHRONIZER_IDENTIFICATION FORCED_IF_ASYNCHRONOUS` | as `_lmcdc_s1` |
  | `_lmcdc_src` | `keep "TRUE"` | `DONT_MERGE_REGISTER ON`, `PRESERVE_REGISTER ON` | `syn_preserve true`, `syn_allow_retiming false`, `syn_replicate false` |
  | `_lmcdc_dst` | none (never `keep`, R154) | `DONT_MERGE_REGISTER ON`, `PRESERVE_REGISTER ON` | `syn_preserve true`, `syn_allow_retiming false`, `syn_replicate false` |

  `SYNCHRONIZER_IDENTIFICATION FORCED` goes on the first stage only: on every stage, Quartus reports each later stage as a chain of its own. `iob "FALSE"` and `syn_useioff false` keep the stages out of I/O registers, also when a stage drives or is driven by a top-level port.
* **R153** CDC constraints select registers only by token (Vivado also by `ASYNC_REG` for the synchronizer stages), never by library, entity, instance, `REF_NAME` or `SCOPED_TO_REF`; the procedural files match the token in the register leaf name only. Every crossing from a launch register to an `_lmcdc_s1` or `_lmcdc_dst` register is bounded by min(T), the smallest period of every clock that reaches its launch or destination registers, so that a multiplexed clock counts with all its clocks:

  | Vendor | Crossing | Bits of one launch register |
  | --- | --- | --- |
  | Vivado | `set_max_delay -datapath_only` min(T): the data path delay, clock skew ignored | `set_bus_skew` min(T) |
  | Quartus | `set_max_delay` min(T) and `set_min_delay 0`: a setup and hold window with clock skew; and `set_net_delay -max` min(T) on the crossing nets: the routing delay, whatever the skew | `set_max_skew` min(T) |
  | Libero | `set_max_delay` min(T) and `set_min_delay 0` with `-ignore_clock_latency`, from the `CLK` pins of the `_lmcdc_src` registers: the window [0, min(T)] on the data path | the same window, a conservative bound |
  | Diamond | `MAXDELAY ... MIN 0 ns DATAPATH_ONLY` from the `_lmcdc_src` cells: the window [0, min(T)] on the data path | the same window, a conservative bound |

  The Libero and Diamond templates take one consumer value per section, the smallest min(T) of its crossings. A first stage driven by an input pin (R154) gets no delay requirement on any vendor. The procedural Vivado and Quartus files stop with an `lmcdc:` error, before applying anything, when no clock reaches a register of a crossing or an input pin drives an `_lmcdc_dst` register. No false path, no `set_clock_groups` and no other cut between two domains with `_lmcdc_` crossings: Vivado and Quartus let the cut override the bounded delays without an error. The single exception is the assertion of a reset synchronizer: a false path to the asynchronous clear or preset pins of the `_lmcdc_rst` stages, never from their outputs, so that the recovery and removal paths from the last stage stay timed. Diamond needs no preference for it (`BLOCK ASYNCPATHS` in the project LPF, unrelated clocks); with related clocks the consumer blocks only its own reset source: `BLOCK PATH FROM CELL "<reset source>" TO CELL "*_lmcdc_rst*";`. A Diamond design with an `_lmcdc_rst` synchronizer turns GSR inference off (`map_infer_gsr = False`, `lse_force_gsr = No`, `syn_force_gsr = False`): TRACE does not time a reset that Map moves onto the global set/reset network.
* **R154** The D input of every `_lmcdc_s1` and `_lmcdc_dst` register is driven directly by an `_lmcdc_src` register of the source domain, with no combinational logic in between. The one exception applies to `_lmcdc_s1` only: an asynchronous signal from outside the FPGA may come directly from an input pin (it has no clock, so the constraint files set no delay requirement on it). An `_lmcdc_dst` register is always driven by an `_lmcdc_src` register. The asynchronous reset input of an `_lmcdc_rst` synchronizer is not a launch in this sense: it may come from a pad or from a register of any domain, needs no `_lmcdc_src`, and its assertion path is the single exception of R153. Every launch register carries `_lmcdc_src` and its attribute set, including Vivado `keep "TRUE"`, which stops Vivado from merging equal launch registers of different instances. `keep` never goes on `_lmcdc_dst`: Vivado then moves the capture enable into a LUT on the D input. `lm_util_cdc_bits` has no launch register of its own: the consumer provides it, named and attributed as above.
* **R155** The token contract is stable across versions: a token never changes its role and a role never changes its constraint, so units copied from lm_util at different commits share one constraint file per vendor in the same design. New roles may be added; a copied unit records the origin commit in its header.
* **R156** A design uses exactly one LogiMentor CDC constraint file per vendor, the newest among its copied units, even when several IPs embed `lm_util_cdc_*` units. A second copy duplicates or overrides the exceptions; Diamond scores overlapping preferences only under the last one and reports 0 items for the others.

---

## 4. Additional Mandatory Conventions

### 4.1 Project & File Organization

* One synthesizable entity per RTL file.
* File name shall match the entity name.
* Recommended directory structure, basic example:

  * `src/`   : RTL sources
  * `sim/`   : testbenches and simulation scripts
  * `docs/`  : documentation
* Shared types and constants shall be placed in dedicated packages.

### 4.2 Libraries and Use Clauses

* Use only required libraries.
* Preferred order:

  1. `ieee.std_logic_1164`
  2. `ieee.numeric_std`
  3. Project-specific packages
* Non-standard arithmetic packages are forbidden.

### 4.3 Port List Conventions

* Ports shall be ordered as follows:

  1. Clock and reset
  2. Inputs
  3. Outputs
  4. Inouts
* Group related interfaces and add short comments (e.g. AXI, streaming, memory).

### 4.4 Synchronous Process Style

* Use one rising-edge process per clock domain.
* Resets are synchronous unless explicitly stated otherwise.
* Use a consistent structure:

  * Default assignments for registered signals
  * Conditional logic (`if`, `case`) after defaults
  * Complete `case` statements with `when others =>`

### 4.5 Combinational Logic

* All outputs shall be assigned default values at the beginning of the process.
* No implied memory or latches are allowed.
* Avoid using combinational process as much as possible, prefer synchronous processes.

### 4.6 Numeric and Conversion Rules

* All arithmetic shall be performed on `signed` or `unsigned` types only.
* Conversions between types shall be explicit and local.
* Use `resize()` for width adaptation.
* Conversion to/from `std_logic_vector` shall only occur at module boundaries.

### 4.7 Clock Domain Crossing (CDC) and Reset Hygiene

* No unsynchronized signals shall cross clock domains.
* Single-bit signals shall use synchronizer flip-flops.
* Multi-bit signals shall use proper handshakes or FIFOs.
* Reset domain assumptions shall be clearly documented and respected.
* Crossings follow the CDC rules R150 to R156 (section 3.2): use the `lm_util_cdc_*` units and the constraint files of lm_util instead of hand-written synchronizers and per-instance constraints.

### 4.8 Assertions and Defensive Coding

* Use `assert` statements to detect invalid generics.
* Assertions intended only for simulation may be wrapped with `translate_off/on`.

### 4.9 Testbench Conventions

* Testbench entity naming: `tb_<dut_name>`.
* Testbench architecture: `a_tb`.
* Testbenches shall be self-checking; waveform inspection alone is not sufficient.
* Clock and reset generation shall be isolated in clearly named processes.

### 4.10 Formatting Rules

* Maximum recommended line length: 120–140 characters.
* Prefer one declaration per line when readability improves.
* Align `=>` in port maps and `<=` in grouped assignments where practical.

---

## 5. Compliance

All new code shall comply with this standard. Deviations must be justified and documented in code comments or design notes.
