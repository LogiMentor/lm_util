# SPDX-License-Identifier: Apache-2.0

"""Tests of the explicit simulator selection (tools/lm_local_tools.py).

Fake vsim and ghdl executables (shell scripts) stand in for the tools, so
the tests need no simulator. Run with: python -m unittest discover -s tools/tests
"""

from __future__ import annotations

import importlib.util
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import lm_local_tools as lt  # noqa: E402


LATTICE = "Questa Lattice OEM Edition-64 vsim 2024.2 Simulator 2024.05 May 20 2024"
MICROCHIP = "QuestaSim Pro Microchip Edition-64 vsim 2025.3 Simulator 2025.09 Sep 10 2025"
COMMERCIAL = "Questa Sim  vsim 2024.3 Simulator 2024.09 Sep 10 2024"
GHDL_OK = "GHDL 6.0.0 (tarball) [Dunoon edition]\n Compiled with GNAT Version: 13.3.0\n llvm 18.1.3 code generator"


def fake_tool(directory: Path, name: str, output: str, status: int = 0, stderr: str = "") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    body = output.replace("'", "'\\''")
    err = stderr.replace("'", "'\\''")
    script = f"#!/bin/sh\nprintf '%s\\n' '{body}'\n"
    if stderr:
        script += f"printf '%s\\n' '{err}' >&2\n"
    path.write_text(script + f"exit {status}\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@unittest.skipIf(os.name == "nt", "fake tools are POSIX shell scripts")
class SelectionTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="lm_tools_test_")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.env = mock.patch.dict(os.environ, {"PATH": os.environ.get("PATH", "")}, clear=False)
        self.env.start()
        for name in ("VUNIT_SIMULATOR", "VUNIT_MODELSIM_PATH", "VUNIT_GHDL_PATH", lt.CONFIG_ENV):
            os.environ.pop(name, None)

    def tearDown(self) -> None:
        self.env.stop()

    # ---- Questa edition check -------------------------------------------------

    def questa(self, edition: str, output: str, status: int = 0, stderr: str = "") -> str:
        bin_dir = self.tmp / f"{edition}_{abs(hash((output, status, stderr)))}"
        fake_tool(bin_dir, "vsim", output, status, stderr)
        return lt.setup_questa(edition, {"questa": {edition: {"path": str(bin_dir)}}})

    def test_second_product_banner_rejected(self) -> None:
        # the two mixed cases of the review, on stdout and on stderr
        for edition, valid, other in (("lattice", LATTICE, COMMERCIAL), ("microchip", MICROCHIP, "ModelSim SE-64 vsim 2024.1 Simulator")):
            with self.subTest(edition=edition, stream="stdout"):
                with self.assertRaisesRegex(lt.ToolSetupError, "ambiguous"):
                    self.questa(edition, f"{valid}\n{other}")
            with self.subTest(edition=edition, stream="stderr"):
                with self.assertRaisesRegex(lt.ToolSetupError, "ambiguous"):
                    self.questa(edition, valid, stderr=other)
        with self.assertRaisesRegex(lt.ToolSetupError, "ambiguous"):
            self.questa("lattice", f"{LATTICE}\n{LATTICE}")
        with self.assertRaisesRegex(lt.ToolSetupError, "ambiguous"):
            self.questa("microchip", MICROCHIP, stderr="Questa Intel Starter FPGA Edition-64 vsim 2023.3")
        # unrelated stderr text without a product name is not a banner
        self.assertEqual(self.questa("lattice", LATTICE, stderr="Reading pref.tcl"), LATTICE)

    def test_env_cannot_redirect_questa(self) -> None:
        bin_dir = self.tmp / "q"
        fake_tool(bin_dir, "vsim", LATTICE)
        for name in ("VUNIT_MODELSIM_PATH", "VUNIT_SIMULATOR", "PATH", "LD_LIBRARY_PATH"):
            with self.subTest(name=name), self.assertRaisesRegex(lt.ToolSetupError, "not accepted"):
                lt.setup_questa("lattice", {"questa": {"lattice": {"path": str(bin_dir), "env": {name: "/elsewhere"}}}})

    def test_protected_names_in_any_letter_case(self) -> None:
        """Windows treats environment names case-insensitively: Path is PATH."""
        bin_dir = self.tmp / "q"
        fake_tool(bin_dir, "vsim", LATTICE)
        for name in ("Path", "path", "vunit_modelsim_path", "Vunit_Simulator", "vunit_ghdl_path", "ld_library_path", "Ld_Preload", "lm_local_tools"):
            with self.subTest(name=name), self.assertRaisesRegex(lt.ToolSetupError, "not accepted"):
                lt.setup_questa("lattice", {"questa": {"lattice": {"path": str(bin_dir), "env": {name: "/elsewhere"}}}})
        for name in ("PATHEXT_EXTRA", "LM_LICENSE_FILE", "salt_license_server", "MY_VUNIT"):
            with self.subTest(name=name):
                self.assertFalse(lt.protected_env(name))

    def test_vendor_banners_accepted(self) -> None:
        self.assertEqual(self.questa("lattice", LATTICE), LATTICE)
        self.assertEqual(os.environ["VUNIT_SIMULATOR"], "modelsim")
        self.assertEqual(self.questa("microchip", MICROCHIP), MICROCHIP)

    def test_commercial_questa_rejected(self) -> None:
        for edition in ("lattice", "microchip"):
            with self.assertRaisesRegex(lt.ToolSetupError, "not the Questa"):
                self.questa(edition, COMMERCIAL)

    def test_wrong_vendor_edition_rejected(self) -> None:
        with self.assertRaisesRegex(lt.ToolSetupError, "not the Questa lattice"):
            self.questa("lattice", MICROCHIP)
        with self.assertRaisesRegex(lt.ToolSetupError, "not the Questa microchip"):
            self.questa("microchip", LATTICE)

    def test_modelsim_microchip_rejected(self) -> None:
        with self.assertRaisesRegex(lt.ToolSetupError, "not the Questa microchip"):
            self.questa("microchip", "ModelSim Microchip Edition 2025.3")
        with self.assertRaisesRegex(lt.ToolSetupError, "not the Questa microchip"):
            self.questa("microchip", MICROCHIP.replace("QuestaSim Pro", "ModelSim"))

    def test_failed_probe_rejected(self) -> None:
        with self.assertRaisesRegex(lt.ToolSetupError, "exit status 1"):
            self.questa("microchip", "failed to load Microchip Edition", status=1)
        with self.assertRaisesRegex(lt.ToolSetupError, "exit status 3"):
            self.questa("lattice", LATTICE, status=3)

    def test_empty_malformed_ambiguous_rejected(self) -> None:
        with self.assertRaisesRegex(lt.ToolSetupError, "reports 'nothing'"):
            self.questa("lattice", "")
        for bad in (
            "Questa Lattice OEM Edition",
            f" {LATTICE}",
            f"{LATTICE} extra",
            "prefix " + MICROCHIP,
            MICROCHIP.replace("vsim 2025.3", "vsim x"),
        ):
            with self.assertRaises(lt.ToolSetupError, msg=bad):
                self.questa("microchip" if "Microchip" in bad else "lattice", bad)
        with self.assertRaisesRegex(lt.ToolSetupError, "ambiguous"):
            self.questa("lattice", f"{LATTICE}\n{MICROCHIP}")

    def test_questa_path_must_be_absolute(self) -> None:
        for path in (".", "bin", "", "./questa/bin"):
            with self.assertRaisesRegex(lt.ToolSetupError, "absolute|non-empty"):
                lt.setup_questa("lattice", {"questa": {"lattice": {"path": path}}})
        with self.assertRaisesRegex(lt.ToolSetupError, "no \\[questa.lattice\\]"):
            lt.setup_questa("lattice", {})

    # ---- GHDL -------------------------------------------------------------------

    def ghdl_config(self, output: str = GHDL_OK, status: int = 0, **extra: object) -> dict:
        prefix = self.tmp / f"ghdl_{abs(hash((output, status)))}"
        fake_tool(prefix / "bin", "ghdl", output, status)
        table = {"prefix": str(prefix), "version": "6.0.0", "backend": "llvm"}
        table.update(extra)
        return {"ghdl": table}

    def test_ghdl_config_required(self) -> None:
        os.environ[lt.CONFIG_ENV] = str(self.tmp / "missing.toml")
        with self.assertRaisesRegex(lt.ToolSetupError, "not found"):
            lt.setup_ghdl()
        with self.assertRaisesRegex(lt.ToolSetupError, "no \\[ghdl\\] table"):
            lt.setup_ghdl(config={})
        with self.assertRaisesRegex(lt.ToolSetupError, "needs version, backend"):
            lt.setup_ghdl(config={"ghdl": {"prefix": str(self.tmp)}})

    def test_ghdl_relative_prefix_rejected(self) -> None:
        for prefix in (".", "ghdl", "../ghdl"):
            with self.assertRaisesRegex(lt.ToolSetupError, "absolute"):
                lt.setup_ghdl(config={"ghdl": {"prefix": prefix, "version": "6.0.0", "backend": "llvm"}})

    def test_ghdl_version_and_backend_checked(self) -> None:
        config = self.ghdl_config()
        ghdl = lt.setup_ghdl(config=config)
        self.assertEqual(Path(ghdl), Path(config["ghdl"]["prefix"]) / "bin" / "ghdl")
        self.assertEqual(os.environ["VUNIT_GHDL_PATH"], str(Path(ghdl).parent))
        with self.assertRaisesRegex(lt.ToolSetupError, "expects GHDL 6.0.0"):
            lt.setup_ghdl(config=self.ghdl_config(GHDL_OK.replace("6.0.0", "5.1.1")))
        with self.assertRaisesRegex(lt.ToolSetupError, "expects GHDL 6.0.0"):
            lt.setup_ghdl(config=self.ghdl_config(GHDL_OK.replace("GHDL 6.0.0", "GHDL 6.0.0.1")))
        with self.assertRaisesRegex(lt.ToolSetupError, "llvm backend"):
            lt.setup_ghdl(config=self.ghdl_config(GHDL_OK.replace(" llvm 18.1.3", " mcode")))
        # "llvm" elsewhere in the banner is not the code generator
        mcode = "GHDL 6.0.0 (llvm-build) [Dunoon edition]\n Compiled with GNAT Version: 13.3.0\n mcode code generator"
        with self.assertRaisesRegex(lt.ToolSetupError, "code generator\\(s\\): mcode"):
            lt.setup_ghdl(config=self.ghdl_config(mcode))
        with self.assertRaisesRegex(lt.ToolSetupError, "exit status 2"):
            lt.setup_ghdl(config=self.ghdl_config(GHDL_OK, status=2))

    def test_ghdl_override_keeps_library_setup(self) -> None:
        lib = self.tmp / "lib-gnat"
        lib.mkdir()
        config = self.ghdl_config(lib_dirs=[str(lib)], env={"LM_TEST_VAR": "x"})
        override = fake_tool(self.tmp / "other" / "bin", "ghdl", GHDL_OK)
        os.environ.pop(lt.LIBRARY_PATH_VAR, None)
        self.assertEqual(lt.setup_ghdl(str(override), config=config), str(override))
        self.assertEqual(os.environ[lt.LIBRARY_PATH_VAR].split(os.pathsep)[0], str(lib))
        self.assertEqual(os.environ["LM_TEST_VAR"], "x")
        with self.assertRaisesRegex(lt.ToolSetupError, "absolute"):
            lt.setup_ghdl("ghdl", config=config)
        with self.assertRaisesRegex(lt.ToolSetupError, "expects GHDL"):
            lt.setup_ghdl(str(fake_tool(self.tmp / "old" / "bin", "ghdl", "GHDL 4.1.0")), config=config)

    def test_env_cannot_redirect_ghdl(self) -> None:
        other = fake_tool(self.tmp / "ghdl-4.1.0" / "bin", "ghdl", GHDL_OK.replace("6.0.0", "4.1.0"))
        for name, value in (("VUNIT_GHDL_PATH", str(other.parent)), ("PATH", str(other.parent)), ("LD_LIBRARY_PATH", "/x")):
            with self.subTest(name=name), self.assertRaisesRegex(lt.ToolSetupError, "not accepted"):
                lt.setup_ghdl(config=self.ghdl_config(env={name: value}))
        # the validated directory wins over a preset VUNIT_GHDL_PATH
        os.environ["VUNIT_GHDL_PATH"] = str(other.parent)
        ghdl = lt.setup_ghdl(config=self.ghdl_config())
        self.assertEqual(os.environ["VUNIT_GHDL_PATH"], str(Path(ghdl).parent))
        self.assertEqual(os.environ["PATH"].split(os.pathsep)[0], str(Path(ghdl).parent))

    def test_ghdl_library_dirs_applied_before_probe(self) -> None:
        lib = self.tmp / "lib-probe"
        lib.mkdir()
        script = f'case ":$LD_LIBRARY_PATH:" in *":{lib}:"*) printf "%s\\n" "{GHDL_OK}";; *) exit 9;; esac'
        prefix = self.tmp / "probe"
        (prefix / "bin").mkdir(parents=True)
        tool = prefix / "bin" / "ghdl"
        tool.write_text(f"#!/bin/sh\n{script}\n")
        tool.chmod(0o755)
        os.environ.pop("LD_LIBRARY_PATH", None)
        lt.setup_ghdl(config={"ghdl": {"prefix": str(prefix), "version": "6.0.0", "backend": "llvm", "lib_dirs": [str(lib)]}})

    # ---- simulator selection ------------------------------------------------------

    def test_simulator_selection(self) -> None:
        self.assertEqual(lt.check_simulator_selection(None), "ghdl")
        self.assertEqual(lt.check_simulator_selection("lattice"), "modelsim")
        os.environ["VUNIT_SIMULATOR"] = "ghdl"
        self.assertEqual(lt.check_simulator_selection(None), "ghdl")
        with self.assertRaisesRegex(lt.ToolSetupError, "conflicts"):
            lt.check_simulator_selection("microchip")
        os.environ["VUNIT_SIMULATOR"] = "modelsim"
        with self.assertRaisesRegex(lt.ToolSetupError, "--questa"):
            lt.check_simulator_selection(None)
        self.assertEqual(lt.check_simulator_selection("lattice"), "modelsim")
        for other in ("nvc", "icarus", "activehdl", "rivierapro", ""):
            os.environ["VUNIT_SIMULATOR"] = other
            with self.assertRaisesRegex(lt.ToolSetupError, "not accepted"):
                lt.check_simulator_selection(None)

    def test_expand_undefined_variable(self) -> None:
        with self.assertRaisesRegex(lt.ToolSetupError, "undefined variable"):
            lt.expand("$LM_SURELY_UNDEFINED_VAR/bin")
        self.assertEqual(lt.expand("${A}/x", {"A": "/a"}), "/a/x")


