# SPDX-License-Identifier: Apache-2.0

"""Tests of the vendor synthesis runner logic (tools/synth/run_vendor_synth.py).

No vendor tool is needed: the tests feed the evaluator with check lines and
reports like those the tools produce. Run with:
python -m unittest discover -s tools/tests
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "synth"))

import run_vendor_synth as rv  # noqa: E402


CASES = {case.name: case for case in rv.load_cases(rv.load_toml(rv.DEFAULT_CASES))}


def target(tool: str, **options: object) -> rv.Target:
    return rv.Target(name=f"test-{tool}", tool=tool, executable=tool, enabled=True, options=dict(options))


DIAMOND_SYNPLIFY = target("diamond", synthesis="synplify")
LIBERO = target("libero")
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
                "chain:din_meta:cell_type": "FAIL " + REAL["ccd_resync_2ff"],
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
                "constraints:listed": "FAIL expected=4 listed=0 rows=",
                "constraints:valid": "FAIL invalid=",
                "constraints:not_overridden": "FAIL overridden=0 rows=",
                "constraints:max_skew_reported": "FAIL report=empty rows=0",
            },
        )
        status, message = judge("neg_cdc_fixture_clock_groups", QUARTUS, lines)
        self.assertEqual(status, "failed")
        self.assertIn("unexpected failing checks", message)
        lines = check_lines(
            "neg_cdc_fixture_clock_groups",
            "quartus",
            {"constraints:not_overridden": "FAIL overridden=0 rows=", "constraints:max_skew_reported": "FAIL report=empty rows=0"},
        )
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


# Failing details as the reference campaign reported them
REAL = {
    "ccd_resync_2ff": "not_slice_ff=ccd_din_o_MGIOL/inst_dut_s_din_metaio[1](FD1P3DX,io_logic),"
    "ccd_din_i_MGIOL/inst_dut_s_din_metaio[0](IFS1P3DX,io_logic)",
    "ccd_resync_4ff": "not_slice_ff=ccd_din_o_MGIOL/inst_dut_s_din_metaio[3](FD1P3DX,io_logic),"
    "ccd_din_i_MGIOL/inst_dut_s_din_metaio[0](IFS1P3DX,io_logic)",
}
REAL_IO = {
    "ccd_resync_2ff": "registers=2 io=ccd_din_o_MGIOL/inst_dut_s_din_metaio[1](FD1P3DX),ccd_din_i_MGIOL/inst_dut_s_din_metaio[0](IFS1P3DX)",
    "ccd_resync_4ff": "registers=4 io=ccd_din_o_MGIOL/inst_dut_s_din_metaio[3](FD1P3DX),ccd_din_i_MGIOL/inst_dut_s_din_metaio[0](IFS1P3DX)",
}
QUARTUS_CG_ROWS = " | ".join(
    f"Fully overridden: {command} [get_registers {{*_lmcdc_src*}}] -> [get_registers {{*_lmcdc_{to}*}}]"
    for to in ("s1", "dst")
    for command in ("set_max_delay", "set_min_delay")
)
REAL_OUTCOMES = [
    ("ccd_resync_2ff", DIAMOND_SYNPLIFY, {"chain:din_meta:cell_type": REAL["ccd_resync_2ff"], rv.NO_IO_REGISTER: REAL_IO["ccd_resync_2ff"]}),
    ("ccd_resync_4ff", DIAMOND_SYNPLIFY, {"chain:din_meta:cell_type": REAL["ccd_resync_4ff"], rv.NO_IO_REGISTER: REAL_IO["ccd_resync_4ff"]}),
    ("neg_cdc_fixture_clock_groups", QUARTUS, {
        "constraints:not_overridden": f"overridden=4 rows={QUARTUS_CG_ROWS}",
        "constraints:max_skew_reported": "report=empty rows=0",
    }),
    ("neg_cdc_fixture_lpf_overlap", DIAMOND_LSE, {"constraint:lm_synth_cdc_fixture:1:scored": "items_scored=setup:0,1 hold:0,1"}),
    ("diamond_rst_related_block_cell", DIAMOND_LSE, {"timing:timed:rst_stages": "timed_paths=0", "timing:timed:pad_rst_stages": "timed_paths=0"}),
    ("diamond_rst_related", DIAMOND_LSE, {"timing:untimed:clk_a_to_rst": "timed_paths=1 first=inst_dut/s_a_q_28->inst_dut/s_r_lmcdc_rst_i1"}),
    ("neg_chain_no_attr", DIAMOND_SYNPLIFY, {
        "chain:din_meta:count": "expected=8 found=7",
        "chain:din_meta:cell_type": "not_slice_ff=ccd_din_i_MGIOL/inst_dut_s_din_metaio[0](IFS1P3DX,io_logic)",
        rv.NO_IO_REGISTER: "registers=7 io=ccd_din_i_MGIOL/inst_dut_s_din_metaio[0](IFS1P3DX)",
    }),
    ("neg_chain_renamed", QUARTUS, {
        "chain:din_meta:count": "expected=2 found=0",
        "chain:din_meta:synchronizer": "identified=0 not_user_specified=",
        "constraint:lm_util_ccd_resync:1:objects": "empty=get_registers {*s_din_meta[0]}",
        "constraints:listed": "expected=1 listed=0 rows=",
        "constraints:valid": "invalid=",
        "constraints:not_overridden": "overridden=0 rows=",
        "constraints:not_ignored": "ignored=set_false_path -to [get_registers {*s_din_meta[0]}]",
        rv.NO_IO_REGISTER: "registers=0 io_registers=0 pins=",
    }),
    ("cdc_reset_fanout_gsr_default", DIAMOND_SYNPLIFY, {
        rv.GSR_CHECK: "gsrs=1 inferred=inst_dut/inst_sync/s_rst_n",
        "timing:timed:recovery": "timed_paths=0",
    }),
    ("neg_lfsr_registers_warning", QUARTUS, {
        "registers": "expected=8 found=16",
        "no_warnings": "warnings=4 allowed=0 ids=10492,10492,10492,10631 first=Warning (10492): VHDL Process Statement warning",
    }),
]


class EvaluationTest(unittest.TestCase):
    def test_real_outcomes_pass(self) -> None:
        for name, tgt, details in REAL_OUTCOMES:
            with self.subTest(case=name, tool=rv.target_flavor(tgt)):
                overrides = {check: f"FAIL {detail}" for check, detail in details.items()}
                status, message = judge(name, tgt, check_lines(name, tgt.tool, overrides))
                self.assertEqual(status, "passed", message)

    def test_unrelated_failure_substituted_for_each_expected_one(self) -> None:
        """Every declared failure, given an unrelated detail, fails the case (no name-only allowance)."""
        for name, tgt, details in REAL_OUTCOMES:
            for check in details:
                with self.subTest(case=name, tool=rv.target_flavor(tgt), check=check):
                    overrides = {other: f"FAIL {detail}" for other, detail in details.items()}
                    overrides[check] = "FAIL expected=8 found=9 unrelated"
                    status, message = judge(name, tgt, check_lines(name, tgt.tool, overrides))
                    self.assertEqual(status, "failed")
                    self.assertIn(check, message)
                    self.assertIn("lack the evidence", message)

    def test_every_declared_expectation_is_exact(self) -> None:
        """For every case and tool of cases.toml: an unrelated detail and an extra failure both fail the case."""
        for case in CASES.values():
            table = case.options.get("expect_failed_checks", {})
            for key in table:
                tgt = {
                    "vivado": VIVADO, "quartus": QUARTUS, "libero": LIBERO,
                    "diamond": DIAMOND_SYNPLIFY, "diamond_synplify": DIAMOND_SYNPLIFY, "diamond_lse": DIAMOND_LSE,
                }[key]
                expected = case.expected_failures(rv.target_keys(tgt))
                for check in expected:
                    with self.subTest(case=case.name, tool=key, check=check):
                        overrides = {name: "FAIL LM_UNRELATED" for name in expected}
                        status, message = judge(case.name, tgt, check_lines(case.name, tgt.tool, overrides))
                        self.assertEqual(status, "failed")
                        self.assertIn(check, message)
                names = rv.expected_check_names(case, tgt.tool)
                undeclared = [name for name in names if name not in expected]
                if undeclared:
                    with self.subTest(case=case.name, tool=key, extra=undeclared[0]):
                        overrides = {name: "FAIL x" for name in expected}
                        overrides[undeclared[0]] = "FAIL expected=1 found=0"
                        status, message = judge(case.name, tgt, check_lines(case.name, tgt.tool, overrides))
                        self.assertEqual(status, "failed")
                        self.assertIn(undeclared[0], message)

    def test_partial_evidence_rejected(self) -> None:
        """A detail that contains the evidence but more besides does not match (whole-detail match)."""
        extra = REAL["ccd_resync_4ff"] + ",ccd_din_o_MGIOL/inst_dut_s_din_metaio[2](FD1P3DX,io_logic)"
        overrides = {"chain:din_meta:cell_type": f"FAIL {extra}", rv.NO_IO_REGISTER: f"FAIL {REAL_IO['ccd_resync_4ff']}"}
        status, message = judge("ccd_resync_4ff", DIAMOND_SYNPLIFY, check_lines("ccd_resync_4ff", "diamond", overrides))
        self.assertEqual(status, "failed")
        self.assertIn("lack the evidence", message)
        partial = f"overridden=4 rows={QUARTUS_CG_ROWS}".replace("Fully overridden: set_min_delay", "Partially overridden: set_min_delay", 1)
        lines = check_lines(
            "neg_cdc_fixture_clock_groups", "quartus",
            {"constraints:not_overridden": f"FAIL {partial}", "constraints:max_skew_reported": "FAIL report=empty rows=0"},
        )
        self.assertEqual(judge("neg_cdc_fixture_clock_groups", QUARTUS, lines)[0], "failed")
        lines = check_lines(
            "neg_lfsr_registers_warning", "quartus",
            {"registers": "FAIL expected=8 found=0", "no_warnings": "FAIL warnings=1 allowed=0 ids=12345 first=lm_synth_neg_lfsr.vhd"},
        )
        status, message = judge("neg_lfsr_registers_warning", QUARTUS, lines)
        self.assertEqual(status, "failed")
        self.assertIn("registers", message)
        self.assertIn("no_warnings", message)

    def test_expected_failure_must_fail(self) -> None:
        status, message = judge("neg_cdc_fixture_lpf_overlap", DIAMOND_LSE, check_lines("neg_cdc_fixture_lpf_overlap", "diamond", {}))
        self.assertEqual(status, "failed")
        self.assertIn("expected failing checks passed", message)

    def test_lm_error_missing_and_duplicate_checks_fail(self) -> None:
        lines = check_lines("ccd_resync_2ff", "diamond", {"chain:din_meta:count": "FAIL LM_ERROR: ldbanno netlist is empty: x"})
        self.assertEqual(judge("ccd_resync_2ff", DIAMOND_SYNPLIFY, lines)[0], "failed")
        lines = check_lines("ccd_resync_2ff", "diamond", {})[1:]
        status, message = judge("ccd_resync_2ff", DIAMOND_SYNPLIFY, lines)
        self.assertEqual(status, "failed")
        self.assertIn("incomplete", message)
        lines = check_lines("lfsr_8", "quartus", {})
        status, message = judge("lfsr_8", QUARTUS, lines + lines[:1])
        self.assertEqual(status, "failed")
        self.assertIn("twice", message)

    def test_ignore_expected_reports_every_failure(self) -> None:
        lines = check_lines("neg_cdc_fixture_lpf_overlap", "diamond", {"constraint:lm_synth_cdc_fixture:1:scored": "FAIL items_scored=setup:0,1 hold:0,1"})
        self.assertEqual(judge("neg_cdc_fixture_lpf_overlap", DIAMOND_LSE, lines, ignore_expected=True)[0], "failed")

    def test_expectations_are_validated(self) -> None:
        with self.assertRaisesRegex(ValueError, "regex of its expected detail"):
            rv.validate_expectations("x", {"expect_failed_checks": {"vivado": ["registers"]}})
        with self.assertRaisesRegex(ValueError, "unknown tool key"):
            rv.validate_expectations("x", {"expect_failed_checks": {"modelsim": {"registers": "x"}}})
        with self.assertRaisesRegex(ValueError, "invalid regex"):
            rv.validate_expectations("x", {"expect_failed_checks": {"vivado": {"registers": "("}}})
        with self.assertRaisesRegex(ValueError, "allow_failed_checks is not supported"):
            rv.validate_expectations("x", {"allow_failed_checks": {"vivado": ["registers"]}})
        with self.assertRaisesRegex(ValueError, "invalidates"):
            rv.validate_expectations("x", {"test_corrupt": {"report": "a.rpt", "mode": "empty"}, "expect_error": "LM_ERROR: x"})
        with self.assertRaisesRegex(ValueError, "expect_error"):
            rv.validate_expectations("x", {"test_corrupt": {"report": "a.rpt", "mode": "empty", "invalidates": ["registers"]}})
        with self.assertRaisesRegex(ValueError, "expect_tool_errors"):
            rv.validate_expectations("x", {"expect_error": "Error: SDC0021"})
        for status in (None, 0, 137, True):
            with self.subTest(status=status), self.assertRaisesRegex(ValueError, "expect_tool_status"):
                options = {"expect_tool_errors": ["Error: x"]}
                if status is not None:
                    options["expect_tool_status"] = status
                rv.validate_expectations("x", options)
        with self.assertRaisesRegex(ValueError, "expect_tool_status needs expect_tool_errors"):
            rv.validate_expectations("x", {"expect_tool_status": 1})

    def test_unknown_check_name_in_expectation(self) -> None:
        case = rv.SynthCase(
            name="t", entity="e", category="c", generics={}, ports=[], tags=[], description="",
            options={"registers": 1, "expect_passed_checks": {"vivado": ["regsiters"]}},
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

    def test_expected_failures_are_explained(self) -> None:
        """Every case with expected failures says why in its description (written to case.json)."""
        for case in CASES.values():
            if case.options.get("expect_failed_checks"):
                with self.subTest(case=case.name):
                    self.assertGreater(len(case.description), 120, case.description)


def corrupt_lines(case_name: str, tool: str, error: str, overrides: dict[str, str] | None = None) -> list[str]:
    """Check lines of a corruption case: the invalidated checks report the error, the others pass."""
    case = CASES[case_name]
    values = {name: f"FAIL {error}: report" for name in case.invalidated_checks}
    values.update(overrides or {})
    return check_lines(case_name, tool, values)


class CorruptionTest(unittest.TestCase):
    """Negative report cases: the five reproductions of the re-review."""

    def test_expected_corruption_passes(self) -> None:
        for name, tgt in (
            ("neg_report_vivado_log_truncated", VIVADO),
            ("neg_report_trace_truncated", DIAMOND_LSE),
            ("neg_report_smarttime_missing", LIBERO),
            ("neg_report_netlist", VIVADO),
        ):
            with self.subTest(case=name):
                status, message = judge(name, tgt, corrupt_lines(name, tgt.tool, CASES[name].expected_error))
                self.assertEqual(status, "passed", message)
                self.assertIn("negative case", message)

    def test_vivado_log_truncated_with_wrong_register_count(self) -> None:
        lines = corrupt_lines("neg_report_vivado_log_truncated", "vivado", "LM_ERROR: Vivado log is truncated", {"registers": "FAIL expected=8 found=0"})
        status, message = judge("neg_report_vivado_log_truncated", VIVADO, lines)
        self.assertEqual(status, "failed")
        self.assertIn("unexpected failing checks: registers", message)

    def test_vivado_log_truncated_with_register_check_missing(self) -> None:
        lines = [line for line in corrupt_lines("neg_report_vivado_log_truncated", "vivado", "LM_ERROR: Vivado log is truncated") if " registers " not in line]
        status, message = judge("neg_report_vivado_log_truncated", VIVADO, lines)
        self.assertEqual(status, "failed")
        self.assertIn("missing: registers", message)

    def test_synplify_log_truncated_with_wrong_register_count(self) -> None:
        lines = corrupt_lines("neg_report_synplify_log_truncated", "diamond", "LM_ERROR: Synplify log is truncated", {"registers": "FAIL expected=8 found=11"})
        status, message = judge("neg_report_synplify_log_truncated", DIAMOND_SYNPLIFY, lines)
        self.assertEqual(status, "failed")
        self.assertIn("registers", message)

    def test_diamond_netlist_empty_with_unscored_maxdelay(self) -> None:
        lines = corrupt_lines(
            "neg_report_diamond_netlist_empty", "diamond", "LM_ERROR: ldbanno netlist is empty",
            {"constraint:lm_synth_cdc_fixture:2:scored": "FAIL items_scored=0"},
        )
        status, message = judge("neg_report_diamond_netlist_empty", DIAMOND_SYNPLIFY, lines)
        self.assertEqual(status, "failed")
        self.assertIn("constraint:lm_synth_cdc_fixture:2:scored", message)

    def test_other_lm_error_or_intact_check_fails(self) -> None:
        name = "neg_report_trace_truncated"
        error = CASES[name].expected_error
        lines = corrupt_lines(name, "diamond", error, {"chain:bit:count": "FAIL LM_ERROR: Diamond map report is truncated: x"})
        status, message = judge(name, DIAMOND_LSE, lines)
        self.assertEqual(status, "failed")
        self.assertIn("unexpected errors besides the corruption", message)
        lines = corrupt_lines(name, "diamond", error, {"constraint:lm_synth_cdc_fixture:2:scored": "PASS items_scored=4"})
        status, message = judge(name, DIAMOND_LSE, lines)
        self.assertEqual(status, "failed")
        self.assertIn("did not invalidate", message)
        lines = corrupt_lines(name, "diamond", "LM_ERROR: TRACE report is missing")
        self.assertEqual(judge(name, DIAMOND_LSE, lines)[0], "failed")

    def test_tool_failure_signal_and_unrelated_errors(self) -> None:
        case = CASES["neg_cdc_fixture_libero_pin_colon"]
        log = textwrap.dedent(
            """\
            Error: SDC0021: /x/lm_synth_top_timing.sdc:4: Invalid max delay constraint: the -from value [get_pins {*_lmcdc_src*:CLK}] is incorrect.
            Error: SDC0023: /x/lm_synth_top_timing.sdc:4: Invalid max delay constraint: the -to value [get_pins {*_lmcdc_s1*:D}] is incorrect.
            Error while executing command check_constraints:
            Error: The command 'run_tool' failed.
            LM_ERROR:
            Error: Failure when executing Tcl script. [ Line 5 ]
            Error: The Execute Script command failed.
            """
        )
        with tempfile.TemporaryDirectory() as tmp:
            case_dir = Path(tmp)
            (case_dir / "libero.log").write_text(log)
            self.assertEqual(rv.judge_tool_failure(case, case_dir, 1)[0], "passed")
            # the stdout copy of Libero has two spaces after "Error:"
            (case_dir / "stdout.log").write_text(log.replace("Error: ", "Error:  "))
            self.assertEqual(rv.judge_tool_failure(case, case_dir, 1)[0], "passed")
            (case_dir / "stdout.log").unlink()
            # simulated SIGSEGV after SDC0021: fails whatever the log says
            status, message = rv.judge_tool_failure(case, case_dir, -signal.SIGSEGV)
            self.assertEqual(status, "failed")
            self.assertIn("SIGSEGV", message)
            self.assertEqual(rv.judge_tool_failure(case, case_dir, 0)[0], "failed")
            (case_dir / "libero.log").write_text(log + "Error: Synthesis failed: license not available.\n")
            status, message = rv.judge_tool_failure(case, case_dir, 1)
            self.assertEqual(status, "failed")
            self.assertIn("unrelated tool errors", message)
            # fatal and crash diagnostics are errors too
            for extra in (
                "FATAL: license manager unavailable",
                "Fatal Error: another error",
                "error: lowercase diagnostic",
                "Segmentation fault (core dumped)",
                "/opt/vendor/bin/libero: line 12: 4242 Killed \"$BIN\" \"$@\"",
                "Killed",
                "INFO: abnormal program termination of the placer",
            ):
                with self.subTest(extra=extra):
                    (case_dir / "libero.log").write_text(log + extra + "\n")
                    status, message = rv.judge_tool_failure(case, case_dir, 1)
                    self.assertEqual(status, "failed")
                    self.assertIn("unrelated tool errors", message)
            # ordinary lines that only mention errors are not error lines
            (case_dir / "libero.log").write_text(log + "2 errors found.\nINFO: Abort flow if errors are found in SDC\n")
            self.assertEqual(rv.judge_tool_failure(case, case_dir, 1)[0], "passed")
            (case_dir / "libero.log").write_text(log)
            # the declared ordinary failure status only; shell-encoded signals fail
            for status_code, text in ((2, "status 2, expected 1"), (137, "SIGKILL"), (139, "SIGSEGV"), (143, "SIGTERM")):
                with self.subTest(status=status_code):
                    status, message = rv.judge_tool_failure(case, case_dir, status_code)
                    self.assertEqual(status, "failed")
                    self.assertIn(text, message)
            (case_dir / "libero.log").write_text("\n".join(log.splitlines()[1:]) + "\n")
            status, message = rv.judge_tool_failure(case, case_dir, 1)
            self.assertEqual(status, "failed")
            self.assertIn("SDC0021", message)


LAUNCHER = """#!/bin/sh
# vendor-style launcher: runs the real program without exec
"$(dirname "$0")/child.sh" "$@"
exit $?
"""


def write_script(path: Path, text: str) -> Path:
    path.write_text(text)
    path.chmod(0o755)
    return path


@unittest.skipIf(os.name == "nt", "shell launchers and signals are POSIX")
class TerminationTest(unittest.TestCase):
    """A vendor child killed behind a shell launcher, and the retry ordering."""

    def test_shell_encoded_signals(self) -> None:
        self.assertEqual(rv.termination_signal(-11), 11)
        self.assertEqual(rv.termination_signal(137), 9)
        self.assertEqual(rv.termination_signal(139), 11)
        self.assertEqual(rv.termination_signal(143), 15)
        for code in (0, 1, 2, 3, 127, 128, None):
            self.assertIsNone(rv.termination_signal(code))

    def test_killed_child_behind_launcher_fails_expected_tool_failure(self) -> None:
        """The child writes every expected diagnostic, then is killed: the case fails."""
        case = CASES["neg_cdc_fixture_libero_pin_colon"]
        lines = [
            "Error: SDC0021: /x/lm_synth_top_timing.sdc:4: Invalid max delay constraint: the -from value [get_pins {*_lmcdc_src*:CLK}] is incorrect.",
            "Error: SDC0023: /x/lm_synth_top_timing.sdc:4: Invalid max delay constraint: the -to value [get_pins {*_lmcdc_s1*:D}] is incorrect.",
            "Error while executing command check_constraints:",
            "Error: The command 'run_tool' failed.",
            "LM_ERROR:",
            "Error: Failure when executing Tcl script. [ Line 5 ]",
            "Error: The Execute Script command failed.",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp) / "bin"
            bin_dir.mkdir()
            launcher = write_script(bin_dir / "libero", LAUNCHER)
            body = "".join(f"printf '%s\\n' {shlex.quote(line)} >> libero.log\n" for line in lines)
            write_script(bin_dir / "child.sh", "#!/bin/sh\n" + body + "kill -KILL $$\n")
            # the expected diagnostics alone pass
            probe = Path(tmp) / "probe"
            probe.mkdir()
            (probe / "libero.log").write_text("\n".join(lines) + "\n")
            self.assertEqual(rv.judge_tool_failure(case, probe, 1)[0], "passed")

            config = rv.load_toml(rv.DEFAULT_CONFIG)
            base = next(item for item in rv.load_targets(config) if item.tool == "libero")
            tgt = rv.Target(name=base.name, tool="libero", executable=str(launcher), enabled=True, options=dict(base.options))
            out = Path(tmp) / "out"
            out.mkdir()
            result = rv.run_case(tgt, case, out, [], dry_run=False, ignore_expected=False, lock_dir=Path(tmp))
            self.assertEqual(result["returncode"], 137)
            self.assertEqual(result["status"], "failed")
            self.assertIn("SIGKILL", result["message"])
            # the logs carry exactly the expected diagnostics, plus the shell's "Killed" report
            self.assertTrue(all(line in (out / tgt.name / case.name / "libero.log").read_text() for line in lines))

    def test_signal_is_not_retried(self) -> None:
        """A transient-looking failure killed by a signal is not retried; a later success cannot hide it."""
        with tempfile.TemporaryDirectory() as tmp:
            case_dir = Path(tmp)
            marker = case_dir / "first_attempt_done"
            script = write_script(
                case_dir / "tool.sh",
                f"#!/bin/sh\nif [ -e {marker} ]; then echo ok; exit 0; fi\n"
                f"touch {marker}\necho \"couldn't read file foo.tcl\"\nkill -SEGV $$\n",
            )
            outcome = rv.run_commands([[str(script)]], case_dir, dict(os.environ), ())
            self.assertEqual(outcome["signal"], signal.SIGSEGV)
            self.assertEqual(outcome["retries"], [])
            # behind a launcher the same signal arrives as 139
            marker.unlink()
            write_script(case_dir / "child.sh", (case_dir / "tool.sh").read_text())
            launcher = write_script(case_dir / "launcher.sh", LAUNCHER)
            outcome = rv.run_commands([[str(launcher)]], case_dir, dict(os.environ), ())
            self.assertEqual((outcome["returncode"], outcome["signal"]), (139, signal.SIGSEGV))

    def test_transient_failure_retried_with_logs_kept(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            case_dir = Path(tmp)
            marker = case_dir / "first_attempt_done"
            script = write_script(
                case_dir / "tool.sh",
                f"#!/bin/sh\nif [ -e {marker} ]; then echo ok; exit 0; fi\n"
                f"touch {marker}\necho \"couldn't read file foo.tcl\"\nexit 1\n",
            )
            outcome = rv.run_commands([[str(script)]], case_dir, dict(os.environ), ())
            self.assertEqual((outcome["returncode"], outcome["signal"]), (0, None))
            self.assertEqual(len(outcome["retries"]), 1)
            self.assertIn("exit status 1", outcome["retries"][0])
            self.assertIn("couldn't read file", (case_dir / "stdout.attempt1.txt").read_text())


class OriginalReportTest(unittest.TestCase):
    """Originals must pass the normal validators before a corruption."""

    def test_incomplete_originals_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            case_dir = Path(tmp)
            for name, tgt in (
                ("neg_report_smarttime_missing", LIBERO),
                ("neg_report_diamond_netlist_empty", DIAMOND_SYNPLIFY),
                ("neg_report_trace_truncated", DIAMOND_LSE),
                ("neg_report_vivado_log_truncated", VIVADO),
            ):
                with self.subTest(case=name):
                    self.assertIn("not complete", rv.corrupt_report(tgt, CASES[name], case_dir))

    def test_original_must_be_complete_not_passing(self) -> None:
        case = CASES["neg_report_panel_empty"]
        names = rv.expected_check_names(case, "quartus")
        with tempfile.TemporaryDirectory() as tmp:
            case_dir = Path(tmp)
            # a shift-register design: no_shift_register fails on the original, which is complete
            failing = [f"LM_CHECK FAIL {name} shift_taps_registers=248" for name in names]
            with mock.patch.object(rv, "collect_checks", return_value=failing):
                self.assertEqual(rv.original_evaluation_error(QUARTUS, case, case_dir), "")
            error = [f"LM_CHECK FAIL {name} LM_ERROR: Analysis & Synthesis report is truncated: x" for name in names]
            with mock.patch.object(rv, "collect_checks", return_value=error):
                self.assertIn("truncated", rv.original_evaluation_error(QUARTUS, case, case_dir))
            with mock.patch.object(rv, "collect_checks", return_value=[]):
                self.assertIn("missing", rv.original_evaluation_error(QUARTUS, case, case_dir))

    def test_smarttime_output_needs_every_check(self) -> None:
        expected = rv.constraint_check_names(CASES["neg_report_smarttime_missing"], "libero")
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "lm_smarttime_checks.txt"
            report.write_text("LM_CHECK PASS constraints:listed expected=4 listed=4\n")
            self.assertIn("incomplete", rv.smarttime_output_error(report, expected))
            report.write_text("".join(f"LM_CHECK PASS {name} x\n" for name in expected))
            self.assertEqual(rv.smarttime_output_error(report, expected), "")

    def test_diamond_netlist_header_only_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "netlist_map.vo"
            path.write_text("module lm_synth_top (\n")
            self.assertIn("LM_ERROR", rv.diamond_netlist_error(path, "lm_synth_top"))
            path.write_text("module lm_synth_top ( a );\nendmodule\n")
            self.assertIn("no register", rv.diamond_netlist_error(path, "lm_synth_top"))
            path.write_text(NETLIST)
            self.assertEqual(rv.diamond_netlist_error(path, "lm_synth_top"), "")

    def test_missing_panel_is_a_clear_failure(self) -> None:
        case = CASES["neg_report_panel_empty"]
        with tempfile.TemporaryDirectory() as tmp:
            case_dir = Path(tmp)
            (case_dir / f"{rv.QUARTUS_PROJECT}.map.rpt").write_text("; Analysis & Synthesis Summary ;\n+--+\n")
            with mock.patch.object(rv, "original_evaluation_error", return_value=""), mock.patch.object(rv, "original_report_error", return_value=""):
                message = rv.corrupt_report(QUARTUS, case, case_dir)
            self.assertIn("has no panel 'Registers Packed Into Inferred Megafunctions'", message)


class QuartusDetailTest(unittest.TestCase):
    def test_ignored_rows_and_skew_state(self) -> None:
        ignored = textwrap.dedent(
            """\
            ; Set False Path ;
            +----------------+-------+------------+------+---------+----------+----------------------------------+------------------------+----------+
            ; SDC Command    ; Flags ; From Flags ; From ; Through ; To Flags ; To                               ; Location               ; Comments ;
            +----------------+-------+------------+------+---------+----------+----------------------------------+------------------------+----------+
            ; set_false_path ;       ;            ;      ;         ; -to      ; [get_registers {*s_din_meta[0]}] ; run_quartus_sta.tcl:27 ; Ignored  ;
            +----------------+-------+------------+------+---------+----------+----------------------------------+------------------------+----------+
            """
        )
        self.assertEqual(rv.ignored_sdc_rows(ignored), ["set_false_path -to [get_registers {*s_din_meta[0]}]"])
        self.assertTrue(rv.max_skew_report_empty("-------------------\n; Report Max Skew ;\n-------------------\nNothing to report.\n"))
        row = ["Fully overridden ", " set_max_delay ", "", " -from ", " [get_registers {a}] ", "", " -to ", " [get_registers {b}] ", " 7.300 "]
        self.assertEqual(rv.quartus_exception_row(row), "Fully overridden: set_max_delay [get_registers {a}] -> [get_registers {b}]")

    def test_warning_ids(self) -> None:
        self.assertEqual(rv.warning_id("WARNING: [Synth 8-614] signal 'load_i' is read"), "Synth 8-614")
        self.assertEqual(rv.warning_id("Warning (10492): VHDL Process Statement warning"), "10492")
        self.assertEqual(rv.warning_id('@W: CG296 :"x.vhd":42:14:42:20|Incomplete sensitivity list'), "CG296")
        self.assertEqual(rv.warning_id("WARNING - synthesis: Mapping latch \\inst_dut/x to logic"), "Mapping latch")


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
    details = "".join(
        f"{indent}TIMING-24#{k} Warning\nOverridden Max delay datapath only  \n"
        f"An asynchronous set_clock_groups or a set_false path (see constraint position 3 in the Timing Constraints window "
        f"in Vivado IDE) between clocks a and b overrides a set_max_delay -datapath_only (position {3 + k}). "
        f"It is not advised to override this kind of constraint\nRelated violations: <none>\n\n"
        for k in range(1, count + 1)
    )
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

    def test_positions(self) -> None:
        self.assertEqual(rv.methodology_positions(methodology(2)), [4, 5])

    def test_truncated_records_rejected(self) -> None:
        full = methodology(2)
        # cut right after the last violation identifier, or inside a record
        for cut in (full.index("TIMING-24#2") + len("TIMING-24#2 Warning\n"), full.rindex("Related violations")):
            with self.subTest(cut=cut):
                count, error = rv.methodology_timing24(full[:cut])
                self.assertIsNone(count)
                self.assertIn("incomplete TIMING-24#2", error)
        # details section without its underline
        self.assertIsNone(rv.methodology_timing24(full.replace("2. REPORT DETAILS\n-----------------\n", "2. REPORT DETAILS\n"))[0])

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

    def test_primitive_directly_in_io_logic(self) -> None:
        text = textwrap.dedent(
            """\
            module lm_synth_top ( q_o );
              q_o_MGIOL q_o_MGIOL( .TXDATA0(b) );
            endmodule
            module q_o_MGIOL ( input TXDATA0 );
              FD1P3DX \\inst_dut_s_x_lmcdc_snio ( .D(TXDATA0) );
            endmodule
            """
        )
        regs = rv.diamond_registers(text, "lm_synth_top")
        self.assertEqual([(reg.primitive, reg.in_io_logic) for reg in regs], [("FD1P3DX", True)])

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


class ExecutableTest(unittest.TestCase):
    def test_no_runner_path_fallback(self) -> None:
        self.assertIsNone(rv.resolve_executable("sh", {}))
        self.assertIsNone(rv.resolve_executable("sh", {"PATH": ""}))
        sh = rv.resolve_executable("sh", {"PATH": "/usr/bin:/bin"})
        self.assertTrue(sh and Path(sh).is_absolute())
        self.assertEqual(rv.resolve_executable(sh, {}), sh)
        self.assertIsNone(rv.resolve_executable("/nonexistent/vivado", {"PATH": "/usr/bin"}))

    def test_diamond_preference_case_needs_timing(self) -> None:
        case = rv.SynthCase(
            name="t", entity="e", category="c", generics={}, ports=[], tags=[], description="",
            options={"preference_checks": [{"label": "x", "preference": "BLOCK ASYNCPATHS", "scored": "positive"}]},
        )
        self.assertTrue(rv.diamond_needs_timing(case))


class OutputDirectoryTest(unittest.TestCase):
    def test_repository_locations(self) -> None:
        self.assertEqual(rv.output_location_error(rv.REPO_ROOT / "vendor_synth_out" / "x"), "")
        self.assertIn("not ignored", rv.output_location_error(rv.REPO_ROOT / "docs" / "results"))
        self.assertIn("not ignored", rv.output_location_error(rv.REPO_ROOT))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(rv.output_location_error(Path(tmp)), "")

    def test_exclusion_of_summary_name_only_is_not_enough(self) -> None:
        """A Git exclusion that matches only one summary file name does not pass the guard."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            (repo / ".gitignore").write_text("out/summary.json\nignored/\nmixed/*\n!mixed/keep/\n")
            with mock.patch.object(rv, "REPO_ROOT", repo):
                self.assertIn("not ignored", rv.output_location_error(repo / "out"))
                self.assertIn("not ignored", rv.output_location_error(repo / "out" / "camp"))
                self.assertEqual(rv.output_location_error(repo / "ignored" / "camp"), "")
                self.assertEqual(rv.output_location_error(repo / "mixed" / "camp"), "")
                # a negated pattern re-includes the directory
                self.assertIn("not ignored", rv.output_location_error(repo / "mixed" / "keep"))
                with self.assertRaises(SystemExit):
                    rv.campaign_directory(repo / "out")
                self.assertEqual(list((repo / "out").iterdir()), [])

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
    rv.STOP_GRACE_SECONDS = {grace}
    rv.install_signal_handlers()
    lock_dir, pid_file = Path(sys.argv[1]), sys.argv[2]
    try:
        with rv.HostLock("test", lock_dir) as lock:
            print("locked", flush=True)
            rv.run_vendor_command(
                ["sh", "-c", {script!r}, pid_file],
                Path("."), None, None, dict(__import__("os").environ), (lock.fileno(),),
            )
    except rv.Terminated:
        print("terminated", flush=True)
        sys.exit(3)
    """
)
# a vendor helper that ignores SIGTERM: the runner must wait for the grace
# period and kill it
STUBBORN = 'sh -c "trap \\"\\" TERM; sleep 60 & wait; sleep 60" & echo $! > "$0"; wait'


TRACE_PART = """\
--------------------------------------------------------------------------------
Lattice TRACE Report - {part}, Version Diamond (64-bit) 3.14.0.75.2

Report Information
------------------
Command line:    trce -v 10 -gt -sethld -sp 6 -sphld m -o top_impl1.twr top_impl1.ncd top_impl1.prf
Design file:     top_impl1.ncd
Preference file: top_impl1.prf
Device,speed:    LFE5U-25F,{speed}
Report level:    verbose report, limited to 10 items per preference
--------------------------------------------------------------------------------

{globals}--------------------------------------------------------------------------------

================================================================================
Preference: FREQUENCY PORT "clk_b_i" 136.986301 MHz ;
            2 items scored, 0 timing errors detected.
--------------------------------------------------------------------------------


Passed: The following path meets requirements by 5.000ns

 Logical Details:  Cell type  Pin type       Cell/ASIC name  (clock net +/-)

   Source:         FF         Q              inst_dut/s_r_lmcdc_rst_i0  (from clk_b_i_c +)
   Destination:    FF         Data in        inst_dut/s_r_lmcdc_rst_i1  (to clk_b_i_c +)


Passed: The following path meets requirements by 4.000ns

 Logical Details:  Cell type  Pin type       Cell/ASIC name  (clock net +/-)

   Source:         FF         Q              inst_dut/s_p_lmcdc_rst_i0  (from clk_b_i_c +)
   Destination:    FF         Data in        inst_dut/s_p_lmcdc_rst_i1  (to clk_b_i_c +)

Report Summary
--------------
----------------------------------------------------------------------------
Preference                              |   Constraint|       Actual|Levels
----------------------------------------------------------------------------
FREQUENCY PORT "clk_b_i" 136.986301 MHz |             |             |
;                                       |  136.986 MHz|  200.000 MHz|   0
----------------------------------------------------------------------------


All preferences were met.


Clock Domains Analysis
------------------------

Found 2 clocks:

Clock Domain: clk_b_i_c   Source: clk_b_i.PAD   Loads: 4
   Covered under: FREQUENCY PORT "clk_b_i" 136.986301 MHz ;

   Data transfers from:
   Clock Domain: clk_a_i_c   Source: clk_a_i.PAD
      {transfer}

Clock Domain: clk_a_i_c   Source: clk_a_i.PAD   Loads: 1
   No transfer within this clock domain is found


Timing summary ({part}):
---------------

Timing errors: 0  Score: 0
Cumulative negative slack: 0

Constraints cover 2 paths, 2 nets, and 4 connections (50.00% coverage)

"""
TRACE_END = """\


Timing summary (Setup and Hold):
---------------

Timing errors: 0 (setup), 0 (hold)
Score: 0 (setup), 0 (hold)
Cumulative negative slack: 0 (0+0)
--------------------------------------------------------------------------------

--------------------------------------------------------------------------------

"""
UNRELATED = "Not reported because source and destination domains are unrelated."


def trace_report(globals_: str = "BLOCK ASYNCPATHS\nBLOCK RESETPATHS\n", transfer: str = UNRELATED) -> str:
    """A complete TRACE report (setup and hold) of the Diamond reset fixture, with the given global preferences and clock transfer."""
    parts = "".join(
        TRACE_PART.format(part=part, speed=speed, globals=globals_, transfer=transfer) for part, speed in (("Setup", "6"), ("Hold", "M"))
    )
    return "Setup and Hold Report\n\n" + parts + TRACE_END


class TraceReportTest(unittest.TestCase):
    """TRACE completeness and the positive evidence of untimed paths."""

    def checks(self, text: str) -> dict[str, str]:
        """The timing checks of diamond_rst_default on a TRACE report."""
        with tempfile.TemporaryDirectory() as tmp:
            case_dir = Path(tmp)
            (case_dir / "reports").mkdir()
            (case_dir / "reports" / "trace.twr").write_text(text)
            lines = rv.diamond_checks(DIAMOND_LSE, CASES["diamond_rst_default"], case_dir)
        return {name: f"{status} {detail}" for status, name, detail in parse(lines) if name.startswith("timing:")}

    def test_complete_report_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trace.twr"
            path.write_text(trace_report())
            self.assertEqual(rv.trace_report_error(path), "")

    def test_every_truncation_rejected(self) -> None:
        lines = trace_report().splitlines(keepends=True)
        last_rule = max(index for index, line in enumerate(lines) if line.startswith("-----"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trace.twr"
            for keep in range(1, last_rule + 1):
                path.write_text("".join(lines[:keep]))
                with self.subTest(keep=keep):
                    self.assertRegex(rv.trace_report_error(path), "^LM_ERROR: TRACE report is (truncated|not recognized)")
            # a preference header without its items-scored line
            path.write_text(trace_report().replace("            2 items scored, 0 timing errors detected.\n", "", 1))
            self.assertIn("has no complete items-scored line", rv.trace_report_error(path))

    def test_untimed_paths_need_positive_evidence(self) -> None:
        checks = self.checks(trace_report())
        self.assertEqual(checks["timing:untimed:pad_to_rst"], "PASS timed_paths=0 evidence=asyncpaths global preference BLOCK ASYNCPATHS")
        self.assertEqual(
            checks["timing:untimed:clk_a_to_rst"], "PASS timed_paths=0 evidence=unrelated transfer clk_a_i->clk_b_i not reported, unrelated clocks"
        )
        self.assertTrue(checks["timing:timed:rst_stages"].startswith("PASS timed_paths=1"))
        # the paths are absent in both reports below, but the reason is not stated
        checks = self.checks(trace_report(globals_="BLOCK RESETPATHS\n", transfer="Covered under: FREQUENCY PORT \"clk_b_i\" 136.986301 MHz ;   Transfers: 0"))
        self.assertEqual(
            checks["timing:untimed:pad_to_rst"], "FAIL timed_paths=0 evidence=none expected=asyncpaths (global preference BLOCK ASYNCPATHS not found)"
        )
        self.assertTrue(checks["timing:untimed:clk_a_to_rst"].startswith("FAIL timed_paths=0 evidence=none expected=unrelated"))

    def test_truncated_report_fails_every_timing_check(self) -> None:
        """A report cut before the clock-domain analysis and the hold part proves nothing about absent paths."""
        text = trace_report()
        checks = self.checks(text[: text.index("Report Summary")])
        self.assertEqual(len(checks), 6)
        for name, detail in checks.items():
            with self.subTest(name=name):
                self.assertRegex(detail, "^FAIL LM_ERROR: TRACE report is truncated")

    def test_untimed_reason_required(self) -> None:
        spec = {"label": "x", "from": "a", "to": "b"}
        for bad in ({}, {"because": "absent"}, {"because": "unrelated"}, {"because": "blocked", "clocks": ["a", "b"]}, {"because": "unrelated", "clocks": ["a"]}):
            with self.subTest(spec=bad), self.assertRaisesRegex(ValueError, "timing_untimed"):
                rv.validate_expectations("x", {"timing_untimed": [{**spec, **bad}]})
        rv.validate_expectations("x", {"timing_untimed": [{**spec, "because": "unrelated", "clocks": ["a", "b"]}]})


TRACE_DATA = Path(__file__).resolve().parent / "data" / "diamond_trace"
HOLD_TITLE = rv.trace_title("Hold")
MAXDELAY_S1 = 'Preference: MAXDELAY FROM CELL "*_lmcdc_src*" TO CELL "*_lmcdc_s1*" 7.300000 ns MIN 0.000000 ns DATAPATH_ONLY ;'
MAXDELAY_DST = 'Preference: MAXDELAY FROM CELL "*_lmcdc_src*" TO CELL "*_lmcdc_dst*" 7.300000 ns MIN 0.000000 ns DATAPATH_ONLY ;'


def real_trace(name: str) -> str:
    """A TRACE report archived from a real Diamond run (the install path on its loading line replaced)."""
    return (TRACE_DATA / f"{name}.twr").read_text()


def split_trace(text: str) -> tuple[str, str]:
    """(setup part, hold part) of a TRACE report; the hold part starts with its title."""
    index = text.index(HOLD_TITLE)
    return text[:index], text[index:]


def section_span(part: str, header: str) -> tuple[int, int]:
    """Start and end of one preference section in a part of a TRACE report."""
    start = part.index(header)
    ends = [index for index in (part.find("\n=====", start), part.find("\nReport Summary\n", start)) if index >= 0]
    return start, min(ends)


def remove_last_path(part: str, header: str) -> str:
    """The part without the last listed path of a section (its score unchanged)."""
    start, end = section_span(part, header)
    section = part[start:end]
    first = section.rindex("\nPassed: ")
    last = section.index("\nReport: ", first)
    return part[:start] + section[:first] + section[last:] + part[end:]


class RealTraceReportTest(unittest.TestCase):
    """TRACE validation and Diamond checks on real archived reports and their mutations."""

    def error(self, text: str) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trace.twr"
            path.write_text(text)
            return rv.trace_report_error(path)

    def checks(self, case_name: str, text: str, analyses: dict[str, rv.TraceAnalysis] | None = None) -> dict[str, str]:
        """The constraint, preference and timing checks of a case on a TRACE report (map report assumed valid)."""
        with tempfile.TemporaryDirectory() as tmp:
            case_dir = Path(tmp)
            (case_dir / "reports").mkdir()
            (case_dir / "reports" / "trace.twr").write_text(text)
            rv.diamond_report(case_dir, rv.wrapper_name(), ".mrp").parent.mkdir(parents=True, exist_ok=True)
            rv.diamond_report(case_dir, rv.wrapper_name(), ".mrp").write_text("")
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(rv, "diamond_map_report_error", return_value=""))
                if analyses is not None:
                    stack.enter_context(mock.patch.object(rv, "trace_report_error", return_value=""))
                    stack.enter_context(mock.patch.object(rv, "parse_trace", return_value=(analyses, "")))
                lines = rv.diamond_checks(DIAMOND_LSE, CASES[case_name], case_dir)
        prefixes = ("constraint:", "preference:", "timing:")
        return {name: f"{status} {detail}" for status, name, detail in parse(lines) if name.startswith(prefixes)}

    def test_archived_reports_are_complete(self) -> None:
        for name in ("cdc_fixture_lse", "rst_related_block_cell_lse", "rst_gsr_off_synplify", "rst_gsr_off_no_block_synplify"):
            with self.subTest(report=name):
                self.assertEqual(self.error(real_trace(name)), "")

    def test_every_cut_rejected(self) -> None:
        """Cuts at every line end and in the middle of every line, and at every character of the end."""
        text = real_trace("cdc_fixture_lse")
        complete = len(text.rstrip("\n")) + 1
        offsets = set(range(complete - 400, complete))
        position = 0
        for line in text[: complete - 1].splitlines(keepends=True):
            offsets.update({position + len(line), position + max(1, len(line) // 2)})
            position += len(line)
        offsets = sorted(offset for offset in offsets if 0 < offset < complete)
        rejected = [offset for offset in offsets if self.error(text[:offset]).startswith("LM_ERROR: TRACE report is")]
        self.assertEqual(len(rejected), len(offsets))

    def test_cut_closing_rule_rejected(self) -> None:
        text = real_trace("cdc_fixture_lse")
        body = text.rstrip("\n")
        self.assertTrue(body.endswith("\n\n" + rv.TRACE_RULE))
        for cut in (body[:-1] + "\n", body[:-40] + "\n\n", body):
            with self.subTest(end=repr(cut[-5:])):
                self.assertIn("no complete 'Timing summary (Setup and Hold):' and closing rules", self.error(cut))

    def test_removed_hold_path_with_score_kept(self) -> None:
        setup, hold = split_trace(real_trace("cdc_fixture_lse"))
        self.assertIn("the hold analysis lists 3 paths for 'MAXDELAY", self.error(setup + remove_last_path(hold, MAXDELAY_DST)))

    def test_removed_setup_score(self) -> None:
        setup, hold = split_trace(real_trace("cdc_fixture_lse"))
        line = MAXDELAY_DST + "\n            4 items scored, 0 timing errors detected.\n"
        self.assertIn(line, setup)
        error = self.error(setup.replace(line, MAXDELAY_DST + "\n") + hold)
        self.assertIn("a preference section of the setup analysis has no complete items-scored line", error)

    def test_removed_hold_body(self) -> None:
        setup, hold = split_trace(real_trace("cdc_fixture_lse"))
        start = hold.index("\n================================================================================\nPreference: ")
        cut = hold[:start] + hold[hold.index("\nReport Summary\n") :]
        self.assertIn("inconsistent", self.error(setup + cut))

    def test_removed_maxdelay_path(self) -> None:
        setup, hold = split_trace(real_trace("cdc_fixture_lse"))
        self.assertIn("the setup analysis lists 0 paths for 'MAXDELAY", self.error(remove_last_path(setup, MAXDELAY_S1) + hold))

    def test_spliced_setup_and_hold_rejected(self) -> None:
        """Setup and hold of two runs whose designs differ only in a global preference."""
        setup, _ = split_trace(real_trace("rst_gsr_off_synplify"))
        _, hold = split_trace(real_trace("rst_gsr_off_no_block_synplify"))
        self.assertIn("different global preferences", self.error(setup + hold))
        setup, _ = split_trace(real_trace("cdc_fixture_lse"))
        _, hold = split_trace(real_trace("rst_related_block_cell_lse"))
        self.assertIn("inconsistent", self.error(setup + hold))

    def test_maxdelay_min_scored_in_setup_and_hold(self) -> None:
        checks = self.checks("cdc_fixture_constraints", real_trace("cdc_fixture_lse"))
        self.assertEqual(checks["constraint:lm_synth_cdc_fixture:1:scored"], "PASS items_scored=setup:1 hold:1")
        self.assertEqual(checks["constraint:lm_synth_cdc_fixture:2:scored"], "PASS items_scored=setup:4 hold:4")
        # the hold analysis scores nothing for the first MAXDELAY: the report is inconsistent
        setup, hold = split_trace(real_trace("cdc_fixture_lse"))
        hold = remove_last_path(hold, MAXDELAY_S1).replace(
            MAXDELAY_S1 + "\n            1 item scored, 0 timing errors detected.", MAXDELAY_S1 + "\n            0 items scored, 0 timing errors detected."
        )
        checks = self.checks("cdc_fixture_constraints", setup + hold)
        self.assertRegex(checks["constraint:lm_synth_cdc_fixture:1:scored"], "^FAIL LM_ERROR: TRACE report is inconsistent")
        # and when the analyses agree, the check still sees both scores
        analyses, error = rv.parse_trace(real_trace("cdc_fixture_lse"))
        self.assertEqual(error, "")
        hold_sections = [
            dataclasses.replace(section, scored=0) if section.preference.startswith("MAXDELAY FROM CELL \"*_lmcdc_src*\" TO CELL \"*_lmcdc_s1*\"") else section
            for section in analyses["hold"].sections
        ]
        analyses = {**analyses, "hold": dataclasses.replace(analyses["hold"], sections=hold_sections)}
        checks = self.checks("cdc_fixture_constraints", real_trace("cdc_fixture_lse"), analyses)
        self.assertEqual(checks["constraint:lm_synth_cdc_fixture:1:scored"], "FAIL items_scored=setup:1 hold:0")

    def test_reset_paths_on_real_report(self) -> None:
        checks = self.checks("diamond_rst_related_block_cell", real_trace("rst_related_block_cell_lse"))
        self.assertEqual(checks["timing:untimed:pad_to_rst"], "PASS timed_paths=0 evidence=asyncpaths global preference BLOCK ASYNCPATHS")
        self.assertEqual(
            checks["timing:untimed:clk_a_to_rst"],
            "PASS timed_paths=0 evidence=blocked blocked_paths=1 first=inst_dut/s_a_q_28->inst_dut/s_r_lmcdc_rst_i1",
        )
        self.assertTrue(checks["timing:timed:rst_recovery"].startswith("PASS timed_paths="))
        self.assertEqual(checks["preference:block_rst"], "PASS items_scored=setup:3 hold:3 expected=positive")

    def test_untimed_rejected_when_either_analysis_times_the_path(self) -> None:
        analyses, _ = rv.parse_trace(real_trace("rst_related_block_cell_lse"))
        timed = (
            "\nPassed: The following path meets requirements by 1.000ns\n\n"
            "   Source:         FF         Q              inst_dut/s_a_q_28  (from clk_a_i_c +)\n"
            "   Destination:    FF         Data in        inst_dut/s_r_lmcdc_rst_i1  (to clk_b_i_c +)\n"
        )

        def with_timed_path(analysis: rv.TraceAnalysis) -> rv.TraceAnalysis:
            sections = [
                dataclasses.replace(section, scored=section.scored + 1, text=section.text + timed) if section.preference.startswith("FREQUENCY PORT \"clk_b_i\"") else section
                for section in analysis.sections
            ]
            return dataclasses.replace(analysis, sections=sections)

        for timed_in in (("hold",), ("setup",), ("setup", "hold")):
            with self.subTest(timed_in=timed_in):
                modified = {name: with_timed_path(analysis) if name in timed_in else analysis for name, analysis in analyses.items()}
                detail = self.checks("diamond_rst_related_block_cell", "", modified)["timing:untimed:clk_a_to_rst"]
                if len(timed_in) == 1:
                    self.assertEqual(detail, f"FAIL LM_ERROR: TRACE setup and hold evidence disagree: only the {timed_in[0]} analysis times the path")
                else:
                    self.assertEqual(detail, "FAIL timed_paths=1 first=inst_dut/s_a_q_28->inst_dut/s_r_lmcdc_rst_i1")

    def test_contradictory_untimed_evidence_fails(self) -> None:
        analyses, _ = rv.parse_trace(real_trace("rst_related_block_cell_lse"))
        hold = analyses["hold"]
        self.assertIn("\nBLOCK ASYNCPATHS\n", hold.text)
        analyses = {**analyses, "hold": dataclasses.replace(hold, text=hold.text.replace("\nBLOCK ASYNCPATHS\n", "\n", 1))}
        detail = self.checks("diamond_rst_related_block_cell", "", analyses)["timing:untimed:pad_to_rst"]
        self.assertEqual(detail, "FAIL LM_ERROR: TRACE setup and hold evidence disagree: only the setup analysis states BLOCK ASYNCPATHS in force")


class QuartusSdcTest(unittest.TestCase):
    """The project SDC (fitter, metastability report) holds what the constraint check applies."""

    def sdc(self, case_name: str) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "top.sdc"
            rv.write_quartus_sdc(path, CASES[case_name])
            return path.read_text().splitlines()

    def test_clock_groups_only_on_request(self) -> None:
        for name in ("cdc_fixture_constraints", "ccd_sync_bus_8", "clock_mux_2"):
            with self.subTest(case=name):
                lines = self.sdc(name)
                self.assertFalse([line for line in lines if line.startswith("set_clock_groups")])
                self.assertEqual(len([line for line in lines if line.startswith("create_clock")]), 2)
        for name in ("neg_cdc_fixture_clock_groups", "ccd_sync_bus_8_clock_groups"):
            with self.subTest(case=name):
                self.assertEqual(len([line for line in self.sdc(name) if line.startswith("set_clock_groups -asynchronous")]), 1)

    def test_project_sdc_matches_constraint_check(self) -> None:
        for name in ("cdc_fixture_constraints", "neg_cdc_fixture_clock_groups", "clock_mux_2"):
            with self.subTest(case=name):
                case = CASES[name]
                expected = rv.constraint_clocks(case) + [command for _, command, _ in rv.case_constraints(case, "quartus")]
                self.assertEqual(self.sdc(name)[1:], expected)


class LockDirectoryTest(unittest.TestCase):
    def test_lock_dir_must_be_absolute(self) -> None:
        self.assertEqual(rv.configured_lock_dir({}), rv.DEFAULT_LOCK_DIR)
        self.assertEqual(rv.configured_lock_dir({"lock_dir": "/var/lock/lm"}), Path("/var/lock/lm"))
        self.assertTrue(rv.configured_lock_dir({"lock_dir": "~/locks"}).is_absolute())
        for value in ("locks", "./locks", "../locks", "", 3):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "lock_dir"):
                rv.configured_lock_dir({"lock_dir": value})

    def test_runner_rejects_relative_lock_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "local.toml"
            config.write_text('[run]\nlock_dir = "locks"\n')
            result = subprocess.run(
                [sys.executable, str(rv.Path(rv.__file__)), "--config", str(config), "--list"],
                capture_output=True, text=True, check=False,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("lock_dir must be an absolute path", result.stderr)


@unittest.skipIf(os.name == "nt", "process groups and flock are POSIX")
class LockAndTerminationTest(unittest.TestCase):
    def start_runner(self, tmp: Path, script: str = 'sleep 60 & echo $! > "$0"; wait', grace: float = 20.0) -> tuple[subprocess.Popen, Path]:
        pid_file = tmp / "vendor.pid"
        code = RUNNER_CHILD.format(synth=str(Path(rv.__file__).parent), script=script, grace=grace)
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

    def test_second_sigterm_during_cleanup(self) -> None:
        """A second SIGTERM while the group is being stopped neither aborts the stop nor frees the lock early."""
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            proc, pid_file = self.start_runner(tmp, script=STUBBORN, grace=3.0)
            helper = int(pid_file.read_text())
            proc.send_signal(signal.SIGTERM)
            time.sleep(0.5)
            proc.send_signal(signal.SIGTERM)
            time.sleep(0.5)
            # the helper ignores SIGTERM: still alive during the grace period, lock held
            self.assertIsNone(proc.poll())
            self.assertTrue(self.alive(helper))
            self.assertFalse(self.lock_free(tmp))
            self.assertEqual(proc.wait(timeout=30), 3)
            self.assertFalse(self.alive(helper))
            self.assertTrue(self.lock_free(tmp))

    def test_lock_file_checks(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            target_file = tmp / "elsewhere"
            target_file.write_text("")
            (tmp / "lm_vendor_synth_link.lock").symlink_to(target_file)
            with self.assertRaisesRegex(OSError, "symbolic link"):
                with rv.HostLock("link", tmp):
                    pass
            (tmp / "lm_vendor_synth_dir.lock").mkdir()
            with self.assertRaises(OSError):
                with rv.HostLock("dir", tmp):
                    pass
            os.link(target_file, tmp / "lm_vendor_synth_hard.lock")
            with self.assertRaisesRegex(OSError, "one link"):
                with rv.HostLock("hard", tmp):
                    pass
            with rv.HostLock("ok", tmp):
                mode = (tmp / "lm_vendor_synth_ok.lock").stat().st_mode & 0o777
            self.assertEqual(mode, 0o600)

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


def cdc_case(**options: object) -> rv.SynthCase:
    """A two-clock case that loads the CDC constraint files (clk_a_i 10 ns, clk_b_i 7.3 ns)."""
    base: dict[str, object] = {
        "clocks": {"clk_a_i": 10.0, "clk_b_i": 7.3},
        "constraint_files": True,
        "constraint_roles": ["s1"],
        "constraint_endpoints": {"libero": ["inst_dut/s1[0]"], "diamond": ["inst_dut/s1[0]"]},
        "constraint_log": {
            "vivado": ["set_max_delay -datapath_only 7.300 clk_clk_a_i->clk_clk_b_i from=4 to=4", "set_bus_skew 7.300 clk_clk_a_i->clk_clk_b_i from=4 to=4"],
            "quartus": [
                "set_max_delay 7.300 clk_clk_a_i->clk_clk_b_i from=4 to=4",
                "set_min_delay 0.000 clk_clk_a_i->clk_clk_b_i from=4 to=4",
                "set_max_skew 7.300 clk_clk_a_i->clk_clk_b_i from=4 to=4",
            ],
        },
    }
    return rv.SynthCase(name="cdc", entity="e", category="cdc", generics={}, ports=[], tags=[], description="", options={**base, **options})


class ConstraintFileTest(unittest.TestCase):
    """The LogiMentor CDC constraint files as the runner loads them."""

    def test_template_sections_of_the_vendor_files(self) -> None:
        for tool in ("libero", "diamond"):
            sections = rv.template_sections(rv.rel_to_repo(rv.CONSTRAINT_FILES[tool]).read_text(encoding="utf-8"))
            self.assertEqual(sorted(sections), sorted(rv.CONSTRAINT_ROLES), tool)
        diamond = rv.template_sections(rv.rel_to_repo(rv.CONSTRAINT_FILES["diamond"]).read_text(encoding="utf-8"))
        # no active reset preference on Diamond
        self.assertEqual(diamond["rst"], [])

    def test_templates_filled_in_for_the_clocks(self) -> None:
        self.assertEqual(
            rv.template_commands(cdc_case(), "libero"),
            [
                "set_max_delay 7.300 -ignore_clock_latency -from [get_pins {*_lmcdc_src*/CLK}] -to [get_pins {*_lmcdc_s1*/D}]",
                "set_min_delay 0.000 -ignore_clock_latency -from [get_pins {*_lmcdc_src*/CLK}] -to [get_pins {*_lmcdc_s1*/D}]",
            ],
        )
        self.assertEqual(
            rv.template_commands(cdc_case(), "diamond"),
            ['MAXDELAY FROM CELL "*_lmcdc_src*" TO CELL "*_lmcdc_s1*" 7.300000 ns MIN 0.000000 ns DATAPATH_ONLY;'],
        )
        # one consumer value per section: the shortest case clock period
        three = cdc_case(clocks={"a": 10.0, "b": 7.3, "c": 20.0})
        self.assertEqual([line.split()[1] for line in rv.template_commands(three, "libero")], ["7.300", "0.000"])
        # the s1 section starts at launch registers, never at a clock
        self.assertFalse([line for line in rv.template_commands(three, "libero") if "get_clocks" in line])
        reset = cdc_case(constraint_roles=["rst"])
        self.assertEqual(rv.template_commands(reset, "diamond"), [])
        self.assertEqual(rv.template_commands(reset, "libero"), ["set_false_path -to [get_pins {*_lmcdc_rst*/ALn}]"])
        with self.assertRaisesRegex(ValueError, "at least two clocks"):
            rv.template_commands(cdc_case(clocks={"a": 4.0}), "libero")

    def test_malformed_templates_are_rejected(self) -> None:
        for text, message in (
            ("# lmcdc section: s1\nset_max_delay 1\n", "not closed"),
            ("set_max_delay 1\n", "outside an lmcdc section"),
            ("# lmcdc section end\n", "without a section"),
            ("# lmcdc section: s1\n# lmcdc section end\n# lmcdc section: s1\n# lmcdc section end\n", "twice"),
        ):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, message):
                rv.template_sections(text)
        unfilled = "# lmcdc section: s1\nset_max_delay <max_delay_ns> -to <unknown>\n# lmcdc section end\n"
        missing = "# lmcdc section: dst\nset_max_delay <max_delay_ns>\n# lmcdc section end\n"
        old_clock = "# lmcdc section: s1\nset_max_delay <max_delay_ns> -from [get_clocks {<src_clock>}]\n# lmcdc section end\n"
        for text, message in ((unfilled, "placeholder"), (missing, "no lmcdc section s1"), (old_clock, "placeholder")):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "lm_util_cdc.sdc"
                path.write_text(text, encoding="utf-8")
                with mock.patch.dict(rv.CONSTRAINT_FILES, {"libero": path}), self.assertRaisesRegex(ValueError, message):
                    rv.template_commands(cdc_case(), "libero")

    def test_constraint_file_options_are_validated(self) -> None:
        base = {"name": "x", "entity": "e", "constraint_files": True, "constraint_roles": ["s1"]}
        logs = {"vivado": ["set_false_path to=1"], "quartus": ["set_false_path to=1"]}
        ends = {"libero": ["a"], "diamond": ["a"]}
        rv.validate_expectations("x", {**base, "constraint_log": logs, "constraint_endpoints": ends})
        rv.validate_expectations("x", {**base, "tools": ["libero", "diamond"], "constraint_endpoints": ends})
        rv.validate_expectations(
            "x", {**base, "tools": ["diamond"], "constraint_endpoints": {"diamond_synplify": ["a"], "diamond_lse": ["a_i0"]}}
        )
        rv.validate_expectations("x", {**base, "constraint_roles": ["rst"], "constraint_log": logs})
        for options, message in (
            ({**base, "constraint_log": logs}, "constraint_endpoints.libero"),
            ({**base, "tools": ["diamond"], "constraint_endpoints": {"diamond_lse": ["a"]}}, "diamond_synplify and .diamond_lse"),
            ({**base, "tools": ["libero"], "constraint_endpoints": {"libero": []}}, "non-empty"),
            ({**base, "tools": ["libero"], "constraint_endpoints": {"vivado": ["a"], "libero": ["a"]}}, "keyed by"),
            ({**base, "constraint_roles": ["rst"], "constraint_log": logs, "constraint_endpoints": ends}, "s1 or dst"),
            ({**base, "tools": ["libero"], "constraint_endpoints": ends, "unconstrained_pins": ["a:D"]}, "_lmcdc_ pins"),
            ({"name": "x", "entity": "e", "unconstrained_pins": ["x_lmcdc_s1:D"]}, "go with constraint_files"),
            ({**base, "constraint_roles": [], "constraint_log": logs}, "constraint_roles"),
            ({**base, "constraint_roles": ["s2"], "constraint_log": logs}, "constraint_roles"),
            ({**base, "constraint_log": {"vivado": logs["vivado"]}}, "constraint_log.quartus"),
            ({**base, "constraint_log": {**logs, "vivado": []}}, "constraint_log.vivado"),
            ({"name": "x", "entity": "e", "constraint_roles": ["s1"]}, "go with constraint_files"),
        ):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, message):
                rv.validate_expectations("x", options)

    def test_check_names_and_exception_counts(self) -> None:
        case = cdc_case()
        vivado = rv.expected_check_names(case, "vivado")
        for name in ("constraint:lm_util_cdc:file:applied", "constraint:lm_util_cdc:file:log", "constraints:listed", "constraints:bus_skew_reported"):
            self.assertIn(name, vivado)
        self.assertNotIn("constraint:lm_util_cdc:file:objects", vivado)
        self.assertIn("constraints:max_skew_reported", rv.expected_check_names(case, "quartus"))
        libero = rv.expected_check_names(case, "libero")
        self.assertIn("constraint:lm_util_cdc:2:objects", libero)
        self.assertNotIn("constraint:lm_util_cdc:3:objects", libero)
        diamond = rv.expected_check_names(case, "diamond")
        self.assertIn("constraint:lm_util_cdc:1:scored", diamond)
        # endpoint coverage on the templates, unconstrained pins on Libero
        self.assertIn(rv.ENDPOINT_CHECK, libero)
        self.assertIn(rv.ENDPOINT_CHECK, diamond)
        self.assertIn(rv.UNCONSTRAINED_CHECK, libero)
        self.assertNotIn(rv.UNCONSTRAINED_CHECK, diamond)
        self.assertIn(rv.INPUT_PATH_CHECK, libero)
        self.assertNotIn(rv.INPUT_PATH_CHECK, diamond)
        reset = cdc_case(constraint_roles=["rst"], constraint_endpoints={})
        self.assertNotIn(rv.ENDPOINT_CHECK, rv.expected_check_names(reset, "libero"))
        self.assertNotIn(rv.INPUT_PATH_CHECK, rv.expected_check_names(reset, "libero"))
        self.assertIn(rv.UNCONSTRAINED_CHECK, rv.expected_check_names(reset, "libero"))
        # the exceptions of the procedural files come from their log
        self.assertEqual([rv.expected_exceptions(case, tool) for tool in ("vivado", "quartus", "libero")], [1, 2, 2])
        # TRACE path checks belong to Diamond only
        timed = cdc_case(timing_timed=[{"label": "p", "from": "a", "to": "b"}])
        self.assertFalse([name for name in rv.expected_check_names(timed, "quartus") if name.startswith("timing:")])
        self.assertIn("timing:timed:p", rv.expected_check_names(timed, "diamond"))

    def test_generated_scripts_read_the_files(self) -> None:
        case = cdc_case()
        vivado = "\n".join(rv.vivado_checks(case))
        self.assertIn("lm_check_file {lm_util_cdc:file} {source ", vivado)
        self.assertIn("{set_bus_skew 7.300 clk_clk_a_i->clk_clk_b_i from=4 to=4}", vivado)
        with tempfile.TemporaryDirectory() as tmp:
            sdc = Path(tmp) / "case.sdc"
            rv.write_quartus_sdc(sdc, case)
            # the procedural file is a separate SDC_FILE, not part of the case SDC
            self.assertNotIn("lm_util_cdc", sdc.read_text(encoding="utf-8"))
            script = Path(tmp) / "run_quartus.tcl"
            rv.write_quartus_script(script, target("quartus", family="Cyclone V", device="5CSEMA5F31C6"), case, "top", [])
            lines = script.read_text(encoding="utf-8").splitlines()
            sdc_files = [line for line in lines if "SDC_FILE" in line]
            self.assertEqual(len(sdc_files), 2)
            self.assertIn("constraints/quartus/lm_util_cdc.sdc", sdc_files[1])
            sta = (Path(tmp) / "run_quartus_sta.tcl").read_text(encoding="utf-8")
            self.assertIn("::lm_synth::check_file {lm_util_cdc:file} {read_sdc ", sta)
            self.assertIn("report_max_skew", sta)


