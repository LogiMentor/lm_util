# SPDX-License-Identifier: Apache-2.0

"""Check the CDC attributes of the lm_util_cdc_* units (coding standard R150 to R152).

Every unit must contain the same attribute declaration block, between the
lines "-- lmcdc attribute declarations: begin" and "-- lmcdc attribute
declarations: end". Every identifier that contains "_lmcdc_" must be a
signal named s_<name>_lmcdc_<role> with a known role and exactly one
token, and every such signal must carry exactly the attribute set of its
role, with the exact values. Nothing else may carry an attribute that the
block declares; an attribute specification may name several signals, but
never "all" or "others". The other VHDL files of src/ may not contain the
reserved token "_lmcdc_" in any identifier (rule R150).

Usage: python tools/check_cdc_attrs.py [FILE ...]
(default: src/*.vhd; files named lm_util_cdc_*.vhd are CDC units)
"""

from __future__ import annotations

import re
import sys
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_GLOB = "src/*.vhd"
UNIT_GLOB = "lm_util_cdc_*.vhd"

BLOCK_BEGIN = "-- lmcdc attribute declarations: begin"
BLOCK_END = "-- lmcdc attribute declarations: end"

# the declaration block, as it must appear in every unit (comments included)
DECLARATIONS = {
    "async_reg": "string",
    "shreg_extract": "string",
    "iob": "string",
    "keep": "string",
    "altera_attribute": "string",
    "syn_preserve": "boolean",
    "syn_srlstyle": "string",
    "syn_allow_retiming": "boolean",
    "syn_replicate": "boolean",
    "syn_useioff": "boolean",
}

_QUARTUS_KEEP = "-name DONT_MERGE_REGISTER ON; -name PRESERVE_REGISTER ON"
_QUARTUS_CHAIN = "-name AUTO_SHIFT_REGISTER_RECOGNITION OFF; " + _QUARTUS_KEEP
_SYNPLIFY_KEEP = {"syn_preserve": "true", "syn_allow_retiming": "false", "syn_replicate": "false"}
_CHAIN = {
    "async_reg": '"TRUE"',
    "shreg_extract": '"no"',
    "iob": '"FALSE"',
    **_SYNPLIFY_KEEP,
    "syn_srlstyle": '"registers"',
    "syn_useioff": "false",
}

# attribute -> value (a string literal with its quotes, or a bare literal)
ROLE_ATTRIBUTES: dict[str, dict[str, str]] = {
    "s1": {**_CHAIN, "altera_attribute": f'"-name SYNCHRONIZER_IDENTIFICATION FORCED; {_QUARTUS_CHAIN}"'},
    "sn": {**_CHAIN, "altera_attribute": f'"{_QUARTUS_CHAIN}"'},
    "rst": {**_CHAIN, "altera_attribute": f'"-name SYNCHRONIZER_IDENTIFICATION FORCED_IF_ASYNCHRONOUS; {_QUARTUS_CHAIN}"'},
    "src": {"keep": '"TRUE"', "altera_attribute": f'"{_QUARTUS_KEEP}"', **_SYNPLIFY_KEEP},
    # never keep on _lmcdc_dst (R154)
    "dst": {"altera_attribute": f'"{_QUARTUS_KEEP}"', **_SYNPLIFY_KEEP},
}

TOKEN = re.compile(r"(?i)\w*_lmcdc_\w*")
TOKEN_SIGNAL = re.compile(r"s_\w+_lmcdc_(s1|sn|src|dst|rst)")
SIGNAL_DECL = re.compile(r"(?is)\bsignal\s+([\w\s,]+?)\s*:")
ATTRIBUTE_DECL = re.compile(r"(?is)\battribute\s+(\w+)\s*:\s*(\w+)\s*;")
# an attribute specification: the entity name list is parsed by check_text
ATTRIBUTE_SPEC = re.compile(r'(?is)\battribute\s+(\w+)\s+of\s+([^:;]+?)\s*:\s*(\w+)\s+is\s+((?:"[^"]*"|[^;"])*);')
TOKEN_MARK = "_lmcdc_"


def strip_comments(text: str) -> str:
    """The text without VHDL comments; '--' inside a string literal is kept."""
    lines = []
    for line in text.splitlines():
        in_string = False
        cut = len(line)
        for index, char in enumerate(line):
            if char == '"':
                in_string = not in_string
            elif not in_string and line.startswith("--", index):
                cut = index
                break
        lines.append(line[:cut])
    return "\n".join(lines)


def attribute_value(text: str) -> str:
    """The value of an attribute specification: concatenated string literals keep one pair of quotes."""
    text = text.strip()
    parts = [part.strip() for part in text.split("&")]
    if len(parts) > 1 or text.startswith('"'):
        if not all(re.fullmatch(r'"[^"]*"', part) for part in parts):
            return text
        return '"' + "".join(part[1:-1] for part in parts) + '"'
    return text.lower()


def declaration_block(text: str) -> tuple[str | None, str]:
    """(block, error): the lines between the markers, with trailing spaces removed."""
    lines = [line.rstrip() for line in text.splitlines()]
    begins = [index for index, line in enumerate(lines) if line.strip().startswith(BLOCK_BEGIN)]
    ends = [index for index, line in enumerate(lines) if line.strip() == BLOCK_END]
    if len(begins) != 1 or len(ends) != 1 or ends[0] < begins[0]:
        return None, "no single attribute declaration block between the lmcdc markers"
    return "\n".join(lines[begins[0] : ends[0] + 1]), ""


