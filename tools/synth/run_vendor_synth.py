# SPDX-License-Identifier: Apache-2.0

"""Run local vendor synthesis smoke tests and collect reports.

The runner is intentionally local-only: FPGA vendor tools are large,
licensed, and machine-specific. This script keeps the campaign definition in
the repository while leaving tool paths, parts, and enabled targets to a local
configuration file.

Targets: Vivado, Quartus, Lattice Diamond (Synplify Pro or LSE) and
Microchip Libero (Synplify Pro). Each target may set up its own tool
environment; Diamond cases run one at a time on a host.

Cases may declare structural checks (synchronizer chains, no shift-register
inference, register count, no tool warning naming given sources). Vivado
checks query the synthesized netlist from Tcl and read the Vivado log; Quartus
checks read the Analysis & Synthesis report and the Timing Analyzer
metastability report; Diamond checks read the map report, a primitive
netlist written by ldbanno and the synthesis log; Libero checks read the
Synplify netlist and log. Each check writes one line to reports/lm_checks.txt
and any failing check fails the case.

Cases may also load the constraint examples published in the module headers
and in the user guide: every collection in them must match objects, and the
resulting exceptions must be listed by the tool and neither ignored nor
overridden (Diamond: every preference scores items in TRACE). Diamond cases
can check single paths of the TRACE report.

Every result records the host and the tool versions read from its logs.
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import dataclasses
import datetime as dt
import fnmatch
import json
import os
import platform
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError as exc:  # pragma: no cover - Python < 3.11 helper
    raise SystemExit("Python 3.11 or newer is required for TOML support.") from exc


REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CASES = Path(__file__).with_name("cases.toml")
DEFAULT_CONFIG = Path(__file__).with_name("local.example.toml")
CHECKS_FILE = Path("reports") / "lm_checks.txt"
# Vivado writes its Tcl checks here; the runner adds the log and methodology
# checks and writes the complete list to CHECKS_FILE
VIVADO_TCL_CHECKS = Path("reports") / "lm_checks_tcl.txt"
QUARTUS_PROJECT = "project"
# Tool failures that are not caused by the design and go away on a rerun:
# Vivado intermittently fails to read its own Tcl scripts or its .Xil scratch
# files on some Windows machines ("couldn't read file ...: No error"), or
# fails inside those scripts with an undefined realtime command.
TRANSIENT_FAILURES = [re.compile(r"^couldn't read file "), re.compile(r'^invalid command name "rt-undefined"')]
ATTEMPTS = 2
CASE_KEYS = {"name", "entity", "category", "generics", "ports", "tags", "description"}


@dataclass(frozen=True)
class Target:
    name: str
    tool: str
    executable: str
    enabled: bool
    options: dict[str, Any]


ENV_VAR = re.compile(r"\$(?:\{(\w+)\}|(\w+))")


def expand_env(value: str, env: dict[str, str], where: str) -> str:
    """value with ~ and $VAR/${VAR} expanded against env (not the runner environment)."""

    def lookup(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        if name not in env:
            raise ValueError(f"{where}: undefined variable ${name} in '{value}'")
        return env[name]

    if value.startswith("~"):
        home = env.get("HOME")
        if not home:
            raise ValueError(f"{where}: '~' in '{value}' needs HOME")
        value = home + value[1:]
    return ENV_VAR.sub(lookup, value)


def target_environment(target: Target) -> dict[str, str]:
    """Environment of the vendor tool processes of a target.

    Built from the runner environment: the names of env_unset are removed,
    then env_script (a POSIX shell script, as the vendor setup scripts) is
    sourced and the resulting environment is taken, then the env table is
    applied in order. Each target gets its own environment, so tools whose
    setup scripts conflict (library preloads, license variables) run in one
    campaign. Values of env may use ~ and $VAR: they are expanded against
    the environment built so far (after env_unset, env_script and the
    previous entries), never against the runner environment, and an
    undefined variable is an error.
    """
    env = dict(os.environ)
    for name in target.options.get("env_unset", []):
        env.pop(name, None)
    script = target.options.get("env_script")
    if script:
        if os.name == "nt":
            raise ValueError(f"Target {target.name}: env_script is supported on POSIX hosts only")
        path = Path(os.path.expanduser(script))
        if not path.is_file():
            raise ValueError(f"Target {target.name}: env_script not found: {path}")
        proc = subprocess.run(
            ["bash", "-c", 'source "$1" >/dev/null 2>&1 || exit 3; env -0', "lm_env", str(path)],
            env=env,
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            raise ValueError(f"Target {target.name}: sourcing {path} failed (exit {proc.returncode})")
        env = dict(item.split("=", 1) for item in proc.stdout.decode("utf-8", errors="replace").split("\0") if "=" in item)
    for name, value in dict(target.options.get("env", {})).items():
        env[name] = expand_env(str(value), env, f"Target {target.name}: env.{name}")
    return env


@dataclass(frozen=True)
class SynthCase:
    name: str
    entity: str
    category: str
    generics: dict[str, Any]
    ports: list[str]
    tags: list[str]
    description: str
    options: dict[str, Any]

    @property
    def chains(self) -> list[dict[str, Any]]:
        return list(self.options.get("chains", []))

    @property
    def no_shift_register(self) -> bool:
        return bool(self.options.get("no_shift_register", False))

    @property
    def constraint_sources(self) -> list[str]:
        return list(self.options.get("constraints", []))

    @property
    def constraint_files(self) -> bool:
        """Load the LogiMentor CDC constraint file of each vendor (constraints/<vendor>/)."""
        return bool(self.options.get("constraint_files", False))

    @property
    def constraint_roles(self) -> list[str]:
        """Sections of the Libero and Diamond templates that the case keeps."""
        return list(self.options.get("constraint_roles", []))

    def constraint_log(self, tool: str) -> list[str]:
        """The exact constraints that the procedural Vivado or Quartus file must apply (::lmcdc::log)."""
        return [str(item) for item in dict(self.options.get("constraint_log", {})).get(tool, [])]

    def constraint_endpoints(self, keys: list[str]) -> list[str]:
        """The exact set of registers that the s1 and dst sections of the Libero or Diamond template constrain."""
        return [str(item) for item in expectation(self.options.get("constraint_endpoints", {}), keys, [])]

    @property
    def window_roles(self) -> bool:
        """The case keeps a template section with a [0, max_delay] window (s1 or dst)."""
        return self.constraint_files and bool(set(self.constraint_roles) & {"s1", "dst"})

    @property
    def unconstrained_pins(self) -> list[str]:
        """The exact set of _lmcdc_ pins that the Libero place-and-route coverage report lists as unconstrained."""
        return [str(item) for item in self.options.get("unconstrained_pins", [])]

    @property
    def registers(self) -> int | None:
        value = self.options.get("registers")
        return None if value is None else int(value)

    @property
    def no_warnings(self) -> list[str]:
        """Source file names that no tool warning may name."""
        return [Path(path).name for path in self.options.get("no_warnings", [])]

    @property
    def has_checks(self) -> bool:
        return (
            bool(self.chains)
            or self.no_shift_register
            or bool(self.constraint_sources)
            or self.constraint_files
            or self.registers is not None
            or bool(self.no_warnings)
            or bool(self.timing_paths)
            or bool(self.preference_checks)
        )

    def expected_failures(self, keys: list[str]) -> dict[str, str]:
        """The complete set of checks that must fail, each with the regex its whole detail must match."""
        return dict(expectation(self.options.get("expect_failed_checks", {}), keys, {}))

    def expected_passes(self, keys: list[str]) -> list[str]:
        return list(expectation(self.options.get("expect_passed_checks", {}), keys, []))

    @property
    def timing_paths(self) -> list[tuple[str, dict[str, str]]]:
        """(untimed|timed, spec) of the Diamond TRACE path checks."""
        return [(kind, dict(spec)) for kind in ("untimed", "timed") for spec in self.options.get(f"timing_{kind}", [])]

    @property
    def preference_checks(self) -> list[dict[str, str]]:
        """Diamond preferences (lpf_lines) that must appear in TRACE with a positive or a zero score."""
        return [dict(spec) for spec in self.options.get("preference_checks", [])]

    @property
    def expected_error(self) -> str:
        """LM_ERROR text that a test_corrupt case expects in every check the corruption invalidates."""
        return str(self.options.get("expect_error", ""))

    @property
    def test_corrupt(self) -> dict[str, Any]:
        return dict(self.options.get("test_corrupt", {}))

    @property
    def invalidated_checks(self) -> list[str]:
        """Checks that the corruption of a test_corrupt case invalidates (they report the expected LM_ERROR)."""
        return list(self.test_corrupt.get("invalidates", []))

    @property
    def expected_tool_errors(self) -> list[str]:
        """Regexes of the complete set of error lines of a run that must fail in the vendor tool."""
        return list(self.options.get("expect_tool_errors", []))

    @property
    def expected_tool_status(self) -> int | None:
        """The ordinary failure exit status of a run that must fail in the vendor tool (Libero: 1)."""
        value = self.options.get("expect_tool_status")
        return None if value is None else int(value)


EXPECTATION_KEYS = ("vivado", "quartus", "diamond", "diamond_synplify", "diamond_lse", "libero")
ENDPOINT_KEYS = ("diamond", "diamond_synplify", "diamond_lse", "libero")
ENDPOINT_CHECK = "constraints:endpoints"
GSR_CHECK = "gsr:not_used"
UNCONSTRAINED_CHECK = "constraints:unconstrained"
INPUT_PATH_CHECK = "constraints:input_paths_nc"


def expectation(table: dict[str, Any], keys: list[str], default: Any) -> Any:
    """Entry of the first key present: the target flavor, then the tool kind."""
    for key in keys:
        if key in table:
            return table[key]
    return default


def compile_pattern(name: str, where: str, pattern: Any) -> None:
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"Case {name}: {where} needs a regex")
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"Case {name}: {where}: invalid regex: {exc}") from exc


NET_DELAY_PAIR = re.compile(r"^(\S+) -> (\S+)$")


def validate_net_delays(name: str, options: dict[str, Any], tools: list[str], logs: Any) -> None:
    """quartus_net_delays: one group per set_net_delay entry of the Quartus log, with its bound and its exact pairs.

    The pairs are written from the design, independently of the log: the
    log gives only the bound and the number of nets of each group, which
    must agree with the declared groups.
    """
    groups = options.get("quartus_net_delays")
    log = logs.get("quartus", []) if isinstance(logs, dict) and "quartus" in tools else []
    logged = [command for command in log if command.startswith("set_net_delay")]
    if groups is None:
        if logged:
            raise ValueError(
                f"Case {name}: the Quartus log has set_net_delay entries: the case needs quartus_net_delays, "
                "the exact source -> destination register pairs of each group"
            )
        return
    if "quartus" not in tools or not isinstance(groups, list) or not groups:
        raise ValueError(f"Case {name}: quartus_net_delays is a non-empty list of groups for a case that runs on Quartus")
    declared = []
    for group in groups:
        pairs = group.get("pairs") if isinstance(group, dict) else None
        bound = group.get("bound") if isinstance(group, dict) else None
        if (
            set(group) != {"bound", "pairs"}
            or not isinstance(bound, float)
            or not isinstance(pairs, list)
            or not pairs
            or not all(isinstance(pair, str) and NET_DELAY_PAIR.match(pair) for pair in pairs)
        ):
            raise ValueError(f"Case {name}: each quartus_net_delays group has a float bound and a non-empty list of 'source -> destination' pairs")
        if len(set(pairs)) != len(pairs):
            raise ValueError(f"Case {name}: quartus_net_delays repeats a pair in one group")
        declared.append((f"{bound:.3f}", len(pairs)))
    if sorted(declared) != sorted(net_delay_groups(logged)):
        raise ValueError(
            f"Case {name}: quartus_net_delays (bound, pairs) {sorted(declared)} does not match the set_net_delay "
            f"entries of the Quartus log {sorted(net_delay_groups(logged))}"
        )


def validate_expectations(name: str, options: dict[str, Any]) -> None:
    """Shape of the expected outcomes of a case.

    expect_failed_checks maps each tool key to a table check name -> regex:
    the complete set of checks expected to fail, each with a regex that the
    whole detail must match (the evidence of the intended condition: exact
    counts, rows, statuses). expect_passed_checks maps each tool key to a
    list of check names. A test_corrupt case names the report, the mode,
    the checks the corruption invalidates and (expect_error) the LM_ERROR
    text they report. expect_tool_errors lists the regexes of the complete
    set of error lines of a run that must fail in the vendor tool.
    """
    if "allow_failed_checks" in options:
        raise ValueError(
            f"Case {name}: allow_failed_checks is not supported: declare every failing check in "
            "expect_failed_checks with the regex of its detail"
        )
    corrupt = options.get("test_corrupt")
    if corrupt is not None:
        if not isinstance(corrupt, dict) or not corrupt.get("report"):
            raise ValueError(f"Case {name}: test_corrupt needs a report")
        invalidates = corrupt.get("invalidates")
        if not isinstance(invalidates, list) or not invalidates or not all(isinstance(item, str) for item in invalidates):
            raise ValueError(f"Case {name}: test_corrupt needs 'invalidates', the list of checks the corruption invalidates")
        if not options.get("expect_error"):
            raise ValueError(f"Case {name}: test_corrupt needs expect_error, the LM_ERROR text of the invalidated checks")
    if options.get("expect_error") and corrupt is None:
        raise ValueError(f"Case {name}: expect_error applies to test_corrupt cases; a tool failure uses expect_tool_errors")
    tool_errors = options.get("expect_tool_errors")
    if "expect_tool_status" in options and tool_errors is None:
        raise ValueError(f"Case {name}: expect_tool_status needs expect_tool_errors")
    if tool_errors is not None:
        if not isinstance(tool_errors, list) or not tool_errors:
            raise ValueError(f"Case {name}: expect_tool_errors must be a non-empty list of regexes")
        for pattern in tool_errors:
            compile_pattern(name, "expect_tool_errors", pattern)
        status = options.get("expect_tool_status")
        if not isinstance(status, int) or isinstance(status, bool) or not 0 < status < 128:
            raise ValueError(
                f"Case {name}: expect_tool_errors needs expect_tool_status, the ordinary failure exit status "
                "of the tool (1 to 127; a status above 128 is a shell-encoded signal)"
            )
        if corrupt is not None or options.get("expect_failed_checks"):
            raise ValueError(f"Case {name}: expect_tool_errors excludes test_corrupt and expect_failed_checks")
    if options.get("constraint_files"):
        roles = options.get("constraint_roles")
        if not isinstance(roles, list) or not roles or not set(roles) <= set(CONSTRAINT_ROLES):
            raise ValueError(
                f"Case {name}: constraint_files needs constraint_roles, the template sections it keeps "
                f"({', '.join(CONSTRAINT_ROLES)})"
            )
        logs = options.get("constraint_log")
        tools = options.get("tools") or list(TOOL_KINDS)
        for tool in ("vivado", "quartus"):
            if tool not in tools:
                continue
            entries = logs.get(tool) if isinstance(logs, dict) else None
            # an empty log only where the case expects the file to stop with an error
            stops = bool(options.get("expect_tool_errors")) or f"constraint:{CONSTRAINT_FILE_LABEL}:applied" in dict(
                options.get("expect_failed_checks", {}).get(tool, {})
            )
            if not isinstance(entries, list) or (not entries and not stops) or not all(isinstance(item, str) for item in entries):
                raise ValueError(
                    f"Case {name}: constraint_files needs constraint_log.{tool}, the exact list of constraints "
                    "that the procedural file applies"
                )
        windows = set(roles) & {"s1", "dst"}
        endpoints = options.get("constraint_endpoints", {})
        if not isinstance(endpoints, dict) or any(
            key not in ENDPOINT_KEYS or not isinstance(value, list) or not value or not all(isinstance(item, str) for item in value)
            for key, value in endpoints.items()
        ):
            raise ValueError(f"Case {name}: constraint_endpoints is a table of non-empty register lists keyed by {', '.join(ENDPOINT_KEYS)}")
        needed = {
            "libero": ["libero"],
            "diamond": ["diamond"] if "diamond" in endpoints else ["diamond_synplify", "diamond_lse"],
        }
        for tool, keys in needed.items():
            if windows and tool in tools and any(key not in endpoints for key in keys):
                raise ValueError(
                    f"Case {name}: constraint_roles {sorted(windows)} needs constraint_endpoints.{' and .'.join(keys)}, "
                    "the exact set of registers that the template constrains"
                )
        if endpoints and not windows:
            raise ValueError(f"Case {name}: constraint_endpoints goes with the s1 or dst section")
        pins = options.get("unconstrained_pins", [])
        if not isinstance(pins, list) or not all(isinstance(item, str) and "_lmcdc_" in item for item in pins):
            raise ValueError(f"Case {name}: unconstrained_pins is a list of _lmcdc_ pins")
        validate_net_delays(name, options, tools, logs)
    elif any(key in options for key in ("constraint_roles", "constraint_log", "constraint_endpoints", "unconstrained_pins", "quartus_net_delays")):
        raise ValueError(
            f"Case {name}: constraint_roles, constraint_log, constraint_endpoints, unconstrained_pins and "
            "quartus_net_delays go with constraint_files = true"
        )
    clock_lines = options.get("clock_lines", {})
    if not isinstance(clock_lines, dict) or any(
        tool not in ("vivado", "quartus") or not isinstance(lines, list) or not all(isinstance(line, str) for line in lines)
        for tool, lines in clock_lines.items()
    ):
        raise ValueError(f"Case {name}: clock_lines is a table of vivado and quartus command lists")
    if clock_lines and (not options.get("tools") or set(options["tools"]) - set(clock_lines)):
        raise ValueError(f"Case {name}: clock_lines needs tools = {sorted(clock_lines)}: the other tools would miss the clocks")
    extra_rows = options.get("clock_line_exceptions", {})
    if not isinstance(extra_rows, dict) or any(
        tool not in clock_lines or not isinstance(rows, int) or isinstance(rows, bool) or rows < 1 for tool, rows in extra_rows.items()
    ):
        raise ValueError(f"Case {name}: clock_line_exceptions maps a tool of clock_lines to the exception rows its clock commands add")
    for spec in options.get("timing_untimed", []):
        reason = spec.get("because")
        if reason not in UNTIMED_REASONS:
            raise ValueError(
                f"Case {name}: timing_untimed '{spec.get('label')}' needs 'because', the reason TRACE leaves the path "
                f"untimed ({', '.join(sorted(UNTIMED_REASONS))}), so that the report must prove it"
            )
        clocks = spec.get("clocks")
        if (reason == "unrelated") != (clocks is not None) or (
            clocks is not None and (not isinstance(clocks, list) or len(clocks) != 2 or not all(isinstance(item, str) for item in clocks))
        ):
            raise ValueError(f"Case {name}: timing_untimed '{spec.get('label')}': 'clocks' = [source port, destination port] goes with because = 'unrelated' only")
    for option in ("expect_failed_checks", "expect_passed_checks"):
        table = options.get(option, {})
        if not isinstance(table, dict):
            raise ValueError(f"Case {name}: {option} must be a table keyed by tool")
        for key, value in table.items():
            if key not in EXPECTATION_KEYS:
                raise ValueError(f"Case {name}: {option} has unknown tool key {key!r}")
            if option == "expect_failed_checks":
                if not isinstance(value, dict) or not value:
                    raise ValueError(
                        f"Case {name}: {option}.{key} must map each check to the regex of its expected detail"
                    )
                for check, pattern in value.items():
                    compile_pattern(name, f"{option}.{key}.{check}", pattern)
            elif not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ValueError(f"Case {name}: {option}.{key} must be a list of check names")


def target_flavor(target: Target) -> str:
    """Tool kind, refined by the synthesis engine for Diamond (diamond_synplify, diamond_lse)."""
    if target.tool == "diamond":
        return f"diamond_{target.options.get('synthesis', 'synplify')}"
    return target.tool


def target_keys(target: Target) -> list[str]:
    """Keys that select per-tool case entries, most specific first."""
    flavor = target_flavor(target)
    return [flavor, target.tool] if flavor != target.tool else [target.tool]


def load_toml(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as fh:
            return tomllib.load(fh)
    except FileNotFoundError as exc:
        raise SystemExit(f"TOML file not found: {path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise SystemExit(f"Invalid TOML in {path}: {exc}") from exc


def rel_to_repo(path: str | Path) -> Path:
    p = Path(path)
    return p if p.is_absolute() else (REPO_ROOT / p)


def tcl(value: str | Path) -> str:
    return "{" + str(value).replace("\\", "/") + "}"


def tcl_list(values: list[str]) -> str:
    return "{" + " ".join(tcl(value) for value in values) + "}"


def sdc_port(name: str) -> str:
    """Port pattern for get_ports; braced, so a bus index stays literal."""
    return "{" + name + "}"


def format_generic(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def source_files(cases_data: dict[str, Any]) -> list[Path]:
    source_cfg = cases_data.get("sources", {})
    patterns = source_cfg.get("files", ["src/lm_util_pkg.vhd", "src/*.vhd"])
    files: list[Path] = []

    for pattern in patterns:
        matches = sorted(REPO_ROOT.glob(pattern))
        if not matches:
            raise SystemExit(f"No files matched source pattern: {pattern}")
        files.extend(path.resolve() for path in matches if path.is_file())

    seen: set[Path] = set()
    ordered: list[Path] = []
    for path in files:
        if path not in seen:
            seen.add(path)
            ordered.append(path)
    return ordered


TOOL_KINDS = ("vivado", "quartus", "diamond", "libero")


def load_targets(config: dict[str, Any]) -> list[Target]:
    targets: list[Target] = []
    for raw in config.get("targets", []):
        name = raw["name"]
        tool = raw["tool"].lower()
        executable = raw.get("executable", tool)
        enabled = bool(raw.get("enabled", False))
        options = {key: value for key, value in raw.items() if key not in {"name", "tool", "executable", "enabled"}}
        if tool not in TOOL_KINDS:
            raise SystemExit(f"Target {name}: unknown tool {tool!r} (expected one of {', '.join(TOOL_KINDS)})")
        if not isinstance(options.get("env_unset", []), list) or not isinstance(options.get("env", {}), dict):
            raise SystemExit(f"Target {name}: env_unset must be a list of names and env a table")
        targets.append(Target(name=name, tool=tool, executable=executable, enabled=enabled, options=options))
    return targets


def load_cases(cases_data: dict[str, Any]) -> list[SynthCase]:
    cases: list[SynthCase] = []
    for raw in cases_data.get("cases", []):
        validate_expectations(raw["name"], raw)
        cases.append(
            SynthCase(
                name=raw["name"],
                entity=raw["entity"],
                category=raw.get("category", "generic"),
                generics=dict(raw.get("generics", {})),
                ports=list(raw.get("ports", [])),
                tags=list(raw.get("tags", [])),
                description=raw.get("description", ""),
                options={key: value for key, value in raw.items() if key not in CASE_KEYS},
            )
        )
    return cases


def case_sources(case: SynthCase, sources: list[Path]) -> list[Path]:
    extra = [rel_to_repo(path).resolve() for path in case.options.get("extra_files", [])]
    for path in extra:
        if not path.is_file():
            raise ValueError(f"Case {case.name}: extra file not found: {path}")
    return sources + extra


def port_name(port_decl: str) -> str:
    return port_decl.split(":", 1)[0].strip()


def wrapper_name() -> str:
    return "lm_synth_top"


# instance label of the case entity in the generated wrapper
DUT_INSTANCE = "inst_dut"


def write_wrapper(case: SynthCase, case_dir: Path) -> tuple[str, Path]:
    if not case.ports:
        raise ValueError(f"Case {case.name} requires concrete wrapper ports.")

    top = wrapper_name()
    wrapper = case_dir / f"{top}.vhd"
    lines = [
        "-- SPDX-License-Identifier: Apache-2.0",
        "",
        "library ieee;",
        "use ieee.std_logic_1164.all;",
        "use ieee.numeric_std.all;",
        "",
        "library lm_util_lib;",
        "use lm_util_lib.lm_util_pkg.all;",
        "",
        f"entity {top} is",
        "  port (",
    ]
    for index, port in enumerate(case.ports):
        suffix = ";" if index < len(case.ports) - 1 else ""
        lines.append(f"    {port}{suffix}")
    lines.extend(
        [
            "  );",
            f"end entity {top};",
            "",
            f"architecture a_wrap of {top} is",
            "begin",
            f"  {DUT_INSTANCE} : entity lm_util_lib.{case.entity}",
        ]
    )
    if case.generics:
        lines.append("    generic map (")
        items = list(case.generics.items())
        for index, (key, value) in enumerate(items):
            suffix = "," if index < len(items) - 1 else ""
            lines.append(f"      {key} => {format_generic(value)}{suffix}")
        lines.append("    )")
    lines.append("    port map (")
    names = [port_name(port) for port in case.ports]
    for index, name in enumerate(names):
        suffix = "," if index < len(names) - 1 else ""
        lines.append(f"      {name} => {name}{suffix}")
    lines.extend(
        [
            "    );",
            "end architecture a_wrap;",
            "",
        ]
    )
    wrapper.write_text("\n".join(lines), encoding="utf-8")
    return top, wrapper


# --- Constraint examples ---------------------------------------------------

SNIPPET_HEADING = re.compile(r"^\s*#?\s*(Vivado|Quartus|Libero|Diamond)\b[^:]*\((XDC|SDC|LPF)\)\s*:?\s*$")
EXCEPTION_COMMANDS = ("set_false_path", "set_max_delay", "set_min_delay", "set_multicycle_path")
# Diamond preferences that TRACE scores (items scored) and that a check can
# therefore show to be effective; DEFINE only names a group
LPF_SCORED = ("MAXDELAY", "BLOCK", "MULTICYCLE")
LPF_COMMAND = re.compile(r"^(MAXDELAY|BLOCK|MULTICYCLE|DEFINE)\b")
MD_MARKER = re.compile(r"^<!--\s*constraints:\s*(\S+)\s*-->\s*$")


def snippet_lines(spec: str) -> list[str]:
    """Candidate lines of a constraint source.

    "file.vhd" uses the comment lines of a VHDL file; "file.md#name" uses the
    fenced code block that follows a <!-- constraints: name --> marker.
    """
    file_part, _, block = spec.partition("#")
    path = rel_to_repo(file_part)
    if not path.is_file():
        raise ValueError(f"Constraint source not found: {file_part}")
    lines = path.read_text(encoding="utf-8").splitlines()
    if path.suffix.lower() == ".vhd":
        return [line[2:] if line.startswith("--") else "" for line in lines]
    selected: list[str] = []
    state = "search"
    for line in lines:
        if state == "search":
            marker = MD_MARKER.match(line.strip())
            if marker and marker.group(1) == block:
                state = "fence"
        elif state == "fence":
            if line.strip().startswith("```"):
                state = "block"
        elif state == "block":
            if line.strip().startswith("```"):
                state = "search"
                selected.append("")
            else:
                selected.append(line)
    if not selected:
        raise ValueError(f"No constraint block '{block}' in {file_part}")
    return selected


def extract_snippets(spec: str) -> dict[str, list[str]]:
    """Commands listed under 'Vivado (XDC):', 'Quartus (SDC):', 'Libero (SDC):' and 'Diamond (LPF):' headings.

    A block ends at the first line that is neither a command nor the
    continuation of a command. An SDC/XDC command continues on the next line
    when it ends with a backslash; a Diamond preference starts with a
    preference keyword and ends with a semicolon.
    """
    snippets: dict[str, list[str]] = {"vivado": [], "quartus": [], "libero": [], "diamond": []}
    current: str | None = None
    pending = ""
    for line in snippet_lines(spec):
        text = line.strip()
        heading = SNIPPET_HEADING.match(line)
        if heading:
            current = heading.group(1).lower()
            pending = ""
            continue
        if current is None:
            continue
        if current == "diamond":
            if pending or LPF_COMMAND.match(text):
                pending = f"{pending} {text}".strip()
                if pending.endswith(";"):
                    snippets[current].append(pending)
                    pending = ""
                continue
            current = None
            continue
        if pending:
            pending = f"{pending} {text.rstrip(chr(92)).strip()}"
            if not text.endswith("\\"):
                snippets[current].append(pending)
                pending = ""
            continue
        if text.startswith(("set_", "create_")):
            if text.endswith("\\"):
                pending = text[:-1].strip()
            else:
                snippets[current].append(text)
            continue
        current = None
    return snippets


def tcl_collections(command: str) -> list[str]:
    """Bracketed get_* sub-commands of a constraint, without the brackets."""
    found: list[str] = []
    stack: list[int] = []
    depth = 0
    for index, char in enumerate(command):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
        elif depth == 0 and char == "[":
            stack.append(index)
        elif depth == 0 and char == "]" and stack:
            start = stack.pop()
            inner = command[start + 1 : index].strip()
            if inner.startswith("get_"):
                found.append(inner)
    return found


# The LogiMentor CDC constraint file of each vendor. The Vivado and Quartus
# files are procedural (they find the clocks of every crossing); the Libero
# and Diamond files are templates with one section per register role.
CONSTRAINT_FILES = {
    "vivado": Path("constraints/vivado/lm_util_cdc.tcl"),
    "quartus": Path("constraints/quartus/lm_util_cdc.sdc"),
    "libero": Path("constraints/libero/lm_util_cdc.sdc"),
    "diamond": Path("constraints/diamond/lm_util_cdc.lpf"),
}
CONSTRAINT_ROLES = ("s1", "dst", "rst")
CONSTRAINT_FILE_LABEL = "lm_util_cdc:file"
TEMPLATE_SECTION = re.compile(r"^#\s*lmcdc section:\s*(\w+)\s*$")
TEMPLATE_SECTION_END = re.compile(r"^#\s*lmcdc section end\s*$")


def template_sections(text: str) -> dict[str, list[str]]:
    """Commands of each '# lmcdc section: <role>' of a template (comments and blank lines dropped)."""
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        stripped = line.strip()
        start = TEMPLATE_SECTION.match(stripped)
        if start:
            if current is not None:
                raise ValueError(f"lmcdc section {current} is not closed before section {start.group(1)}")
            current = start.group(1)
            if current in sections:
                raise ValueError(f"lmcdc section {current} appears twice")
            sections[current] = []
        elif TEMPLATE_SECTION_END.match(stripped):
            if current is None:
                raise ValueError("'# lmcdc section end' without a section")
            current = None
        elif current is not None and stripped and not stripped.startswith("#"):
            sections[current].append(stripped)
        elif current is None and stripped and not stripped.startswith("#"):
            raise ValueError(f"command outside an lmcdc section: {stripped}")
    if current is not None:
        raise ValueError(f"lmcdc section {current} is not closed")
    return sections


def template_bound(case: SynthCase) -> float:
    """<max_delay_ns> of the Libero and Diamond templates for a case: the shortest case clock period."""
    periods = [float(period) for period in dict(case.options.get("clocks", {})).values()]
    if len(periods) < 2:
        raise ValueError(f"Case {case.name}: constraint_files needs at least two clocks")
    return min(periods)


def template_commands(case: SynthCase, tool: str) -> list[str]:
    """The Libero or Diamond template filled in for the clocks of a case, as a consumer would.

    The sections of constraint_roles are kept, in template order, and
    <max_delay_ns> is the shortest min(T_src, T_dst) of the case clocks
    (template_bound).
    """
    path = rel_to_repo(CONSTRAINT_FILES[tool])
    sections = template_sections(path.read_text(encoding="utf-8"))
    missing = [role for role in case.constraint_roles if role not in sections]
    if missing:
        raise ValueError(f"Case {case.name}: {path.name} has no lmcdc section {', '.join(missing)}")
    unit = "{:.6f}" if tool == "diamond" else "{:.3f}"
    value = unit.format(template_bound(case))
    commands: list[str] = []
    for role in (role for role in sections if role in case.constraint_roles):
        commands.extend(line.replace("<max_delay_ns>", value) for line in sections[role])
    for command in commands:
        if re.search(r"<[a-z_]+>", command):
            raise ValueError(f"Case {case.name}: {path.name} has a placeholder that the runner does not fill: {command}")
    return commands


def is_file_item(label: str) -> bool:
    return label == CONSTRAINT_FILE_LABEL


def case_constraints(case: SynthCase, tool: str) -> list[tuple[str, str, list[str]]]:
    """(label, command, collections) for every example the case loads.

    constraint_tools restricts the examples to some tool kinds (the sources
    publish no example for the others); every listed tool must have one.
    With constraint_files, the Vivado and Quartus files are one item
    (CONSTRAINT_FILE_LABEL, the command that reads the file, no
    collections) and the Libero and Diamond templates contribute their
    filled-in commands, labelled lm_util_cdc:<n>.
    """
    result: list[tuple[str, str, list[str]]] = []
    if tool not in case.options.get("constraint_tools", [tool]):
        return result
    for spec in case.constraint_sources:
        file_part, _, block = spec.partition("#")
        name = f"{Path(file_part).stem}#{block}" if block else Path(file_part).stem
        commands = extract_snippets(spec)[tool]
        if not commands:
            raise ValueError(f"No {tool} constraint example found in {spec}")
        for index, command in enumerate(commands, start=1):
            result.append((f"{name}:{index}", command, tcl_collections(command)))
    if case.constraint_files:
        path = rel_to_repo(CONSTRAINT_FILES[tool]).resolve().as_posix()
        if tool == "vivado":
            result.append((CONSTRAINT_FILE_LABEL, f"source {path}", []))
        elif tool == "quartus":
            result.append((CONSTRAINT_FILE_LABEL, f"read_sdc {path}", []))
        else:
            for index, command in enumerate(template_commands(case, tool), start=1):
                result.append((f"lm_util_cdc:{index}", command, tcl_collections(command)))
    return result


def effective_commands(case: SynthCase, tool: str) -> list[str]:
    """The constraint commands a case applies: the examples, and the log of a procedural file."""
    commands: list[str] = []
    for label, command, _ in case_constraints(case, tool):
        commands.extend(case.constraint_log(tool) if is_file_item(label) else [command])
    return commands


def expected_exceptions(case: SynthCase, tool: str) -> int:
    """Timing exceptions that report_exceptions (or the SmartTime lists) must show.

    clock_line_exceptions.<tool> adds the rows that the clock commands of
    clock_lines produce (Vivado lists a physically exclusive clock group as
    one row per direction).
    """
    rows = int(dict(case.options.get("clock_line_exceptions", {})).get(tool, 0))
    return rows + sum(1 for command in effective_commands(case, tool) if is_exception(command))


def is_exception(command: str) -> bool:
    return command.split(" ", 1)[0] in EXCEPTION_COMMANDS


def is_scored_preference(command: str) -> bool:
    return command.split(" ", 1)[0] in LPF_SCORED


def clock_name(port: str) -> str:
    return "clk_" + re.sub(r"[^A-Za-z0-9]+", "_", port).strip("_")


def constraint_clocks(case: SynthCase, tool: str | None = None) -> list[str]:
    """Clock definitions for the constraint check, optionally grouped.

    clock_lines.<tool> adds clock commands of that tool after the port
    clocks, such as a create_generated_clock on a register of the fixture.
    """
    lines: list[str] = []
    names: list[str] = []
    for port, period in dict(case.options.get("clocks", {})).items():
        names.append(clock_name(port))
        lines.append(f"create_clock -name {clock_name(port)} -period {float(period):.3f} [get_ports {sdc_port(port)}]")
    if tool is not None:
        lines.extend(dict(case.options.get("clock_lines", {})).get(tool, []))
    if case.options.get("constraint_clock_groups", False) and len(names) > 1:
        groups = " ".join(f"-group [get_clocks {name}]" for name in names)
        lines.append(f"set_clock_groups -asynchronous {groups}")
    return lines


def tcl_check_constraint(label: str, command: str, colls: list[str], proc: str = "lm_check_constraint") -> str:
    return f"{proc} {tcl(label)} {{{command}}} {{{' '.join('{' + c + '}' for c in colls)}}}"


def tcl_check_file(label: str, command: str, expected: list[str], proc: str = "lm_check_file") -> str:
    """Read a procedural constraint file and compare ::lmcdc::log with the expected entries."""
    return f"{proc} {tcl(label)} {{{command}}} {tcl_list(expected)}"


# Netlist checks run inside Vivado after synth_design. A chain cell is a
# primitive whose leaf name is <signal>_reg, <signal>_reg[n], <signal>_reg[i][j]
# or, once packed into a shift register, <signal>_reg[n]_srl<k>; registers in a generate
# block carry a "<label>[i]." prefix in the same leaf name.
# A check that passes when something is absent (no SRL cell, no ignored
# exception) needs an open, non-empty netlist and a recognized report;
# otherwise it fails with an LM_ERROR detail, which fails the case.
VIVADO_CHECK_PROCS = r"""
set lm_fh [open [file join $script_dir reports lm_checks_tcl.txt] w]
proc lm_check {name ok detail} {
  global lm_fh
  puts $lm_fh "LM_CHECK [expr {$ok ? {PASS} : {FAIL}}] $name $detail"
}
proc lm_netlist_error {} {
  if {[catch {current_design} design] || $design eq ""} { return "LM_ERROR: no synthesized design is open" }
  if {[llength [get_cells -hier -quiet -filter {IS_PRIMITIVE}]] == 0} { return "LM_ERROR: the synthesized netlist has no primitive cells" }
  return ""
}
proc lm_report_error {report command heading} {
  if {[string trim $report] eq ""} { return "LM_ERROR: $command returned an empty report" }
  if {[string first $heading $report] < 0} { return "LM_ERROR: $command report is not recognized (no '$heading')" }
  return ""
}
proc lm_chain_cells {signals} {
  set found {}
  foreach c [get_cells -hier -quiet -filter {IS_PRIMITIVE}] {
    set leaf [lindex [split [get_property NAME $c] /] end]
    if {[regexp {^(?:.*\.)?([^.]*)_reg(?:\[[0-9]+\])*(_srl[0-9]+)?$} $leaf -> base] && [lsearch -exact $signals $base] >= 0} {
      lappend found $c
    }
  }
  return $found
}
proc lm_check_chain {label signals expected} {
  global lm_netlist_err
  if {$lm_netlist_err ne ""} {
    foreach item {count cell_type async_reg} { lm_check "chain:$label:$item" 0 $lm_netlist_err }
    return
  }
  set cells [lm_chain_cells $signals]
  set n [llength $cells]
  lm_check "chain:$label:count" [expr {$n == $expected}] "expected=$expected found=$n"
  set bad_type {}
  set bad_async {}
  foreach c $cells {
    if {![string match FD* [get_property REF_NAME $c]]} { lappend bad_type "[get_property NAME $c]([get_property REF_NAME $c])" }
    if {![string is true -strict [get_property ASYNC_REG $c]]} { lappend bad_async [get_property NAME $c] }
  }
  lm_check "chain:$label:cell_type" [expr {$n > 0 && [llength $bad_type] == 0}] "not_fd=[join $bad_type ,]"
  lm_check "chain:$label:async_reg" [expr {$n > 0 && [llength $bad_async] == 0}] "missing=[join $bad_async ,]"
}
proc lm_check_constraint {label cmd colls} {
  set empty {}
  foreach c $colls {
    if {[catch {llength [uplevel #0 $c]} n] || $n == 0} { lappend empty $c }
  }
  lm_check "constraint:$label:objects" [expr {[llength $empty] == 0}] "empty=[join $empty {; }]"
  set failed [catch {uplevel #0 $cmd} err]
  lm_check "constraint:$label:applied" [expr {!$failed}] [expr {$failed ? $err : {}}]
}
proc lm_check_file {label cmd expected} {
  set failed [catch {uplevel #0 $cmd} err]
  lm_check "constraint:$label:applied" [expr {!$failed}] [expr {$failed ? $err : {}}]
  set got [expr {[info exists ::lmcdc::log] ? [lsort $::lmcdc::log] : {}}]
  lm_check "constraint:$label:log" [expr {!$failed && $got eq [lsort $expected]}] "entries=[join $got { | }]"
}
proc lm_rows {report} {
  set rows {}
  foreach line [split $report "\n"] {
    if {[regexp {^[0-9]+\s} $line]} { lappend rows [regsub -all {\s+} [string trim $line] { }] }
  }
  return $rows
}
"""


def constraint_check_names(case: SynthCase, tool: str) -> list[str]:
    constraints = case_constraints(case, tool)
    if not constraints:
        return []
    if tool == "diamond":
        names = [f"constraint:{label}:applied" for label, _, _ in constraints]
        names += [f"constraint:{label}:scored" for label, command, _ in constraints if is_scored_preference(command)]
        return names + ["constraints:valid"]
    names = [
        f"constraint:{label}:{item}"
        for label, _, _ in constraints
        for item in (("applied", "log") if is_file_item(label) else ("objects", "applied"))
    ]
    names.append("constraints:listed")
    if tool in {"vivado", "quartus"}:
        names += ["constraints:not_ignored", "constraints:not_overridden"]
    if tool == "quartus":
        names.append("constraints:valid")
    commands = effective_commands(case, tool)
    if tool == "vivado" and any(command.startswith("set_bus_skew") for command in commands):
        names.append("constraints:bus_skew_reported")
    if tool == "quartus" and any(command.startswith("set_max_skew") for command in commands):
        names.append("constraints:max_skew_reported")
    if tool == "quartus" and any(command.startswith("set_net_delay") for command in commands):
        names.append(NET_DELAY_CHECK)
    return names


CHAIN_ITEMS = {
    "vivado": ("count", "cell_type", "async_reg"),
    "quartus": ("count", "synchronizer"),
    "diamond": ("count", "cell_type"),
    "libero": ("count", "cell_type"),
}


# No synchronizer stage may sit in an I/O register: Vivado ILOGIC/OLOGIC
# sites after placement, Quartus fast input/output registers, Diamond I/O
# logic blocks (Synplify Pro and LSE), Libero I/O register combining.
NO_IO_REGISTER = "chains:no_io_register"


# corruptions done inside the Vivado script, on the open design
VIVADO_TCL_CORRUPTIONS = {"netlist", "exceptions_ignored"}


def expected_check_names(case: SynthCase, tool: str) -> list[str]:
    """Every check the generated scripts and the report parser must report."""
    names = [f"chain:{chain['label']}:{item}" for chain in case.chains for item in CHAIN_ITEMS[tool]]
    if case.chains:
        names.append(NO_IO_REGISTER)
    if case.no_shift_register:
        names.append("no_shift_register")
    if case.registers is not None:
        names.append("registers")
    if case.no_warnings:
        names.append("no_warnings")
    if tool == "diamond":
        # TRACE path and preference checks: Diamond only
        if has_reset_synchronizer(case):
            names.append(GSR_CHECK)
        names += [f"timing:{kind}:{spec['label']}" for kind, spec in case.timing_paths]
        names += [f"preference:{spec['label']}" for spec in case.preference_checks]
    if tool == "vivado" and case.test_corrupt.get("report") in VIVADO_TCL_CORRUPTIONS:
        names.append("test_corrupt:original")
    if tool in ("libero", "diamond") and case.window_roles:
        names.append(ENDPOINT_CHECK)
    if tool == "libero" and case.window_roles:
        names.append(INPUT_PATH_CHECK)
    if tool == "libero" and case.constraint_files:
        names.append(UNCONSTRAINED_CHECK)
    return names + constraint_check_names(case, tool)


def vivado_checks(case: SynthCase) -> list[str]:
    if not case.has_checks:
        return []
    lines = VIVADO_CHECK_PROCS.strip().splitlines()
    corrupt = case.test_corrupt.get("report", "")
    if corrupt == "netlist":
        # negative cases only: run the checks without a synthesized design,
        # after checking that the original design is open and complete
        lines.extend(
            [
                "set lm_orig_err [lm_netlist_error]",
                "lm_check test_corrupt:original [expr {$lm_orig_err eq {}}] [expr {$lm_orig_err eq {} ? {complete} : $lm_orig_err}]",
                "close_design",
            ]
        )
    lines.append("set lm_netlist_err [lm_netlist_error]")
    for chain in case.chains:
        lines.append(f"lm_check_chain {tcl(chain['label'])} {tcl_list(chain['signals'])} {int(chain['registers'])}")
    if case.registers is not None:
        lines.extend(
            [
                "if {$lm_netlist_err ne \"\"} {",
                "  lm_check registers 0 $lm_netlist_err",
                "} else {",
                "  set lm_ff [get_cells -hier -quiet -filter {IS_PRIMITIVE && REF_NAME =~ FD*}]",
                f"  lm_check registers [expr {{[llength $lm_ff] == {case.registers}}}] \"expected={case.registers} found=[llength $lm_ff]\"",
                "}",
            ]
        )
    if case.no_shift_register:
        lines.extend(
            [
                "if {$lm_netlist_err ne \"\"} {",
                "  lm_check no_shift_register 0 $lm_netlist_err",
                "} else {",
                "  set lm_srl [get_cells -hier -quiet -filter {REF_NAME =~ SRL*}]",
                "  lm_check no_shift_register [expr {[llength $lm_srl] == 0}] \"srl_cells=[llength $lm_srl]\"",
                "}",
            ]
        )
    constraints = case_constraints(case, "vivado")
    if constraints:
        expected = expected_exceptions(case, "vivado")
        bus_skew = any(command.startswith("set_bus_skew") for command in effective_commands(case, "vivado"))
        body = [*constraint_clocks(case, "vivado")]
        body.extend(
            tcl_check_file(label, command, case.constraint_log("vivado"))
            if is_file_item(label)
            else tcl_check_constraint(label, command, colls)
            for label, command, colls in constraints
        )
        body.extend(
            [
                "set lm_exc [report_exceptions -return_string]",
                "set lm_ign [report_exceptions -ignored -return_string]",
                # negative case: the original report must be complete before
                # it is replaced by an empty one
                *(
                    [
                        "set lm_orig_err [lm_report_error $lm_ign {report_exceptions -ignored} {Exceptions Report}]",
                        "if {$lm_orig_err eq {} && [llength [lm_rows $lm_ign]] == 0 && [string first {No ignored timing exceptions found.} $lm_ign] < 0} {",
                        "  set lm_orig_err {LM_ERROR: report_exceptions -ignored report is not recognized (no rows, no empty-report message)}",
                        "}",
                        "lm_check test_corrupt:original [expr {$lm_orig_err eq {}}] [expr {$lm_orig_err eq {} ? {complete} : $lm_orig_err}]",
                        'set lm_ign ""',
                    ]
                    if corrupt == "exceptions_ignored"
                    else []
                ),
                "set lm_rpt [open [file join $script_dir reports constraint_exceptions.rpt] w]",
                "puts $lm_rpt $lm_exc",
                "puts $lm_rpt $lm_ign",
                "close $lm_rpt",
                "set lm_exc_err [lm_report_error $lm_exc {report_exceptions} {Exceptions Report}]",
                "set lm_ign_err [lm_report_error $lm_ign {report_exceptions -ignored} {Exceptions Report}]",
                "set lm_ign_rows [lm_rows $lm_ign]",
                "if {$lm_ign_err eq \"\" && [llength $lm_ign_rows] == 0 && [string first {No ignored timing exceptions found.} $lm_ign] < 0} {",
                "  set lm_ign_err {LM_ERROR: report_exceptions -ignored report is not recognized (no rows, no empty-report message)}",
                "}",
                "set lm_exc_rows [lm_rows $lm_exc]",
                f"lm_check constraints:listed [expr {{$lm_exc_err eq \"\" && [llength $lm_exc_rows] == {expected}}}] "
                f"[expr {{$lm_exc_err ne \"\" ? $lm_exc_err : \"expected={expected} listed=[llength $lm_exc_rows] rows=[join $lm_exc_rows {{ | }}]\"}}]",
                "lm_check constraints:not_ignored [expr {$lm_ign_err eq \"\" && [llength $lm_ign_rows] == 0}] "
                "[expr {$lm_ign_err ne \"\" ? $lm_ign_err : \"ignored=[join $lm_ign_rows { | }]\"}]",
                # TIMING-24: a set_max_delay -datapath_only overridden by
                # clock groups or a false path. The report is written here
                # and parsed by vivado_methodology_checks() after the run.
                "set lm_meth [report_methodology -checks {TIMING-24} -return_string]",
                "set lm_rpt [open [file join $script_dir reports constraint_methodology.rpt] w]",
                "puts -nonewline $lm_rpt $lm_meth",
                "close $lm_rpt",
            ]
        )
        if bus_skew:
            body.extend(
                [
                    "set lm_skew [report_bus_skew -return_string]",
                    "set lm_rpt [open [file join $script_dir reports constraint_bus_skew.rpt] w]",
                    "puts $lm_rpt $lm_skew",
                    "close $lm_rpt",
                    "lm_check constraints:bus_skew_reported [expr {[llength [lm_rows $lm_skew]] > 0}] \"rows=[llength [lm_rows $lm_skew]]\"",
                ]
            )
        # without a netlist the constraint commands cannot run: every
        # constraint check fails with the netlist error
        failed = [f"lm_check {name} 0 $lm_netlist_err" for name in constraint_check_names(case, "vivado")]
        lines.append("if {$lm_netlist_err eq \"\"} {")
        lines.extend("  " + line for line in body)
        lines.append("} else {")
        lines.extend("  " + line for line in failed)
        lines.append("}")
    if case.chains:
        # last, because it changes the design: I/O registers are chosen by
        # the placer, so the chain cells are checked on their placed sites
        signals = sorted({signal for chain in case.chains for signal in chain["signals"]})
        lines.extend(
            [
                "if {$lm_netlist_err ne \"\"} {",
                f"  lm_check {NO_IO_REGISTER} 0 $lm_netlist_err",
                "} elseif {[catch {opt_design -quiet; place_design -quiet} lm_err]} {",
                f'  lm_check {NO_IO_REGISTER} 0 "LM_ERROR: placement failed: [string map {{\\n {{ }}}} $lm_err]"',
                "} else {",
                f"  set lm_cells [lm_chain_cells {tcl_list(signals)}]",
                "  set lm_io {}",
                "  set lm_unplaced {}",
                "  foreach c $lm_cells {",
                "    set lm_loc [get_property LOC $c]",
                "    if {$lm_loc eq {}} { lappend lm_unplaced [get_property NAME $c] }",
                "    if {[regexp {^[IO]LOGIC} $lm_loc]} { lappend lm_io \"[get_property NAME $c]($lm_loc)\" }",
                "  }",
                "  if {[llength $lm_unplaced] > 0} {",
                f'    lm_check {NO_IO_REGISTER} 0 "LM_ERROR: chain cells not placed: found=[llength $lm_cells] unplaced=[join $lm_unplaced ,]"',
                "  } else {",
                "    # no chain cell found is a failure, not a pass: there is nothing to check",
                f'    lm_check {NO_IO_REGISTER} [expr {{[llength $lm_cells] > 0 && [llength $lm_io] == 0}}] "placed=[llength $lm_cells] io=[join $lm_io ,]"',
                "  }",
                "}",
            ]
        )
    lines.append("close $lm_fh")
    return lines


METHODOLOGY_REPORT = Path("reports") / "constraint_methodology.rpt"


def methodology_timing24(text: str) -> tuple[int | None, str]:
    """(TIMING-24 violations, error) of a report_methodology -checks TIMING-24 report.

    The report must be complete and consistent before a count is returned:
    the title, the summary with "Checks: TIMING-24" and "Violations found: N",
    the closed rule table, the details section, and as many TIMING-24#k
    details (k = 1..N) as the summary and the table state. Leading and
    trailing whitespace of the lines is not significant.
    """
    lines = [line.strip() for line in text.splitlines()]
    if not any(lines):
        return None, "report is empty"
    for heading in ("Report Methodology", "1. REPORT SUMMARY", "2. REPORT DETAILS"):
        if heading not in lines:
            return None, f"report is not recognized or truncated (no '{heading}')"
    checks = [line for line in lines if line.startswith("Checks:")]
    if len(checks) != 1 or checks[0].split(":", 1)[1].split() != ["TIMING-24"]:
        return None, "report does not cover exactly the TIMING-24 check"
    found = [re.fullmatch(r"Violations found:\s*(\d+)", line) for line in lines]
    found = [match for match in found if match]
    if len(found) != 1:
        return None, "report has no single 'Violations found' line"
    count = int(found[0].group(1))
    # the section headings also appear in the table of contents: the
    # sections start at their last occurrence
    start = len(lines) - 1 - lines[::-1].index("1. REPORT SUMMARY")
    stop = len(lines) - 1 - lines[::-1].index("2. REPORT DETAILS")
    if stop < start:
        return None, "report sections are out of order"
    summary = lines[start:stop]
    borders = [index for index, line in enumerate(summary) if re.fullmatch(r"\+(?:-+\+)+", line)]
    if len(borders) != 3 or not re.fullmatch(r"\|\s*Rule\s*\|\s*Severity\s*\|.*\|\s*Violations\s*\|", summary[borders[0] + 1]):
        return None, "report summary table is malformed or not closed"
    rows = [line for line in summary[borders[1] + 1 : borders[2]] if line]
    table = sum(int(match.group(1)) for line in rows for match in [re.fullmatch(r"\|\s*TIMING-24\s*\|.*\|\s*(\d+)\s*\|", line)] if match)
    if len(rows) != (1 if count else 0) or table != count:
        return None, f"report summary table ({table}) does not match 'Violations found: {count}'"
    details = lines[stop + 1 :]
    if not details or not re.fullmatch(r"-+", details[0]):
        return None, "report details section is incomplete (no underline)"
    starts = [index for index, line in enumerate(details) if re.match(r"TIMING-24#\d+\b", line)]
    numbers = [int(re.match(r"TIMING-24#(\d+)", details[index]).group(1)) for index in starts]
    if numbers != list(range(1, count + 1)):
        return None, f"report lists {len(numbers)} TIMING-24 details for {count} violations"
    # each record: "TIMING-24#k <severity>", the description, the message
    # and "Related violations: ...", in this order
    for number, start, stop_record in zip(numbers, starts, [*starts[1:], len(details)]):
        record = [line for line in details[start:stop_record] if line]
        if (
            not re.fullmatch(r"TIMING-24#\d+ (Warning|Critical Warning|Error|Advisory)", record[0])
            or len(record) != 4
            or not record[1].startswith("Overridden Max delay datapath only")
            or not re.search(r"\(position \d+\)", record[2])
            or not record[3].startswith("Related violations:")
        ):
            return None, f"report has an incomplete TIMING-24#{number} record"
    return count, ""


def methodology_positions(text: str) -> list[int]:
    """Constraint positions of the set_max_delay -datapath_only that TIMING-24 reports overridden."""
    return [int(value) for value in re.findall(r"overrides a set_max_delay -datapath_only \(position (\d+)\)", text)]


def vivado_methodology_checks(case: SynthCase, case_dir: Path, reported: list[tuple[str, str, str]]) -> list[str]:
    """constraints:not_overridden from the TIMING-24 methodology report, unless Tcl already reported it."""
    if not case_constraints(case, "vivado") or any(name == "constraints:not_overridden" for _, name, _ in reported):
        return []
    path = case_dir / METHODOLOGY_REPORT
    if not path.is_file():
        return [f"LM_CHECK FAIL constraints:not_overridden LM_ERROR: report_methodology report is missing: {path.name}"]
    count, error = methodology_timing24(path.read_text(encoding="utf-8", errors="ignore"))
    if error:
        return [f"LM_CHECK FAIL constraints:not_overridden LM_ERROR: report_methodology {error}: {path.name}"]
    positions = ",".join(str(value) for value in methodology_positions(path.read_text(encoding="utf-8", errors="ignore")))
    return [f"LM_CHECK {'PASS' if count == 0 else 'FAIL'} constraints:not_overridden timing_24={count} positions={positions}"]


def write_vivado_script(path: Path, target: Target, case: SynthCase, top: str, sources: list[Path]) -> list[list[str]]:
    part = target.options.get("part")
    if not part:
        raise ValueError(f"Vivado target {target.name} requires a 'part' option.")
    script_dir = path.parent.resolve().as_posix()
    lines = [
        "# SPDX-License-Identifier: Apache-2.0",
        f"set script_dir {tcl(script_dir)}",
        "file mkdir [file join $script_dir reports]",
        f"if {{[llength [get_parts -quiet {tcl(part)}]] == 0}} {{",
        f"  puts \"LM_ERROR: Vivado part {part} is not installed\"",
        "  exit 2",
        "}",
        f"create_project -force {tcl(top)} [file join $script_dir project] -part {tcl(part)}",
        "set_param general.maxThreads 1",
        "set_property target_language VHDL [current_project]",
    ]
    lines.extend(f"read_vhdl -library lm_util_lib -vhdl2008 {tcl(src)}" for src in sources)
    lines.extend(
        [
            f"synth_design -top {tcl(top)} -part {tcl(part)}",
            "report_utilization -hierarchical -file [file join $script_dir reports utilization_hier.rpt]",
            "report_timing_summary -file [file join $script_dir reports timing_summary.rpt]",
            "write_checkpoint -force [file join $script_dir reports synth.dcp]",
        ]
    )
    lines.extend(vivado_checks(case))
    lines.extend(["exit", ""])
    path.write_text("\n".join(lines), encoding="utf-8")
    return [[target.executable, "-mode", "batch", "-source", path.as_posix()]]


def write_quartus_sdc(path: Path, case: SynthCase) -> None:
    """Project SDC of a Quartus case: the fitter and the metastability report read it.

    It holds exactly what the constraint check applies, as a consumer SDC
    would: the clock definitions (grouped as asynchronous only when the
    case sets constraint_clock_groups) and the constraint commands of the
    case. The fitter, the metastability report and the constraint
    evaluation therefore see the same timing.
    """
    lines = [
        "# SPDX-License-Identifier: Apache-2.0",
        *constraint_clocks(case, "quartus"),
        *[command for label, command, _ in case_constraints(case, "quartus") if not is_file_item(label)],
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def quartus_sibling(executable: str, tool: str) -> str:
    """Path of another Quartus executable next to quartus_sh."""
    path = Path(executable)
    if path.parent == Path("."):
        return tool
    return str(path.with_name(tool + path.suffix))


def write_quartus_script(path: Path, target: Target, case: SynthCase, top: str, sources: list[Path]) -> list[list[str]]:
    family = target.options.get("family")
    device = target.options.get("device")
    if not family or not device:
        raise ValueError(f"Quartus target {target.name} requires 'family' and 'device' options.")
    sdc = path.with_name(f"{top}.sdc")
    write_quartus_sdc(sdc, case)
    lines = [
        "# SPDX-License-Identifier: Apache-2.0",
        "load_package device",
        "set lm_families [get_family_list]",
        f"if {{[lsearch -exact $lm_families {tcl(family)}] < 0}} {{",
        f"  puts \"LM_ERROR: Quartus device family '{family}' is not installed (installed: [join $lm_families {{, }}])\"",
        "  exit 2",
        "}",
        f"if {{[lsearch -exact [get_part_list -family {tcl(family)}] {tcl(device)}] < 0}} {{",
        f"  puts \"LM_ERROR: Quartus device '{device}' is not available in family '{family}'\"",
        "  exit 2",
        "}",
        "load_package flow",
        f"project_new {QUARTUS_PROJECT} -overwrite",
        f"set_global_assignment -name FAMILY {tcl(family)}",
        f"set_global_assignment -name DEVICE {tcl(device)}",
        f"set_global_assignment -name TOP_LEVEL_ENTITY {tcl(top)}",
        "set_global_assignment -name VHDL_INPUT_VERSION VHDL_2008",
        f"set_global_assignment -name SDC_FILE {tcl(sdc.resolve())}",
    ]
    if case.constraint_files and case_constraints(case, "quartus"):
        # the LogiMentor CDC file, read after the SDC that defines the clocks,
        # as a consumer project includes it
        lines.append(f"set_global_assignment -name SDC_FILE {tcl(rel_to_repo(CONSTRAINT_FILES['quartus']).resolve())}")
    lines.extend(f"set_global_assignment -name VHDL_FILE {tcl(src)} -library lm_util_lib" for src in sources)
    lines.append("execute_module -tool map")
    constraints = case_constraints(case, "quartus")
    if case.chains or constraints:
        # synchronizer identification, MTBF and timing exceptions need the
        # fitted netlist
        lines.append("execute_module -tool fit")
    lines.extend(["project_close", ""])
    path.write_text("\n".join(lines), encoding="utf-8")
    commands = [[target.executable, "-t", path.as_posix()]]

    if case.chains or constraints:
        sta_lines = [
            "# SPDX-License-Identifier: Apache-2.0",
            f"project_open {QUARTUS_PROJECT}",
            "file mkdir reports",
        ]
        if case.chains:
            sta_lines.extend(
                [
                    "create_timing_netlist",
                    "read_sdc",
                    "update_timing_netlist",
                    "report_metastability -file reports/metastability.rpt -nchains 1000",
                    "delete_timing_netlist",
                ]
            )
        if constraints:
            # a fresh timing netlist with the case clocks only, so that the
            # examples are evaluated on their own
            sta_lines.extend(QUARTUS_CONSTRAINT_PROCS.strip().splitlines())
            sta_lines.append("create_timing_netlist")
            sta_lines.extend(constraint_clocks(case, "quartus"))
            sta_lines.extend(
                tcl_check_file(label, command, case.constraint_log("quartus"), "::lm_synth::check_file")
                if is_file_item(label)
                else tcl_check_constraint(label, command, colls, "::lm_synth::check_constraint")
                for label, command, colls in constraints
            )
            sta_lines.extend(
                [
                    "update_timing_netlist",
                    "report_exceptions -file reports/constraint_exceptions.rpt",
                    "report_sdc -ignored -file reports/constraint_ignored.rpt",
                    *(
                        ["report_max_skew -file reports/constraint_max_skew.rpt -npaths 1000 -detail summary"]
                        if any(command.startswith("set_max_skew") for command in effective_commands(case, "quartus"))
                        else []
                    ),
                    *(
                        [f"report_net_delay -panel_name {{{NET_DELAY_PANEL}}} -file {NET_DELAY_REPORT.as_posix()}"]
                        if any(command.startswith("set_net_delay") for command in effective_commands(case, "quartus"))
                        else []
                    ),
                    "delete_timing_netlist",
                    "close $::lm_synth::fh",
                ]
            )
        sta_lines.extend(["project_close", ""])
        sta = path.with_name("run_quartus_sta.tcl")
        sta.write_text("\n".join(sta_lines), encoding="utf-8")
        commands.append([quartus_sibling(target.executable, "quartus_sta"), "-t", sta.as_posix()])
    return commands


# Quartus Timing Analyzer counterpart of lm_check_constraint; the results are
# merged with the report-based checks by quartus_checks(). The runner state
# and helpers live in the ::lm_synth namespace; the constraint commands and
# collections of the examples are evaluated at global level (uplevel #0), as
# an SDC file would be.
QUARTUS_CONSTRAINT_PROCS = r"""
namespace eval ::lm_synth {
  variable fh [open reports/lm_constraint_checks.txt w]
  proc check {name ok detail} {
    variable fh
    puts $fh "LM_CHECK [expr {$ok ? {PASS} : {FAIL}}] $name $detail"
  }
  proc check_constraint {label cmd colls} {
    set empty {}
    foreach c $colls {
      if {[catch {get_collection_size [uplevel #0 $c]} n] || $n == 0} { lappend empty $c }
    }
    check "constraint:$label:objects" [expr {[llength $empty] == 0}] "empty=[join $empty {; }]"
    set failed [catch {uplevel #0 $cmd} err]
    check "constraint:$label:applied" [expr {!$failed}] [expr {$failed ? $err : {}}]
  }
  proc check_file {label cmd expected} {
    set failed [catch {uplevel #0 $cmd} err]
    check "constraint:$label:applied" [expr {!$failed}] [expr {$failed ? $err : {}}]
    set got [expr {[info exists ::lmcdc::log] ? [lsort $::lmcdc::log] : {}}]
    check "constraint:$label:log" [expr {!$failed && $got eq [lsort $expected]}] "entries=[join $got { | }]"
  }
}
"""


# --- Lattice Diamond -----------------------------------------------------------
# Diamond runs as a project flow in diamondc: Synthesis (Synplify Pro or LSE,
# per target), Translate, Map and, for timing checks, PAR followed by TRACE
# with every scored item listed. The checks read the map report, a
# primitive-level netlist of the mapped design written by ldbanno -noslice,
# the synthesis log and the TRACE report.

DIAMOND_IMPL = "impl1"
DIAMOND_TRACE_ITEMS = 10000
DIAMOND_BASE_STRATEGY = {"syn_vhdl2008": "True", "lse_vhdl2008": "True"}


def lpf_frequency(port: str, period_ns: float) -> str:
    return f'FREQUENCY PORT "{port}" {1000.0 / float(period_ns):.6f} MHz;'


def diamond_needs_timing(case: SynthCase) -> bool:
    return bool(case_constraints(case, "diamond")) or bool(case.timing_paths) or bool(case.preference_checks)


def strategy_value(value: Any) -> str:
    if isinstance(value, bool):
        return "True" if value else "False"
    return str(value)


def write_diamond_script(path: Path, target: Target, case: SynthCase, top: str, sources: list[Path], wrapper: Path) -> list[list[str]]:
    device = target.options.get("device")
    if not device:
        raise ValueError(f"Diamond target {target.name} requires a 'device' option.")
    synthesis = target.options.get("synthesis", "synplify")
    if synthesis not in {"synplify", "lse"}:
        raise ValueError(f"Diamond target {target.name}: synthesis must be 'synplify' or 'lse'")
    script_dir = path.parent.resolve().as_posix()
    strategy = {**DIAMOND_BASE_STRATEGY, **dict(target.options.get("strategy", {})), **dict(case.options.get("diamond_strategy", {}))}
    lpf = path.with_name(f"{top}_case.lpf")
    lpf_lines = ["# SPDX-License-Identifier: Apache-2.0"]
    lpf_lines += [lpf_frequency(port, period) for port, period in dict(case.options.get("clocks", {})).items()]
    lpf_lines += list(case.options.get("lpf_lines", []))
    lpf_lines += [command for _, command, _ in case_constraints(case, "diamond")]
    lpf.write_text("\n".join(lpf_lines) + "\n", encoding="utf-8")
    # the case clocks for Synplify (.fdc): without them Synplify infers the
    # clocks and warns (MT420, MT529) on the sources
    clocks = [line for line in constraint_clocks(case) if line.startswith("create_clock")]
    # LSE gets none: from an .ldc it writes preferences of its own into the
    # map input (BLOCK ASYNCPATHS, BLOCK RESETPATHS and a CLKSKEWDIFF that
    # relates the clocks), and TRACE then times paths between the clocks
    if synthesis == "lse":
        clocks = []
    synth_constraints = path.with_name(f"{top}_synthesis.fdc")
    synth_constraints.write_text("\n".join(["# SPDX-License-Identifier: Apache-2.0", *clocks]) + "\n", encoding="utf-8")
    base = f"{DIAMOND_IMPL}/{top}_{DIAMOND_IMPL}"
    lines = [
        "# SPDX-License-Identifier: Apache-2.0",
        f"set script_dir {tcl(script_dir)}",
        "cd $script_dir",
        "file mkdir reports",
        "proc lm_fail {msg} {",
        '  puts "LM_ERROR: $msg"',
        "  catch {prj_project close}",
        "  exit 1",
        "}",
        "# run a Diamond command line tool; output in a log, a failure stops the flow",
        "proc lm_exec {log args} {",
        "  if {[catch {exec {*}$args > $log 2>@1} msg opts]} {",
        "    set code [dict get $opts -errorcode]",
        '    if {[lindex $code 0] eq "CHILDSTATUS"} { lm_fail "[lindex $args 0] exited with [lindex $code 2], see $log" }',
        '    lm_fail "[lindex $args 0]: $msg"',
        "  }",
        "}",
        "if {[catch {",
        f"  prj_project new -name {tcl(top)} -impl {DIAMOND_IMPL} -dev {tcl(device)} -synthesis {synthesis}",
        "  prj_strgy set_value -strategy Strategy1 " + " ".join(f"{key}={strategy_value(value)}" for key, value in strategy.items()),
    ]
    lines.extend(f"  prj_src add -work lm_util_lib {tcl(src)}" for src in sources)
    lines.extend(
        [
            f"  prj_src add {tcl(wrapper)}",
            *([f"  prj_src add {tcl(synth_constraints.resolve())}"] if clocks else []),
            f"  prj_impl option top {tcl(top)}",
            "  prj_project save",
            f"  file copy -force {tcl(lpf.resolve())} {tcl(top + '.lpf')}",
            f"  prj_run Synthesis -impl {DIAMOND_IMPL}",
            f"  prj_run Translate -impl {DIAMOND_IMPL}",
            f"  prj_run Map -impl {DIAMOND_IMPL}",
        ]
    )
    if diamond_needs_timing(case):
        lines.append(f"  prj_run PAR -impl {DIAMOND_IMPL}")
    lines.append("} err]} { lm_fail $err }")
    if case.chains:
        lines.append(f"lm_exec reports/ldbanno.log ldbanno -w -noslice -n Verilog -o reports/netlist_map.vo {base}_map.ncd")
    if diamond_needs_timing(case):
        lines.append(
            f"lm_exec reports/trce.log trce -v {DIAMOND_TRACE_ITEMS} -fullname -sethld -o reports/trace.twr {base}.ncd {base}.prf"
        )
    lines.extend(["prj_project close", "exit 0", ""])
    path.write_text("\n".join(lines), encoding="utf-8")
    return [[target.executable, *target.options.get("arguments", []), path.as_posix()]]


def diamond_report(case_dir: Path, top: str, suffix: str) -> Path:
    return case_dir / DIAMOND_IMPL / f"{top}_{DIAMOND_IMPL}{suffix}"


def diamond_map_report_error(path: Path) -> str:
    """Empty when the map report covers a complete run without errors."""
    kind = "Diamond map report"
    text, error = read_report(path, kind)
    if error:
        return error
    first = next((line for line in text.splitlines() if line.strip()), "")
    if "Lattice Mapping Report File for Design Module" not in first:
        return f"LM_ERROR: {kind} is not recognized: {path.name}"
    if not re.search(r"^\s+Number of registers:\s+\d+ out of", text, flags=re.MULTILINE):
        return f"LM_ERROR: {kind} is truncated: {path.name}: no design summary"
    errors = re.search(r"^\s+Number of errors:\s+(\d+)", text, flags=re.MULTILINE)
    if not errors or "Run Time and Memory Usage" not in text:
        return f"LM_ERROR: {kind} is truncated: {path.name}: no end of processing"
    if int(errors.group(1)) != 0:
        return f"LM_ERROR: {kind} reports {errors.group(1)} errors: {path.name}"
    return ""


def map_summary_value(text: str, label: str) -> int | None:
    match = re.search(rf"^\s+{re.escape(label)}:?\s+(\d+)", text, flags=re.MULTILINE)
    return int(match.group(1)) if match else None


# resources that hold a packed shift register on ECP5: distributed RAM, block
# RAM, LUT shift registers
DIAMOND_SHIFT_RESOURCES = [
    "SLICEs as RAM",
    "Number used as distributed RAM",
    "Number used as shift registers",
    "Number of block RAMs",
]


def diamond_synthesis_log(case_dir: Path, top: str, synthesis: str) -> Path:
    if synthesis == "lse":
        return case_dir / DIAMOND_IMPL / "synthesis.log"
    return diamond_report(case_dir, top, ".srr")


def synplify_log_error(path: Path) -> str:
    """Empty when a Synplify Pro log (.srr) covers a complete run without errors."""
    kind = "Synplify log"
    text, error = read_report(path, kind)
    if error:
        return error
    if not re.search(r"^#Build: Synplify", text, flags=re.MULTILINE):
        return f"LM_ERROR: {kind} is not recognized: {path.name}"
    if re.search(r"^@E:", text, flags=re.MULTILINE):
        return f"LM_ERROR: {kind} reports errors: {path.name}"
    if not text.rstrip().endswith("###########################################################]"):
        return f"LM_ERROR: {kind} is truncated: {path.name}"
    return ""


def lse_log_error(path: Path) -> str:
    """Empty when an LSE synthesis log covers a complete run without errors."""
    kind = "LSE synthesis log"
    text, error = read_report(path, kind)
    if error:
        return error
    if not re.search(r"^synthesis:\s+version Diamond", text, flags=re.MULTILINE):
        return f"LM_ERROR: {kind} is not recognized: {path.name}"
    if re.search(r"^ERROR - ", text, flags=re.MULTILINE):
        return f"LM_ERROR: {kind} reports errors: {path.name}"
    if "Elapsed CPU time for LSE flow" not in text:
        return f"LM_ERROR: {kind} is truncated: {path.name}"
    return ""


VERILOG_MODULE = re.compile(r"^module\s+(\S+)\s*\(.*?^endmodule", flags=re.MULTILINE | re.DOTALL)
VERILOG_INSTANCE = re.compile(r"^\s*(?:\(\*.*?\*\)\s*)?([A-Za-z_][\w$]*)\s+(\\\S+|[A-Za-z_][\w$]*)\s*\(", flags=re.MULTILINE)
VERILOG_KEYWORDS = {"module", "input", "output", "inout", "wire", "reg", "assign", "defparam", "specify", "endspecify", "endmodule", "parameter"}


def verilog_instances(text: str) -> dict[str, list[tuple[str, str]]]:
    """(cell type, instance name) of every module of a structural Verilog netlist."""
    modules: dict[str, list[tuple[str, str]]] = {}
    for match in VERILOG_MODULE.finditer(text):
        body = match.group(0).split(";", 1)[1] if ";" in match.group(0) else ""
        modules[match.group(1)] = [
            (cell, name.lstrip("\\")) for cell, name in VERILOG_INSTANCE.findall(body) if cell not in VERILOG_KEYWORDS
        ]
    return modules


def flatten_instances(modules: dict[str, list[tuple[str, str]]], top: str, prefix: str = "") -> list[tuple[str, str]]:
    """(primitive or leaf cell, hierarchical name) below top, submodules expanded once per instance."""
    found: list[tuple[str, str]] = []
    for cell, name in modules.get(top, []):
        if cell in modules and modules[cell] and cell != top:
            found.extend(flatten_instances(modules, cell, f"{prefix}{name}/"))
        else:
            found.append((cell, f"{prefix}{name}"))
    return found


DIAMOND_REGISTER = re.compile(r"^(FD1|FL1|IFS1|OFS1|IFD1|OFD1)\w*$")
# ldbanno names the module of an I/O logic block <port>_MGIOL (IOLOGIC site)
DIAMOND_IO_LOGIC = re.compile(r"(?:_MGIOL|IOLOGIC)$")


@dataclass(frozen=True)
class NetlistRegister:
    primitive: str
    name: str
    in_io_logic: bool


def diamond_registers(text: str, top: str) -> list[NetlistRegister]:
    """Register primitives instantiated below top in an ldbanno -noslice netlist.

    The hierarchy is traversed from the requested top, so a module that is
    defined but not instantiated contributes nothing and a module
    instantiated twice contributes its registers twice. ldbanno wraps each
    register primitive (FD1*, FL1*, IFS1*, ...) in a small module
    (svmuxregsre, mfflsre, ...): the register primitive is the instance of
    that module whose cell matches DIAMOND_REGISTER, and the wrapper
    instance carries the register name of the synthesized design. A
    register inside an I/O logic block (<port>_MGIOL) is marked as such,
    whatever its primitive.
    """
    modules = verilog_instances(text)
    if top not in modules:
        return []
    found: list[NetlistRegister] = []

    def walk(module: str, path: tuple[str, ...], stack: tuple[str, ...], in_io: bool) -> None:
        if module in stack:
            raise ValueError(f"recursive instantiation of module {module}")
        for cell, inst in modules[module]:
            if cell in modules:
                # the I/O status of the instantiated module applies to the
                # primitives it contains directly, too
                io = in_io or bool(DIAMOND_IO_LOGIC.search(cell))
                primitives = [inner for inner, _ in modules[cell] if inner not in modules and DIAMOND_REGISTER.match(inner)]
                if primitives:
                    # a wrapper: its instance name is the register name
                    found.extend(NetlistRegister(primitive, "/".join((*path, inst)), io) for primitive in primitives)
                walk(cell, (*path, inst), (*stack, module), io)
            elif DIAMOND_REGISTER.match(cell) and module == top:
                found.append(NetlistRegister(cell, "/".join((*path, inst)), in_io))

    walk(top, (), (), False)
    return found


def netlist_name_matches(name: str, signals: list[str]) -> bool:
    """True when the leaf of a netlist instance name is one of the signals.

    The leaf follows the last '/'; a '.'-separated prefix (instance or
    generate label, as Synplify writes them) is skipped. It may carry
    indexes ([n]) or a suffix that synthesis adds to a bit or a replica
    (_n, _in, __n, __in; LSE writes for example s_x_i0, s_x_78, s_x_0__70
    and, for an array of vectors, s_x_0__i2 or s_x_1[[0__12). Synplify for
    Lattice appends "io" to a register it packs into an I/O cell
    (inst_dut_s_x_metaio[0]): matching it lets cell_type report it.
    """
    leaf = name.split("/")[-1]
    return any(
        re.fullmatch(rf"(?:.*[._])?{re.escape(signal)}(?:io)?(?:\[+\d+\]*|_i?\d+|__i?\d+)*", leaf) for signal in signals
    )


TRACE_PREFERENCE = re.compile(
    r"^Preference: (.*?) ;\n\s+(\d+) items? scored(?:, (\d+) timing errors? detected)?\.[ \t]*$", flags=re.MULTILINE
)
TRACE_ANALYSES = (("setup", "Setup"), ("hold", "Hold"))
TRACE_RULE = "-" * 80
TRACE_HEADER_FIELDS = ("Command line", "Design file", "Preference file", "Device,speed", "Report level")
# the end of a complete TRACE report: the setup-and-hold summary and two
# full rules, each line complete
TRACE_END = re.compile(
    r"^Timing summary \(Setup and Hold\):\n-+\n\s*"
    r"Timing errors: (\d+) \(setup\), (\d+) \(hold\)\n"
    r"Score: (\d+) \(setup\), (\d+) \(hold\)\n"
    r"Cumulative negative slack: (\d+) \((\d+)\+(\d+)\)\n"
    + TRACE_RULE + r"\n\n" + TRACE_RULE + r"\n\n?\Z",
    flags=re.MULTILINE,
)
TRACE_UNRELATED = "Not reported because source and destination domains are unrelated."


def trace_title(name: str) -> str:
    return f"Lattice TRACE Report - {name}, Version"


@dataclasses.dataclass
class TraceSection:
    """One preference section of a TRACE analysis."""

    preference: str
    scored: int
    errors: int | None  # None for a BLOCK preference
    text: str

    @property
    def blocking(self) -> bool:
        return self.preference.upper().startswith("BLOCK")

    @property
    def items(self) -> list[tuple[str, str]]:
        return trace_items(self.text)


@dataclasses.dataclass
class TraceAnalysis:
    """The setup or the hold analysis of a TRACE report."""

    name: str
    text: str
    header: dict[str, str]
    limit: int
    sections: list[TraceSection]
    errors: int
    score: int
    slack: int
    cover: str


def parse_trace_analysis(name: str, title: str, text: str) -> tuple[TraceAnalysis | None, str]:
    """(analysis, "") or (None, reason) for the text of one analysis."""
    header = {}
    for field in TRACE_HEADER_FIELDS:
        match = re.search(rf"^{re.escape(field)}:\s+(.*?)\s*$", text, flags=re.MULTILINE)
        if not match:
            return None, f"no '{field}' in the {name} analysis"
        header[field] = match.group(1)
    limit = re.search(r"limited to (\d+) items per preference", header["Report level"])
    if not limit:
        return None, f"no item limit in the report level of the {name} analysis"
    for heading in ("Report Summary", "Clock Domains Analysis"):
        if not re.search(rf"^{re.escape(heading)}\s*$", text, flags=re.MULTILINE):
            return None, f"no '{heading}' in the {name} analysis"
    summary = re.search(
        rf"^Timing summary \({title}\):\n-+\n\s*"
        r"Timing errors: (\d+)\s+Score: (\d+)\n"
        r"Cumulative negative slack: (\d+)\n\s*"
        r"(Constraints cover \d+ paths?, \d+ nets?, and \d+ connections? \([\d.]+% coverage\))[ \t]*$",
        text,
        flags=re.MULTILINE,
    )
    if not summary:
        return None, f"incomplete 'Timing summary ({title}):'"
    body = text.split("\nReport Summary\n", 1)[0]
    matches = list(TRACE_PREFERENCE.finditer(body))
    if len(matches) != len(re.findall(r"^Preference: ", body, flags=re.MULTILINE)):
        return None, f"a preference section of the {name} analysis has no complete items-scored line"
    sections = []
    for index, match in enumerate(matches):
        stop = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        errors = None if match.group(3) is None else int(match.group(3))
        section = TraceSection(match.group(1).strip(), int(match.group(2)), errors, body[match.start() : stop])
        if section.blocking != (errors is None):
            return None, f"malformed items-scored line for '{section.preference}' in the {name} analysis"
        listed = len(section.items)
        if listed != min(section.scored, int(limit.group(1))):
            return None, f"the {name} analysis lists {listed} paths for '{section.preference}', which scores {section.scored}"
        sections.append(section)
    errors = int(summary.group(1))
    if sum(section.errors or 0 for section in sections) != errors:
        return None, f"the timing errors of the {name} preferences do not add up to its summary ({errors})"
    analysis = TraceAnalysis(
        name, text, header, int(limit.group(1)), sections, errors, int(summary.group(2)), int(summary.group(3)), summary.group(4)
    )
    return analysis, ""


def parse_trace(text: str) -> tuple[dict[str, TraceAnalysis], str]:
    """({"setup": ..., "hold": ...}, "") for a complete, consistent TRACE report, else ({}, reason).

    Each analysis is validated on its own (header, report summary,
    clock-domain analysis, timing summary with errors, score, cumulative
    slack and coverage, every preference section with its items scored and
    as many listed paths as it scores up to the item limit, timing errors
    that add up); then both together (the same run header apart from the
    speed grade, the same preferences with the same scores and, within the
    item limit, the same listed paths, the same coverage) and against the
    final setup-and-hold summary, which must end the report with two full
    rules.
    """
    setup_title, hold_title = trace_title("Setup"), trace_title("Hold")
    if text.count(setup_title) != 1:
        return {}, "not recognized" if setup_title not in text else "inconsistent: several setup analyses"
    if text.count(hold_title) != 1:
        return {}, "truncated: no hold analysis" if hold_title not in text else "inconsistent: several hold analyses"
    setup_text, _, hold_text = text.partition(hold_title)
    if setup_title not in setup_text:
        return {}, "inconsistent: the hold analysis precedes the setup analysis"
    analyses: dict[str, TraceAnalysis] = {}
    for (name, title), part in zip(TRACE_ANALYSES, (setup_text, hold_title + hold_text)):
        analysis, reason = parse_trace_analysis(name, title, part)
        if analysis is None:
            return {}, f"truncated: {reason}"
        analyses[name] = analysis
    setup, hold = analyses["setup"], analyses["hold"]
    for field in TRACE_HEADER_FIELDS:
        a, b = setup.header[field], hold.header[field]
        if field == "Device,speed":
            a, b = a.rsplit(",", 1)[0], b.rsplit(",", 1)[0]
        if a != b:
            return {}, f"inconsistent: '{field}' differs between the setup and hold analyses"
    if [(s.preference, s.scored) for s in setup.sections] != [(s.preference, s.scored) for s in hold.sections]:
        return {}, "inconsistent: the setup and hold analyses list different preferences or scores"
    for a, b in zip(setup.sections, hold.sections):
        if a.scored <= setup.limit and sorted(a.items) != sorted(b.items):
            return {}, f"inconsistent: the setup and hold analyses list different paths for '{a.preference}'"
    if setup.cover != hold.cover:
        return {}, "inconsistent: the setup and hold analyses cover different paths"
    if trace_global_preferences(setup.text) != trace_global_preferences(hold.text):
        return {}, "inconsistent: the setup and hold analyses list different global preferences"
    # TRACE may list the lines of a clock domain in another order in the hold analysis
    if sorted(trace_clock_domain_lines(setup.text)) != sorted(trace_clock_domain_lines(hold.text)):
        return {}, "inconsistent: the setup and hold analyses report different clock domains"
    end = TRACE_END.search(text)
    if not end:
        return {}, "truncated: no complete 'Timing summary (Setup and Hold):' and closing rules at the end"
    values = [int(value) for value in end.groups()]
    if values[:4] != [setup.errors, hold.errors, setup.score, hold.score] or values[5:] != [setup.slack, hold.slack] or values[4] != values[5] + values[6]:
        return {}, "inconsistent: the setup-and-hold summary does not match the setup and hold analyses"
    return analyses, ""


def trace_report_error(path: Path) -> str:
    """Empty when a TRACE report is complete and consistent (parse_trace)."""
    kind = "TRACE report"
    text, error = read_report(path, kind)
    if error:
        return error
    _, reason = parse_trace(text)
    if not reason:
        return ""
    # reason: "<state>" or "<state>: <detail>", state being not recognized, truncated or inconsistent
    state, _, detail = reason.partition(": ")
    return f"LM_ERROR: {kind} is {state}: {path.name}" + (f": {detail}" if detail else "")


UNTIMED_REASONS = {
    # the path starts at a pad and BLOCK ASYNCPATHS is in force
    "asyncpaths": "BLOCK ASYNCPATHS in force",
    # the clock-domain analysis does not report the transfer between the two clocks
    "unrelated": "unrelated clocks",
    # a BLOCK preference lists the path as blocked
    "blocked": "blocked by a BLOCK preference",
}


def path_hits(sections: list[TraceSection], spec: dict[str, Any], blocking: bool) -> list[str]:
    """source->destination of the listed paths that match a path spec, under timing (or BLOCK) preferences."""
    return [
        f"{src}->{dst}"
        for section in sections
        if section.blocking == blocking
        for src, dst in section.items
        if fnmatch.fnmatchcase(src, spec["from"]) and fnmatch.fnmatchcase(dst, spec["to"])
    ]


def trace_untimed_evidence(analyses: dict[str, TraceAnalysis], spec: dict[str, Any]) -> str:
    """Positive evidence, in both analyses, that TRACE leaves a path untimed for the reason the spec declares.

    Returns "evidence=<reason> ..." when both the setup and the hold
    analysis state the reason, "evidence=none expected=<reason> ..." when
    neither does, and an LM_ERROR when they disagree. The absence of the
    path from the timed sections alone proves nothing.
    """
    reason = spec.get("because")
    found: dict[str, bool] = {}
    for name, analysis in analyses.items():
        if reason == "asyncpaths":
            found[name] = "BLOCK ASYNCPATHS" in trace_global_preferences(analysis.text)
            detail = "global preference BLOCK ASYNCPATHS"
        elif reason == "unrelated":
            source, destination = spec["clocks"]
            found[name] = trace_unrelated_transfer(analysis.text, source, destination)
            detail = f"transfer {source}->{destination} not reported, unrelated clocks"
        elif reason == "blocked":
            blocked = path_hits(analysis.sections, spec, blocking=True)
            found[name] = bool(blocked)
            if name == "setup":
                detail = f"blocked_paths={len(blocked)}" + (f" first={blocked[0]}" if blocked else "")
        else:
            return f"evidence=none expected={reason}: LM_ERROR: unknown reason"
    if found["setup"] != found["hold"]:
        stated = "setup" if found["setup"] else "hold"
        return f"LM_ERROR: TRACE setup and hold evidence disagree: only the {stated} analysis states {UNTIMED_REASONS[reason]}"
    return f"evidence={reason} {detail}" if found["setup"] else f"evidence=none expected={reason} ({detail} not found)"


def trace_global_preferences(text: str) -> list[str]:
    """Global preferences in force (BLOCK ASYNCPATHS, ...), listed after the report information of an analysis."""
    match = re.search(r"^Report level:[^\n]*\n-+\n(.*?)^-+\n", text, flags=re.MULTILINE | re.DOTALL)
    return [" ".join(line.split()) for line in match.group(1).splitlines() if line.strip()] if match else []


def trace_clock_domain_lines(text: str) -> list[str]:
    """The non-empty lines of the clock-domain analysis of an analysis."""
    analysis = text.partition("\nClock Domains Analysis")[2].partition("\nTiming summary (")[0]
    return [line.rstrip() for line in analysis.splitlines() if line.strip() and not set(line.strip()) <= {"-"}]


def trace_unrelated_transfer(text: str, source_port: str, destination_port: str) -> bool:
    """True when the clock-domain analysis of an analysis reports the transfer between two clock ports as not reported because the clocks are unrelated."""
    analysis = text.partition("\nClock Domains Analysis")[2].partition("\nTiming summary (")[0]
    # one top-level block per destination clock domain, its sources indented below
    for block in re.split(r"\n(?=Clock Domain: )", analysis):
        if not re.match(rf"Clock Domain: \S+\s+Source: {re.escape(destination_port)}\.PAD\b", block):
            continue
        for entry in re.split(r"\n(?=\s+Clock Domain: )", block)[1:]:
            if re.match(rf"\s+Clock Domain: \S+\s+Source: {re.escape(source_port)}\.PAD\b", entry) and TRACE_UNRELATED in entry:
                return True
    return False


def lpf_tokens(command: str) -> list[str]:
    """Normalized tokens of a preference: upper-case keywords, quoted names kept, numbers as values."""
    tokens: list[str] = []
    for token in re.findall(r'"[^"]*"|[^\s;]+', command):
        if token.startswith('"'):
            tokens.append(token)
        elif re.fullmatch(r"\d+(?:\.\d*)?|\.\d+", token):
            tokens.append(f"{float(token):g}")
        else:
            tokens.append(token.upper())
    return tokens


def trace_items(section: str) -> list[tuple[str, str]]:
    """(source, destination) of the paths listed in one preference section.

    A timing preference lists each path after "Passed:" or "Error:"; a BLOCK
    preference lists the paths it removes, one Source/Destination pair each.
    """
    items: list[tuple[str, str]] = []
    splitter = r"\n(?=\s+Source:)" if section.startswith("Preference: BLOCK") else r"\n(?:Passed|Error): "
    for block in re.split(splitter, section)[1:]:
        source = re.search(r"^\s+Source:\s+\S+\s+(?:\S+\s+)?(\S+)(?:\s+\(from .*\))?\s*$", block, flags=re.MULTILINE)
        destination = re.search(r"^\s+Destination:\s+\S+\s+(?:Data in|\S+)\s+(\S+)(?:\s+\(to .*\))?\s*$", block, flags=re.MULTILINE)
        if source and destination:
            items.append((source.group(1), destination.group(1)))
    return items


def is_window_command(label: str, command: str) -> bool:
    """A filled-in s1 or dst command of the Libero or Diamond template."""
    return label.startswith("lm_util_cdc:") and bool(re.search(r"_lmcdc_(s1|dst)\b", command))


def endpoint_detail(found: dict[str, set[str]], expected: list[str], bad: list[str]) -> tuple[bool, str]:
    """(ok, detail) of an endpoint check: every analysis lists exactly the expected registers."""
    want = set(expected)
    parts = []
    for name, endpoints in found.items():
        missing = sorted(want - endpoints)
        extra = sorted(endpoints - want)
        parts.append(f"{name}={len(endpoints)} {name}_missing={','.join(missing)} {name}_unexpected={','.join(extra)}")
    ok = bool(found) and all(endpoints == want for endpoints in found.values()) and not bad
    return ok, f"expected={len(want)} " + " ".join(parts) + f" bad={';'.join(bad)}"


def has_reset_synchronizer(case: SynthCase) -> bool:
    """The case design contains a reset synchronizer: lm_util_cdc_reset, or _lmcdc_rst stages of a fixture."""
    if case.entity == "lm_util_cdc_reset":
        return True
    for name in case.options.get("extra_files", []):
        path = rel_to_repo(name)
        if path.is_file() and re.search(r"\blm_util_cdc_reset\b|_lmcdc_rst\b", path.read_text(encoding="utf-8", errors="ignore"), flags=re.IGNORECASE):
            return True
    return False


def diamond_gsr_check(map_text: str, map_error: str) -> tuple[bool, str]:
    """Map placed no reset on the global set/reset network (GSR), which TRACE does not time.

    With GSR inference on, Map may turn the pin reset of a reset
    synchronizer, or its synchronized output, into GSR: the assertion of the
    stages or the recovery of the downstream registers is then untimed.
    """
    if map_error:
        return False, map_error
    used = re.findall(r"^\s*Number of GSRs:\s+(\d+) out of \d+", map_text, flags=re.MULTILINE)
    if len(used) != 1:
        return False, "LM_ERROR: Map report has no single 'Number of GSRs' line"
    # Synplify: "The local reset signal 'x' of the design has been inferred as
    # Global Set Reset (GSR)..."; LSE: "The Global Set Reset (GSR) resource
    # has been used...". Both, wrapped over lines: "The reset signal used
    # for GSR control is 'x'."
    inferred = re.findall(r"The\s+reset\s+signal\s+used\s+for\s+GSR\s+control\s+is\s+'([^']+)'", map_text)
    gsrs = int(used[0])
    return gsrs == 0 and not inferred, f"gsrs={gsrs} inferred={','.join(inferred)}"


def diamond_endpoint_check(analyses: dict[str, "TraceAnalysis"], constraints: list[tuple[str, str, list[str]]], expected: list[str]) -> tuple[bool, str]:
    """The registers listed under the s1 and dst template preferences, in the setup and in the hold analysis.

    Every occurrence of a window preference lists exactly as many paths as it
    scores; the union of their destinations must be the expected set in both
    analyses.
    """
    windows = [command for label, command, _ in constraints if is_window_command(label, command)]
    if set(analyses) != {"setup", "hold"}:
        return False, "LM_ERROR: TRACE report has no setup and hold analysis"
    found: dict[str, set[str]] = {}
    bad: list[str] = []
    for name in ("setup", "hold"):
        found[name] = set()
        for command in windows:
            sections = [s for s in analyses[name].sections if lpf_tokens(s.preference) == lpf_tokens(command)]
            if not sections:
                bad.append(f"{name}:not_listed:{command}")
            for section in sections:
                items = section.items
                if len(items) != section.scored:
                    bad.append(f"{name}:scored={section.scored}:listed={len(items)}")
                found[name].update(destination for _, destination in items)
    return endpoint_detail(found, expected, bad)


def diamond_checks(target: Target, case: SynthCase, case_dir: Path) -> list[str]:
    lines: list[str] = []
    top = wrapper_name()
    synthesis = target.options.get("synthesis", "synplify")

    def check(name: str, ok: bool, detail: str) -> None:
        lines.append(f"LM_CHECK {'PASS' if ok else 'FAIL'} {name} {detail}")

    map_path = diamond_report(case_dir, top, ".mrp")
    map_error = diamond_map_report_error(map_path)
    map_text = "" if map_error else map_path.read_text(encoding="utf-8", errors="ignore")
    if has_reset_synchronizer(case):
        check(GSR_CHECK, *diamond_gsr_check(map_text, map_error))

    if case.chains:
        net_path = case_dir / "reports" / "netlist_map.vo"
        # the same validator as for the original report of a negative case
        net_error = diamond_netlist_error(net_path, top)
        registers = [] if net_error else diamond_registers(net_path.read_text(encoding="utf-8", errors="ignore"), top)
        for chain in case.chains:
            label, signals, expected = chain["label"], list(chain["signals"]), int(chain["registers"])
            if net_error:
                check(f"chain:{label}:count", False, net_error)
                check(f"chain:{label}:cell_type", False, net_error)
                continue
            found = [reg for reg in registers if netlist_name_matches(reg.name, signals)]
            check(f"chain:{label}:count", len(found) == expected, f"expected={expected} found={len(found)}")
            # slice flip-flops; an I/O register (IFS1*, OFS1*, or any register
            # in an I/O logic block) is not a synchronizer stage
            bad = [
                f"{reg.name}({reg.primitive}{',io_logic' if reg.in_io_logic else ''})"
                for reg in found
                if not reg.primitive.startswith(("FD1", "FL1")) or reg.in_io_logic
            ]
            check(f"chain:{label}:cell_type", bool(found) and not bad, f"not_slice_ff={','.join(bad)}")
        if net_error:
            check(NO_IO_REGISTER, False, net_error)
        else:
            signals = [signal for chain in case.chains for signal in chain["signals"]]
            found = [reg for reg in registers if netlist_name_matches(reg.name, signals)]
            io = [
                f"{reg.name}({reg.primitive})"
                for reg in found
                if reg.in_io_logic or reg.primitive.startswith(("IFS1", "OFS1", "IFD1", "OFD1"))
            ]
            check(NO_IO_REGISTER, bool(found) and not io, f"registers={len(found)} io={','.join(io)}")

    if case.registers is not None:
        total = None if map_error else map_summary_value(map_text, "Number of registers")
        if map_error:
            check("registers", False, map_error)
        elif total is None:
            check("registers", False, f"LM_ERROR: map report has no 'Number of registers': {map_path.name}")
        else:
            check("registers", total == case.registers, f"expected={case.registers} found={total}")

    if case.no_shift_register:
        if map_error:
            check("no_shift_register", False, map_error)
        else:
            values = {label: map_summary_value(map_text, label) for label in DIAMOND_SHIFT_RESOURCES}
            missing = [label for label, value in values.items() if value is None]
            used = [f"{label}={value}" for label, value in values.items() if value]
            if missing:
                check("no_shift_register", False, f"LM_ERROR: map report has no '{missing[0]}': {map_path.name}")
            else:
                check("no_shift_register", not used, "used=" + ",".join(used))

    if case.no_warnings:
        log_path = diamond_synthesis_log(case_dir, top, synthesis)
        log_error = (lse_log_error if synthesis == "lse" else synplify_log_error)(log_path)
        log_text = "" if log_error else log_path.read_text(encoding="utf-8", errors="ignore")
        pattern = r"^WARNING - " if synthesis == "lse" else r"^@W:"
        # LSE names the source file only in analysis warnings; the warnings
        # of elaboration and optimization name the instance path instead
        names = case.no_warnings + ([f"\\{DUT_INSTANCE}/"] if synthesis == "lse" else [])
        ok, detail = warning_check(log_text, log_error, pattern, names, allowed_warnings(target))
        check("no_warnings", ok, detail)

    constraints = case_constraints(case, "diamond")
    if constraints or case.timing_paths or case.preference_checks:
        twr_path = case_dir / "reports" / "trace.twr"
        twr_error = trace_report_error(twr_path)
        analyses: dict[str, TraceAnalysis] = {}
        if not twr_error:
            analyses, _ = parse_trace(twr_path.read_text(encoding="utf-8", errors="ignore"))

        def scores(preference: str) -> dict[str, list[int]]:
            """Items scored by every occurrence of a preference, per analysis."""
            return {
                name: [s.scored for s in analysis.sections if lpf_tokens(s.preference) == lpf_tokens(preference)]
                for name, analysis in analyses.items()
            }

        def scores_detail(found: dict[str, list[int]]) -> str:
            if not any(found.values()):
                return "items_scored=none"
            return "items_scored=" + " ".join(f"{name}:{','.join(str(v) for v in values) or 'none'}" for name, values in found.items())

        for label, command, _ in constraints:
            if twr_error or map_error:
                check(f"constraint:{label}:applied", False, twr_error or map_error)
                if is_scored_preference(command):
                    check(f"constraint:{label}:scored", False, twr_error or map_error)
                continue
            found = scores(command)
            # a DEFINE is not a timing preference: applied when the map
            # report states no preference error
            applied = all(found.values()) or not is_scored_preference(command)
            check(f"constraint:{label}:applied", applied, "" if applied else "preference not in both TRACE analyses")
            if is_scored_preference(command):
                # preferences that cover the same paths: TRACE scores the paths
                # under the last one only and the others show 0 items scored,
                # so every occurrence must score, in the setup and in the hold
                # analysis (one LogiMentor CDC file per design)
                ok = all(values and min(values) > 0 for values in found.values())
                check(f"constraint:{label}:scored", ok, scores_detail(found))
        if constraints:
            pref_errors = [line.strip() for line in map_text.splitlines() if re.search(r"(Syntax|Semantic) error|preference .*(ignored|error)", line, flags=re.IGNORECASE)]
            check("constraints:valid", not map_error and not pref_errors, map_error or f"preference_errors={len(pref_errors)}" + (f" first={pref_errors[0]}" if pref_errors else ""))
        if case.window_roles:
            if twr_error or map_error:
                check(ENDPOINT_CHECK, False, twr_error or map_error)
            else:
                ok, detail = diamond_endpoint_check(analyses, constraints, case.constraint_endpoints(target_keys(target)))
                check(ENDPOINT_CHECK, ok, detail)
        for spec in case.preference_checks:
            # a preference of lpf_lines: present in both TRACE analyses, every
            # occurrence with the expected score (positive: applied; zero:
            # overridden)
            name = f"preference:{spec['label']}"
            if twr_error or map_error:
                check(name, False, twr_error or map_error)
                continue
            if spec.get("scored") not in {"positive", "zero"}:
                check(name, False, f"LM_ERROR: preference_checks.{spec['label']}: scored must be 'positive' or 'zero'")
                continue
            found = scores(spec["preference"])
            if spec["scored"] == "positive":
                ok = all(values and min(values) > 0 for values in found.values())
            else:
                ok = all(values and max(values) == 0 for values in found.values())
            check(name, ok, f"{scores_detail(found)} expected={spec['scored']}")
        for kind, spec in case.timing_paths:
            name = f"timing:{kind}:{spec['label']}"
            if twr_error:
                check(name, False, twr_error)
                continue
            # paths a BLOCK preference lists are removed from the analysis
            hits = {analysis_name: path_hits(analysis.sections, spec, blocking=False) for analysis_name, analysis in analyses.items()}
            if bool(hits["setup"]) != bool(hits["hold"]):
                stated = "setup" if hits["setup"] else "hold"
                check(name, False, f"LM_ERROR: TRACE setup and hold evidence disagree: only the {stated} analysis times the path")
                continue
            if kind == "timed" or hits["setup"]:
                ok = not hits["setup"] if kind == "untimed" else bool(hits["setup"])
                check(name, ok, f"timed_paths={len(hits['setup'])}" + (f" first={hits['setup'][0]}" if hits["setup"] else ""))
                continue
            # TRACE lists the scored paths up to its item limit: beyond it, an
            # absent path may still be timed
            beyond = [(a.name, s) for a in analyses.values() for s in a.sections if not s.blocking and s.scored > a.limit]
            if beyond:
                analysis_name, section = beyond[0]
                check(name, False, f"LM_ERROR: the TRACE {analysis_name} analysis lists only {analyses[analysis_name].limit} of {section.scored} paths for '{section.preference}'")
                continue
            # an untimed path needs positive evidence of why TRACE does not time it
            evidence = trace_untimed_evidence(analyses, spec)
            if evidence.startswith("LM_ERROR"):
                check(name, False, evidence)
            else:
                check(name, not evidence.startswith("evidence=none"), f"timed_paths=0 {evidence}")
    return lines


DEFAULT_LOCK_DIR = Path("/tmp") if os.name != "nt" else Path(tempfile.gettempdir())


def configured_lock_dir(run_cfg: dict[str, Any]) -> Path:
    """The host-wide lock directory: [run] lock_dir (absolute after ~ expansion) or DEFAULT_LOCK_DIR.

    A relative directory would resolve against the working directory of
    each runner, so two runners could hold different locks at once.
    """
    value = run_cfg.get("lock_dir")
    if value is None:
        return DEFAULT_LOCK_DIR
    if not isinstance(value, str) or not value:
        raise ValueError("[run] lock_dir must be a non-empty path")
    path = Path(os.path.expanduser(value))
    if not path.is_absolute():
        raise ValueError(f"[run] lock_dir must be an absolute path (every runner on the host must use the same lock): {value}")
    return path


class HostLock:
    """Inter-process lock on this host, for tools with a single-seat license (POSIX only).

    Two Diamond runs at the same time fail on the license ("Licensed number
    of users already reached"); the lock makes every runner process on the
    host wait for the running case instead. The lock file lives in one
    host-wide directory (DEFAULT_LOCK_DIR, or [run] lock_dir), not in the
    per-user temporary directory. It is opened without following a
    symbolic link and must be a regular file with one link, owned by the
    user running the campaign; its permissions are set on the verified
    descriptor. The locked descriptor is passed to the vendor processes
    (fileno()) and never unlocked explicitly: the lock stays held until the
    last of them has exited and closed it, even if the runner itself is
    killed.
    """

    def __init__(self, name: str, directory: Path = DEFAULT_LOCK_DIR) -> None:
        self.path = directory / f"lm_vendor_synth_{name}.lock"
        self.fd = -1

    def fileno(self) -> int:
        return self.fd

    def open_verified(self) -> int:
        if os.name == "nt":
            raise OSError("the host lock is supported on POSIX hosts only")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            fd = os.open(self.path, flags, 0o600)
        except OSError as exc:
            raise OSError(f"cannot open the lock file {self.path} (a symbolic link is refused): {exc}") from exc
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise OSError(f"the lock file {self.path} is not a regular file with one link")
            if info.st_uid != os.getuid():
                raise OSError(
                    f"the lock file {self.path} belongs to another user (uid {info.st_uid}); "
                    "set [run] lock_dir to a directory of your own"
                )
            os.fchmod(fd, 0o600)
        except BaseException:
            os.close(fd)
            raise
        return fd

    def __enter__(self) -> "HostLock":
        import fcntl

        self.fd = self.open_verified()
        try:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                print(f"  waiting for {self.path}")
                fcntl.flock(self.fd, fcntl.LOCK_EX)
        except BaseException:
            os.close(self.fd)
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        # closing, not unlocking: a vendor process that still holds the
        # inherited descriptor keeps the lock
        os.close(self.fd)
        self.fd = -1


class Terminated(Exception):
    """The runner received SIGTERM or SIGHUP."""


TERMINATION_SIGNALS = tuple(getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGHUP") if hasattr(signal, name))
TERMINATING = {"active": False}


def install_signal_handlers() -> None:
    """Turn the first SIGINT, SIGTERM or SIGHUP into an exception; ignore later ones.

    The exception stops the running case: its vendor process group is
    stopped and reaped before the campaign ends. A second signal during
    that cleanup is ignored, so that it cannot interrupt it.
    """

    def handler(signum: int, _frame: Any) -> None:
        if TERMINATING["active"]:
            print(f"  signal {signum} ignored: stopping the vendor processes")
            return
        TERMINATING["active"] = True
        if signum == getattr(signal, "SIGINT", None):
            raise KeyboardInterrupt
        raise Terminated(f"terminated by signal {signum}")

    for signum in TERMINATION_SIGNALS:
        signal.signal(signum, handler)


@contextlib.contextmanager
def deferred_signals() -> Any:
    """Defer SIGINT, SIGTERM and SIGHUP while a vendor process group is stopped."""
    if os.name == "nt" or not hasattr(signal, "pthread_sigmask"):
        yield
        return
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, TERMINATION_SIGNALS)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


STOP_GRACE_SECONDS = 20.0


def signal_group(pgid: int, signum: int) -> bool:
    """Send signum to a process group; False when the group no longer exists."""
    try:
        os.killpg(pgid, signum)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def group_alive(pgid: int) -> bool:
    return signal_group(pgid, 0)


def stop_group(proc: subprocess.Popen[Any]) -> None:
    """Stop a vendor process and every process of its group, then reap it.

    Termination signals are deferred until the group is stopped. On Windows
    only the vendor process itself is stopped.
    """
    if os.name == "nt":
        proc.kill()
        proc.wait()
        return
    with deferred_signals():
        stop_posix_group(proc)


def stop_posix_group(proc: subprocess.Popen[Any]) -> None:
    pgid = proc.pid
    if signal_group(pgid, signal.SIGTERM):
        deadline = time.monotonic() + STOP_GRACE_SECONDS
        while time.monotonic() < deadline:
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=0.2)
            if proc.poll() is not None and not group_alive(pgid):
                break
        signal_group(pgid, signal.SIGKILL)
    proc.wait()


def run_vendor_command(command: list[str], cwd: Path, stdout: Any, stderr: Any, env: dict[str, str], keep_fds: tuple[int, ...]) -> int:
    """Run one vendor command in its own process group and return its exit status.

    The command, and any process it starts, form one group: when the runner
    is interrupted or terminated, the whole group is stopped and reaped
    before the exception goes on (and before a host lock is released);
    processes left in the group after a normal exit are stopped too.
    keep_fds (the host lock) are inherited by the vendor processes.
    """
    if os.name == "nt":
        proc = subprocess.Popen(command, cwd=cwd, stdout=stdout, stderr=stderr, text=True, env=env)
    else:
        proc = subprocess.Popen(
            command, cwd=cwd, stdout=stdout, stderr=stderr, text=True, env=env, start_new_session=True, pass_fds=keep_fds
        )
    try:
        returncode = proc.wait()
    except BaseException:
        stop_group(proc)
        raise
    if os.name != "nt" and group_alive(proc.pid):
        print(f"  stopping processes left by {Path(command[0]).name}")
        stop_group(proc)
    return returncode


SUMMARY_FILES = ("summary.json", "summary.md")


def output_location_error(campaign: Path) -> str:
    """Error when results would be written to a path of the repository that Git does not ignore.

    The results record the host name and local paths, so inside the
    repository the campaign directory and both summaries must be ignored
    (vendor_synth_out/).
    """
    resolved = campaign.resolve()
    if resolved != REPO_ROOT and REPO_ROOT not in resolved.parents:
        return ""
    paths = [resolved.relative_to(REPO_ROOT).as_posix() + "/"] + [
        (resolved / name).relative_to(REPO_ROOT).as_posix() for name in SUMMARY_FILES
    ]
    try:
        proc = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "check-ignore", "--no-index", "--verbose", "--non-matching", "--", *paths],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return f"cannot check whether {campaign} is ignored by Git ({exc}); use a directory outside the repository"
    if proc.returncode not in {0, 1}:
        return f"cannot check whether {campaign} is ignored by Git: {proc.stderr.strip()}"
    # --verbose --non-matching lists every path as "<source>:<line>:<pattern>\t<path>";
    # no pattern ("::") or a negated pattern ("!...") means not ignored
    not_ignored = [
        line.split("\t", 1)[-1]
        for line in proc.stdout.splitlines()
        if line.split("\t", 1)[0].split(":", 2)[-1] in {""} or line.split("\t", 1)[0].split(":", 2)[-1].startswith("!")
    ]
    if not_ignored or len(proc.stdout.splitlines()) != len(paths):
        return (
            f"output directory {campaign} is inside the repository and not ignored by Git "
            f"({', '.join(not_ignored) or 'unverified'}): the results record the host name and local paths; "
            "use vendor_synth_out/ or a directory outside the repository"
        )
    return ""


def campaign_directory(base: Path) -> Path:
    """A new, unique directory for one campaign, created atomically below base.

    The directory and both summary paths are checked against the Git ignore
    rules before anything is written to them; a directory that is not
    ignored is removed again.
    """
    base.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(tz=dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    campaign = Path(tempfile.mkdtemp(prefix=f"{stamp}_", dir=base))
    error = output_location_error(campaign)
    if error:
        campaign.rmdir()
        raise SystemExit(f"ERROR: {error}")
    return campaign


# --- Microchip Libero SoC -------------------------------------------------------
# Libero runs as a project flow: SYNTHESIZE (Synplify Pro), and for timing
# checks PLACEROUTE and VERIFYTIMING, then a SmartTime script that checks
# the constraint examples. The structural checks read the synthesized
# netlist (.vm) and the Synplify log; the Synplify CDC report and the
# SmartTime CDC report are archived as information only.

LIBERO_DEVICE_KEYS = ("family", "die", "package", "speed", "die_voltage", "part_range")


def libero_needs_timing(case: SynthCase) -> bool:
    return bool(case_constraints(case, "libero")) or bool(case.options.get("sdc_lines"))


def write_libero_script(path: Path, target: Target, case: SynthCase, top: str, sources: list[Path], wrapper: Path) -> list[list[str]]:
    missing = [key for key in LIBERO_DEVICE_KEYS if key not in target.options]
    if missing:
        raise ValueError(f"Libero target {target.name} requires the options {', '.join(missing)}")
    script_dir = path.parent.resolve()
    clocks = [line for line in constraint_clocks(case) if line.startswith("create_clock")]
    synth_sdc = script_dir / f"{top}_synthesis.sdc"
    synth_sdc.write_text("\n".join(["# SPDX-License-Identifier: Apache-2.0", *clocks]) + "\n", encoding="utf-8")
    constraints = case_constraints(case, "libero")
    timing_sdc = script_dir / f"{top}_timing.sdc"
    timing_sdc.write_text(
        "\n".join(
            ["# SPDX-License-Identifier: Apache-2.0", *constraint_clocks(case), *case.options.get("sdc_lines", []), *[command for _, command, _ in constraints]]
        )
        + "\n",
        encoding="utf-8",
    )
    module = f"{top}::work"
    device = " ".join(f"-{key} {tcl(str(target.options[key]))}" for key in LIBERO_DEVICE_KEYS)
    lines = [
        "# SPDX-License-Identifier: Apache-2.0",
        f"set script_dir {tcl(script_dir.as_posix())}",
        "file mkdir [file join $script_dir reports]",
        "file delete -force [file join $script_dir project]",
        "if {[catch {",
        f"  new_project -location [file join $script_dir project] -name {tcl(top)} -hdl VHDL {device}",
        "  project_settings -vhdl_mode {VHDL_2008}",
        "  add_library -library {lm_util_lib}",
    ]
    for src in sources:
        lines.append(f"  create_links -hdl_source {tcl(src)}")
        lines.append(f"  add_file_to_library -library {{lm_util_lib}} -file {tcl(src)}")
    lines.extend(
        [
            f"  create_links -hdl_source {tcl(wrapper)}",
            "  build_design_hierarchy",
            f"  set_root -module {tcl(module)}",
        ]
    )
    if clocks:
        lines.append(f"  create_links -sdc {tcl(synth_sdc.as_posix())}")
        lines.append(f"  organize_tool_files -tool {{SYNTHESIZE}} -file {tcl(synth_sdc.as_posix())} -module {tcl(module)} -input_type {{constraint}}")
    if libero_needs_timing(case):
        lines.append(f"  create_links -sdc {tcl(timing_sdc.as_posix())}")
        for tool in ("PLACEROUTE", "VERIFYTIMING"):
            lines.append(f"  organize_tool_files -tool {{{tool}}} -file {tcl(timing_sdc.as_posix())} -module {tcl(module)} -input_type {{constraint}}")
    elif case.chains and clocks:
        # the clocks make place and route timing driven, the only mode in
        # which it combines registers into I/O registers
        lines.append(f"  create_links -sdc {tcl(timing_sdc.as_posix())}")
        lines.append(f"  organize_tool_files -tool {{PLACEROUTE}} -file {tcl(timing_sdc.as_posix())} -module {tcl(module)} -input_type {{constraint}}")
    lines.append("  run_tool -name {SYNTHESIZE}")
    if case.chains:
        # let place and route combine registers into I/O registers, so that
        # chains:no_io_register sees whether a synchronizer stage moved
        # there (timing-driven place and route only)
        lines.append("  configure_tool -name {PLACEROUTE} -params {IOREG_COMBINING:true}")
    if libero_needs_timing(case):
        st = script_dir / "smarttime_checks.tcl"
        st.write_text("\n".join(smarttime_checks(case, script_dir)) + "\n", encoding="utf-8")
        lines.extend(
            [
                "  run_tool -name {PLACEROUTE}",
                "  run_tool -name {VERIFYTIMING}",
                f"  run_tool -name {{VERIFYTIMING}} -script {tcl(st.as_posix())}",
            ]
        )
    elif case.chains:
        # compile (I/O register combining) runs with place and route
        lines.append("  run_tool -name {PLACEROUTE}")
    lines.extend(
        [
            "  save_project",
            '} err]} { puts "LM_ERROR: $err"; exit 1 }',
            "exit 0",
            "",
        ]
    )
    path.write_text("\n".join(lines), encoding="utf-8")
    return [[target.executable, f"SCRIPT:{path.as_posix()}", f"LOGFILE:{(script_dir / 'libero.log').as_posix()}"]]


def smarttime_pins(collection: str) -> str:
    """A get_pins query as the SmartTime Tcl API takes it.

    The SDC file names a pin <cell>/<pin> (the <cell>:<pin> form is an SDC
    error), while the Tcl API of SmartTime lists and matches <cell>:<pin>.
    """
    return re.sub(r"(get_pins\s+(?:-\S+\s+)*\{[^}]*)/(\w+)\}", r"\1:\2}", collection)


def smarttime_checks(case: SynthCase, script_dir: Path) -> list[str]:
    """SmartTime script: objects of every collection, listed exceptions, information reports."""
    reports = (script_dir / "reports").as_posix()
    constraints = case_constraints(case, "libero")
    expected = expected_exceptions(case, "libero")
    lines = [
        "# SPDX-License-Identifier: Apache-2.0",
        f"set lm_fh [open {tcl(reports + '/lm_smarttime_checks.txt')} w]",
        "proc lm_check {name ok detail} {",
        "  global lm_fh",
        '  puts $lm_fh "LM_CHECK [expr {$ok ? {PASS} : {FAIL}}] $name $detail"',
        "}",
        "# a SmartTime collection is a query: list_objects gives its objects",
        "proc lm_objects {coll} {",
        "  if {[catch {list_objects [uplevel #0 $coll]} objs]} { return -1 }",
        "  return [llength $objs]",
        "}",
        "# table rows of a list_* command: lines starting with '| <id> |'",
        "proc lm_rows {cmd} {",
        "  if {[catch {$cmd} text]} { return -1 }",
        "  return [regexp -all -line {^\\| [0-9]+ +\\|} $text]",
        "}",
    ]
    for label, _, colls in constraints:
        lines.append(f"set lm_empty {{}}")
        for coll in colls:
            lines.append(f"if {{[lm_objects {{{smarttime_pins(coll)}}}] <= 0}} {{ lappend lm_empty {{{coll}}} }}")
        lines.append(f'lm_check {tcl("constraint:" + label + ":objects")} [expr {{[llength $lm_empty] == 0}}] "empty=[join $lm_empty {{; }}]"')
        # the file was accepted by the SDC check of PLACEROUTE and VERIFYTIMING
        # (the flow stops on an SDC error), so every command is applied
        lines.append(f"lm_check {tcl('constraint:' + label + ':applied')} 1 {{}}")
    lines.extend(
        [
            "set lm_listed 0",
            "foreach lm_cmd {list_false_paths list_max_delays list_min_delays list_multicycle_paths} {",
            "  set lm_n [lm_rows $lm_cmd]",
            "  if {$lm_n < 0} { set lm_listed -1; break }",
            "  incr lm_listed $lm_n",
            "}",
            f"lm_check constraints:listed [expr {{$lm_listed == {expected}}}] "
            f'[expr {{$lm_listed < 0 ? "LM_ERROR: a SmartTime list command failed" : "expected={expected} listed=$lm_listed"}}]',
            *smarttime_path_dump(case, reports),
            f"catch {{report -type cdc -format text {tcl(reports + '/info_smarttime_cdc.txt')}}}",
            f"catch {{report -type timing -format text {tcl(reports + '/smarttime_timing.txt')}}}",
            "close $lm_fh",
        ]
    )
    return lines


SMARTTIME_PATHS = "smarttime_cdc_paths.txt"
SMARTTIME_INPUT_PATHS = "smarttime_input_paths.txt"
SMARTTIME_PATH_LIMIT = 10000


def smarttime_path_dump(case: SynthCase, reports: str) -> list[str]:
    """Tcl that writes the setup and hold paths between every ordered pair of case clocks (list_paths, CSV)."""
    if not case.window_roles:
        return []
    clocks = [clock_name(port) for port in dict(case.options.get("clocks", {}))]
    pairs = " ".join(f"{a} {b}" for a in clocks for b in clocks if a != b)
    return [
        f"catch {{set_options -limit_max_paths {SMARTTIME_PATH_LIMIT}}}",
        f"set lm_pf [open {tcl(reports + '/' + SMARTTIME_PATHS)} w]",
        f"foreach {{lm_from lm_to}} {{{pairs}}} {{",
        "  foreach lm_an {max min} {",
        "    set lm_r [catch {list_paths -analysis $lm_an -format csv -from_clock $lm_from -to_clock $lm_to} lm_out]",
        '    puts $lm_pf "=== $lm_an $lm_from $lm_to $lm_r"',
        "    puts $lm_pf $lm_out",
        "  }",
        "}",
        'puts $lm_pf "=== end"',
        "close $lm_pf",
        # the paths from input pins to the registers of each clock, with their requirement
        f"set lm_pf [open {tcl(reports + '/' + SMARTTIME_INPUT_PATHS)} w]",
        f"foreach lm_clock {{{' '.join(clocks)}}} {{",
        "  foreach {lm_an lm_type} {max external_setup min external_hold} {",
        "    set lm_r [catch {list_paths -analysis $lm_an -format csv -clock $lm_clock -type $lm_type} lm_out]",
        '    puts $lm_pf "=== $lm_an $lm_clock $lm_r"',
        "    puts $lm_pf $lm_out",
        "  }",
        "}",
        'puts $lm_pf "=== end"',
        "close $lm_pf",
    ]


SMARTTIME_NO_SET = re.compile(r"^Error while executing command list_paths: Unable to find Inter-clockdomain set from \S+ to \S+\s*$")


def smarttime_endpoint_check(text: str, expected: list[str], bound: float) -> tuple[bool, str]:
    """The registers that the s1 and dst windows constrain, from the list_paths dump of SmartTime.

    Every inter-clock path that ends at the D pin of an _lmcdc_ register must
    start at the CLK pin of an _lmcdc_src register and carry the window: a
    required time equal to <max_delay_ns> in the max analysis and a required
    time equal to the hold time (a 0 ns minimum delay) in the min analysis.
    The endpoints must be exactly the expected set in both analyses.
    """
    blocks = re.split(r"^=== ", text, flags=re.MULTILINE)
    if len(blocks) < 2 or blocks[-1].strip() != "end":
        return False, f"LM_ERROR: SmartTime path listing {SMARTTIME_PATHS} is not complete"
    found: dict[str, set[str]] = {"max": set(), "min": set()}
    bad: list[str] = []
    for block in blocks[1:-1]:
        head, _, body = block.partition("\n")
        fields = head.split()
        if len(fields) != 4 or fields[0] not in found or fields[3] not in ("0", "1"):
            return False, f"LM_ERROR: SmartTime path listing has a malformed header: {head.strip()}"
        analysis, lines = fields[0], [line for line in body.splitlines() if line.strip()]
        if fields[3] == "1":
            if len(lines) != 1 or not SMARTTIME_NO_SET.match(lines[0]):
                return False, f"LM_ERROR: list_paths failed for {fields[1]} -> {fields[2]}: {' '.join(lines)[:200]}"
            continue
        if lines == ["No Path"]:
            continue
        column = "Setup (ns)" if analysis == "max" else "Hold (ns)"
        header = lines[0].split(",") if lines else []
        if header[:3] != ["", "From", "To"] or "Required (ns)" not in header or column not in header:
            return False, f"LM_ERROR: list_paths output for {fields[1]} -> {fields[2]} has no CSV header with {column}"
        rows = lines[1:]
        if len(rows) >= SMARTTIME_PATH_LIMIT:
            return False, f"LM_ERROR: list_paths output for {fields[1]} -> {fields[2]} reaches the path limit {SMARTTIME_PATH_LIMIT}"
        for row in rows:
            cells = row.split(",")
            if len(cells) != len(header) or not re.fullmatch(r"Path \d+", cells[0]):
                return False, f"LM_ERROR: list_paths output for {fields[1]} -> {fields[2]} has a malformed row: {row[:200]}"
            source, destination = cells[1], cells[2]
            if "_lmcdc_" not in destination:
                continue
            register, _, pin = destination.rpartition(":")
            try:
                required = float(cells[header.index("Required (ns)")])
                check_time = float(cells[header.index(column)])
            except ValueError:
                return False, f"LM_ERROR: list_paths output for {fields[1]} -> {fields[2]} has a malformed row: {row[:200]}"
            window = bound if analysis == "max" else check_time
            if pin != "D" or "_lmcdc_src" not in source or not source.endswith(":CLK") or abs(required - window) > 0.0005:
                bad.append(f"{analysis}:{source}->{destination}:required={required:.3f}")
            found[analysis].add(register)
    return endpoint_detail(found, expected, bad)


InputEntries = dict[str, list[tuple[str, str]]]


def not_constrained(value: str) -> bool:
    """A required time or slack that SmartTime leaves empty or reports as N/C."""
    return value.strip() in ("", "N/C")


def smarttime_input_rows(text: str) -> tuple[dict[str, InputEntries], str]:
    """{analysis: {_lmcdc_ pin: [(required, slack) of every row]}} of the input-pin paths in the list_paths dump."""
    blocks = re.split(r"^=== ", text, flags=re.MULTILINE)
    if len(blocks) < 2 or blocks[-1].strip() != "end":
        return {}, f"LM_ERROR: SmartTime input path listing {SMARTTIME_INPUT_PATHS} is not complete"
    found: dict[str, InputEntries] = {"max": {}, "min": {}}
    seen: set[tuple[str, str]] = set()
    for block in blocks[1:-1]:
        head, _, body = block.partition("\n")
        fields = head.split()
        if len(fields) != 3 or fields[0] not in found or fields[2] not in ("0", "1") or (fields[0], fields[1]) in seen:
            return {}, f"LM_ERROR: SmartTime input path listing has a malformed header: {head.strip()}"
        seen.add((fields[0], fields[1]))
        analysis, lines = fields[0], [line for line in body.splitlines() if line.strip()]
        if fields[2] == "1":
            return {}, f"LM_ERROR: list_paths failed for the input paths of {fields[1]}: {' '.join(lines)[:200]}"
        if lines == ["No Path"]:
            continue
        column = "External Setup (ns)" if analysis == "max" else "External Hold (ns)"
        header = lines[0].split(",") if lines else []
        if header[:3] != ["", "From", "To"] or not {"Required (ns)", "Slack (ns)", column} <= set(header):
            return {}, f"LM_ERROR: input path listing of {fields[1]} has no CSV header with Required, Slack and {column}"
        if len(lines) - 1 >= SMARTTIME_PATH_LIMIT:
            return {}, f"LM_ERROR: input path listing of {fields[1]} reaches the path limit {SMARTTIME_PATH_LIMIT}"
        for row in lines[1:]:
            cells = row.split(",")
            if len(cells) != len(header) or not re.fullmatch(r"Path \d+", cells[0]):
                return {}, f"LM_ERROR: input path listing of {fields[1]} has a malformed row: {row[:200]}"
            source, destination = cells[1], cells[2]
            if "_lmcdc_" not in destination:
                continue
            if "/" in source or ":" in source:
                return {}, f"LM_ERROR: input path listing of {fields[1]} has a path that does not start at a pin: {row[:200]}"
            # every row is kept: one constrained row among N/C rows fails the pin
            found[analysis].setdefault(destination, []).append((cells[header.index("Required (ns)")], cells[header.index("Slack (ns)")]))
    return found, ""


def timing_report_input_requirements(text: str) -> tuple[InputEntries, str]:
    """{_lmcdc_ pin: [(required, slack) of every path]} of the External Setup sets in the SmartTime max timing report.

    A path summary without a 'Required (ns)' or 'Slack (ns)' line has none
    (N/C).
    """
    opened = re.findall(r"^SET (.+)$", text, flags=re.MULTILINE)
    closed = re.findall(r"^END SET (.+)$", text, flags=re.MULTILINE)
    # the report ends with the pin-to-pin set; every set is closed
    if opened != closed or not closed or closed[-1] != "Input to Output" or "External Setup" not in opened:
        return {}, "LM_ERROR: SmartTime timing report is not complete or has no External Setup set"
    found: InputEntries = {}
    for section in re.findall(r"^SET External Setup\n(.*?)^END SET External Setup$", text, flags=re.MULTILINE | re.DOTALL):
        for summary in re.findall(r"^Path \d+\n(.*?)(?=^Path \d+$|^Expanded Path \d+$|\Z)", section, flags=re.MULTILINE | re.DOTALL):
            target = re.search(r"^  To:\s+(\S+)$", summary, flags=re.MULTILINE)
            if not target or "_lmcdc_" not in target.group(1):
                continue
            values = [re.search(rf"^  {label} \(ns\):\s+(\S+)$", summary, flags=re.MULTILINE) for label in ("Required", "Slack")]
            found.setdefault(target.group(1), []).append(tuple(value.group(1) if value else "" for value in values))  # type: ignore[arg-type]
    return found, ""


def smarttime_input_check(paths_text: str, timing_text: str, expected: list[str]) -> tuple[bool, str]:
    """The paths from input pins to _lmcdc_ registers carry no requirement (N/C), and end exactly at the expected pins.

    An input pin may drive an _lmcdc_s1 stage directly (R154); the CDC
    template must not give that path a delay requirement. The list_paths
    rows of every case clock (external setup and hold) must reach exactly
    the expected pins, and the External Setup sets of the timing report
    too. Every entry of a pin counts, in each source: a pin passes only if
    all its entries have neither a required time nor a slack (N/C).
    """
    rows, error = smarttime_input_rows(paths_text)
    if error:
        return False, error
    report, error = timing_report_input_requirements(timing_text)
    if error:
        return False, error
    want = sorted(expected)

    def free(entry: tuple[str, str]) -> bool:
        return all(not_constrained(value) for value in entry)

    def show(found: InputEntries) -> str:
        def entry(item: tuple[str, str]) -> str:
            return "N/C" if free(item) else f"required={item[0] or 'N/C'}/slack={item[1] or 'N/C'}"

        return ",".join(f"{pin}:{'+'.join(entry(item) for item in entries)}" for pin, entries in sorted(found.items())) or "none"

    sources = [rows["max"], rows["min"], report]
    ok = all(sorted(found) == want and all(free(item) for entries in found.values() for item in entries) for found in sources)
    return ok, f"max={show(rows['max'])} min={show(rows['min'])} report={show(report)} expected={','.join(want) or 'none'}"


COVERAGE_LIST = re.compile(r"^\s*-\s*(Setup|Hold) unconstrained for the following pins?:\s*$")


def libero_unconstrained_pins(text: str) -> tuple[dict[str, set[str]], str]:
    """The pins listed as setup and as hold unconstrained in a Libero constraint coverage report (XML)."""
    import xml.etree.ElementTree as ET

    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        return {}, f"LM_ERROR: constraint coverage report is not well-formed XML: {exc}"
    names = [element.text or "" for element in root.iter("name")]
    if "Coverage Summary" not in names or not any(name.startswith("Clock domain") for name in names):
        return {}, "LM_ERROR: constraint coverage report has no Coverage Summary and clock domain sections"
    pins: dict[str, set[str]] = {"setup": set(), "hold": set()}
    for section in root.iter("section"):
        pending = ""
        for child in section:
            if child.tag == "text":
                match = COVERAGE_LIST.match(child.text or "")
                if match:
                    pending = match.group(1).lower()
                elif (child.text or "").strip():
                    pending = ""
            elif child.tag == "list":
                if pending:
                    pins[pending].update((item.text or "").strip() for item in child.iter("item"))
                pending = ""
    return pins, ""


def libero_unconstrained_check(text: str, error: str, expected: list[str]) -> tuple[bool, str]:
    """The _lmcdc_ pins that place and route left unconstrained are exactly the expected ones (setup and hold)."""
    if error:
        return False, error
    pins, error = libero_unconstrained_pins(text)
    if error:
        return False, error
    want = set(expected)
    found = {kind: {pin for pin in listed if "_lmcdc_" in pin} for kind, listed in pins.items()}
    ok = all(listed == want for listed in found.values())
    return ok, " ".join(f"{kind}={','.join(sorted(listed))}" for kind, listed in found.items()) + f" expected={','.join(sorted(want))}"


def libero_netlist(case_dir: Path, top: str) -> Path:
    return case_dir / "project" / "synthesis" / f"{top}.vm"


LIBERO_REGISTER = "SLE"
LIBERO_IO_REGISTERS = re.compile(r"^\| I/O Register Flip-Flops\s*\| (\d+)\s*\| (\d+)\s*\| [\d.]+\s*\|$", flags=re.MULTILINE)


def libero_io_registers(case_dir: Path, top: str) -> tuple[int, str]:
    """(I/O register flip-flops used, error) from the resource table of the place-and-route log.

    Place and route runs with I/O register combining on for every case with
    chains, so this is the final placement. The table gives a count, not
    names: a case with synchronizer chains passes only when the design uses
    no I/O register flip-flop at all.
    """
    path = case_dir / "project" / "designer" / top / f"{top}_layout_log.log"
    text, error = read_report(path, "Libero place-and-route log")
    if error:
        return 0, error
    if not re.search(r"^I/O Register Combining\s*:\s*ON\s*$", text, flags=re.MULTILINE):
        return 0, f"LM_ERROR: Libero place-and-route log does not state 'I/O Register Combining : ON': {path.name}"
    usage = text.partition("\nResource Usage")[2]
    rows = LIBERO_IO_REGISTERS.findall(usage)
    if len(rows) != 1 or "| -- Enable I/O Flip-Flops" not in usage:
        return 0, f"LM_ERROR: Libero place-and-route log has no single complete 'I/O Register Flip-Flops' row: {path.name}"
    return int(rows[0][0]), ""


def libero_checks(target: Target, case: SynthCase, case_dir: Path) -> list[str]:
    lines: list[str] = []
    top = wrapper_name()

    def check(name: str, ok: bool, detail: str) -> None:
        lines.append(f"LM_CHECK {'PASS' if ok else 'FAIL'} {name} {detail}")

    srr_path = case_dir / "project" / "synthesis" / f"{top}.srr"
    srr_error = synplify_log_error(srr_path)
    if case.chains or case.registers is not None or case.no_shift_register:
        net_path = libero_netlist(case_dir, top)
        net_text, net_error = read_report(net_path, "Synplify netlist")
        net_error = net_error or srr_error
        if not net_error and not re.search(r"^module\s+" + re.escape(top) + r"\b", net_text, flags=re.MULTILINE):
            net_error = f"LM_ERROR: Synplify netlist has no module {top}: {net_path.name}"
        cells = [] if net_error else flatten_instances(verilog_instances(net_text), top)
        if not net_error and not cells:
            net_error = f"LM_ERROR: Synplify netlist has no cell below {top}: {net_path.name}"
        registers = [(cell, name) for cell, name in cells if cell == LIBERO_REGISTER]
        for chain in case.chains:
            label, signals, expected = chain["label"], list(chain["signals"]), int(chain["registers"])
            if net_error:
                check(f"chain:{label}:count", False, net_error)
                check(f"chain:{label}:cell_type", False, net_error)
                continue
            found = [(cell, name) for cell, name in cells if netlist_name_matches(name, signals) and (cell == LIBERO_REGISTER or cell.startswith("RAM"))]
            check(f"chain:{label}:count", len(found) == expected, f"expected={expected} found={len(found)}")
            bad = [f"{name}({cell})" for cell, name in found if cell != LIBERO_REGISTER]
            check(f"chain:{label}:cell_type", bool(found) and not bad, f"not_sle={','.join(bad)}")
        if case.chains:
            chain_count = 0 if net_error else sum(
                1 for cell, name in cells if cell == LIBERO_REGISTER and any(netlist_name_matches(name, list(chain["signals"])) for chain in case.chains)
            )
            io_count, io_error = libero_io_registers(case_dir, top)
            io_error = net_error or io_error
            check(NO_IO_REGISTER, not io_error and chain_count > 0 and io_count == 0, io_error or f"registers={chain_count} io_registers={io_count}")
        if case.registers is not None:
            check("registers", not net_error and len(registers) == case.registers, net_error or f"expected={case.registers} found={len(registers)}")
        if case.no_shift_register:
            rams = [f"{name}({cell})" for cell, name in cells if cell.startswith("RAM")]
            check("no_shift_register", not net_error and not rams, net_error or f"ram_cells={len(rams)} cells={','.join(rams)}")

    if case.no_warnings:
        text = "" if srr_error else srr_path.read_text(encoding="utf-8", errors="ignore")
        ok, detail = warning_check(text, srr_error, r"^@W:", case.no_warnings, allowed_warnings(target))
        check("no_warnings", ok, detail)

    if case.window_roles:
        paths_text, paths_error = read_report(case_dir / "reports" / SMARTTIME_PATHS, "SmartTime path listing")
        if paths_error:
            check(ENDPOINT_CHECK, False, paths_error)
        else:
            ok, detail = smarttime_endpoint_check(paths_text, case.constraint_endpoints(target_keys(target)), template_bound(case))
            check(ENDPOINT_CHECK, ok, detail)
        input_text, input_error = read_report(case_dir / "reports" / SMARTTIME_INPUT_PATHS, "SmartTime input path listing")
        timing_text, timing_error = read_report(case_dir / "reports" / "smarttime_timing.txt", "SmartTime timing report")
        if input_error or timing_error:
            check(INPUT_PATH_CHECK, False, input_error or timing_error)
        else:
            check(INPUT_PATH_CHECK, *smarttime_input_check(input_text, timing_text, case.unconstrained_pins))
    if case.constraint_files:
        coverage = case_dir / "project" / "designer" / top / f"{top}_place_and_route_constraint_coverage.xml"
        cov_text, cov_error = read_report(coverage, "Libero place-and-route constraint coverage report")
        ok, detail = libero_unconstrained_check(cov_text, cov_error, case.unconstrained_pins)
        check(UNCONSTRAINED_CHECK, ok, detail)

    if case_constraints(case, "libero"):
        # every SmartTime check: a missing or incomplete output reports an
        # LM_ERROR for each check it does not give
        st_path = case_dir / "reports" / "lm_smarttime_checks.txt"
        expected = constraint_check_names(case, "libero")
        st_error = smarttime_output_error(st_path, expected)
        st_lines = [] if not st_path.exists() else [
            line for line in st_path.read_text(encoding="utf-8", errors="ignore").splitlines() if line.startswith("LM_CHECK")
        ]
        lines.extend(st_lines)
        given = {name for _, name, _ in parse_check_lines(st_lines)}
        for name in expected:
            if name not in given:
                check(name, False, st_error or f"LM_ERROR: SmartTime check output has no {name}")
    return lines


def archive_information(target: Target, case_dir: Path) -> list[str]:
    """Copy the information-only reports into reports/; relative paths of the copies."""
    archived: list[str] = []
    if target.tool == "libero":
        csv = case_dir / "project" / "synthesis" / f"{wrapper_name()}_cdc.csv"
        if csv.is_file():
            shutil.copyfile(csv, case_dir / "reports" / "info_synplify_cdc.csv")
            archived.append("reports/info_synplify_cdc.csv")
        if (case_dir / "reports" / "info_smarttime_cdc.txt").is_file():
            archived.append("reports/info_smarttime_cdc.txt")
    return archived


def write_script(target: Target, case: SynthCase, case_dir: Path, sources: list[Path]) -> list[list[str]]:
    top, wrapper = write_wrapper(case, case_dir)
    lib_sources = case_sources(case, sources)
    all_sources = lib_sources + [wrapper.resolve()]
    if target.tool == "vivado":
        return write_vivado_script(case_dir / "run_vivado.tcl", target, case, top, all_sources)
    if target.tool == "quartus":
        return write_quartus_script(case_dir / "run_quartus.tcl", target, case, top, all_sources)
    if target.tool == "diamond":
        return write_diamond_script(case_dir / "run_diamond.tcl", target, case, top, lib_sources, wrapper.resolve())
    if target.tool == "libero":
        return write_libero_script(case_dir / "run_libero.tcl", target, case, top, lib_sources, wrapper.resolve())
    raise ValueError(f"Unsupported tool kind: {target.tool}")


def resolve_executable(command: str, env: dict[str, str]) -> str | None:
    """Path of a tool executable: an absolute path, or a name searched in the PATH of the target environment.

    Without a PATH in the target environment only an absolute executable is
    accepted: the PATH of the runner is never searched.
    """
    if Path(command).is_absolute():
        return command if Path(command).is_file() and os.access(command, os.X_OK) else None
    if not env.get("PATH"):
        return None
    return shutil.which(command, path=env["PATH"])


def expectation_patterns(target: Target, case: SynthCase) -> list[str]:
    patterns: list[str] = []
    patterns.extend(case.options.get("expect_regex", []))
    patterns.extend(case.options.get(f"expect_{target.tool}_regex", []))
    patterns.extend(target.options.get("expect_regex", []))
    return patterns


def collect_report_text(case_dir: Path) -> str:
    """Text of the vendor reports only; generated scripts and logs are excluded."""
    chunks: list[str] = []
    for path in sorted(case_dir.rglob("*")):
        if path.is_file() and path.suffix.lower() in {".rpt", ".srr", ".mrp"}:
            try:
                chunks.append(f"\n--- {path.relative_to(case_dir)} ---\n")
                chunks.append(path.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                pass
    return "".join(chunks)


def first_failure_message(case_dir: Path) -> str:
    log_paths = [case_dir / "stdout.log", case_dir / "stderr.log"]
    log_paths.extend(sorted(path for path in case_dir.glob("*.log") if path.name not in {"stdout.log", "stderr.log"}))
    patterns = [
        r"^Error: SDC\d+:.*",
        r"Licensed number of users already reached.*",
        r"^LM_ERROR:.*",
        r"couldn't read file.*",
        r'invalid command name "rt-undefined"',
        r"can't create directory.*",
        r"package .*isn't loaded.*",
        r"invalid part.*",
        r"No parts matched.*",
        r"ERROR:.*",
        r"Error \(.*",
        r"Command failed.*",
    ]

    for pattern in patterns:
        regex = re.compile(pattern, flags=re.IGNORECASE)
        for path in log_paths:
            if not path.exists():
                continue
            try:
                for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if line.lstrip().startswith(("#", "Download Error:")):
                        # Vivado echoes the sourced script, error strings
                        # included; Libero logs failed update checks
                        continue
                    match = regex.search(line.strip())
                    if match:
                        return match.group(0)[:180]
            except OSError:
                continue
    return ""


# --- Quartus report parsing -------------------------------------------------


def rpt_rows(lines: list[str]) -> list[list[str]]:
    """Cells of the ';'-delimited table rows in a Quartus report fragment."""
    rows: list[list[str]] = []
    for line in lines:
        if line.startswith(";") and line.rstrip().endswith(";"):
            rows.append([cell for cell in line.rstrip()[1:-1].split(";")])
    return rows


def rpt_panel_lines(text: str, title: str) -> list[str] | None:
    """Lines of the first panel whose title row matches, None if absent."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        cells = rpt_rows([line])
        if cells and len(cells[0]) == 1 and cells[0][0].strip() == title:
            body: list[str] = []
            for follow in lines[index + 1 :]:
                if not follow.strip():
                    break
                body.append(follow)
            return body
    return None


def rpt_titles(lines: list[str]) -> set[str]:
    """Panel titles of a Quartus report: rows with a single cell."""
    return {cells[0].strip() for cells in rpt_rows(lines) if len(cells) == 1}


PACKED_PANEL = "Registers Packed Into Inferred Megafunctions"
PACKED_COLUMNS = ["Register Name", "Megafunction", "Type"]
EXCEPTIONS_PANEL = "Report Exceptions Summary"
EXCEPTIONS_COLUMNS = [
    "Status", "Exception Command", "Flags", "From Flag", "From", "Through", "To Flag", "To", "Value",
    "Setup Slack", "Hold Slack", "Recovery Slack", "Removal Slack",
]
STATISTICS_COLUMNS = ["Property", "Value", "Clock Period", "Active Edge Rate", "Output Slack"]
# a Quartus 23.1 table border: '+', then runs of '-' each closed by '+'
RPT_BORDER = re.compile(r"^\+(?:-+\+)+$")


def rpt_separators(line: str, char: str) -> list[int]:
    return [index for index, value in enumerate(line) if value == char]


def rpt_table(text: str, title: str, columns: list[str] | None, kind: str) -> tuple[list[list[str]] | None, str]:
    """(data rows, error) of a table panel; rows are None when the panel is absent.

    The caller decides whether an absent panel is acceptable: only the
    register packing panel may be absent, every other caller turns None into
    an LM_ERROR. A present panel must be structurally complete, as Quartus
    23.1 writes it: a border, the column header (columns, or none for a
    property table), a border, at least one data row with as many cells as
    the header, and the closing border. A border is a whole line of '-' runs
    between '+', and every border and row has its separators in the same
    columns. Quartus omits a table panel that has no data rows, so a panel
    without rows is not complete either.
    """
    body = rpt_panel_lines(text, title)
    if body is None:
        return None, ""
    body = [line.rstrip() for line in body]
    name = f"LM_ERROR: {kind} panel '{title}'"
    if not body or not body[0].startswith("+"):
        return [], f"{name} has no column header" if columns is not None else f"{name} has no border"
    if not RPT_BORDER.match(body[0]):
        return [], f"{name} has an invalid border"
    if columns is not None:
        header = rpt_rows(body[1:2])
        if len(body) < 3 or not header or [cell.strip() for cell in header[0]] != columns or not body[2].startswith("+"):
            return [], f"{name} has no column header"
        rows_start, width = 3, len(columns)
    else:
        rows_start, width = 1, 2
    if len(body) <= rows_start:
        return [], f"{name} has no data rows"
    if not body[-1].startswith("+"):
        return [], f"{name} is not closed"
    borders = [body[0], body[-1]] + ([body[2]] if columns is not None else [])
    if not all(RPT_BORDER.match(line) for line in borders):
        return [], f"{name} has an invalid border"
    data = body[rows_start:-1]
    if not data:
        return [], f"{name} has no data rows"
    rows = rpt_rows(data)
    if len(rows) != len(data) or any(len(row) != width for row in rows):
        return [], f"{name} has a malformed row"
    grid = rpt_separators(body[0], "+")
    lines = (body[1:2] if columns is not None else []) + data
    if any(rpt_separators(line, "+") != grid for line in borders) or any(rpt_separators(line, ";") != grid for line in lines):
        return [], f"{name} has misaligned columns"
    return rows, ""


# --- Quartus report completeness ---------------------------------------------
# A check that passes when something is absent (no SHIFT_TAPS row, no invalid
# or ignored exception, no register identified another way) reads a report
# that must first be shown complete: an empty, truncated or unrecognized
# report fails the check with an LM_ERROR detail, which fails the case.


def read_report(path: Path, kind: str) -> tuple[str, str]:
    """(text, error) of a report file; error is empty when the file has content."""
    if not path.exists():
        return "", f"LM_ERROR: {kind} is missing: {path.name}"
    text = path.read_text(encoding="utf-8", errors="ignore")
    if not text.strip():
        return "", f"LM_ERROR: {kind} is empty: {path.name}"
    return text, ""


def map_report_error(path: Path) -> str:
    """Empty when the Analysis & Synthesis report is complete and successful.

    Complete: every panel of the table of contents is present (the summary
    and the messages are mandatory) and the messages end with the processing
    end of a successful run.
    """
    kind = "Analysis & Synthesis report"
    text, error = read_report(path, kind)
    if error:
        return error
    lines = text.splitlines()
    toc: list[str] = []
    if lines[0].startswith("Analysis & Synthesis report for ") and "; Table of Contents ;" in lines:
        for line in lines[lines.index("; Table of Contents ;") + 2 :]:
            match = re.match(r"^\s*\d+\.\s+(.*\S)\s*$", line)
            if not match:
                break
            toc.append(match.group(1))
    required = ["Analysis & Synthesis Summary", "Analysis & Synthesis Messages"]
    if not all(title in toc for title in required):
        return f"LM_ERROR: {kind} is not recognized: {path.name}"
    missing = [title for title in toc if title not in rpt_titles(lines)]
    if missing:
        return f"LM_ERROR: {kind} is truncated: {path.name}: panel '{missing[0]}' is missing"
    done = [index for index, line in enumerate(lines) if line.startswith("Info: Quartus Prime Analysis & Synthesis was successful.")]
    if not done or not any("Processing ended:" in line for line in lines[done[-1] :]):
        return f"LM_ERROR: {kind} is truncated: {path.name}: no successful end of processing"
    summary, error = rpt_table(text, "Analysis & Synthesis Summary", None, kind)
    if summary is None:
        return f"LM_ERROR: {kind} has no 'Analysis & Synthesis Summary' panel: {path.name}"
    if error:
        return error
    status = [row[1].strip() for row in summary if row[0].strip() == "Analysis & Synthesis Status"]
    if not status or not status[0].startswith("Successful"):
        return f"LM_ERROR: {kind} does not report a successful run: {path.name}"
    return ""


def metastability_report_error(path: Path) -> str:
    """Empty when every synchronizer chain announced by the summary is complete."""
    kind = "metastability report"
    text, error = read_report(path, kind)
    if error:
        return error
    match = re.search(r"^Number of Synchronizer Chains Found: (\d+)$", text, flags=re.MULTILINE)
    if "; MTBF Summary ;" not in text or not match:
        return f"LM_ERROR: {kind} is not recognized: {path.name}"
    sections = text.split("\nSynchronizer Chain #")[1:]
    for index, section in enumerate(sections, start=1):
        rows, error = rpt_table(section, "Statistics", STATISTICS_COLUMNS, kind)
        if rows is None:
            return f"LM_ERROR: {kind} chain {index} has no 'Statistics' panel: {path.name}"
        if error:
            return f"{error} (chain {index})"
    chains = parse_metastability(text)
    incomplete = [
        str(index)
        for index, chain in enumerate(chains, start=1)
        if not chain["method"] or not chain["registers"] or len(chain["registers"]) != chain["length"]
    ]
    if len(chains) != int(match.group(1)) or incomplete:
        detail = f", incomplete chain {incomplete[0]}" if incomplete else ""
        return f"LM_ERROR: {kind} is truncated: {path.name}: {len(chains)} of {match.group(1)} chains{detail}"
    return ""


def exceptions_report_error(path: Path) -> str:
    """Empty when the report has no exceptions or a closed summary panel."""
    kind = "exceptions report"
    text, error = read_report(path, kind)
    if error:
        return error
    lines = text.splitlines()
    if "; Report Exceptions ;" in lines and any(line.startswith("No exceptions were found.") for line in lines):
        return ""
    rows, error = rpt_table(text, EXCEPTIONS_PANEL, EXCEPTIONS_COLUMNS, kind)
    if rows is None:
        return f"LM_ERROR: {kind} is not recognized: {path.name}"
    return error


MAX_SKEW_PANEL = "Report Max Skew"
MAX_SKEW_COLUMNS = [
    "Name", "Slack", "Required Skew", "Actual Skew", "From Node", "To Node", "Launch Clock", "Latch Clock", "Options",
]


def max_skew_report_error(path: Path) -> str:
    """Empty when the report states that nothing is reported or has a complete table."""
    kind = "max skew report"
    text, error = read_report(path, kind)
    if error:
        return error
    if max_skew_report_empty(text):
        return ""
    rows, error = rpt_table(text, MAX_SKEW_PANEL, MAX_SKEW_COLUMNS, kind)
    if rows is None:
        return f"LM_ERROR: {kind} is not recognized: {path.name}"
    return error


NET_DELAY_CHECK = "constraints:net_delay_met"
NET_DELAY_PANEL = "Report Net Delay"
NET_DELAY_REPORT = Path("reports") / "constraint_net_delay.rpt"
NET_DELAY_COLUMNS = ["Name", "Slack", "Required", "Actual", "From", "To", "Type"]


def net_delay_groups(commands: list[str]) -> list[tuple[str, int]]:
    """(bound, nets) of each set_net_delay entry of a constraint log: one net per endpoint (to=)."""
    groups: list[tuple[str, int]] = []
    for command in commands:
        match = re.match(r"set_net_delay -max (\d+\.\d+) .* to=(\d+)(?: |$)", command)
        if command.startswith("set_net_delay") and not match:
            raise ValueError(f"set_net_delay entry without a bound and an endpoint count: {command}")
        if match:
            groups.append((f"{float(match.group(1)):.3f}", int(match.group(2))))
    return groups


def quartus_register_path(name: str) -> str:
    """A Quartus register name with '/' separators and without the entity of each level ('ent:inst|...')."""
    return "/".join(level.rpartition(":")[2] for level in name.split("|"))


def net_delay_check(path: Path, groups: list[dict[str, Any]]) -> tuple[bool, str]:
    """The net delay constraints on the fitted design: exactly the declared groups and pairs, none violated.

    report_net_delay lists each set_net_delay constraint (Name set_net_delay,
    its Required bound) followed by one '--' row per net, with the source and
    the destination register. Each constraint with its bound and its list of
    pairs must match one declared group (quartus_net_delays) exactly: the
    same pairs, each as many times as declared. Every net row carries the
    bound of its constraint and a slack of at least 0.
    """
    text, error = read_report(path, "net delay report")
    if error:
        return False, error
    rows, error = rpt_table(text, NET_DELAY_PANEL, NET_DELAY_COLUMNS, "net delay report")
    if rows is None:
        return False, f"LM_ERROR: net delay report is not recognized: {path.name}"
    if error:
        return False, error
    cells = [[cell.strip() for cell in row] for row in rows]
    if any(row[0] not in ("set_net_delay", "--") or row[6] != "max" for row in cells) or (cells and cells[0][0] != "set_net_delay"):
        return False, f"LM_ERROR: net delay report has rows other than max set_net_delay constraints and their nets: {path.name}"
    found: list[tuple[str, list[str]]] = []
    negative = 0
    try:
        for row in cells:
            bound = f"{float(row[2]):.3f}"
            negative += float(row[1]) < 0
            if row[0] == "set_net_delay":
                found.append((bound, []))
            elif bound != found[-1][0]:
                return False, f"LM_ERROR: net delay report has a net whose bound differs from its constraint: {path.name}"
            else:
                found[-1][1].append(f"{quartus_register_path(row[4])} -> {quartus_register_path(row[5])}")
    except ValueError:
        return False, f"LM_ERROR: net delay report has a slack or bound that is not a number: {path.name}"
    want = sorted((f"{float(group['bound']):.3f}", sorted(group["pairs"])) for group in groups)
    got = sorted((bound, sorted(pairs)) for bound, pairs in found)
    expected_pairs = collections.Counter(f"{bound} {pair}" for bound, pairs in want for pair in pairs)
    found_pairs = collections.Counter(f"{bound} {pair}" for bound, pairs in got for pair in pairs)
    missing = sorted((expected_pairs - found_pairs).elements())
    unexpected = sorted((found_pairs - expected_pairs).elements())
    detail = (
        f"groups={len(got)} expected_groups={len(want)} nets={sum(found_pairs.values())} expected_nets={sum(expected_pairs.values())} "
        f"negative_slack={negative}"
    )
    if missing or unexpected:
        detail += f" missing={';'.join(missing)[:400]} unexpected={';'.join(unexpected)[:400]}"
    elif got != want:
        detail += " grouping differs from the declared groups"
    return got == want and not negative, detail


def quartus_exception_row(row: list[str]) -> str:
    """'<status>: <command> <from> -> <to>' of a Report Exceptions Summary row."""
    cells = [cell.strip() for cell in row]
    return f"{cells[0]}: {cells[1]} {cells[4]} -> {cells[7]}"


def max_skew_report_empty(text: str) -> bool:
    lines = [line.rstrip() for line in text.splitlines()]
    return "; Report Max Skew ;" in lines and "Nothing to report." in lines


def ignored_sdc_rows(text: str) -> list[str]:
    """'<command> <from flag> <from> <to flag> <to>' of every ignored SDC command (data rows of the SDC Command panels)."""
    found: list[str] = []
    for line in text.splitlines():
        if not line.startswith("; set_"):
            continue
        cells = [cell.strip() for cell in line.strip().strip(";").split(";")]
        found.append(" ".join(cell for cell in (cells[0], cells[2], cells[3], cells[5], cells[6]) if cell))
    return found


def max_skew_rows(text: str) -> list[list[str]]:
    """set_max_skew rows of a max skew report that max_skew_report_error accepts."""
    rows = rpt_table(text, MAX_SKEW_PANEL, MAX_SKEW_COLUMNS, "")[0] or []
    return [row for row in rows if row[0].strip() == "set_max_skew"]


def ignored_report_error(path: Path) -> str:
    """Empty when the report states that nothing was ignored, or lists ignored SDC commands."""
    kind = "ignored-constraints report"
    text, error = read_report(path, kind)
    if error:
        return error
    lines = text.splitlines()
    nothing = "No constraints were ignored." in lines
    rows = ignored_sdc_rows(text)
    if not nothing and not rows:
        return f"LM_ERROR: {kind} is not recognized: {path.name}"
    return ""


def vivado_log_error(path: Path) -> str:
    """Empty when the Vivado log covers a complete, successful synthesis run.

    Complete: the log starts with the Vivado banner, reports the end of
    synthesis with its message counts and a successful synth_design, and
    ends with the exit of Vivado.
    """
    kind = "Vivado log"
    text, error = read_report(path, kind)
    if error:
        return error
    lines = [line.rstrip() for line in text.splitlines()]
    if not lines[0].startswith("#---") or not any(line.startswith("# Vivado v") for line in lines[:3]):
        return f"LM_ERROR: {kind} is not recognized: {path.name}"
    if not any(re.match(r"^Synthesis finished with \d+ errors, \d+ critical warnings and \d+ warnings\.$", line) for line in lines):
        return f"LM_ERROR: {kind} is truncated: {path.name}: no end of synthesis"
    if "synth_design completed successfully" not in lines:
        return f"LM_ERROR: {kind} does not report a successful synth_design: {path.name}"
    if not lines[-1].startswith("INFO: [Common 17-206] Exiting Vivado"):
        return f"LM_ERROR: {kind} is truncated: {path.name}: no exit of Vivado"
    return ""


def warnings_naming(lines: list[str], pattern: str, files: list[str]) -> list[str]:
    """Warning messages that name one of the files."""
    return [line.strip() for line in lines if re.match(pattern, line) and any(name in line for name in files)]


# [allowed_warnings] of cases.toml: per tool kind or flavor, regular
# expressions of the warnings that no_warnings accepts (vendor attributes
# that another tool does not know, for example); set by main()
ALLOWED_WARNINGS: dict[str, list[str]] = {}


def allowed_warnings(target: Target) -> list[str]:
    return [pattern for key in target_keys(target) for pattern in ALLOWED_WARNINGS.get(key, [])]


def warning_check(text: str, error: str, pattern: str, files: list[str], allowed: list[str] | None = None) -> tuple[bool, str]:
    """(ok, detail) of a no_warnings check on a report that error declares complete.

    A warning that matches one of the allowed expressions is counted apart
    and does not fail the check.
    """
    if error:
        return False, error
    found = warnings_naming(text.splitlines(), pattern, files)
    accepted = [line for line in found if any(re.search(regex, line) for regex in allowed or [])]
    found = [line for line in found if line not in accepted]
    detail = f"warnings={len(found)} allowed={len(accepted)} ids={','.join(warning_id(line) for line in found)}"
    return not found, detail + (f" first={found[0]}" if found else "")


def warning_id(line: str) -> str:
    """Message identifier of a warning line: Vivado 'Synth 8-614', Quartus '10492', Synplify 'CG296'.

    LSE warnings carry no identifier: the leading words of the message
    stand for it ('Mapping latch').
    """
    for pattern in (r"WARNING: \[([^\]]+)\]", r"Warning \((\d+)\)", r"^@W:\s*([A-Z]+\d+)"):
        match = re.search(pattern, line)
        if match:
            return match.group(1)
    match = re.match(r"WARNING - \w+: ([A-Za-z ]+)", line.strip())
    return match.group(1).strip() if match else "?"


def vivado_log_checks(target: Target, case: SynthCase, case_dir: Path) -> list[str]:
    if not case.no_warnings:
        return []
    path = case_dir / "vivado.log"
    error = vivado_log_error(path)
    text = "" if error else path.read_text(encoding="utf-8", errors="ignore")
    ok, detail = warning_check(text, error, r"^(?:CRITICAL )?WARNING: ", case.no_warnings, allowed_warnings(target))
    return [f"LM_CHECK {'PASS' if ok else 'FAIL'} no_warnings {detail}"]


def leaf_matches(register: str, signals: list[str]) -> bool:
    leaf = register.split("|")[-1].strip()
    base = re.sub(r"(?:\[\d+\])+$", "", leaf)
    return base in signals


def parse_metastability(text: str) -> list[dict[str, Any]]:
    """Synchronizer chains of a report_metastability file."""
    chains: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    in_registers = False
    for line in text.splitlines():
        if line.startswith("Synchronizer Chain #"):
            current = {"method": "", "registers": [], "length": None}
            chains.append(current)
            in_registers = False
            continue
        if current is None:
            continue
        cells = rpt_rows([line])
        if not cells:
            continue
        first = cells[0][0]
        if first.startswith("  "):
            if in_registers:
                current["registers"].append(first.strip())
            continue
        key = first.strip()
        in_registers = key == "Synchronization Registers"
        if key == "Method of Synchronizer Identification" and len(cells[0]) > 1:
            current["method"] = cells[0][1].strip()
        if key == "Number of Synchronization Registers in Chain" and len(cells[0]) > 1 and cells[0][1].strip().isdigit():
            current["length"] = int(cells[0][1].strip())
    return chains


QUARTUS_IO_REGISTER_COLUMNS = (("Input Pins", ("Input Register",)), ("Output Pins", ("Output Register", "Output Enable Register")))


def quartus_io_registers(text: str) -> tuple[list[str], str]:
    """(pins whose fast input, output or output-enable register is used, error) of a Fitter report.

    The Input Pins and Output Pins panels must be complete and have a yes or
    no in every register column. The panels name pins, not registers: a
    case with synchronizer chains passes only when no pin uses an I/O
    register.
    """
    used: list[str] = []
    for title, columns in QUARTUS_IO_REGISTER_COLUMNS:
        body = rpt_panel_lines(text, title)
        if body is None:
            return [], f"LM_ERROR: Fitter report has no '{title}' panel"
        header = rpt_rows(body[1:2])
        names = [cell.strip() for cell in header[0]] if header else []
        if "Name" not in names or any(column not in names for column in columns):
            return [], f"LM_ERROR: Fitter report panel '{title}' has no Name and {', '.join(columns)} columns"
        rows, error = rpt_table(text, title, names, "Fitter report")
        if error or rows is None:
            return [], error or f"LM_ERROR: Fitter report panel '{title}' is not complete"
        for row in rows:
            for column in columns:
                value = row[names.index(column)].strip()
                if value not in ("yes", "no"):
                    return [], f"LM_ERROR: Fitter report panel '{title}' has '{value}' in column {column}"
                if value == "yes":
                    used.append(f"{row[names.index('Name')].strip()}({column})")
    return used, ""


def quartus_checks(target: Target, case: SynthCase, case_dir: Path) -> list[str]:
    lines: list[str] = []

    def check(name: str, ok: bool, detail: str) -> None:
        lines.append(f"LM_CHECK {'PASS' if ok else 'FAIL'} {name} {detail}")

    if case.chains:
        meta_path = case_dir / "reports" / "metastability.rpt"
        meta_error = metastability_report_error(meta_path)
        chains = [] if meta_error else parse_metastability(meta_path.read_text(encoding="utf-8", errors="ignore"))
        chain_count = 0
        for chain in case.chains:
            label, signals, expected = chain["label"], list(chain["signals"]), int(chain["registers"])
            if meta_error:
                check(f"chain:{label}:count", False, meta_error)
                check(f"chain:{label}:synchronizer", False, meta_error)
                continue
            found = [(reg, item["method"]) for item in chains for reg in item["registers"] if leaf_matches(reg, signals)]
            chain_count += len(found)
            check(f"chain:{label}:count", len(found) == expected, f"expected={expected} found={len(found)}")
            not_user = [reg for reg, method in found if method != "User Specified"]
            check(
                f"chain:{label}:synchronizer",
                bool(found) and not not_user,
                f"identified={len(found)} not_user_specified={','.join(not_user)}",
            )
        fit_text, fit_error = read_report(case_dir / f"{QUARTUS_PROJECT}.fit.rpt", "Fitter report")
        used, io_error = ([], fit_error) if fit_error else quartus_io_registers(fit_text)
        # a check of nothing proves nothing: the chain registers come from
        # the metastability report, as for chain:<label>:count
        io_error = meta_error or io_error
        check(
            NO_IO_REGISTER,
            not io_error and chain_count > 0 and not used,
            io_error or f"registers={chain_count} io_registers={len(used)} pins={','.join(used)}",
        )

    constraints = case_constraints(case, "quartus")
    if constraints:
        tcl_checks = case_dir / "reports" / "lm_constraint_checks.txt"
        if tcl_checks.exists():
            lines.extend(line for line in tcl_checks.read_text(encoding="utf-8", errors="ignore").splitlines() if line.startswith("LM_CHECK"))
        else:
            check("constraints:applied", False, "LM_ERROR: Timing Analyzer check output is missing: lm_constraint_checks.txt")
        expected = expected_exceptions(case, "quartus")
        exc_path = case_dir / "reports" / "constraint_exceptions.rpt"
        ign_path = case_dir / "reports" / "constraint_ignored.rpt"
        exc_error = exceptions_report_error(exc_path)
        # without exc_error the summary panel is complete, or absent because
        # the report states that no exceptions were found (no rows)
        panel = None if exc_error else rpt_table(exc_path.read_text(encoding="utf-8", errors="ignore"), EXCEPTIONS_PANEL, EXCEPTIONS_COLUMNS, "")[0]
        rows = panel if panel is not None else []
        # each exception as "<status>: <command> <from> -> <to>", so that an
        # expected outcome names every exception and its status exactly
        listed = [quartus_exception_row(row) for row in rows]
        invalid = [item for item, row in zip(listed, rows) if row[0].strip() == "Invalid"]
        # "Fully overridden" / "Partially overridden": a clock group or a
        # false path takes precedence over the exception (report_sdc
        # -ignored does not list it)
        overridden = [item for item, row in zip(listed, rows) if "overridden" in row[0].lower()]
        check(
            "constraints:listed",
            not exc_error and len(rows) == expected,
            exc_error or f"expected={expected} listed={len(rows)} rows={' | '.join(listed)}",
        )
        check("constraints:valid", not exc_error and bool(rows) and not invalid, exc_error or f"invalid={' | '.join(invalid)}")
        check(
            "constraints:not_overridden",
            not exc_error and bool(rows) and not overridden,
            exc_error or f"overridden={len(overridden)} rows={' | '.join(overridden)}",
        )
        if any(command.startswith("set_max_skew") for command in effective_commands(case, "quartus")):
            skew_path = case_dir / "reports" / "constraint_max_skew.rpt"
            skew_error = max_skew_report_error(skew_path)
            skew_text = "" if skew_error else skew_path.read_text(encoding="utf-8", errors="ignore")
            skew_rows = max_skew_rows(skew_text) if skew_text else []
            # "report=empty": the report states "Nothing to report."
            state = "empty" if skew_text and not skew_rows and max_skew_report_empty(skew_text) else "table"
            check(
                "constraints:max_skew_reported",
                not skew_error and bool(skew_rows),
                skew_error or f"report={state} rows={len(skew_rows)}",
            )
        if case.options.get("quartus_net_delays"):
            check(NET_DELAY_CHECK, *net_delay_check(case_dir / NET_DELAY_REPORT, case.options["quartus_net_delays"]))
        ign_error = ignored_report_error(ign_path)
        ignored_rows = [] if ign_error else ignored_sdc_rows(ign_path.read_text(encoding="utf-8", errors="ignore"))
        check(
            "constraints:not_ignored",
            not ign_error and not ignored_rows,
            ign_error or f"ignored={' | '.join(ignored_rows)}",
        )

    map_path = case_dir / f"{QUARTUS_PROJECT}.map.rpt"
    if case.registers is not None or case.no_warnings:
        map_error = map_report_error(map_path)
        map_text = "" if map_error else map_path.read_text(encoding="utf-8", errors="ignore")
        if case.registers is not None:
            # map_report_error has checked that the summary panel is complete
            summary = [] if map_error else rpt_table(map_text, "Analysis & Synthesis Summary", None, "")[0] or []
            total = [row[1].strip().replace(",", "") for row in summary if row[0].strip() == "Total registers"]
            if map_error:
                check("registers", False, map_error)
            elif not total or not total[0].isdigit():
                check("registers", False, f"LM_ERROR: Analysis & Synthesis Summary has no 'Total registers' row: {map_path.name}")
            else:
                check("registers", int(total[0]) == case.registers, f"expected={case.registers} found={total[0]}")
        if case.no_warnings:
            ok, detail = warning_check(map_text, map_error, r"^\s*(?:Critical )?Warning \(\d+\)", case.no_warnings, allowed_warnings(target))
            check("no_warnings", ok, detail)

    if case.no_shift_register:
        map_error = map_report_error(map_path)
        if map_error:
            check("no_shift_register", False, map_error)
        else:
            text = map_path.read_text(encoding="utf-8", errors="ignore")
            # the only panel that may be absent: Quartus omits it, and drops it
            # from the table of contents, when no register is packed
            panel, panel_error = rpt_table(text, PACKED_PANEL, PACKED_COLUMNS, "Analysis & Synthesis report")
            packed = [row[0].strip() for row in (panel if panel is not None else []) if row[2].strip() == "SHIFT_TAPS"]
            check("no_shift_register", not panel_error and not packed, panel_error or f"shift_taps_registers={len(packed)}")
    return lines


# --- Result evaluation ------------------------------------------------------


def collect_checks(target: Target, case: SynthCase, case_dir: Path) -> list[str] | None:
    """LM_CHECK lines of a case from its reports (None when the tool wrote no check output).

    Reading the reports has no side effect, so the original reports of a
    negative case are judged by the same code before they are corrupted.
    """
    parsers = {"quartus": quartus_checks, "diamond": diamond_checks, "libero": libero_checks}
    if target.tool in parsers:
        return parsers[target.tool](target, case, case_dir)
    tcl_path = case_dir / VIVADO_TCL_CHECKS
    if not tcl_path.exists():
        return None
    lines = [line for line in tcl_path.read_text(encoding="utf-8", errors="ignore").splitlines() if line.startswith("LM_CHECK")]
    # the log is complete only after Vivado exits, and the methodology
    # report is parsed here: both are checked in Python, not in Tcl
    lines += vivado_methodology_checks(case, case_dir, parse_check_lines(lines))
    if case.no_warnings:
        lines += vivado_log_checks(target, case, case_dir)
    return lines


def parse_check_lines(lines: list[str]) -> list[tuple[str, str, str]]:
    checks: list[tuple[str, str, str]] = []
    for line in lines:
        parts = line.split(" ", 3)
        if len(parts) >= 3 and parts[0] == "LM_CHECK":
            checks.append((parts[1], parts[2], parts[3] if len(parts) > 3 else ""))
    return checks


def evaluate_checks(target: Target, case: SynthCase, case_dir: Path, ignore_expected: bool) -> tuple[str, str, list[dict[str, str]]]:
    lines = collect_checks(target, case, case_dir)
    if lines is None:
        return "failed", f"structural check report missing: {VIVADO_TCL_CHECKS.as_posix()}", []
    checks_path = case_dir / CHECKS_FILE
    checks_path.parent.mkdir(parents=True, exist_ok=True)
    checks_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return judge_checks(case, target_keys(target), expected_check_names(case, target.tool), parse_check_lines(lines), ignore_expected)


def judge_checks(
    case: SynthCase,
    keys: list[str],
    expected_names: list[str],
    checks: list[tuple[str, str, str]],
    ignore_expected: bool,
) -> tuple[str, str, list[dict[str, str]]]:
    """Verdict of a case from its reported checks.

    The report must be complete (every expected check, each once). Every
    failing check must be declared in expect_failed_checks, and its whole
    detail must match the declared regex; any other failure fails the case.
    An LM_ERROR (a check that could not be evaluated) fails the case, except
    in a test_corrupt case, where exactly the checks that the corruption
    invalidates must report the expected LM_ERROR and every other check is
    judged as in a normal run.
    """
    details = [{"status": status, "name": name, "detail": detail} for status, name, detail in checks]
    if not checks:
        return "failed", "LM_ERROR: structural check report is empty", details
    names = [name for _, name, _ in checks]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        return "failed", "LM_ERROR: structural check report lists checks twice: " + ", ".join(duplicates), details
    # a check that is not reported cannot be taken as passed
    reported = {name: (status, detail) for status, name, detail in checks}
    missing = [name for name in expected_names if name not in reported]
    if missing:
        return "failed", "LM_ERROR: structural check report is incomplete, missing: " + ", ".join(missing), details

    corrupt = bool(case.test_corrupt) and not ignore_expected
    invalidated = case.invalidated_checks if corrupt else []
    expected_error = case.expected_error
    errors = [(name, detail) for _, name, detail in checks if detail.startswith("LM_ERROR")]
    if corrupt:
        unknown = [name for name in invalidated if name not in expected_names]
        if unknown:
            return "failed", "test_corrupt invalidates a check that this tool does not report: " + ", ".join(unknown), details
        other = [f"{name} ({detail})" for name, detail in errors if name not in invalidated or expected_error not in detail]
        if other:
            return "failed", "negative case: unexpected errors besides the corruption: " + "; ".join(other), details
        intact = [name for name in invalidated if reported[name][0] == "PASS" or expected_error not in reported[name][1]]
        if intact:
            return "failed", f"negative case: the corruption did not invalidate with '{expected_error}': " + ", ".join(
                f"{name} ({reported[name][1]})" for name in intact
            ), details
    elif errors:
        return "failed", "; ".join(sorted({detail for _, detail in errors})), details

    failed = [name for status, name, _ in checks if status != "PASS" and name not in invalidated]
    if ignore_expected:
        if failed:
            return "failed", "failed checks: " + ", ".join(failed), details
        return "passed", f"{len(checks)} structural checks passed", details

    must_fail = case.expected_failures(keys)
    must_pass = case.expected_passes(keys)
    unknown = [name for name in [*must_fail, *must_pass] if name not in expected_names]
    if unknown:
        return "failed", "case expectation names a check that this tool does not report: " + ", ".join(unknown), details
    unexpected = [name for name in failed if name not in must_fail]
    if unexpected:
        return "failed", "unexpected failing checks: " + ", ".join(
            f"{name} ({reported[name][1]})" if reported[name][1] else name for name in unexpected
        ), details
    not_failing = [name for name in must_fail if name not in failed]
    if not_failing:
        return "failed", "expected failing checks passed: " + ", ".join(not_failing), details
    no_evidence = [
        f"{name} (detail '{reported[name][1]}' does not match '{pattern}')"
        for name, pattern in must_fail.items()
        if not re.fullmatch(pattern, reported[name][1])
    ]
    if no_evidence:
        return "failed", "expected failing checks lack the evidence of the intended condition: " + ", ".join(no_evidence), details
    not_passing = [name for name in must_pass if reported[name][0] != "PASS"]
    if not_passing:
        return "failed", "checks expected to pass did not: " + ", ".join(not_passing), details
    message = f"{len(checks) - len(invalidated)} structural checks passed"
    if failed:
        message = "failed as expected: " + ", ".join(failed)
    if corrupt:
        message = f"negative case: the corruption invalidated {', '.join(invalidated)} with '{expected_error}'; " + message
    return "passed", message, details


def tool_error_lines(case_dir: Path) -> list[str]:
    """Distinct error lines of the tool logs of a case (whitespace runs as one space), in order of appearance."""
    paths = [case_dir / "stdout.log", case_dir / "stderr.log"]
    paths.extend(sorted(path for path in case_dir.glob("*.log") if path.name not in {"stdout.log", "stderr.log"}))
    found: list[str] = []
    for path in paths:
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            # Libero writes the same message with one space to its log and
            # with two to stdout: compare lines with single spaces
            line = " ".join(line.split())
            if line.startswith(("#", "Download Error:")):
                # Vivado echoes the sourced script; Libero logs failed update checks
                continue
            if (ERROR_LINE.match(line) or CRASH_TEXT.search(line) or KILLED_TEXT.search(line)) and line not in found:
                found.append(line)
    return found


# Error lines of the tool logs: errors, fatal errors and critical warnings
# at the start of a line (any case: "Error:", "ERROR -", "error:",
# "FATAL:", "Fatal Error", "LM_ERROR"), and crash messages anywhere in a
# line (a segmentation fault, a core dump, "Killed" from a shell launcher).
ERROR_LINE = re.compile(r"(?:LM_ERROR|ERROR|FATAL|FATAL ERROR|CRITICAL WARNING|INTERNAL ERROR)\b", flags=re.IGNORECASE)
CRASH_TEXT = re.compile(
    r"\b(?:segmentation fault|segfault|core dumped|abnormal program termination|bus error|stack dump|fatal error)\b",
    flags=re.IGNORECASE,
)
KILLED_TEXT = re.compile(r"(?:^|\s)Killed\b")


def termination_signal(returncode: int | None) -> int | None:
    """Signal that terminated a vendor command, or None.

    A negative return code is a signal reported by Python. A tool started
    through a shell launcher that does not exec the real program reports a
    signal of its child as 128 + N (137 for SIGKILL, 139 for SIGSEGV, 143
    for SIGTERM): on POSIX such a status is taken as a signal too.
    """
    if returncode is None:
        return None
    if returncode < 0:
        return -returncode
    if os.name != "nt" and returncode > 128 and (returncode - 128) in {int(item) for item in signal.valid_signals()}:
        return returncode - 128
    return None


def run_commands(
    commands: list[list[str]], case_dir: Path, env: dict[str, str], keep_fds: tuple[int, ...]
) -> dict[str, Any]:
    """Run the commands of a case, retrying a transient failure once.

    The termination of each command is classified right after it exits,
    before any retry decision: a command terminated by a signal ends the
    run (no retry), whatever its output says. The logs of an attempt that
    is retried are kept as stdout.attempt<k>.txt and stderr.attempt<k>.txt.
    Returns returncode, signal (or None) and the messages of the retried
    attempts.
    """
    outcome: dict[str, Any] = {"returncode": None, "signal": None, "retries": []}
    for attempt in range(1, ATTEMPTS + 1):
        with (case_dir / "stdout.log").open("w", encoding="utf-8") as stdout, (case_dir / "stderr.log").open("w", encoding="utf-8") as stderr:
            for command in commands:
                outcome["returncode"] = run_vendor_command(command, case_dir, stdout, stderr, env, keep_fds)
                outcome["signal"] = termination_signal(outcome["returncode"])
                if outcome["returncode"] != 0:
                    break
        if outcome["signal"] is not None or outcome["returncode"] == 0:
            return outcome
        message = first_failure_message(case_dir)
        if attempt == ATTEMPTS or not any(pattern.search(message) for pattern in TRANSIENT_FAILURES):
            return outcome
        for name in ("stdout", "stderr"):
            (case_dir / f"{name}.log").replace(case_dir / f"{name}.attempt{attempt}.txt")
        outcome["retries"].append(f"attempt {attempt}: exit status {outcome['returncode']}: {message}")
        print(f"  retrying after a transient tool failure: {message}")
    return outcome


def judge_tool_failure(case: SynthCase, case_dir: Path, returncode: int) -> tuple[str, str]:
    """Verdict of a case that expects the vendor tool to fail (expect_tool_errors).

    The tool must exit with the declared ordinary failure status
    (expect_tool_status); a signal, also one reported by a shell launcher
    as 128 + N, always fails the case. Every declared error regex must
    match at least one error line of the logs, and every error line (fatal
    and crash messages included) must match one of them, so that an
    unrelated fatal error fails the case.
    """
    terminated = termination_signal(returncode)
    if terminated is not None:
        return "failed", f"vendor tool terminated by signal {signal_name(terminated)} (exit status {returncode})"
    if returncode == 0:
        return "failed", "negative case: the vendor tool was expected to fail and succeeded"
    if returncode != case.expected_tool_status:
        return "failed", f"negative case: the vendor tool exited with status {returncode}, expected {case.expected_tool_status}"
    patterns = case.expected_tool_errors
    lines = tool_error_lines(case_dir)
    absent = [pattern for pattern in patterns if not any(re.fullmatch(pattern, line) for line in lines)]
    if absent:
        return "failed", "negative case: expected tool errors not reported: " + ", ".join(absent)
    unrelated = [line for line in lines if not any(re.fullmatch(pattern, line) for pattern in patterns)]
    if unrelated:
        return "failed", "negative case: unrelated tool errors: " + " | ".join(line[:200] for line in unrelated)
    return "passed", f"negative case: the tool failed with exactly the expected errors ({len(lines)} lines)"


def signal_name(number: int) -> str:
    try:
        return signal.Signals(number).name
    except ValueError:
        return str(number)


def corrupt_panel(lines: list[str], title: str, mode: str) -> list[str]:
    """Lines of a report with one panel gutted, keeping its title.

    empty_panel keeps the border below the title, header_only_panel also the
    column header and its border, unclosed_panel drops the closing border,
    untitled_panel drops the title row, invalid_border replaces the closing
    border with a line that only starts like one.
    """
    start = next(
        (
            index
            for index, line in enumerate(lines)
            if line.strip() == f"; {title} ;"
            or (line.startswith(";") and line.rstrip().endswith(";") and line.strip()[1:-1].strip() == title)
        ),
        None,
    )
    if start is None:
        raise ValueError(f"the report has no panel '{title}' to corrupt")
    end = start + 1
    while end < len(lines) and lines[end].strip():
        end += 1
    if mode == "untitled_panel":
        return lines[:start] + lines[start + 1 :]
    if mode == "invalid_border":
        return lines[: end - 1] + ["+INVALID BORDER\n"] + lines[end:]
    keep = {"empty_panel": 1, "header_only_panel": 3, "unclosed_panel": end - start - 2}[mode]
    return lines[: start + 1 + keep] + lines[end:]


def netlist_error(path: Path, kind: str, top: str) -> str:
    text, error = read_report(path, kind)
    if error:
        return error
    if not re.search(r"^module\s+" + re.escape(top) + r"\b", text, flags=re.MULTILINE):
        return f"LM_ERROR: {kind} has no module {top}: {path.name}"
    return ""


def smarttime_output_error(path: Path, expected: list[str]) -> str:
    """Empty when the SmartTime output reports every expected check (each per-command check and the listing)."""
    text, error = read_report(path, "SmartTime check output")
    if error:
        return error
    reported = [name for _, name, _ in parse_check_lines(text.splitlines())]
    missing = [name for name in expected if name not in reported]
    if not expected or missing:
        return f"LM_ERROR: SmartTime check output is incomplete: {path.name}" + (f": missing {', '.join(missing)}" if missing else "")
    return ""


def diamond_netlist_error(path: Path, top: str) -> str:
    """Empty when the ldbanno netlist has the top module, closed, with registers below it."""
    kind = "ldbanno netlist"
    error = netlist_error(path, kind, top)
    if error:
        return error
    text = path.read_text(encoding="utf-8", errors="ignore")
    if not re.search(r"^\s*endmodule\b", text, flags=re.MULTILINE):
        return f"LM_ERROR: {kind} is truncated (no endmodule): {path.name}"
    try:
        registers = diamond_registers(text, top)
    except ValueError as exc:
        return f"LM_ERROR: {kind}: {exc}: {path.name}"
    if not registers:
        return f"LM_ERROR: {kind} has no register below {top}: {path.name}"
    return ""


def original_report_error(case: SynthCase, case_dir: Path, report: str) -> str:
    """Completeness error of a report before a negative case corrupts it ("" when complete).

    Every report that a case may corrupt has its normal completeness check
    here; a report without one cannot be corrupted.
    """
    path = case_dir / report
    top = wrapper_name()
    name = Path(report).name
    if name == f"{QUARTUS_PROJECT}.map.rpt":
        return map_report_error(path)
    if name == "metastability.rpt":
        return metastability_report_error(path)
    if name == "vivado.log":
        return vivado_log_error(path)
    if name.endswith(".mrp"):
        return diamond_map_report_error(path)
    if name.endswith(".srr"):
        return synplify_log_error(path)
    if name == "synthesis.log":
        return lse_log_error(path)
    if name == "netlist_map.vo":
        return diamond_netlist_error(path, top)
    if name == "trace.twr":
        return trace_report_error(path)
    if name.endswith(".vm"):
        return netlist_error(path, "Synplify netlist", top)
    if name == "lm_smarttime_checks.txt":
        return smarttime_output_error(path, constraint_check_names(case, "libero"))
    return f"LM_ERROR: no completeness check for report {report}"


def original_evaluation_error(target: Target, case: SynthCase, case_dir: Path) -> str:
    """Error when the reports of a negative case are not complete before the corruption.

    The original reports are read by the same checks and completeness
    validators as in a normal run (netlist traversal, SmartTime per-command
    checks, report panels), as if the case had no test_corrupt: every check
    must be reported once and none may report an LM_ERROR, so that the
    expected errors can only come from the corruption. A check may fail on
    the original (a shift-register design fails no_shift_register, for
    example); the corrupted run judges the checks the corruption leaves
    intact. The original checks are kept in reports/lm_checks_original.txt.
    """
    original = dataclasses.replace(
        case, options={key: value for key, value in case.options.items() if key not in {"test_corrupt", "expect_error"}}
    )
    lines = collect_checks(target, original, case_dir)
    if lines is None:
        return f"no structural check output: {VIVADO_TCL_CHECKS.as_posix()}"
    path = case_dir / "reports" / "lm_checks_original.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    checks = parse_check_lines(lines)
    names = [name for _, name, _ in checks]
    missing = [name for name in expected_check_names(original, target.tool) if name not in names]
    if missing:
        return "check report is incomplete, missing: " + ", ".join(missing)
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        return "check report lists checks twice: " + ", ".join(duplicates)
    errors = sorted({detail for _, _, detail in checks if detail.startswith("LM_ERROR")})
    return "; ".join(errors)


def corrupt_report(target: Target, case: SynthCase, case_dir: Path) -> str:
    """Negative cases only: empty, truncate, delete or gut a report before the checks read it.

    The original reports must pass the normal evaluation and the report
    must pass its own completeness check first, so that the error the case
    expects comes from the corruption. Returns an error message when they
    do not, or when the report cannot be corrupted as asked ("" otherwise).
    """
    spec = case.test_corrupt
    path = case_dir / spec["report"]
    mode = spec.get("mode")
    error = original_evaluation_error(target, case, case_dir) or original_report_error(case, case_dir, spec["report"])
    if error:
        return f"test_corrupt: the original reports are not complete and correct: {error}"
    if mode == "empty":
        path.write_text("", encoding="utf-8")
    elif mode == "delete":
        path.unlink()
    elif mode == "truncate":
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines(keepends=True)
        path.write_text("".join(lines[: int(spec.get("keep_lines", len(lines) // 2))]), encoding="utf-8")
    elif mode in {"empty_panel", "header_only_panel", "unclosed_panel", "untitled_panel", "invalid_border"}:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines(keepends=True)
        try:
            path.write_text("".join(corrupt_panel(lines, spec["panel"], mode)), encoding="utf-8")
        except ValueError as exc:
            return f"test_corrupt: {exc}: {spec['report']}"
    else:
        raise ValueError(f"Case {case.name}: unknown test_corrupt mode {mode!r}")
    return ""


def run_case(
    target: Target, case: SynthCase, out_root: Path, sources: list[Path], dry_run: bool, ignore_expected: bool, lock_dir: Path
) -> dict[str, Any]:
    case_dir = out_root / target.name / case.name
    case_dir.mkdir(parents=True, exist_ok=False)
    (case_dir / "case.json").write_text(
        json.dumps(
            {
                "target": target.name,
                "tool": target.tool,
                "case": case.name,
                "entity": case.entity,
                "category": case.category,
                "generics": case.generics,
                "tags": case.tags,
                "description": case.description,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    result: dict[str, Any] = {
        "target": target.name,
        "tool": target.tool,
        "flavor": target_flavor(target),
        "host": host_name(),
        "tool_version": "",
        "case": case.name,
        "entity": case.entity,
        "category": case.category,
        "status": "planned" if dry_run else "unknown",
        "returncode": None,
        "seconds": 0.0,
        "directory": str(case_dir),
        "message": "",
        "checks": [],
        "missing_expectations": [],
    }

    if case.has_checks and not expected_check_names(case, target.tool):
        message = f"case {case.name} defines no check for {target.tool}: restrict it with 'tools'"
        result.update(status="error", error=message, message=message)
        return result
    try:
        commands = write_script(target, case, case_dir, sources)
    except Exception as exc:  # noqa: BLE001 - report generation errors cleanly
        result.update(status="error", error=str(exc), message=str(exc))
        return result

    result["command"] = commands

    if dry_run:
        return result

    try:
        env = target_environment(target)
    except ValueError as exc:
        result.update(status="error", error=str(exc), message=str(exc))
        return result

    exclusive = target.tool == "diamond" or target.options.get("exclusive", False)
    if exclusive and os.name == "nt":
        message = f"{target.tool} runs one case at a time under a host lock, which is supported on POSIX hosts only"
        result.update(status="error", error=message, message=message)
        return result

    for command in commands:
        executable = resolve_executable(command[0], env)
        if executable is None:
            message = f"Tool executable not found: {command[0]}" + (
                "" if Path(command[0]).is_absolute() or env.get("PATH") else " (the target environment has no PATH: give an absolute path)"
            )
            result.update(status="skipped", error=message, message=message)
            return result
        command[0] = executable

    started = time.monotonic()
    # single-seat tools (Diamond) run one case at a time on this host, also
    # across runner processes; the lock is held until every vendor process
    # of the case has exited
    lock: Any = HostLock(target.tool, lock_dir) if exclusive else contextlib.nullcontext()
    with lock:
        keep_fds = (lock.fileno(),) if exclusive else ()
        outcome = run_commands(commands, case_dir, env, keep_fds)
    result["returncode"] = outcome["returncode"]
    if outcome["retries"]:
        result["retries"] = outcome["retries"]
    result["seconds"] = round(time.monotonic() - started, 3)
    result["tool_version"] = tool_version(target, case_dir)

    if outcome["signal"] is not None:
        # killed by a signal (a crash of the vendor tool, for example, also
        # behind a shell launcher): the case fails whatever it expects
        message = first_failure_message(case_dir)
        result.update(
            status="failed",
            message=f"vendor tool terminated by signal {signal_name(outcome['signal'])} (exit status {outcome['returncode']})"
            + (f": {message}" if message else ""),
        )
        return result
    if case.expected_tool_errors and not ignore_expected:
        status, message = judge_tool_failure(case, case_dir, result["returncode"])
        result.update(status=status, message=message)
        return result
    if result["returncode"] != 0:
        message = first_failure_message(case_dir)
        result.update(status="failed", message=message or f"vendor tool exited with status {result['returncode']}")
        return result

    # report files are corrupted here; "netlist" and "exceptions_ignored" are
    # handled inside the Vivado script
    if case.test_corrupt and case.test_corrupt.get("report") not in VIVADO_TCL_CORRUPTIONS:
        error = corrupt_report(target, case, case_dir)
        if error:
            result.update(status="failed", message=error)
            return result

    (case_dir / "reports").mkdir(exist_ok=True)
    result["information"] = archive_information(target, case_dir)

    if case.has_checks:
        status, message, details = evaluate_checks(target, case, case_dir, ignore_expected)
        result.update(status=status, message=message, checks=details)
        if status != "passed":
            return result

    # regex expectations are hints on the vendor reports; they never pass a
    # structural check and they cannot hide a failing one
    text = collect_report_text(case_dir)
    missing = [pattern for pattern in expectation_patterns(target, case) if not re.search(pattern, text, flags=re.MULTILINE)]
    result["missing_expectations"] = missing
    if missing:
        hint = "Missing report hints: " + ", ".join(missing)
        result.update(status="review", message=f"{result['message']}; {hint}" if result["message"] else hint)
    else:
        result["status"] = "passed"
    return result


# Tool version lines, read from the logs and reports of each case: every
# result records the host and the exact tool versions that produced it.
VERSION_SOURCES: dict[str, list[tuple[str, str, str]]] = {
    "vivado": [("vivado.log", r"^# Vivado (v\S+ \(\d+-bit\))", "Vivado "), ("vivado.log", r"^# (SW Build \d+)", "")],
    "quartus": [(f"{QUARTUS_PROJECT}.map.rpt", r"^Quartus Prime Version (.+?)\s*$", "Quartus Prime ")],
    "diamond_synplify": [
        (f"{DIAMOND_IMPL}/lm_synth_top_{DIAMOND_IMPL}.mrp", r"version:\s+Diamond \(64-bit\) (\S+)", "Diamond "),
        (f"{DIAMOND_IMPL}/lm_synth_top_{DIAMOND_IMPL}.srr", r"^#Build: (Synplify Pro \(R\) [^,]+)", ""),
    ],
    "diamond_lse": [
        (f"{DIAMOND_IMPL}/lm_synth_top_{DIAMOND_IMPL}.mrp", r"version:\s+Diamond \(64-bit\) (\S+)", "Diamond "),
        (f"{DIAMOND_IMPL}/synthesis.log", r"^synthesis:\s+version Diamond \(64-bit\) (\S+)", "LSE "),
    ],
    "libero": [
        ("libero.log", r"Software Version:\s+(\S+)", "Libero SoC "),
        ("project/synthesis/lm_synth_top.srr", r"^#Build: (Synplify Pro \(R\) [^,]+)", ""),
    ],
}


def tool_version(target: Target, case_dir: Path) -> str:
    """Version of the tools that ran the case, from its logs ("" if none is found)."""
    parts: list[str] = []
    for name, pattern, prefix in VERSION_SOURCES.get(target_flavor(target), []):
        path = case_dir / name
        if not path.is_file():
            continue
        match = re.search(pattern, path.read_text(encoding="utf-8", errors="ignore"), flags=re.MULTILINE)
        if match:
            parts.append(prefix + match.group(1).strip())
    return ", ".join(parts)


def host_name() -> str:
    return platform.node() or "unknown"


def markdown_cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def source_state(root: Path = REPO_ROOT) -> dict[str, Any]:
    """The commit of the runner's checkout and whether its tree is clean (no change, no untracked file)."""
    try:
        commit = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--verify", "HEAD"], capture_output=True, text=True, check=True, timeout=60
        ).stdout.strip()
        status = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=all"], capture_output=True, text=True, check=True, timeout=60
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {"commit": "", "clean": False, "changes": None}
    changes = [line for line in status.splitlines() if line.strip()]
    return {"commit": commit, "clean": not changes, "changes": len(changes)}


def case_applies(target: Target, case: SynthCase) -> bool:
    """Whether a case runs on a target (cases without 'tools' run everywhere)."""
    return not case.options.get("tools") or bool(set(target_keys(target)).intersection(case.options["tools"]))


def outcome_reasons(tracked: dict[str, list[str]], results: list[dict[str, Any]]) -> list[str]:
    """Why the results of a campaign are not complete and passing: every tracked case of every target, once, passed."""
    reasons = []
    if not tracked:
        reasons.append("no target ran")
    for target in sorted({item["target"] for item in results} - set(tracked)):
        reasons.append(f"{target}: results of a target that was not selected")
    for target, names in tracked.items():
        mine = [item for item in results if item["target"] == target]
        ran = collections.Counter(item["case"] for item in mine)
        missing = [name for name in names if not ran[name]]
        extra = sorted(set(ran) - set(names))
        repeated = sorted(name for name, count in ran.items() if count > 1)
        if missing or extra or repeated or len(mine) != len(names):
            reasons.append(
                f"{target}: {len(mine)} results for {len(names)} tracked cases"
                + (f", missing {', '.join(missing[:5])}" + (" ..." if len(missing) > 5 else "") if missing else "")
                + (f", not tracked {', '.join(extra[:5])}" if extra else "")
                + (f", repeated {', '.join(repeated[:5])}" if repeated else "")
            )
        failed: dict[str, list[str]] = {}
        for item in mine:
            if item["status"] != "passed":
                failed.setdefault(item["status"], []).append(item["case"])
        if failed:
            listed = "; ".join(f"{status}: {', '.join(names[:5])}" + (" ..." if len(names) > 5 else "") for status, names in sorted(failed.items()))
            reasons.append(f"{target}: {sum(len(names) for names in failed.values())} cases did not pass ({listed})")
    return reasons


def campaign_record(
    start: dict[str, Any],
    end: dict[str, Any],
    tracked: dict[str, list[str]] | None = None,
    results: list[dict[str, Any]] | None = None,
    **run: Any,
) -> dict[str, Any]:
    """Provenance of a campaign, and whether "Verified on" may cite it.

    A campaign is citable only when it ran the tracked case file at one
    commit from a clean tree (checked before the first case and after the
    last one), with the normal evaluation, without interruption, and not as
    a dry run, and when every case of the tracked set that applies to each
    selected target ran exactly once and passed its declared outcome: no
    skipped, errored, failed, review or missing case. tracked maps each
    selected target to the names of those cases.
    """
    tracked = tracked or {}
    results = results or []
    reasons = []
    if not start["commit"]:
        reasons.append("the source is not a Git checkout")
    elif start["commit"] != end["commit"]:
        reasons.append("the commit changed during the campaign")
    if start["commit"] and not (start["clean"] and end["clean"]):
        reasons.append("the tree had uncommitted or untracked changes")
    if run.get("dry_run"):
        reasons.append("dry run")
    if run.get("cases_file") != DEFAULT_CASES.resolve():
        reasons.append("a cases file other than tools/synth/cases.toml")
    if run.get("selection"):
        reasons.append("a case selection (--case or --tag)")
    if run.get("ignore_expected"):
        reasons.append("--ignore-expected-failures")
    if run.get("interrupted"):
        reasons.append("interrupted")
    if not run.get("dry_run"):
        reasons.extend(outcome_reasons(tracked, results))
    return {
        "host": host_name(),
        "platform": f"{platform.system()} {platform.release()}",
        "source_commit": start["commit"],
        "source_commit_at_end": end["commit"],
        "source_clean": bool(start["commit"]) and start["clean"] and end["clean"],
        "source_changes": start["changes"] if start["changes"] is not None else None,
        "targets": {
            target: {"tracked": len(names), "passed": sum(1 for item in results if item["target"] == target and item["status"] == "passed")}
            for target, names in tracked.items()
        },
        "citable": not reasons,
        "not_citable_because": reasons,
    }


def write_summary(out_root: Path, results: list[dict[str, Any]], campaign: dict[str, Any] | None = None) -> None:
    out_root.mkdir(parents=True, exist_ok=True)
    if campaign is None:
        campaign = campaign_record(*(2 * [source_state()]), dry_run=True)
    (out_root / "summary.json").write_text(json.dumps({"campaign": campaign, "results": results}, indent=2), encoding="utf-8")

    if campaign["source_commit"]:
        tree = "clean tree" if campaign["source_clean"] else f"tree with changes ({campaign['source_changes']} at the start)"
        source = f"commit {campaign['source_commit']}, {tree}"
        if campaign["source_commit_at_end"] != campaign["source_commit"]:
            source += f"; commit {campaign['source_commit_at_end'] or 'unknown'} at the end"
    else:
        source = "not a Git checkout"
    citable = "yes" if campaign["citable"] else "no (" + "; ".join(campaign["not_citable_because"]) + ")"
    lines = [
        "# Vendor Synthesis Summary",
        "",
        f"Host: {campaign['host']} ({campaign['platform']})",
        "",
        f"Source: {source}",
        "",
        f'Citable in "Verified on": {citable}',
        "",
        *(
            [
                "Cases passed per target: "
                + ", ".join(f"{target} {counts['passed']}/{counts['tracked']}" for target, counts in sorted(campaign["targets"].items())),
                "",
            ]
            if campaign.get("targets")
            else []
        ),
        "## Tool versions",
        "",
        "| Target | Flavor | Tool versions |",
        "| --- | --- | --- |",
    ]
    found: dict[tuple[str, str], set[str]] = {}
    for item in results:
        found.setdefault((item["target"], item.get("flavor", item["tool"])), set())
        if item.get("tool_version"):
            found[(item["target"], item.get("flavor", item["tool"]))].add(item["tool_version"])
    for (target, flavor), versions in sorted(found.items()):
        # more than one version for a target means the tool changed during the run
        lines.append(f"| {target} | {flavor} | {markdown_cell('; '.join(sorted(versions)) or 'not found in the logs')} |")
    lines.extend(
        [
            "",
            "## Cases",
            "",
            "| Target | Tool | Case | Entity | Status | Seconds | Directory | Notes |",
            "| --- | --- | --- | --- | --- | ---: | --- | --- |",
        ]
    )
    for item in results:
        directory = Path(item["directory"])
        try:
            display_dir = directory.relative_to(out_root).as_posix()
        except ValueError:
            display_dir = str(directory)
        lines.append(
            f"| {item['target']} | {item['tool']} | {item['case']} | {item['entity']} | "
            f"{item['status']} | {item.get('seconds', 0.0)} | `{display_dir}` | "
            f"{markdown_cell(item.get('message', ''))} |"
        )
    lines.append("")
    lines.append(
        "Statuses: `passed` means the tool returned success and every structural check passed "
        "(for a negative case: every expected check failed) and the report hints matched; "
        "`review` means the checks passed but a report hint was not found; "
        "`failed` means the tool failed or a structural check failed."
    )
    informative = [item for item in results if item.get("information")]
    if informative:
        lines.extend(["", "## Information reports (not checked)", ""])
        for item in informative:
            lines.append(f"- {item['target']} / {item['case']}: " + ", ".join(f"`{path}`" for path in item["information"]))
    checked = [item for item in results if item.get("checks")]
    if checked:
        lines.extend(["", "## Structural checks", ""])
        for item in checked:
            lines.append(f"### {item['target']} / {item['case']}")
            lines.append("")
            for check in item["checks"]:
                lines.append(f"- {check['status']} `{check['name']}` {markdown_cell(check['detail'])}")
            lines.append("")
    (out_root / "summary.md").write_text("\n".join(lines), encoding="utf-8")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--target", action="append", default=[], help="Run only the named target; can be repeated.")
    parser.add_argument("--tool", action="append", default=[], help="Run only targets of this tool kind; can be repeated.")
    parser.add_argument("--case", action="append", default=[], help="Run only the named case; can be repeated.")
    parser.add_argument("--tag", action="append", default=[], help="Run only cases carrying this tag; can be repeated.")
    parser.add_argument("--list", action="store_true", help="List selected targets and cases without generating scripts.")
    parser.add_argument("--dry-run", action="store_true", help="Generate scripts and summary without launching vendor tools.")
    parser.add_argument("--include-disabled", action="store_true", help="Include disabled targets from the local configuration.")
    parser.add_argument(
        "--ignore-expected-failures",
        action="store_true",
        help="Evaluate negative cases like regular ones, so their failing checks fail the run.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    cases_data = load_toml(rel_to_repo(args.cases))
    config = load_toml(rel_to_repo(args.config))
    try:
        lock_dir = configured_lock_dir(config.get("run", {}))
    except ValueError as exc:
        raise SystemExit(f"error: {exc}") from None
    targets = load_targets(config)
    cases = load_cases(cases_data)
    ALLOWED_WARNINGS.update({key: list(value) for key, value in cases_data.get("allowed_warnings", {}).items()})

    if not args.include_disabled:
        targets = [target for target in targets if target.enabled]
    if args.target:
        wanted = set(args.target)
        targets = [target for target in targets if target.name in wanted]
    if args.tool:
        wanted_tools = {tool.lower() for tool in args.tool}
        targets = [target for target in targets if wanted_tools.intersection(target_keys(target))]
    if args.case:
        wanted_cases = set(args.case)
        cases = [case for case in cases if case.name in wanted_cases]
    if args.tag:
        wanted_tags = set(args.tag)
        cases = [case for case in cases if wanted_tags.intersection(case.tags)]

    if args.list:
        print("Targets:")
        for target in targets:
            print(f"  - {target.name} ({target.tool})")
        print("Cases:")
        for case in cases:
            print(f"  - {case.name} ({case.entity}) [{', '.join(case.tags)}]")
        return 0

    if not targets:
        raise SystemExit("No targets selected. Enable targets in local config or use --include-disabled.")
    if not cases:
        raise SystemExit("No cases selected.")

    run_cfg = config.get("run", {})
    out_root = campaign_directory(rel_to_repo(args.out or run_cfg.get("output_dir", "vendor_synth_out")))
    start_state = source_state()
    sources = source_files(cases_data)
    install_signal_handlers()

    results: list[dict[str, Any]] = []
    interrupted = ""
    try:
        for target in targets:
            for case in cases:
                if not case_applies(target, case):
                    continue
                print(f"[{target.name}] {case.name}")
                result = run_case(
                    target, case, out_root, sources, dry_run=args.dry_run, ignore_expected=args.ignore_expected_failures, lock_dir=lock_dir
                )
                print(f"  -> {result['status']} {result['message']}")
                results.append(result)
    except (KeyboardInterrupt, Terminated) as exc:
        # the vendor processes of the running case are already stopped
        interrupted = str(exc) or "interrupted"
        print(f"Campaign stopped: {interrupted}")

    try:
        tracked_cases = load_cases(load_toml(DEFAULT_CASES))
    except (ValueError, SystemExit):
        # a broken tracked case file: the campaign is not citable anyway
        tracked_cases = []
    tracked = {target.name: [case.name for case in tracked_cases if case_applies(target, case)] for target in targets}
    campaign = campaign_record(
        start_state,
        source_state(),
        tracked,
        results,
        dry_run=args.dry_run,
        cases_file=rel_to_repo(args.cases).resolve(),
        selection=bool(args.case or args.tag),
        ignore_expected=args.ignore_expected_failures,
        interrupted=interrupted,
    )
    write_summary(out_root, results, campaign)
    print(f"Summary: {out_root / 'summary.md'}")
    print(f'Source: {campaign["source_commit"] or "unknown"}; citable in "Verified on": ' + ("yes" if campaign["citable"] else "no, " + "; ".join(campaign["not_citable_because"])))
    if interrupted:
        return 1
    return 0 if all(item["status"] in {"passed", "planned", "skipped", "review"} for item in results) else 1


if __name__ == "__main__":
    sys.exit(main())