def quartus_panel(title: str, header: list[str], rows: list[list[str]]) -> str:
    """A Quartus report table panel with aligned columns."""
    widths = [max(len(cell) for cell in column) for column in zip(header, *rows)]
    border = "+" + "+".join("-" * (width + 2) for width in widths) + "+"

    def row(cells: list[str]) -> str:
        return ";" + ";".join(f" {cell.ljust(width)} " for cell, width in zip(cells, widths)) + ";"

    title_line = "; " + title.ljust(len(border) - 4) + " ;"
    return "\n".join(["+" + "-" * (len(border) - 2) + "+", title_line, border, row(header), border, *map(row, rows), border, "", ""])


def quartus_fit(input_register: str = "no", output_register: str = "no") -> str:
    inputs = quartus_panel(
        "Input Pins",
        ["Name", "Pin #", "Input Register", "I/O Standard"],
        [["bit_i", "AB30", input_register, "2.5 V"], ["clk_a_i", "AA26", "no", "2.5 V"]],
    )
    outputs = quartus_panel(
        "Output Pins",
        ["Name", "Pin #", "Output Register", "Output Enable Register", "Slew Rate"],
        [["bit_b_o", "AA28", output_register, "no", "1"]],
    )
    return "Fitter report\n\n" + inputs + outputs


