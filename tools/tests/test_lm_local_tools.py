# SPDX-License-Identifier: Apache-2.0

"""Tests of the explicit simulator selection (tools/lm_local_tools.py).

Fake vsim and ghdl executables (shell scripts) stand in for the tools, so
the tests need no simulator. Run with: python -m unittest discover -s tools/tests
"""

from __future__ import annotations

import os
import stat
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


def fake_tool(directory: Path, name: str, output: str, status: int = 0) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    body = output.replace("'", "'\\''")
    path.write_text(f"#!/bin/sh\nprintf '%s\\n' '{body}'\nexit {status}\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@unittest.skipIf(os.name == "nt", "fake tools are POSIX shell scripts")
class SelectionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="lm_tools_test_"))
        self.env = mock.patch.dict(os.environ, {"PATH": os.environ.get("PATH", "")}, clear=False)
        self.env.start()
        for name in ("VUNIT_SIMULATOR", "VUNIT_MODELSIM_PATH", "VUNIT_GHDL_PATH", lt.CONFIG_ENV):
            os.environ.pop(name, None)

    def tearDown(self) -> None:
        self.env.stop()

    # ---- Questa edition check -------------------------------------------------

    def questa(self, edition: str, output: str, status: int = 0) -> str:
        bin_dir = self.tmp / f"{edition}_{abs(hash((output, status)))}"
        fake_tool(bin_dir, "vsim", output, status)
        return lt.setup_questa(edition, {"questa": {edition: {"path": str(bin_dir)}}})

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
        with self.assertRaisesRegex(lt.ToolSetupError, "llvm backend"):
            lt.setup_ghdl(config=self.ghdl_config(GHDL_OK.replace("llvm", "mcode")))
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


if __name__ == "__main__":
    unittest.main()
