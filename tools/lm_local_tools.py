# SPDX-License-Identifier: Apache-2.0

"""Explicit simulator selection for the lm_util check and simulation runners.

The machine-specific file tools/local_tools.toml (not versioned; see
tools/local_tools.example.toml), or the file named by LM_LOCAL_TOOLS,
selects every simulator by explicit absolute path. Nothing is taken from
PATH.

  [ghdl]      GHDL installation for sim/scripts/run.py,
              sim/scripts/check_elab_failures.py and tools/check_vhdl_std.py:
              prefix (absolute), version and backend (both required and
              checked against "ghdl --version"), optional lib_dirs (added
              first to the library search path of these runners only) and
              env. An executable override (--ghdl) replaces only the
              executable: library directories, environment and version
              checks still apply.
  [questa.<edition>]
              Vendor edition of Questa for sim/scripts/run.py --questa
              <edition>: path (absolute directory holding vsim) and env.
              "vsim -version" must exit with status 0 and its first line
              must be the product banner of that edition (EDITION_BANNERS),
              so a full Questa, another vendor edition or a ModelSim is
              never used by mistake.

Only the Python standard library is used (tomllib needs Python 3.11).
"""

from __future__ import annotations

import os
import re
import subprocess
import tomllib
from pathlib import Path
from typing import Any


DEFAULT_CONFIG = Path(__file__).resolve().with_name("local_tools.toml")
CONFIG_ENV = "LM_LOCAL_TOOLS"
# Simulators that the runners accept, as VUnit names them
ALLOWED_SIMULATORS = ("ghdl", "modelsim")
# First line of "vsim -version" of each accepted vendor edition, for example
#   Questa Lattice OEM Edition-64 vsim 2024.2 Simulator 2024.05 May 20 2024
#   QuestaSim Pro Microchip Edition-64 vsim 2025.3 Simulator 2025.09 Sep 10 2025
_BANNER_TAIL = r"-64 vsim (\d{4}\.\d+(?:\.\d+)?) Simulator \d{4}\.\d{2} [A-Z][a-z]{2} {1,2}\d{1,2} \d{4}$"
EDITION_BANNERS = {
    "lattice": re.compile(r"^Questa Lattice OEM Edition" + _BANNER_TAIL),
    "microchip": re.compile(r"^QuestaSim Pro Microchip Edition" + _BANNER_TAIL),
}
LIBRARY_PATH_VAR = "PATH" if os.name == "nt" else "LD_LIBRARY_PATH"
_VAR = re.compile(r"\$(?:\{(\w+)\}|(\w+))")


class ToolSetupError(Exception):
    """The local tool configuration or the selected tool is not usable."""


def config_path() -> Path:
    return Path(os.environ.get(CONFIG_ENV, DEFAULT_CONFIG))


def load_config() -> dict[str, Any]:
    """Contents of the local tools file; a missing file is an error."""
    path = config_path()
    if not path.is_file():
        raise ToolSetupError(
            f"local tools file not found: {path} (copy tools/local_tools.example.toml to "
            f"tools/local_tools.toml, or name a file with {CONFIG_ENV})"
        )
    try:
        with path.open("rb") as fh:
            return tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ToolSetupError(f"invalid TOML in {path}: {exc}") from exc