class IoRegisterTest(unittest.TestCase):
    """No synchronizer stage may sit in an I/O register."""

    def test_check_name_for_every_chain_case(self) -> None:
        for tool in ("vivado", "quartus", "diamond", "libero"):
            self.assertIn(rv.NO_IO_REGISTER, rv.expected_check_names(CASES["ccd_resync_2ff"], tool))
            self.assertNotIn(rv.NO_IO_REGISTER, rv.expected_check_names(CASES["lfsr_8"], tool))
        vivado = "\n".join(rv.vivado_checks(CASES["ccd_resync_2ff"]))
        self.assertIn("place_design", vivado)
        self.assertIn(rv.NO_IO_REGISTER, vivado)

    def test_lse_names_of_arrays_of_vectors(self) -> None:
        signals = ["s_data_lmcdc_s1", "s_data_lmcdc_sn"]
        for name in (
            "inst_dut/inst_bus/SLICE_1/inst_dut/inst_bus/s_data_lmcdc_sn_0__i2",
            "inst_dut/inst_pad/SLICE_6/inst_dut/inst_pad/s_data_lmcdc_sn_1[[0__12",
            "inst_dut/inst_pad/SLICE_5/inst_dut/inst_pad/s_data_lmcdc_s1_0__10",
            "inst_dut/inst_bus/s_data_lmcdc_s1_i3",
        ):
            self.assertTrue(rv.netlist_name_matches(name, signals), name)
        for name in ("inst_dut/s_data_lmcdc_src_i1", "inst_dut/s_other_lmcdc_sn_0__i2", "inst_dut/s_data_lmcdc_snx_0"):
            self.assertFalse(rv.netlist_name_matches(name, signals), name)

    def test_quartus_io_registers(self) -> None:
        self.assertEqual(rv.quartus_io_registers(quartus_fit()), ([], ""))
        self.assertEqual(
            rv.quartus_io_registers(quartus_fit(input_register="yes", output_register="yes")),
            (["bit_i(Input Register)", "bit_b_o(Output Register)"], ""),
        )
        _, error = rv.quartus_io_registers(quartus_fit(input_register="maybe"))
        self.assertIn("'maybe' in column Input Register", error)
        _, error = rv.quartus_io_registers(quartus_fit().replace("Output Pins", "Other Pins"))
        self.assertEqual(error, "LM_ERROR: Fitter report has no 'Output Pins' panel")
        text = quartus_fit()
        _, error = rv.quartus_io_registers(text[: text.index("bit_b_o") + 20])
        self.assertTrue(error.startswith("LM_ERROR"), error)

    def test_libero_io_registers(self) -> None:
        rows = textwrap.dedent(
            """\
            | I/O Register Flip-Flops     | {used}    | 732    | 0.00       |
            | -- Input  I/O Flip-Flops    | 0    | 244    | 0.00       |
            | -- Output I/O Flip-Flops    | 0    | 244    | 0.00       |
            | -- Enable I/O Flip-Flops    | 0    | 244    | 0.00       |
            """
        )
        with tempfile.TemporaryDirectory() as tmp:
            case_dir = Path(tmp)
            path = case_dir / "project" / "designer" / "top" / "top_layout_log.log"
            path.parent.mkdir(parents=True)
            self.assertTrue(rv.libero_io_registers(case_dir, "top")[1].startswith("LM_ERROR"))
            head = "I/O Register Combining   : ON\n\nResource Usage\n"
            rows = head + rows
            # a run without I/O register combining proves nothing
            path.write_text(rows.format(used=0).replace(": ON", ": OFF"), encoding="utf-8")
            self.assertIn("I/O Register Combining : ON", rv.libero_io_registers(case_dir, "top")[1])
            path.write_text(rows.format(used=0), encoding="utf-8")
            self.assertEqual(rv.libero_io_registers(case_dir, "top"), (0, ""))
            path.write_text(rows.format(used=2), encoding="utf-8")
            self.assertEqual(rv.libero_io_registers(case_dir, "top"), (2, ""))
            # a duplicated row or a report cut before the last I/O row is rejected
            for text in (rows.format(used=0) * 2, rows.format(used=0).rsplit("| -- Enable", 1)[0]):
                path.write_text(text, encoding="utf-8")
                self.assertTrue(rv.libero_io_registers(case_dir, "top")[1].startswith("LM_ERROR"))