RUN_PY = Path(__file__).resolve().parents[2] / "sim" / "scripts" / "run.py"


@unittest.skipIf(os.name == "nt", "fake tools are POSIX shell scripts")
@unittest.skipUnless(importlib.util.find_spec("vunit"), "VUnit is not installed")
class RunPyRedirectionTest(unittest.TestCase):
    """sim/scripts/run.py with a fake validated GHDL and a fake second GHDL."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="lm_runpy_test_")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.good = fake_tool(self.tmp / "ghdl-6.0.0" / "bin", "ghdl", GHDL_OK)
        self.other = fake_tool(self.tmp / "ghdl-4.1.0" / "bin", "ghdl", GHDL_OK.replace("6.0.0", "4.1.0").replace("llvm 18.1.3", "mcode"))

    def run_py(self, env_table: str, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        config = self.tmp / "local_tools.toml"
        config.write_text(f'[ghdl]\nprefix = "{self.good.parent.parent}"\nversion = "6.0.0"\nbackend = "llvm"\n{env_table}')
        env = {key: value for key, value in os.environ.items() if not key.startswith("VUNIT_")}
        env.update({lt.CONFIG_ENV: str(config), **(extra_env or {})})
        return subprocess.run(
            [sys.executable, str(RUN_PY), "--list", "--output-path", str(self.tmp / "vunit_out")],
            capture_output=True, text=True, env=env, timeout=300, check=False,
        )

    def test_env_redirection_to_another_ghdl_rejected(self) -> None:
        result = self.run_py(f'env = {{ VUNIT_GHDL_PATH = "{self.other.parent}" }}\n')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("VUNIT_GHDL_PATH is not accepted", result.stdout + result.stderr)
        self.assertNotIn("Listed", result.stdout)

    def test_env_path_redirection_rejected(self) -> None:
        result = self.run_py(f'env = {{ PATH = "{self.other.parent}:/usr/bin:/bin" }}\n')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PATH is not accepted", result.stdout + result.stderr)

    def test_preset_redirection_overridden(self) -> None:
        # a VUNIT_GHDL_PATH preset in the runner environment is replaced by
        # the validated directory: the run lists the tests with the fake 6.0.0
        result = self.run_py("", {"VUNIT_GHDL_PATH": str(self.other.parent), "PATH": f"{self.other.parent}:/usr/bin:/bin"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("GHDL: GHDL 6.0.0", result.stdout)
        self.assertNotIn("4.1.0", result.stdout)


if __name__ == "__main__":
    unittest.main()