def expand(value: str, env: dict[str, str] | None = None) -> str:
    """value with ~ and $VAR/${VAR} expanded; an undefined variable is an error."""
    env = os.environ if env is None else env

    def lookup(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        if name not in env:
            raise ToolSetupError(f"undefined variable ${name} in '{value}'")
        return env[name]

    return _VAR.sub(lookup, os.path.expanduser(value))


def absolute_path(value: Any, where: str) -> Path:
    """An explicit absolute path from the configuration; relative paths and '.' are rejected."""
    if not isinstance(value, str) or not value.strip():
        raise ToolSetupError(f"{where} must be a non-empty path")
    path = Path(expand(value))
    if not path.is_absolute():
        raise ToolSetupError(f"{where} must be an absolute path, not '{value}'")
    return path


def prepend(var: str, entries: list[Path]) -> None:
    """Put entries first in the os.pathsep list held by environment variable var."""
    old = os.environ.get(var, "")
    os.environ[var] = os.pathsep.join([str(entry) for entry in entries] + ([old] if old else []))


# Variables that decide which simulator runs or which libraries it loads:
# the runners set them from the explicit paths, an env table may not.
# Names are compared case-insensitively (casefold): Windows does not
# distinguish Path from PATH.
PROTECTED_ENV = {"PATH", LIBRARY_PATH_VAR, "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "LD_PRELOAD", CONFIG_ENV}
PROTECTED_ENV_FOLDED = {name.casefold() for name in PROTECTED_ENV}
PROTECTED_ENV_PREFIX = "VUNIT_".casefold()


def protected_env(name: str) -> bool:
    """True for a variable that decides which simulator runs or which libraries it loads, in any letter case."""
    folded = name.casefold()
    return folded in PROTECTED_ENV_FOLDED or folded.startswith(PROTECTED_ENV_PREFIX)


def apply_env(table: dict[str, Any], where: str) -> None:
    """Set the variables of an env table; simulator-selecting variables are rejected."""
    if not isinstance(table, dict):
        raise ToolSetupError(f"{where}.env must be a table")
    for name, value in table.items():
        if not isinstance(name, str) or protected_env(name):
            raise ToolSetupError(
                f"{where}.env.{name} is not accepted: it could change which simulator or which libraries run "
                "(use prefix, path and lib_dirs)"
            )
        if not isinstance(value, str):
            raise ToolSetupError(f"{where}.env.{name} must be a string")
    for name, value in table.items():
        os.environ[name] = expand(value)


def probe(command: list[str]) -> tuple[list[str], list[str]]:
    """(stdout lines, stderr lines) of a version command; a failed command is an error."""
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ToolSetupError(f"cannot run {' '.join(command)}: {exc}") from exc
    if result.returncode != 0:
        output = (result.stdout + result.stderr).strip().splitlines()
        raise ToolSetupError(
            f"{' '.join(command)} failed with exit status {result.returncode}: {output[0] if output else 'no output'}"
        )
    return [line.rstrip() for line in result.stdout.splitlines()], [line.rstrip() for line in result.stderr.splitlines()]


GHDL_BANNER = re.compile(r"^GHDL (\S+) \(.*\) \[.* edition\]$")
GHDL_BACKEND = re.compile(r"^\s*(\w+)(?: [\d.]+)? code generator$")


def check_ghdl_version(lines: list[str], version: str, backend: str, ghdl: Path | str) -> None:
    """The first line names exactly the version; exactly one code-generator line names the backend.

    For example:
      GHDL 6.0.0 (6.0.0.r0.ge589c698c) [Dunoon edition]
       llvm 18.1.3 code generator
    """
    first = lines[0] if lines else ""
    match = GHDL_BANNER.match(first)
    if not match or match.group(1) != version:
        raise ToolSetupError(f"[ghdl] expects GHDL {version}, {ghdl} reports: {first or 'nothing'}")
    generators = [found.group(1).lower() for line in lines for found in [GHDL_BACKEND.match(line)] if found]
    if generators != [backend.lower()]:
        raise ToolSetupError(
            f"[ghdl] expects the {backend} backend, {ghdl} reports code generator(s): {', '.join(generators) or 'none'}"
        )


def ghdl_table(config: dict[str, Any]) -> dict[str, Any]:
    table = config.get("ghdl")
    if not isinstance(table, dict) or not table:
        raise ToolSetupError(f"no [ghdl] table in {config_path()}: the GHDL installation must be configured explicitly")
    missing = [key for key in ("prefix", "version", "backend") if not table.get(key)]
    if missing:
        raise ToolSetupError(f"[ghdl] needs {', '.join(missing)}")
    return table


def setup_ghdl(executable: str | None = None, config: dict[str, Any] | None = None) -> str:
    """GHDL executable to use, after the [ghdl] environment is applied to this process.

    The executable is <prefix>/bin/ghdl, or the absolute override. The env
    table is applied first (it may not set PATH, the library search path or
    VUNIT_* variables); then the executable directory goes first in PATH and
    into VUNIT_GHDL_PATH and the lib_dirs first in the library search path,
    so that nothing configurable can redirect the simulator. Only then is
    "ghdl --version" run and checked against version and backend.
    """
    table = ghdl_table(load_config() if config is None else config)
    name = "ghdl.exe" if os.name == "nt" else "ghdl"
    if executable is None:
        ghdl = absolute_path(table["prefix"], "[ghdl] prefix") / "bin" / name
    else:
        ghdl = absolute_path(executable, "the GHDL executable override")
    if not ghdl.is_file():
        raise ToolSetupError(f"GHDL executable not found: {ghdl}")
    lib_dirs = [absolute_path(item, "[ghdl] lib_dirs entry") for item in table.get("lib_dirs", [])]
    missing = [str(item) for item in lib_dirs if not item.is_dir()]
    if missing:
        raise ToolSetupError(f"[ghdl] lib_dirs not found: {', '.join(missing)}")
    apply_env(table.get("env", {}), "[ghdl]")
    prepend("PATH", [ghdl.parent])
    if lib_dirs:
        prepend(LIBRARY_PATH_VAR, lib_dirs)
    os.environ["VUNIT_GHDL_PATH"] = str(ghdl.parent)
    stdout, stderr = probe([str(ghdl), "--version"])
    check_ghdl_version(stdout + stderr, str(table["version"]), str(table["backend"]), ghdl)
    return str(ghdl)


def setup_questa(edition: str, config: dict[str, Any] | None = None) -> str:
    """Banner of the selected vendor edition of Questa, after its environment is applied.

    VUnit is directed to the configured directory with VUNIT_SIMULATOR=modelsim
    and VUNIT_MODELSIM_PATH.
    """
    if edition not in EDITION_BANNERS:
        raise ToolSetupError(f"unknown Questa edition '{edition}' (accepted: {', '.join(EDITION_BANNERS)})")
    table = (load_config() if config is None else config).get("questa", {}).get(edition)
    if not isinstance(table, dict) or "path" not in table:
        raise ToolSetupError(f"no [questa.{edition}] table with a 'path' in {config_path()}")
    bin_dir = absolute_path(table["path"], f"[questa.{edition}] path")
    vsim = bin_dir / ("vsim.exe" if os.name == "nt" else "vsim")
    if not vsim.is_file():
        raise ToolSetupError(f"[questa.{edition}] path has no vsim: {vsim}")
    apply_env(table.get("env", {}), f"[questa.{edition}]")
    stdout, stderr = probe([str(vsim), "-version"])
    banner = check_edition(edition, stdout, vsim, stderr)
    os.environ["VUNIT_SIMULATOR"] = "modelsim"
    os.environ["VUNIT_MODELSIM_PATH"] = str(bin_dir)
    return banner


# Any line that names a Questa or ModelSim product (a banner of some edition)
PRODUCT_NAME = re.compile(r"(?i)\b(?:questa\w*|modelsim\w*)\b")


def check_edition(edition: str, stdout: list[str], vsim: Path | str, stderr: list[str] | None = None) -> str:
    """The banner of the edition: the first line of "vsim -version", matched exactly.

    Across stdout and stderr there must be exactly one line naming a
    Questa or ModelSim product, and it must be that banner: empty or
    malformed output, another product (a full Questa, a ModelSim, another
    vendor edition) and output that carries any second product banner are
    rejected.
    """
    first = stdout[0] if stdout else ""
    if not EDITION_BANNERS[edition].match(first):
        raise ToolSetupError(
            f"{vsim} is not the Questa {edition} vendor edition: 'vsim -version' reports '{first or 'nothing'}'"
        )
    products = [line for line in [*stdout, *(stderr or [])] if PRODUCT_NAME.search(line)]
    if products != [first]:
        others = [line for line in products if line is not first] or products[1:]
        raise ToolSetupError(f"{vsim}: ambiguous 'vsim -version' output, it also reports '{others[0]}'")
    return first


def check_simulator_selection(questa: str | None) -> str:
    """Simulator VUnit must use: ghdl, or modelsim when a vendor Questa edition is selected.

    A preset VUNIT_SIMULATOR must agree; any other simulator is rejected.
    """
    expected = "modelsim" if questa else "ghdl"
    preset = os.environ.get("VUNIT_SIMULATOR")
    if preset is not None and preset not in ALLOWED_SIMULATORS:
        raise ToolSetupError(f"VUNIT_SIMULATOR={preset} is not accepted (only GHDL, or Questa with --questa)")
    if preset is not None and preset != expected:
        hint = "use --questa <edition> for Questa" if preset == "modelsim" else "--questa runs Questa only"
        raise ToolSetupError(f"VUNIT_SIMULATOR={preset} conflicts with the selection ({expected}): {hint}")
    return expected