class CdcCaseTest(unittest.TestCase):
    """The synthesis cases of the lm_util_cdc units."""

    def test_diamond_reset_recipe_matches_the_fixture_case(self) -> None:
        text = rv.rel_to_repo(rv.CONSTRAINT_FILES["diamond"]).read_text(encoding="utf-8")
        recipe = 'BLOCK PATH FROM CELL "<consumer reset source>" TO CELL "*_lmcdc_rst*";'
        self.assertIn(f"# {recipe}\n", text)
        case = CASES["cdc_reset_related_block_from"]
        self.assertIn(recipe.replace("<consumer reset source>", "*s_a_q*"), case.options["lpf_lines"])
        self.assertEqual(case.options["preference_checks"][0]["scored"], "positive")

    def test_every_cdc_case_checks_the_constraint_files_and_io_registers(self) -> None:
        for name in ("cdc_bits", "cdc_reset"):
            case = CASES[name]
            self.assertTrue(case.constraint_files, name)
            for tool in ("vivado", "quartus", "libero", "diamond"):
                names = rv.expected_check_names(case, tool)
                self.assertIn(rv.NO_IO_REGISTER, names, (name, tool))
                self.assertTrue(any(check.startswith("constraint:lm_util_cdc:") for check in names) or tool == "diamond", (name, tool))
            # no expected failure: the units must pass every check on every tool
            self.assertEqual(case.options.get("expect_failed_checks", {}), {}, name)
        self.assertEqual(rv.template_commands(CASES["cdc_reset"], "diamond"), [])



