# SPDX-License-Identifier: Apache-2.0

"""Tests of the vendor synthesis runner logic (tools/synth/run_vendor_synth.py).

No vendor tool is needed: the tests feed the evaluator with check lines and
reports like those the tools produce. Run with:
python -m unittest discover -s tools/tests
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "synth"))

import run_vendor_synth as rv  # noqa: E402


CASES = {case.name: case for case in rv.load_cases(rv.load_toml(rv.DEFAULT_CASES))}


def target(tool: str, **options: object) -> rv.Target:
    return rv.Target(name=f"test-{tool}", tool=tool, executable=tool, enabled=True, options=dict(options))


DIAMOND_SYNPLIFY = target("diamond", synthesis="synplify")
DIAMOND_LSE = target("diamond", synthesis="lse")
QUARTUS = target("quartus")
VIVADO = target("vivado")


def parse(lines: list[str]) -> list[tuple[str, str, str]]:
    checks = []
    for line in lines:
        _, status, name, *rest = line.split(" ", 3)
        checks.append((status, name, rest[0] if rest else ""))
    return checks


def judge(case_name: str, tgt: rv.Target, lines: list[str], ignore_expected: bool = False) -> tuple[str, str]:
    case = CASES[case_name]
    status, message, _ = rv.judge_checks(case, rv.target_keys(tgt), rv.expected_check_names(case, tgt.tool), parse(lines), ignore_expected)
    return status, message


def check_lines(case_name: str, tool: str, overrides: dict[str, str]) -> list[str]:
    """Every expected check of a case as PASS, except the given name -> 'FAIL detail' overrides."""
    lines = []
    for name in rv.expected_check_names(CASES[case_name], tool):
        status, _, detail = overrides.get(name, "PASS ok").partition(" ")
        lines.append(f"LM_CHECK {status} {name} {detail}")
    return lines


class ReviewFalsePassTest(unittest.TestCase):
    """The four synthetic reports of the closure review that used to pass."""

    def test_ccd_resync_2ff_extra_failures(self) -> None:
        lines = check_lines(
            "ccd_resync_2ff",
            "diamond",
            {
                "chain:din_meta:count": "FAIL expected=2 found=3",
                "chain:din_meta:cell_type": "FAIL not_slice_ff=ccd_din_i_MGIOL/inst_dut_s_din_metaio[0](IFS1P3DX,io_logic)",
                "no_shift_register": "FAIL used=SLICEs as RAM=1",
            },
        )
        status, message = judge("ccd_resync_2ff", DIAMOND_SYNPLIFY, lines)
        self.assertEqual(status, "failed")
        self.assertIn("unexpected failing checks: chain:din_meta:count", message)
        self.assertIn("no_shift_register", message)

    def test_neg_cdc_fixture_clock_groups_without_overrides(self) -> None:
        # Quartus reports no exceptions and zero overrides
        lines = check_lines(
            "neg_cdc_fixture_clock_groups",
            "quartus",
            {
                "constraints:listed": "FAIL expected=4 listed=0",
                "constraints:valid": "FAIL invalid=",
                "constraints:not_overridden": "FAIL overridden=0",
                "constraints:max_skew_reported": "FAIL rows=0",
            },
        )
        status, message = judge("neg_cdc_fixture_clock_groups", QUARTUS, lines)
        self.assertEqual(status, "failed")
        self.assertIn("unexpected failing checks", message)
        # also without the collateral failures: overridden=0 is no evidence
        lines = check_lines("neg_cdc_fixture_clock_groups", "quartus", {"constraints:not_overridden": "FAIL overridden=0"})
        status, message = judge("neg_cdc_fixture_clock_groups", QUARTUS, lines)
        self.assertEqual(status, "failed")
        self.assertIn("lack the evidence", message)

    def test_neg_cdc_fixture_lpf_overlap_preference_absent(self) -> None:
        lines = check_lines(
            "neg_cdc_fixture_lpf_overlap",
            "diamond",
            {
                "constraint:lm_synth_cdc_fixture:1:applied": "FAIL preference not in the TRACE report",
                "constraint:lm_synth_cdc_fixture:1:scored": "FAIL items_scored=none",
            },
        )
        for tgt in (DIAMOND_SYNPLIFY, DIAMOND_LSE):
            status, message = judge("neg_cdc_fixture_lpf_overlap", tgt, lines)
            self.assertEqual(status, "failed")
        lines = check_lines("neg_cdc_fixture_lpf_overlap", "diamond", {"constraint:lm_synth_cdc_fixture:1:scored": "FAIL items_scored=none"})
        status, message = judge("neg_cdc_fixture_lpf_overlap", DIAMOND_LSE, lines)
        self.assertEqual(status, "failed")
        self.assertIn("lack the evidence", message)

    def test_diamond_rst_related_block_cell_recovery_failures(self) -> None:
        lines = check_lines(
            "diamond_rst_related_block_cell",
            "diamond",
            {
                "timing:timed:rst_stages": "FAIL timed_paths=0",
                "timing:timed:pad_rst_stages": "FAIL timed_paths=0",
                "timing:timed:rst_recovery": "FAIL timed_paths=0",
                "timing:timed:pad_rst_recovery": "FAIL timed_paths=0",
            },
        )
        status, message = judge("diamond_rst_related_block_cell", DIAMOND_SYNPLIFY, lines)
        self.assertEqual(status, "failed")
        self.assertIn("unexpected failing checks: timing:timed:rst_recovery", message)


class EvaluationTest(unittest.TestCase):
    def test_real_outcomes_pass(self) -> None:
        """Details as the reference campaign reported them pass with the expectations."""
        cases = [
            ("ccd_resync_2ff", DIAMOND_SYNPLIFY, {
                "chain:din_meta:cell_type": "FAIL not_slice_ff=ccd_din_o_MGIOL/inst_dut_s_din_metaio[1](FD1P3DX,io_logic),"
                "ccd_din_i_MGIOL/inst_dut_s_din_metaio[0](IFS1P3DX,io_logic)",
            }),
            ("neg_cdc_fixture_clock_groups", QUARTUS, {
                "constraints:not_overridden": "FAIL overridden=4 first=Fully overridden: set_max_delay [get_registers {*_lmcdc_s1*}]",
                "constraints:max_skew_reported": "FAIL rows=0",
            }),
            ("neg_cdc_fixture_clock_groups", VIVADO, {
                "constraints:not_ignored": "FAIL ignored=4 [get_cells] * Totally overridden path by clock groups",
                "constraints:not_overridden": "FAIL timing_24=2",
            }),
            ("neg_cdc_fixture_lpf_overlap", DIAMOND_LSE, {"constraint:lm_synth_cdc_fixture:1:scored": "FAIL items_scored=0,1"}),
            ("diamond_rst_related_block_cell", DIAMOND_LSE, {
                "timing:timed:rst_stages": "FAIL timed_paths=0",
                "timing:timed:pad_rst_stages": "FAIL timed_paths=0",
            }),
            ("diamond_rst_related", DIAMOND_LSE, {
                "timing:untimed:clk_a_to_rst": "FAIL timed_paths=1 first=inst_dut/s_a_q_28->inst_dut/s_r_lmcdc_rst_i1",
            }),
        ]
        for name, tgt, overrides in cases:
            with self.subTest(case=name, tool=rv.target_flavor(tgt)):
                status, message = judge(name, tgt, check_lines(name, tgt.tool, overrides))
                self.assertEqual(status, "passed", message)

    def test_expected_failure_must_fail(self) -> None:
        status, message = judge("neg_cdc_fixture_lpf_overlap", DIAMOND_LSE, check_lines("neg_cdc_fixture_lpf_overlap", "diamond", {}))
        self.assertEqual(status, "failed")
        self.assertIn("expected failing checks passed", message)

    def test_lm_error_and_missing_checks_fail(self) -> None:
        lines = check_lines("ccd_resync_2ff", "diamond", {"chain:din_meta:count": "FAIL LM_ERROR: ldbanno netlist is empty: x"})
        self.assertEqual(judge("ccd_resync_2ff", DIAMOND_SYNPLIFY, lines)[0], "failed")
        lines = check_lines("ccd_resync_2ff", "diamond", {})[1:]
        status, message = judge("ccd_resync_2ff", DIAMOND_SYNPLIFY, lines)
        self.assertEqual(status, "failed")
        self.assertIn("incomplete", message)

    def test_ignore_expected_reports_every_failure(self) -> None:
        lines = check_lines("neg_cdc_fixture_lpf_overlap", "diamond", {"constraint:lm_synth_cdc_fixture:1:scored": "FAIL items_scored=0,1"})
        self.assertEqual(judge("neg_cdc_fixture_lpf_overlap", DIAMOND_LSE, lines, ignore_expected=True)[0], "failed")

    def test_expectations_are_validated(self) -> None:
        with self.assertRaisesRegex(ValueError, "regex of its expected detail"):
            rv.validate_expectations("x", {"expect_failed_checks": {"vivado": ["registers"]}})
        with self.assertRaisesRegex(ValueError, "unknown tool key"):
            rv.validate_expectations("x", {"expect_failed_checks": {"modelsim": {"registers": "x"}}})
        with self.assertRaisesRegex(ValueError, "invalid regex"):
            rv.validate_expectations("x", {"expect_failed_checks": {"vivado": {"registers": "("}}})
        with self.assertRaisesRegex(ValueError, "list of check names"):
            rv.validate_expectations("x", {"allow_failed_checks": {"vivado": "registers"}})

    def test_unknown_check_name_in_expectation(self) -> None:
        case = rv.SynthCase(
            name="t", entity="e", category="c", generics={}, ports=[], tags=[], description="",
            options={"registers": 1, "allow_failed_checks": {"vivado": ["regsiters"]}},
        )
        status, message, _ = rv.judge_checks(case, ["vivado"], ["registers"], [("PASS", "registers", "expected=1 found=1")], False)
        self.assertEqual(status, "failed")
        self.assertIn("does not report: regsiters", message)

    def test_every_case_has_checks_on_its_tools(self) -> None:
        for case in CASES.values():
            for tool in rv.TOOL_KINDS:
                if case.options.get("tools") and not ({tool, f"{tool}_synplify", f"{tool}_lse"} & set(case.options["tools"])):
                    continue
                if case.has_checks:
                    with self.subTest(case=case.name, tool=tool):
                        self.assertTrue(rv.expected_check_names(case, tool))


class ExpectedErrorTest(unittest.TestCase):
    def result(self, *details: str, status: str = "failed", message: str = "") -> dict:
        checks = [{"status": "FAIL", "name": f"c{i}", "detail": detail} for i, detail in enumerate(details)]
        return {"status": status, "message": message or "; ".join(sorted(set(details))), "checks": checks}

    def test_only_the_expected_error(self) -> None:
        case = CASES["neg_report_trace_truncated"]
        ok = self.result("LM_ERROR: TRACE report is truncated: trace.twr: no 'Timing summary (Setup):'")
        self.assertEqual(rv.apply_expected_error(case, ok, False)["status"], "passed")
        mixed = self.result(
            "LM_ERROR: TRACE report is truncated: trace.twr: no 'Timing summary (Setup):'",
            "LM_ERROR: Diamond map report is truncated: x.mrp: no design summary",
        )
        self.assertEqual(rv.apply_expected_error(case, mixed, False)["status"], "failed")

    def test_invalid_original_report_fails(self) -> None:
        case = CASES["neg_report_trace_truncated"]
        result = {"status": "failed", "message": "test_corrupt: the original report is not complete: LM_ERROR: TRACE report is missing", "checks": []}
        self.assertEqual(rv.apply_expected_error(case, result, False)["status"], "failed")

    def test_corrupt_requires_complete_original(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            case_dir = Path(tmp)
            for name in ("neg_report_smarttime_missing", "neg_report_diamond_netlist_empty", "neg_report_trace_truncated"):
                with self.subTest(case=name):
                    self.assertIn("not complete", rv.corrupt_report(CASES[name], case_dir))
            report = case_dir / "reports" / "lm_smarttime_checks.txt"
            report.parent.mkdir()
            report.write_text("LM_CHECK PASS constraints:listed expected=4 listed=4\n")
            self.assertEqual(rv.corrupt_report(CASES["neg_report_smarttime_missing"], case_dir), "")
            self.assertFalse(report.exists())


METHODOLOGY = textwrap.dedent(
    """\
    Report Methodology

    Table of Contents
    -----------------
    1. REPORT SUMMARY
    2. REPORT DETAILS

    1. REPORT SUMMARY
    -----------------
                Netlist: lm_synth_top
                Checks: TIMING-24
                 Max violations: <unlimited>
                 Violations found: {count}
    +-----------+----------+------------------------------------+------------+
    | Rule      | Severity | Description                        | Violations |
    +-----------+----------+------------------------------------+------------+
    {rows}+-----------+----------+------------------------------------+------------+

    2. REPORT DETAILS
    -----------------
    {details}
    """
)


def methodology(count: int, indent: str = "") -> str:
    rows = f"| TIMING-24 | Warning  | Overridden Max delay datapath only | {count}          |\n" if count else ""
    details = "".join(f"{indent}TIMING-24#{k} Warning\nOverridden Max delay datapath only\n\n" for k in range(1, count + 1))
    return METHODOLOGY.format(count=count, rows=rows, details=details)


class MethodologyTest(unittest.TestCase):
    def test_counts(self) -> None:
        self.assertEqual(rv.methodology_timing24(methodology(0)), (0, ""))
        self.assertEqual(rv.methodology_timing24(methodology(2)), (2, ""))
        self.assertEqual(rv.methodology_timing24(methodology(1, indent="   ")), (1, ""))

    def test_title_only_rejected(self) -> None:
        count, error = rv.methodology_timing24("Report Methodology\n")
        self.assertIsNone(count)
        self.assertIn("no '1. REPORT SUMMARY'", error)

    def test_truncated_and_malformed_rejected(self) -> None:
        full = methodology(2)
        for cut in (len(full) // 3, full.index("2. REPORT DETAILS", full.index("Violations found")), full.index("TIMING-24#2")):
            with self.subTest(cut=cut):
                self.assertIsNone(rv.methodology_timing24(full[:cut])[0])
        self.assertIsNone(rv.methodology_timing24(full.replace("Violations found: 2", "Violations found: 1"))[0])
        self.assertIsNone(rv.methodology_timing24(full.replace("Checks: TIMING-24", "Checks: TIMING-6"))[0])
        self.assertIsNone(rv.methodology_timing24(methodology(0).replace("Violations found: 0", "Violations found: x"))[0])
        self.assertIsNone(rv.methodology_timing24("")[0])


NETLIST = textwrap.dedent(
    """\
    module lm_synth_top ( clk_i, d_i, q_o );
      inst_dut_SLICE_1 \\inst_dut/SLICE_1 ( .M0(a), .CLK(c), .Q0(b) );
      inst_dut_SLICE_1 \\inst_dut/SLICE_2 ( .M0(a), .CLK(c), .Q0(b) );
      q_o_MGIOL q_o_MGIOL( .TXDATA0(b), .CLK(c) );
      VHI VHI_INST( .Z(v) );
    endmodule

    module inst_dut_SLICE_1 ( input M0, CLK, output Q0 );
      vcc DRIVEVCC( .PWR1(v) );
      svmuxregsre \\inst_dut/s_x_lmcdc_s1 ( .D0(M0), .CK(CLK), .Q(Q0) );
    endmodule

    module svmuxregsre ( input D0, CK, output Q );
      gnd DRIVEGND( .PWR0(g) );
      FL1P3DX INST01( .D0(D0), .CK(CK), .Q(Q) );
    endmodule

    module q_o_MGIOL ( input TXDATA0, CLK );
      mfflsre \\inst_dut_s_x_lmcdc_snio ( .D0(TXDATA0), .CK(CLK), .Q(o) );
    endmodule

    module mfflsre ( input D0, CK, output Q );
      FD1P3DX INST01( .D(D0), .CK(CK), .Q(Q) );
    endmodule

    module unused_SLICE ( input M0, CLK, output Q0 );
      svmuxregsre \\inst_dut/s_x_lmcdc_s1 ( .D0(M0), .CK(CLK), .Q(Q0) );
    endmodule
    """
)


class DiamondNetlistTest(unittest.TestCase):
    def test_traversal_from_top(self) -> None:
        regs = rv.diamond_registers(NETLIST, "lm_synth_top")
        names = sorted((reg.name, reg.primitive, reg.in_io_logic) for reg in regs)
        self.assertEqual(
            names,
            [
                ("inst_dut/SLICE_1/inst_dut/s_x_lmcdc_s1", "FL1P3DX", False),
                ("inst_dut/SLICE_2/inst_dut/s_x_lmcdc_s1", "FL1P3DX", False),
                ("q_o_MGIOL/inst_dut_s_x_lmcdc_snio", "FD1P3DX", True),
            ],
        )

    def test_unknown_top(self) -> None:
        self.assertEqual(rv.diamond_registers(NETLIST, "other_top"), [])

    def test_recursion_rejected(self) -> None:
        text = "module a ( x );\n  b u1 ( .x(x) );\nendmodule\nmodule b ( x );\n  a u2 ( .x(x) );\nendmodule\n"
        with self.assertRaisesRegex(ValueError, "recursive"):
            rv.diamond_registers(text, "a")


class EnvironmentTest(unittest.TestCase):
    def test_expansion_uses_target_environment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "setup.sh"
            script.write_text('export LM_VENDOR_BIN=/opt/vendor/bin\nexport PATH="$LM_VENDOR_BIN:/usr/bin:/bin"\n')
            os.environ["LM_TEST_LEAK"] = "/runner/value"
            try:
                tgt = target(
                    "diamond",
                    env_unset=["LM_TEST_LEAK"],
                    env_script=str(script),
                    env={"LM_A": "$LM_VENDOR_BIN/a", "LM_B": "${LM_A}/b", "PATH": "/extra:$PATH"},
                )
                env = rv.target_environment(tgt)
                self.assertEqual(env["LM_A"], "/opt/vendor/bin/a")
                self.assertEqual(env["LM_B"], "/opt/vendor/bin/a/b")
                self.assertEqual(env["PATH"], "/extra:/opt/vendor/bin:/usr/bin:/bin")
                leak = target("diamond", env_unset=["LM_TEST_LEAK"], env={"LM_C": "$LM_TEST_LEAK"})
                with self.assertRaisesRegex(ValueError, "undefined variable \\$LM_TEST_LEAK"):
                    rv.target_environment(leak)
            finally:
                os.environ.pop("LM_TEST_LEAK", None)


class OutputDirectoryTest(unittest.TestCase):
    def test_repository_locations(self) -> None:
        self.assertEqual(rv.output_location_error(rv.REPO_ROOT / "vendor_synth_out" / "x"), "")
        self.assertIn("not ignored", rv.output_location_error(rv.REPO_ROOT / "docs" / "results"))
        self.assertIn("not ignored", rv.output_location_error(rv.REPO_ROOT))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(rv.output_location_error(Path(tmp)), "")

    def test_unique_campaign_directories(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dirs = {rv.campaign_directory(Path(tmp)) for _ in range(20)}
            self.assertEqual(len(dirs), 20)
            with self.assertRaises(SystemExit):
                rv.campaign_directory(rv.REPO_ROOT / "docs" / "results")


RUNNER_CHILD = textwrap.dedent(
    """\
    import sys
    from pathlib import Path
    sys.path.insert(0, {synth!r})
    import run_vendor_synth as rv
    rv.install_signal_handlers()
    lock_dir, pid_file = Path(sys.argv[1]), sys.argv[2]
    try:
        with rv.HostLock("test", lock_dir) as lock:
            print("locked", flush=True)
            rv.run_vendor_command(
                ["sh", "-c", 'sleep 60 & echo $! > "$0"; wait', pid_file],
                Path("."), None, None, dict(__import__("os").environ), (lock.fileno(),),
            )
    except rv.Terminated:
        print("terminated", flush=True)
        sys.exit(3)
    """
)


@unittest.skipIf(os.name == "nt", "process groups and flock are POSIX")
class LockAndTerminationTest(unittest.TestCase):
    def start_runner(self, tmp: Path) -> tuple[subprocess.Popen, Path]:
        pid_file = tmp / "vendor.pid"
        code = RUNNER_CHILD.format(synth=str(Path(rv.__file__).parent))
        proc = subprocess.Popen([sys.executable, "-c", code, str(tmp), str(pid_file)], stdout=subprocess.PIPE, text=True)
        self.addCleanup(proc.stdout.close)
        self.assertEqual(proc.stdout.readline().strip(), "locked")
        deadline = time.monotonic() + 10
        while not (pid_file.exists() and pid_file.read_text().strip()) and time.monotonic() < deadline:
            time.sleep(0.05)
        return proc, pid_file

    @staticmethod
    def lock_free(tmp: Path) -> bool:
        import fcntl

        with (tmp / "lm_vendor_synth_test.lock").open("a+") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return False
            fcntl.flock(handle, fcntl.LOCK_UN)
            return True

    @staticmethod
    def alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        # a zombie is not running: look at its state
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().split()[2] != "Z"

    def test_sigterm_stops_vendor_group_before_release(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            proc, pid_file = self.start_runner(tmp)
            vendor = int(pid_file.read_text())
            self.assertFalse(self.lock_free(tmp))
            proc.send_signal(signal.SIGTERM)
            self.assertEqual(proc.wait(timeout=30), 3)
            self.assertFalse(self.alive(vendor))
            self.assertTrue(self.lock_free(tmp))

    def test_lock_held_by_vendor_after_runner_is_killed(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            proc, pid_file = self.start_runner(tmp)
            vendor = int(pid_file.read_text())
            proc.kill()
            proc.wait(timeout=10)
            try:
                self.assertTrue(self.alive(vendor))
                self.assertFalse(self.lock_free(tmp))
            finally:
                os.killpg(os.getpgid(vendor), signal.SIGKILL)
            deadline = time.monotonic() + 10
            while not self.lock_free(tmp) and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(self.lock_free(tmp))


if __name__ == "__main__":
    unittest.main()
