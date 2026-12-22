# SPDX-License-Identifier: Apache-2.0

"""Tests of tools/check_cdc_attrs.py on the real units and on modified copies."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "tools"))

import check_cdc_attrs as cca  # noqa: E402

BITS = ROOT_DIR / "src" / "lm_util_cdc_bits.vhd"
RESET = ROOT_DIR / "src" / "lm_util_cdc_reset.vhd"


def errors_of(text: str, name: str = "unit.vhd") -> list[str]:
    return cca.check_text(name, text)[0]


class CheckCdcAttrsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.bits = BITS.read_text(encoding="utf-8")
        self.reset = RESET.read_text(encoding="utf-8")

    def replaced(self, old: str, new: str, text: str | None = None) -> str:
        text = self.bits if text is None else text
        self.assertEqual(text.count(old), 1, old)
        return text.replace(old, new)

    def test_real_units_pass(self) -> None:
        self.assertEqual(cca.check_files(sorted((ROOT_DIR / "src").glob("lm_util_cdc_*.vhd"))), [])
        self.assertEqual(cca.main([]), 0)

    def test_missing_attribute(self) -> None:
        text = self.replaced("  attribute syn_useioff of s_data_lmcdc_sn        : signal is false;\n", "")
        self.assertEqual(errors_of(text), ["unit.vhd: s_data_lmcdc_sn lacks syn_useioff false"])

    def test_wrong_value(self) -> None:
        text = self.replaced('attribute iob of s_data_lmcdc_s1                : signal is "FALSE";', 'attribute iob of s_data_lmcdc_s1 : signal is "TRUE";')
        self.assertEqual(errors_of(text), ['unit.vhd: s_data_lmcdc_s1 has iob "TRUE", expected "FALSE"'])

    def test_identification_on_later_stage(self) -> None:
        text = self.replaced(
            '"-name AUTO_SHIFT_REGISTER_RECOGNITION OFF; -name DONT_MERGE_REGISTER ON; -name PRESERVE_REGISTER ON";',
            '"-name SYNCHRONIZER_IDENTIFICATION FORCED; -name AUTO_SHIFT_REGISTER_RECOGNITION OFF; " &\n    "-name DONT_MERGE_REGISTER ON; -name PRESERVE_REGISTER ON";',
        )
        [error] = errors_of(text)
        self.assertIn("s_data_lmcdc_sn has altera_attribute", error)

    def test_keep_on_dst_is_rejected(self) -> None:
        text = self.replaced(
            "  signal s_data_lmcdc_sn : t_stages;\n",
            "  signal s_data_lmcdc_sn : t_stages;\n  signal s_cap_lmcdc_dst : std_logic;\n",
        )
        text = self.replaced(
            "begin\n\n  assert g_width",
            '  attribute keep of s_cap_lmcdc_dst : signal is "TRUE";\n'
            '  attribute altera_attribute of s_cap_lmcdc_dst : signal is "-name DONT_MERGE_REGISTER ON; -name PRESERVE_REGISTER ON";\n'
            "  attribute syn_preserve of s_cap_lmcdc_dst : signal is true;\n"
            "  attribute syn_allow_retiming of s_cap_lmcdc_dst : signal is false;\n"
            "  attribute syn_replicate of s_cap_lmcdc_dst : signal is false;\n"
            "begin\n\n  assert g_width",
            text,
        )
        self.assertEqual(errors_of(text), ["unit.vhd: s_cap_lmcdc_dst must not carry keep (role _lmcdc_dst)"])

    def test_unknown_role_and_port_token(self) -> None:
        text = self.replaced("    src_data_i : in  std_logic_vector", "    src_lmcdc_s1_i : in  std_logic_vector")
        text = text.replace("<= src_data_i;", "<= src_lmcdc_s1_i;")
        text = self.replaced("signal s_data_lmcdc_s1 ", "signal s_data_lmcdc_s2 ", text).replace("s_data_lmcdc_s1", "s_data_lmcdc_s2")
        errors = errors_of(text)
        self.assertIn("unit.vhd: 'src_lmcdc_s1_i' is not a signal named s_<name>_lmcdc_<s1|sn|src|dst|rst>", errors)
        self.assertIn("unit.vhd: 's_data_lmcdc_s2' is not a signal named s_<name>_lmcdc_<s1|sn|src|dst|rst>", errors)

    def test_attribute_on_other_signal(self) -> None:
        text = self.replaced(
            "begin\n\n  assert g_width",
            '  attribute async_reg of s_other : signal is "TRUE";\nbegin\n\n  assert g_width',
        )
        self.assertEqual(errors_of(text), ["unit.vhd: attribute async_reg is set on 's_other', which is not an _lmcdc_ signal"])

    def test_tokens_in_comments_are_ignored(self) -> None:
        text = self.bits + "\n-- s_x_lmcdc_bad is only a comment\n"
        self.assertEqual(errors_of(text), [])

    def test_declaration_block_missing_or_different(self) -> None:
        text = self.replaced("  -- lmcdc attribute declarations: end\n", "")
        self.assertIn("unit.vhd: no single attribute declaration block between the lmcdc markers", errors_of(text))
        text = self.replaced("  attribute iob                : string;\n", "  attribute iob : boolean;\n")
        self.assertIn("unit.vhd: declaration block differs (missing=[] extra=[] wrong_type=['iob'])", errors_of(text))

    def test_blocks_must_be_identical_across_units(self) -> None:
        reset = self.replaced("  -- AMD Vivado\n", "  -- Vivado\n", self.reset)
        with tempfile.TemporaryDirectory() as tmp:
            bits_path = Path(tmp) / "lm_util_cdc_bits.vhd"
            reset_path = Path(tmp) / "lm_util_cdc_reset.vhd"
            bits_path.write_text(self.bits, encoding="utf-8")
            reset_path.write_text(reset, encoding="utf-8")
            self.assertEqual(
                cca.check_files([bits_path, reset_path]),
                ["the attribute declaration blocks are not identical across units: lm_util_cdc_bits.vhd; lm_util_cdc_reset.vhd"],
            )

    def test_no_units(self) -> None:
        self.assertEqual(cca.check_files([]), ["no lm_util_cdc_* unit found"])

    def test_exactly_one_token_per_identifier(self) -> None:
        text = self.bits.replace("s_data_lmcdc_sn", "s_data_lmcdc_src_lmcdc_sn")
        self.assertIn("unit.vhd: 's_data_lmcdc_src_lmcdc_sn' contains more than one reserved _lmcdc_ token", errors_of(text))

    def test_token_reserved_in_labels_and_instances(self) -> None:
        text = self.replaced("  gen_sync : if", "  gen_lmcdc_s1 : if")
        text = text.replace("end generate gen_sync;", "end generate gen_lmcdc_s1;")
        self.assertIn("unit.vhd: 'gen_lmcdc_s1' is not a signal named s_<name>_lmcdc_<s1|sn|src|dst|rst>", errors_of(text))

    def test_multi_target_specifications_are_parsed(self) -> None:
        # one specification for both stage signals is the same as two
        text = self.replaced('  attribute async_reg of s_data_lmcdc_s1          : signal is "TRUE";\n', "")
        text = self.replaced('  attribute async_reg of s_data_lmcdc_sn          : signal is "TRUE";\n',
                             '  attribute async_reg of s_data_lmcdc_s1, s_data_lmcdc_sn : signal is "TRUE";\n', text)
        self.assertEqual(errors_of(text), [])
        # a non-token signal in the list is still rejected
        wrong = text.replace("of s_data_lmcdc_s1, s_data_lmcdc_sn :", "of s_data_lmcdc_s1, s_data_lmcdc_sn, s_other :")
        self.assertEqual(errors_of(wrong), ["unit.vhd: attribute async_reg is set on 's_other', which is not an _lmcdc_ signal"])
        # and a duplicate through the list too
        twice = self.replaced('  attribute async_reg of s_data_lmcdc_sn          : signal is "TRUE";\n',
                              '  attribute async_reg of s_data_lmcdc_sn, s_data_lmcdc_s1 : signal is "TRUE";\n')
        self.assertIn("unit.vhd: attribute async_reg is set twice on s_data_lmcdc_s1", errors_of(twice))

    def test_all_and_others_are_rejected(self) -> None:
        for target in ("all", "others"):
            with self.subTest(target=target):
                text = self.replaced("begin\n\n  assert g_width", f'  attribute syn_keep_x of {target} : signal is true;\nbegin\n\n  assert g_width')
                self.assertEqual(errors_of(text), [])  # an attribute the block does not declare is not checked
                text = self.replaced("begin\n\n  assert g_width", f'  attribute keep of {target} : signal is "TRUE";\nbegin\n\n  assert g_width')
                self.assertEqual(
                    errors_of(text),
                    [f"unit.vhd: attribute keep is set on '{target}': name every _lmcdc_ signal, never all or others"],
                )

    def test_reserved_token_outside_the_units(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            unit = Path(tmp) / "lm_util_cdc_bits.vhd"
            other = Path(tmp) / "lm_util_other.vhd"
            unit.write_text(self.bits, encoding="utf-8")
            other.write_text("-- s_x_lmcdc_s1 in a comment is fine\narchitecture rtl of x is\n  signal s_q_lmcdc_rst : std_logic;\nbegin\n  inst_lmcdc_rst_wrap : entity work.y;\nend rtl;\n", encoding="utf-8")
            self.assertEqual(
                cca.check_files([unit, other]),
                [
                    "lm_util_other.vhd: 'inst_lmcdc_rst_wrap' uses the reserved token _lmcdc_ outside an lm_util_cdc_* unit (R150)",
                    "lm_util_other.vhd: 's_q_lmcdc_rst' uses the reserved token _lmcdc_ outside an lm_util_cdc_* unit (R150)",
                ],
            )


if __name__ == "__main__":
    unittest.main()