def check_text(name: str, text: str) -> tuple[list[str], str | None]:
    """(errors, declaration block) of one unit."""
    errors: list[str] = []
    block, error = declaration_block(text)
    if error:
        errors.append(f"{name}: {error}")
    code = strip_comments(text)

    if block is not None:
        declared = {attr.lower(): kind.lower() for attr, kind in ATTRIBUTE_DECL.findall(strip_comments(block))}
        if declared != DECLARATIONS:
            missing = sorted(set(DECLARATIONS) - set(declared))
            extra = sorted(set(declared) - set(DECLARATIONS))
            wrong = sorted(attr for attr in set(declared) & set(DECLARATIONS) if declared[attr] != DECLARATIONS[attr])
            errors.append(f"{name}: declaration block differs (missing={missing} extra={extra} wrong_type={wrong})")
    outside = [attr for attr, _ in ATTRIBUTE_DECL.findall(code)]
    if block is not None and len(outside) != len(ATTRIBUTE_DECL.findall(strip_comments(block))):
        errors.append(f"{name}: attributes are declared outside the lmcdc declaration block")

    signals: set[str] = set()
    for names in SIGNAL_DECL.findall(code):
        signals.update(item.strip().lower() for item in names.split(",") if item.strip())
    tokens = {match.lower() for match in TOKEN.findall(code)}
    for token in sorted(tokens):
        if token.count(TOKEN_MARK) != 1:
            errors.append(f"{name}: '{token}' contains more than one reserved _lmcdc_ token")
        elif not TOKEN_SIGNAL.fullmatch(token):
            errors.append(f"{name}: '{token}' is not a signal named s_<name>_lmcdc_<s1|sn|src|dst|rst>")
        elif token not in signals:
            errors.append(f"{name}: '{token}' is not declared as a signal (ports, records and aliases may not carry a token)")

    specs: dict[str, dict[str, str]] = {}
    for attr, target_list, kind, value in ATTRIBUTE_SPEC.findall(code):
        attr = attr.lower()
        if attr not in DECLARATIONS:
            continue
        targets = [item.strip().lower() for item in target_list.split(",")]
        if any(target in ("all", "others") for target in targets):
            errors.append(f"{name}: attribute {attr} is set on '{target_list.strip()}': name every _lmcdc_ signal, never all or others")
            continue
        for target in targets:
            if not re.fullmatch(r"\w+", target):
                errors.append(f"{name}: attribute {attr} has an entity name that is not a simple name: '{target}'")
                continue
            if kind.lower() != "signal" or target not in tokens:
                errors.append(f"{name}: attribute {attr} is set on '{target}', which is not an _lmcdc_ signal")
                continue
            if attr in specs.setdefault(target, {}):
                errors.append(f"{name}: attribute {attr} is set twice on {target}")
            specs[target][attr] = attribute_value(value)

    for token in sorted(tokens):
        role = TOKEN_SIGNAL.fullmatch(token)
        if role is None or token not in signals:
            continue
        expected = ROLE_ATTRIBUTES[role.group(1)]
        actual = specs.get(token, {})
        for attr in sorted(set(expected) | set(actual)):
            if attr not in actual:
                errors.append(f"{name}: {token} lacks {attr} {expected[attr]}")
            elif attr not in expected:
                errors.append(f"{name}: {token} must not carry {attr} (role _lmcdc_{role.group(1)})")
            elif actual[attr] != expected[attr]:
                errors.append(f"{name}: {token} has {attr} {actual[attr]}, expected {expected[attr]}")
    return errors, block


def check_other_text(name: str, text: str) -> list[str]:
    """Errors of a VHDL file that is not a CDC unit: no identifier may contain the reserved token."""
    found = sorted({match.lower() for match in TOKEN.findall(strip_comments(text))})
    return [f"{name}: '{token}' uses the reserved token _lmcdc_ outside an lm_util_cdc_* unit (R150)" for token in found]


def is_unit(path: Path) -> bool:
    return path.match(UNIT_GLOB)


def check_files(paths: list[Path]) -> list[str]:
    errors: list[str] = []
    units = [path for path in paths if is_unit(path)]
    if not units:
        return ["no lm_util_cdc_* unit found"]
    blocks: dict[str, list[str]] = {}
    for path in paths:
        name = path.name
        if not is_unit(path):
            errors.extend(check_other_text(name, path.read_text(encoding="utf-8")))
            continue
        file_errors, block = check_text(name, path.read_text(encoding="utf-8"))
        errors.extend(file_errors)
        if block is not None:
            blocks.setdefault(block, []).append(name)
    if len(blocks) > 1:
        groups = "; ".join(", ".join(names) for names in blocks.values())
        errors.append(f"the attribute declaration blocks are not identical across units: {groups}")
    return errors


def main(argv: list[str]) -> int:
    paths = [Path(arg) for arg in argv] if argv else sorted(ROOT_DIR.glob(DEFAULT_GLOB))
    errors = check_files(paths)
    for error in errors:
        print(f"ERROR: {error}")
    if errors:
        return 1
    units = [path.name for path in paths if is_unit(path)]
    print(f"CDC attributes are consistent in {len(units)} unit(s): {', '.join(units)}; {len(paths) - len(units)} other file(s) without _lmcdc_")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
