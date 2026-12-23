<!-- SPDX-License-Identifier: Apache-2.0 -->

# Archived Diamond TRACE Reports

TRACE reports (`reports/trace.twr`) written by the vendor synthesis runner
with Diamond 3.14.0.75.2 on `LFE5U-25F-6BG381C`. The unit tests of
`tools/tests/test_run_vendor_synth.py` validate them and derive cut, spliced
and edited copies that the runner must reject.

| File | Case | Synthesis |
| --- | --- | --- |
| `cdc_fixture_lse.twr` | `cdc_fixture_constraints` | LSE |
| `rst_related_block_cell_lse.twr` | `diamond_rst_related_block_cell` | LSE |
| `rst_gsr_off_synplify.twr` | `diamond_rst_gsr_off` | Synplify Pro |
| `rst_gsr_off_no_block_synplify.twr` | `diamond_rst_gsr_off_no_block` | Synplify Pro |

The reports are unchanged except for the device-loading line, where the
Diamond installation directory is written as `<diamond>`. They keep the
trailing spaces that TRACE writes, so `.gitattributes` excludes this
directory from whitespace checks.