DATA = Path(__file__).resolve().parent / "data"
WINDOW_S1 = 'MAXDELAY FROM CELL "*_lmcdc_src*" TO CELL "*_lmcdc_s1*" 7.300000 ns MIN 0.000000 ns DATAPATH_ONLY;'
WINDOW_DST = 'MAXDELAY FROM CELL "*_lmcdc_src*" TO CELL "*_lmcdc_dst*" 7.300000 ns MIN 0.000000 ns DATAPATH_ONLY;'
FIXTURE_ENDPOINTS = ["inst_dut/s_bit_lmcdc_s1_17"] + [f"inst_dut/s_data_lmcdc_dst_i{i}" for i in range(1, 5)]
BITS_ENDPOINTS = [f"inst_dut/inst_bus/s_data_lmcdc_s1[{i}]" for i in range(4)]


class EndpointCoverageTest(unittest.TestCase):
    """The exact registers that the Libero and Diamond templates constrain (real reports)."""

    def smarttime(self) -> str:
        return (DATA / "libero" / "cdc_bits_smarttime_cdc_paths.txt").read_text(encoding="utf-8")

    def test_smarttime_paths_of_the_real_case(self) -> None:
        ok, detail = rv.smarttime_endpoint_check(self.smarttime(), BITS_ENDPOINTS, 7.3)
        self.assertTrue(ok, detail)
        self.assertIn("max=4", detail)
        self.assertIn("min=4", detail)

    def test_smarttime_endpoint_sets_must_match_exactly(self) -> None:
        text = self.smarttime()
        # a missing and an unexpected endpoint
        ok, detail = rv.smarttime_endpoint_check(text, BITS_ENDPOINTS[:3] + ["inst_dut/other_lmcdc_s1[0]"], 7.3)
        self.assertFalse(ok)
        self.assertIn("max_missing=inst_dut/other_lmcdc_s1[0]", detail)
        self.assertIn("max_unexpected=inst_dut/inst_bus/s_data_lmcdc_s1[3]", detail)
        # an endpoint listed in the max analysis only
        lines = text.splitlines()
        cut = "\n".join(line for line in lines if not (line.startswith("Path 4,") and line.endswith(",0.068,0.068")))
        ok, detail = rv.smarttime_endpoint_check(cut + "\n", BITS_ENDPOINTS, 7.3)
        self.assertFalse(ok)
        self.assertIn("min_missing=inst_dut/inst_bus/s_data_lmcdc_s1[1]", detail)

    def test_smarttime_window_values_and_launch_points(self) -> None:
        text = self.smarttime()
        # another bound than the template value
        self.assertIn("required=7.300", rv.smarttime_endpoint_check(text, BITS_ENDPOINTS, 5.0)[1])
        self.assertFalse(rv.smarttime_endpoint_check(text, BITS_ENDPOINTS, 5.0)[0])
        # a min-analysis required time that is not the hold time: no 0 ns minimum delay
        shifted = text.replace(",0.071,0.071", ",0.571,0.071")
        ok, detail = rv.smarttime_endpoint_check(shifted, BITS_ENDPOINTS, 7.3)
        self.assertFalse(ok)
        self.assertIn("min:inst_dut/s_data_lmcdc_src[0]:CLK->inst_dut/inst_bus/s_data_lmcdc_s1[0]:D:required=0.571", detail)
        # a path that does not start at the clock pin of a launch register
        other = text.replace("inst_dut/s_data_lmcdc_src[2]:CLK", "inst_dut/s_other[2]:CLK", 1)
        self.assertIn("max:inst_dut/s_other[2]:CLK", rv.smarttime_endpoint_check(other, BITS_ENDPOINTS, 7.3)[1])

    def test_smarttime_incomplete_or_failed_listings_are_rejected(self) -> None:
        text = self.smarttime()
        for damaged in (
            text.replace("=== end\n", ""),
            text.replace(",From,To,Delay (ns)", ",From,Delay (ns)", 1),
            text.replace("Unable to find Inter-clockdomain set", "Invalid clock name", 1),
            text.replace("=== max clk_clk_a_i clk_clk_b_i 0", "=== max clk_clk_a_i 0"),
            text.replace(",0.369,6.931,", ",0.369,", 1),
            text.replace("Path 1,", "Row 1,", 1),
        ):
            with self.subTest(damaged=damaged[:80]):
                ok, detail = rv.smarttime_endpoint_check(damaged, BITS_ENDPOINTS, 7.3)
                self.assertFalse(ok)
                self.assertTrue(detail.startswith("LM_ERROR"), detail)

    def test_smarttime_path_dump_covers_every_ordered_clock_pair(self) -> None:
        lines = "\n".join(rv.smarttime_path_dump(cdc_case(clocks={"a": 1.0, "b": 2.0, "c": 3.0}), "/r"))
        self.assertIn("{clk_a clk_b clk_a clk_c clk_b clk_a clk_b clk_c clk_c clk_a clk_c clk_b}", lines)
        self.assertIn("-limit_max_paths", lines)
        self.assertEqual(rv.smarttime_path_dump(cdc_case(constraint_roles=["rst"]), "/r"), [])

    def test_smarttime_path_dump_lists_the_input_paths_of_every_clock(self) -> None:
        lines = "\n".join(rv.smarttime_path_dump(cdc_case(clocks={"a": 1.0, "b": 2.0}), "/r"))
        self.assertIn(f"/r/{rv.SMARTTIME_INPUT_PATHS}", lines)
        self.assertIn("foreach lm_clock {clk_a clk_b}", lines)
        self.assertIn("{max external_setup min external_hold}", lines)
        self.assertIn("list_paths -analysis $lm_an -format csv -clock $lm_clock -type $lm_type", lines)

    def test_input_pin_path_has_no_requirement(self) -> None:
        data = DATA / "libero"
        pad = "inst_dut/inst_pad/s_data_lmcdc_s1[0]:D"
        paths = (data / "cdc_bits_smarttime_input_paths.txt").read_text(encoding="utf-8")
        timing = (data / "cdc_bits_smarttime_timing.txt").read_text(encoding="utf-8")
        ok, detail = rv.smarttime_input_check(paths, timing, [pad])
        self.assertTrue(ok, detail)
        self.assertEqual(detail, f"max={pad}:N/C min={pad}:N/C report={pad}:N/C expected={pad}")
        # the pin must be declared, and only that pin
        self.assertFalse(rv.smarttime_input_check(paths, timing, [])[0])
        self.assertFalse(rv.smarttime_input_check(paths, timing, [pad, "inst_dut/x_lmcdc_s1[0]:D"])[0])

    def test_defective_template_gives_the_pin_a_requirement(self) -> None:
        # real outputs of the earlier template, whose s1 window started at the
        # case clocks: SmartTime gave the input pin path the CDC bound, while
        # the coverage report still listed the pin as unconstrained
        old = DATA / "libero" / "defective_cdc_bits"
        pad = "inst_dut/inst_pad/s_data_lmcdc_s1[0]:D"
        self.assertIn("-from [get_clocks {clk_clk_b_i}] -to [get_pins {*_lmcdc_s1*/D}]", (old / "timing.sdc").read_text(encoding="utf-8"))
        coverage = (old / "constraint_coverage.xml").read_text(encoding="utf-8")
        self.assertTrue(rv.libero_unconstrained_check(coverage, "", [pad])[0])
        paths = (old / "smarttime_input_paths.txt").read_text(encoding="utf-8")
        timing = (old / "smarttime_timing.txt").read_text(encoding="utf-8")
        ok, detail = rv.smarttime_input_check(paths, timing, [pad])
        self.assertFalse(ok)
        self.assertEqual(
            detail,
            f"max={pad}:required=7.300/slack=4.359 min={pad}:required=0.062/slack=1.413 report={pad}:required=7.300/slack=4.359 expected={pad}",
        )
        # either source alone fails: the listing with the current report, and the report with the current listing
        current = DATA / "libero"
        self.assertFalse(rv.smarttime_input_check(paths, (current / "cdc_bits_smarttime_timing.txt").read_text(encoding="utf-8"), [pad])[0])
        self.assertFalse(rv.smarttime_input_check((current / "cdc_bits_smarttime_input_paths.txt").read_text(encoding="utf-8"), timing, [pad])[0])

    def test_numeric_slack_without_required_time_fails(self) -> None:
        # the required time removed, the numeric slack kept: in the listing and in the report
        data, old = DATA / "libero", DATA / "libero" / "defective_cdc_bits"
        pad = "inst_dut/inst_pad/s_data_lmcdc_s1[0]:D"
        paths = (data / "cdc_bits_smarttime_input_paths.txt").read_text(encoding="utf-8")
        timing = (data / "cdc_bits_smarttime_timing.txt").read_text(encoding="utf-8")
        old_paths = (old / "smarttime_input_paths.txt").read_text(encoding="utf-8")
        old_timing = (old / "smarttime_timing.txt").read_text(encoding="utf-8")
        row = "Path 1,bit_i,inst_dut/inst_pad/s_data_lmcdc_s1[0]:D,2.941,4.359,2.941,7.300,0.000,2.941"
        self.assertIn(row, old_paths)
        listing = old_paths.replace(row, row.replace(",7.300,", ",,")).replace(
            "Path 1,bit_i,inst_dut/inst_pad/s_data_lmcdc_s1[0]:D,1.475,1.413,1.475,0.062,", "Path 1,bit_i,inst_dut/inst_pad/s_data_lmcdc_s1[0]:D,1.475,1.413,1.475,,"
        )
        ok, detail = rv.smarttime_input_check(listing, timing, [pad])
        self.assertFalse(ok)
        self.assertIn(f"max={pad}:required=N/C/slack=4.359 min={pad}:required=N/C/slack=1.413", detail)
        start = old_timing.index("SET External Setup", old_timing.index("Clock Domain clk_clk_b_i"))
        summary = old_timing.index("  Required (ns):           7.300\n", start)
        report = old_timing[:summary] + old_timing[summary + len("  Required (ns):           7.300\n") :]
        ok, detail = rv.smarttime_input_check(paths, report, [pad])
        self.assertFalse(ok)
        self.assertIn(f"report={pad}:required=N/C/slack=4.359", detail)

    def test_constrained_entry_before_an_nc_entry_fails(self) -> None:
        # the same pin listed twice in one source: a constrained entry, then an N/C entry
        data, old = DATA / "libero", DATA / "libero" / "defective_cdc_bits"
        pad = "inst_dut/inst_pad/s_data_lmcdc_s1[0]:D"
        paths = (data / "cdc_bits_smarttime_input_paths.txt").read_text(encoding="utf-8")
        timing = (data / "cdc_bits_smarttime_timing.txt").read_text(encoding="utf-8")
        nc = "Path 1,bit_i,inst_dut/inst_pad/s_data_lmcdc_s1[0]:D,2.941,,2.941,,0.000,-0.011"
        constrained = "Path 1,bit_i,inst_dut/inst_pad/s_data_lmcdc_s1[0]:D,2.941,4.359,2.941,7.300,0.000,2.941"
        listing = paths.replace(nc, constrained + "\n" + nc.replace("Path 1", "Path 2"))
        ok, detail = rv.smarttime_input_check(listing, timing, [pad])
        self.assertFalse(ok)
        self.assertIn(f"max={pad}:required=7.300/slack=4.359+N/C", detail)
        # in the External Setup set of the timing report
        old_timing = (old / "smarttime_timing.txt").read_text(encoding="utf-8")
        start = old_timing.index("SET External Setup", old_timing.index("Clock Domain clk_clk_b_i"))
        constrained_summary = old_timing[old_timing.index("Path 1\n", start) : old_timing.index("\n\n\nExpanded Path 1", start)]
        start = timing.index("SET External Setup", timing.index("Clock Domain clk_clk_b_i"))
        at = timing.index("Path 1\n", start)
        nc_summary = timing[at : timing.index("\n\n\nExpanded Path 1", start)]
        report = timing[:at] + constrained_summary + "\n\n" + nc_summary.replace("Path 1", "Path 2", 1) + timing[at + len(nc_summary) :]
        ok, detail = rv.smarttime_input_check(paths, report, [pad])
        self.assertFalse(ok)
        self.assertIn(f"report={pad}:required=7.300/slack=4.359+N/C", detail)

    def test_damaged_input_listing_or_report_fails(self) -> None:
        data = DATA / "libero"
        pad = "inst_dut/inst_pad/s_data_lmcdc_s1[0]:D"
        paths = (data / "cdc_bits_smarttime_input_paths.txt").read_text(encoding="utf-8")
        timing = (data / "cdc_bits_smarttime_timing.txt").read_text(encoding="utf-8")
        cases = {
            "cut listing": (paths[: paths.index("=== end")], timing),
            "failed command": (paths.replace("=== max clk_clk_b_i 0", "=== max clk_clk_b_i 1"), timing),
            "repeated block": (paths.replace("=== min clk_clk_b_i 0", "=== max clk_clk_b_i 0"), timing),
            "no header": (paths.replace(",From,To,Delay (ns),Slack (ns),Arrival (ns),Required (ns),Setup (ns),External Setup (ns)\nPath 1,bit_i", "Path 1,bit_i"), timing),
            "internal source": (paths.replace("Path 1,bit_i,", "Path 1,inst_dut/s_x:CLK,"), timing),
            "cut report": (paths, timing[: timing.index("END SET External Setup", timing.index("inst_pad"))]),
        }
        for name, (listing, report) in cases.items():
            with self.subTest(name=name):
                ok, detail = rv.smarttime_input_check(listing, report, [pad])
                self.assertFalse(ok)
                self.assertTrue(detail.startswith("LM_ERROR"), detail)

    def test_coverage_report_of_the_real_case(self) -> None:
        text = (DATA / "libero" / "cdc_bits_constraint_coverage.xml").read_text(encoding="utf-8")
        pad = "inst_dut/inst_pad/s_data_lmcdc_s1[0]:D"
        ok, detail = rv.libero_unconstrained_check(text, "", [pad])
        self.assertTrue(ok, detail)
        pins, error = rv.libero_unconstrained_pins(text)
        self.assertEqual(error, "")
        # the registers that the window constrains are not listed
        self.assertFalse({f"{name}:D" for name in BITS_ENDPOINTS} & (pins["setup"] | pins["hold"]))
        self.assertFalse(rv.libero_unconstrained_check(text, "", [])[0])
        # a window endpoint reported as unconstrained fails
        listed = text.replace(f"<item>{pad}</item>", f"<item>{pad}</item>\n <item>{BITS_ENDPOINTS[0]}:D</item>")
        self.assertFalse(rv.libero_unconstrained_check(listed, "", [pad])[0])
        for damaged in (text[: len(text) // 2], text.replace("<name>Coverage Summary</name>", "<name>Summary</name>")):
            with self.subTest(damaged=len(damaged)):
                ok, detail = rv.libero_unconstrained_check(damaged, "", [pad])
                self.assertFalse(ok)
                self.assertTrue(detail.startswith("LM_ERROR"), detail)
        self.assertEqual(rv.libero_unconstrained_check("", "LM_ERROR: missing", [pad]), (False, "LM_ERROR: missing"))

    def test_trace_endpoints_of_a_real_report(self) -> None:
        analyses, _ = rv.parse_trace(real_trace("cdc_fixture_lse"))
        constraints = [("lm_util_cdc:1", WINDOW_S1, []), ("lm_util_cdc:2", WINDOW_DST, [])]
        ok, detail = rv.diamond_endpoint_check(analyses, constraints, FIXTURE_ENDPOINTS)
        self.assertTrue(ok, detail)
        ok, detail = rv.diamond_endpoint_check(analyses, constraints, FIXTURE_ENDPOINTS[1:])
        self.assertFalse(ok)
        self.assertIn("setup_unexpected=inst_dut/s_bit_lmcdc_s1_17", detail)
        # a window preference that TRACE does not list
        missing = [("lm_util_cdc:1", WINDOW_S1.replace("7.300000", "6.000000"), [])]
        self.assertIn("not_listed", rv.diamond_endpoint_check(analyses, missing, FIXTURE_ENDPOINTS[:1])[1])
        # a score that disagrees with the listed paths
        section = next(s for s in analyses["hold"].sections if "_lmcdc_dst" in s.preference)
        analyses["hold"].sections[analyses["hold"].sections.index(section)] = dataclasses.replace(section, scored=section.scored + 1)
        ok, detail = rv.diamond_endpoint_check(analyses, constraints, FIXTURE_ENDPOINTS)
        self.assertFalse(ok)
        self.assertIn("hold:scored=5:listed=4", detail)
        self.assertTrue(rv.diamond_endpoint_check({}, constraints, FIXTURE_ENDPOINTS)[1].startswith("LM_ERROR"))


class QuartusNetDelayTest(unittest.TestCase):
    """set_net_delay constraints on the fitted design (real report of cdc_clocks)."""

    REPORT = DATA / "quartus" / "cdc_clocks_net_delay.rpt"
    GROUPS = [
        {"bound": 7.3, "pairs": ["inst_dut/s_c_lmcdc_src -> inst_dut/inst_cb/s_data_lmcdc_s1[0]"]},
        {"bound": 7.3, "pairs": [f"inst_dut/s_a_lmcdc_src[{i}] -> inst_dut/inst_am/s_data_lmcdc_s1[{i}]" for i in range(4)]},
        {"bound": 7.3, "pairs": [f"inst_dut/s_m_lmcdc_src[{i}] -> inst_dut/inst_mc/s_data_lmcdc_s1[{i}]" for i in range(2)]},
    ]
    LOG = [
        "set_net_delay -max 7.300 clk_c->clk_clk_b_i from=1 to=1 group=g1",
        "set_net_delay -max 7.300 clk_clk_a_i->clk_m_a+clk_m_b from=4 to=4 group=g2",
        "set_net_delay -max 7.300 clk_m_a+clk_m_b->clk_c from=2 to=2 group=g3",
        "set_max_skew 7.300 clk_clk_a_i->clk_m_a+clk_m_b from=4 to=4 group=g4",
    ]

    def check_text(self, text: str, groups: list | None = None) -> tuple[bool, str]:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "net.rpt"
            path.write_text(text, encoding="utf-8")
            return rv.net_delay_check(path, self.GROUPS if groups is None else groups)

    @staticmethod
    def substitute(text: str, old: str, new: str) -> str:
        """Replace a register name inside a report cell, keeping the column width."""
        index = text.index(old)
        end = text.index(";", index)
        cell = text[index:end]
        assert len(new) <= len(cell)
        return text[:index] + new.ljust(len(cell)) + text[end:]

    def test_real_report_matches_the_declared_pairs(self) -> None:
        ok, detail = rv.net_delay_check(self.REPORT, self.GROUPS)
        self.assertTrue(ok, detail)
        self.assertEqual(detail, "groups=3 expected_groups=3 nets=7 expected_nets=7 negative_slack=0")

    def test_same_clock_substitution_fails(self) -> None:
        # the same-clock pair inst_bb in place of the crossing inst_cb: same bound, same counts
        text = self.REPORT.read_text(encoding="utf-8")
        row = next(line for line in text.splitlines() if line.startswith(";  --") and "inst_cb|s_data_lmcdc_s1[0]" in line)
        changed = self.substitute(row, "lm_synth_cdc_clocks:inst_dut|s_c_lmcdc_src", "lm_synth_cdc_clocks:inst_dut|s_b_lmcdc_src")
        changed = self.substitute(
            changed, "lm_synth_cdc_clocks:inst_dut|lm_util_cdc_bits:inst_cb|s_data_lmcdc_s1[0]", "lm_synth_cdc_clocks:inst_dut|lm_util_cdc_bits:inst_bb|s_data_lmcdc_s1[0]"
        )
        ok, detail = self.check_text(text.replace(row, changed))
        self.assertFalse(ok)
        self.assertIn("missing=7.300 inst_dut/s_c_lmcdc_src -> inst_dut/inst_cb/s_data_lmcdc_s1[0]", detail)
        self.assertIn("unexpected=7.300 inst_dut/s_b_lmcdc_src -> inst_dut/inst_bb/s_data_lmcdc_s1[0]", detail)
        # the bounds and net counts alone, as the earlier check compared them, are unchanged
        self.assertIn("groups=3 expected_groups=3 nets=7 expected_nets=7", detail)
        self.assertEqual(rv.net_delay_groups(self.LOG), [("7.300", 1), ("7.300", 4), ("7.300", 2)])

    def test_duplicated_bus_connection_fails(self) -> None:
        # the net of bit 2 listed twice, in place of the net of bit 1
        lines = self.REPORT.read_text(encoding="utf-8").split("\n")
        bit2 = next(i for i, line in enumerate(lines) if line.startswith(";  --") and "inst_am|s_data_lmcdc_s1[2]" in line)
        bit1 = next(i for i, line in enumerate(lines) if line.startswith(";  --") and "inst_am|s_data_lmcdc_s1[1]" in line)
        lines[bit1] = lines[bit2]
        ok, detail = self.check_text("\n".join(lines))
        self.assertFalse(ok)
        self.assertIn("missing=7.300 inst_dut/s_a_lmcdc_src[1] -> inst_dut/inst_am/s_data_lmcdc_s1[1]", detail)
        self.assertIn("unexpected=7.300 inst_dut/s_a_lmcdc_src[2] -> inst_dut/inst_am/s_data_lmcdc_s1[2]", detail)

    def test_grouping_and_bounds_must_match(self) -> None:
        # the same pairs declared in other groups
        merged = [{"bound": 7.3, "pairs": [pair for group in self.GROUPS for pair in group["pairs"]]}]
        ok, detail = rv.net_delay_check(self.REPORT, merged)
        self.assertFalse(ok)
        self.assertIn("grouping differs", detail)
        other = [dict(group, bound=6.0) if index == 0 else group for index, group in enumerate(self.GROUPS)]
        self.assertFalse(rv.net_delay_check(self.REPORT, other)[0])

    def test_violations_and_damage_fail(self) -> None:
        text = self.REPORT.read_text(encoding="utf-8")
        ok, detail = self.check_text(text.replace(";  --           ; 5.260 ; 7.300    ; 2.040  ;", ";  --           ; -0.26 ; 7.300    ; 7.560  ;"))
        self.assertFalse(ok)
        self.assertIn("negative_slack=1", detail)
        # a net row with another bound than its constraint
        ok, detail = self.check_text(text.replace(";  --           ; 5.260 ; 7.300    ;", ";  --           ; 5.260 ; 7.200    ;"))
        self.assertTrue(detail.startswith("LM_ERROR"), detail)
        self.assertTrue(self.check_text(text[: len(text) // 2])[1].startswith("LM_ERROR"))
        with self.assertRaisesRegex(ValueError, "without a bound"):
            rv.net_delay_groups(["set_net_delay -max x"])

    def test_declarations_are_validated_against_the_log(self) -> None:
        base = {"constraint_files": True, "constraint_roles": ["s1"], "tools": ["quartus"], "constraint_log": {"quartus": self.LOG}}
        rv.validate_expectations("x", {**base, "quartus_net_delays": self.GROUPS})
        for options, message in (
            (base, "needs quartus_net_delays"),
            ({**base, "quartus_net_delays": self.GROUPS[:2]}, "does not match"),
            ({**base, "quartus_net_delays": [{"bound": 7.3, "pairs": ["a -> b", "a -> b"]}, *self.GROUPS[1:]]}, "repeats a pair"),
            ({**base, "quartus_net_delays": [{"bound": 7.3, "pairs": ["a b"]}]}, "source -> destination"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                rv.validate_expectations("x", options)


class ProvenanceTest(unittest.TestCase):
    """Source commit, clean tree and citability of a campaign."""

    @staticmethod
    def git(repo: Path, *args: str) -> None:
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], check=True, capture_output=True)

    TRACKED = {"t1": ["a", "b", "c"], "t2": ["a", "d"]}

    @staticmethod
    def results(statuses: dict[str, dict[str, str]]) -> list[dict]:
        return [{"target": target, "case": case, "status": status} for target, cases in statuses.items() for case, status in cases.items()]

    def passed(self) -> list[dict]:
        return self.results({target: {case: "passed" for case in names} for target, names in self.TRACKED.items()})

    def run_options(self, **changes: object) -> dict:
        return {
            "tracked": self.TRACKED,
            "results": self.passed(),
            "dry_run": False,
            "cases_file": rv.DEFAULT_CASES.resolve(),
            "selection": False,
            "ignore_expected": False,
            "interrupted": "",
            **changes,
        }

    def test_source_state_of_a_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self.assertEqual(rv.source_state(repo), {"commit": "", "clean": False, "changes": None})
            self.git(repo, "init", "-q")
            (repo / "a.txt").write_text("a\n")
            self.git(repo, "add", "a.txt")
            self.git(repo, "commit", "-q", "-m", "a")
            state = rv.source_state(repo)
            self.assertRegex(state["commit"], r"^[0-9a-f]{40}$")
            self.assertTrue(state["clean"])
            (repo / "b.txt").write_text("b\n")
            self.assertEqual(rv.source_state(repo)["changes"], 1)
            self.assertFalse(rv.source_state(repo)["clean"])
            (repo / "b.txt").unlink()
            (repo / "a.txt").write_text("changed\n")
            self.assertFalse(rv.source_state(repo)["clean"])

    def test_only_a_clean_complete_run_is_citable(self) -> None:
        clean = {"commit": "c" * 40, "clean": True, "changes": 0}
        record = rv.campaign_record(clean, clean, **self.run_options())
        self.assertTrue(record["citable"])
        self.assertEqual(record["source_commit"], "c" * 40)
        self.assertTrue(record["source_clean"])
        dirty = {"commit": "c" * 40, "clean": False, "changes": 2}
        moved = {"commit": "d" * 40, "clean": True, "changes": 0}
        cases = [
            ((dirty, clean), {}, "the tree had uncommitted or untracked changes"),
            ((clean, dirty), {}, "the tree had uncommitted or untracked changes"),
            ((clean, moved), {}, "the commit changed during the campaign"),
            (({"commit": "", "clean": False, "changes": None},) * 2, {}, "the source is not a Git checkout"),
            ((clean, clean), {"dry_run": True}, "dry run"),
            ((clean, clean), {"selection": True}, "a case selection (--case or --tag)"),
            ((clean, clean), {"ignore_expected": True}, "--ignore-expected-failures"),
            ((clean, clean), {"interrupted": "SIGTERM"}, "interrupted"),
            ((clean, clean), {"cases_file": Path("/x/cases.toml")}, "a cases file other than tools/synth/cases.toml"),
        ]
        for states, changes, reason in cases:
            with self.subTest(reason=reason):
                record = rv.campaign_record(*states, **self.run_options(**changes))
                self.assertFalse(record["citable"])
                self.assertEqual(record["not_citable_because"], [reason])

    def test_every_tracked_case_must_run_and_pass(self) -> None:
        clean = {"commit": "c" * 40, "clean": True, "changes": 0}
        record = rv.campaign_record(clean, clean, **self.run_options())
        self.assertTrue(record["citable"], record["not_citable_because"])
        self.assertEqual(record["targets"], {"t1": {"tracked": 3, "passed": 3}, "t2": {"tracked": 2, "passed": 2}})
        every = {target: dict.fromkeys(names, "passed") for target, names in self.TRACKED.items()}
        cases = {
            "all skipped": (
                self.results({target: dict.fromkeys(names, "skipped") for target, names in self.TRACKED.items()}),
                ["t1: 3 cases did not pass (skipped: a, b, c)", "t2: 2 cases did not pass (skipped: a, d)"],
            ),
            "all errored on one target": (
                self.results({**every, "t2": {"a": "error", "d": "error"}}),
                ["t2: 2 cases did not pass (error: a, d)"],
            ),
            "one failed case among passes": (
                self.results({**every, "t1": {"a": "passed", "b": "failed", "c": "passed"}}),
                ["t1: 1 cases did not pass (failed: b)"],
            ),
            "a review case": (self.results({**every, "t2": {"a": "review", "d": "passed"}}), ["t2: 1 cases did not pass (review: a)"]),
            "a missing case": (self.results({**every, "t1": {"a": "passed", "c": "passed"}}), ["t1: 2 results for 3 tracked cases, missing b"]),
            "a repeated case": (
                self.passed() + self.results({"t2": {"d": "passed"}}),
                ["t2: 3 results for 2 tracked cases, repeated d"],
            ),
            "an untracked case": (
                self.passed() + self.results({"t2": {"z": "passed"}}),
                ["t2: 3 results for 2 tracked cases, not tracked z"],
            ),
            "a target that was not selected": (
                self.passed() + self.results({"t3": {"a": "passed"}}),
                ["t3: results of a target that was not selected"],
            ),
            "no result": ([], ["t1: 0 results for 3 tracked cases, missing a, b, c", "t2: 0 results for 2 tracked cases, missing a, d"]),
        }
        for name, (results, reasons) in cases.items():
            with self.subTest(name=name):
                record = rv.campaign_record(clean, clean, **self.run_options(results=results))
                self.assertFalse(record["citable"])
                self.assertEqual(record["not_citable_because"], reasons)
        self.assertEqual(rv.campaign_record(clean, clean, **self.run_options(tracked={}, results=[]))["not_citable_because"], ["no target ran"])

    def test_tracked_cases_follow_the_tools_of_each_case(self) -> None:
        target = rv.Target(name="t", tool="quartus", executable="quartus_sh", enabled=True, options={})
        case = cdc_case()
        self.assertTrue(rv.case_applies(target, dataclasses.replace(case, options={**case.options, "tools": ["quartus", "vivado"]})))
        self.assertFalse(rv.case_applies(target, dataclasses.replace(case, options={**case.options, "tools": ["vivado"]})))
        self.assertTrue(rv.case_applies(target, dataclasses.replace(case, options={k: v for k, v in case.options.items() if k != "tools"})))

    def test_summary_records_the_source_and_the_citability(self) -> None:
        clean = {"commit": "c" * 40, "clean": True, "changes": 0}
        dirty = {"commit": "c" * 40, "clean": False, "changes": 3}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            rv.write_summary(out, [], rv.campaign_record(clean, clean, **self.run_options()))
            data = json.loads((out / "summary.json").read_text())
            self.assertEqual(data["results"], [])
            self.assertEqual((data["campaign"]["source_commit"], data["campaign"]["source_clean"], data["campaign"]["citable"]), ("c" * 40, True, True))
            text = (out / "summary.md").read_text()
            self.assertIn(f"Source: commit {'c' * 40}, clean tree", text)
            self.assertIn('Citable in "Verified on": yes', text)
            self.assertIn("Cases passed per target: t1 3/3, t2 2/2", text)
            rv.write_summary(out, [], rv.campaign_record(dirty, clean, **self.run_options()))
            text = (out / "summary.md").read_text()
            self.assertIn("tree with changes (3 at the start)", text)
            self.assertIn('Citable in "Verified on": no (the tree had uncommitted or untracked changes)', text)
            self.assertFalse(json.loads((out / "summary.json").read_text())["campaign"]["citable"])


class DiamondGsrTest(unittest.TestCase):
    """GSR use in the Map report of a design with a reset synchronizer."""

    SUMMARY = "Design Summary\n   Number of registers:     66 out of 24879 (0%)\n   Number of GSRs:  {n} out of 1 (0%)\n"
    SYNPLIFY = (
        "GSR Usage\n---------\n\nGSR Component:\n   The local reset signal 'inst_dut/inst_sync/s_rst_n' of the design has been\n"
        "        inferred as Global Set Reset (GSR). The reset signal used for GSR\n        control is 'inst_dut/inst_sync/s_rst_n'.\n"
    )
    LSE = (
        "GSR Usage\n---------\n\nGSR Component:\n   The Global Set Reset (GSR) resource has been used to implement a global reset\n"
        "        of the design. The reset signal used for GSR control is 's_rst_n'.\n"
    )

    def test_map_reports(self) -> None:
        self.assertEqual(rv.diamond_gsr_check(self.SUMMARY.format(n=0), ""), (True, "gsrs=0 inferred="))
        self.assertEqual(
            rv.diamond_gsr_check(self.SUMMARY.format(n=1) + self.SYNPLIFY, ""), (False, "gsrs=1 inferred=inst_dut/inst_sync/s_rst_n")
        )
        self.assertEqual(rv.diamond_gsr_check(self.SUMMARY.format(n=1) + self.LSE, ""), (False, "gsrs=1 inferred=s_rst_n"))
        self.assertTrue(rv.diamond_gsr_check("Design Summary\n", "")[1].startswith("LM_ERROR"))
        self.assertEqual(rv.diamond_gsr_check("", "LM_ERROR: x"), (False, "LM_ERROR: x"))

    def test_cases_with_a_reset_synchronizer(self) -> None:
        for name in ("cdc_reset", "cdc_reset_fanout", "diamond_rst_default", "cdc_collision"):
            self.assertTrue(rv.has_reset_synchronizer(CASES[name]), name)
            self.assertIn(rv.GSR_CHECK, rv.expected_check_names(CASES[name], "diamond"))
        self.assertFalse(rv.has_reset_synchronizer(CASES["cdc_bits"]))
        self.assertNotIn(rv.GSR_CHECK, rv.expected_check_names(CASES["cdc_reset"], "vivado"))


class ClockLinesTest(unittest.TestCase):
    """Generated and multiplexed clocks of a case, and the exception rows they add."""

    def test_clock_lines_follow_the_port_clocks(self) -> None:
        case = CASES["cdc_clocks"]
        vivado = rv.constraint_clocks(case, "vivado")
        self.assertTrue(vivado[0].startswith("create_clock -name clk_clk_a_i"))
        self.assertTrue(any("-name clk_c " in line for line in vivado))
        self.assertFalse(any("-name clk_c " in line for line in rv.constraint_clocks(case)))
        self.assertEqual(rv.expected_exceptions(case, "vivado"), 2 + 3)
        self.assertEqual(rv.expected_exceptions(case, "quartus"), 6)

    def test_clock_line_options_are_validated(self) -> None:
        base = {"name": "x", "entity": "e", "tools": ["vivado"], "clock_lines": {"vivado": ["create_generated_clock"]}}
        rv.validate_expectations("x", {**base, "clock_line_exceptions": {"vivado": 2}})
        for options, message in (
            ({**base, "tools": None}, "needs tools"),
            ({**base, "tools": ["vivado", "libero"]}, "needs tools"),
            ({**base, "clock_lines": {"libero": ["x"]}, "tools": ["libero"]}, "table of vivado and quartus"),
            ({**base, "clock_line_exceptions": {"quartus": 2}}, "clock_line_exceptions"),
            ({**base, "clock_line_exceptions": {"vivado": 0}}, "clock_line_exceptions"),
        ):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, message):
                rv.validate_expectations("x", {key: value for key, value in options.items() if value is not None})

    def test_unresolved_clock_cases(self) -> None:
        vivado = CASES["neg_cdc_clocks_unresolved"]
        self.assertEqual(vivado.constraint_log("vivado"), [])
        self.assertIn("no clock reaches the register", vivado.expected_failures(["vivado"])["constraint:lm_util_cdc:file:applied"])
        quartus = CASES["neg_cdc_clocks_unresolved_quartus"]
        self.assertEqual(quartus.expected_tool_status, 3)
        self.assertTrue(any("no clock reaches the register" in line for line in quartus.expected_tool_errors))
        # an empty log needs a declared stop of the file
        with self.assertRaisesRegex(ValueError, "constraint_log.vivado"):
            rv.validate_expectations(
                "x", {"name": "x", "entity": "e", "tools": ["vivado"], "constraint_files": True, "constraint_roles": ["s1"], "constraint_log": {"vivado": []}}
            )


if __name__ == "__main__":
    unittest.main()
