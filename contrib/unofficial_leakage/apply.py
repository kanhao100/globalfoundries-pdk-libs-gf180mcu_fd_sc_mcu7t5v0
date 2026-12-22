#!/usr/bin/env python3
# Copyright 2026 kanhao100
# SPDX-License-Identifier: Apache-2.0
"""UNOFFICIAL: copy an official mcu7t5v0 Liberty file and replace only its leakage_power() values with the CSV's new_pW.

Usage: apply.py official.lib leakage.csv output.lib
The official file is only read. Everything outside the leakage values, and one comment after the license header, is
kept byte for byte; the script checks this before it writes.
"""
import csv
import re
import sys
from pathlib import Path

NOTE = """/*
 * MODIFIED, UNOFFICIAL FILE - not foundry data, not measured on silicon.
 * Only the leakage_power() values differ from the official file. They are ngspice estimates from the open PDK
 * device models without the 1e-12 S simulator floor. See contrib/unofficial_leakage/README.md.
 */
"""
GROUP = re.compile(r"leakage_power\s*\(\s*\)\s*\{.*?\}", re.S)
VALUE = re.compile(r'(value\s*:\s*"?)([-+.\deE]+)')
CELL = re.compile(r'\n\s*cell\s*\(\s*"?(\w+)"?\s*\)\s*\{')


def main():
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    src, table, dst = map(Path, sys.argv[1:])
    if dst.exists() and dst.samefile(src):
        sys.exit("refusing to overwrite the official file")
    text = src.read_bytes().decode("latin-1")
    unit = {"mW": 1e9, "uW": 1e6, "nW": 1e3, "pW": 1.0}[re.search(r'leakage_power_unit\s*:\s*"?1(\w+)', text).group(1)]
    rows = list(csv.DictReader(table.open()))
    starts = [(m.start(), m.group(1)) for m in CELL.finditer(text)]
    out, pos, k = [], 0, 0
    for g in GROUP.finditer(text):
        cell = [n for s, n in starts if s < g.start()][-1]
        when = re.search(r'when\s*:\s*"([^"]*)"', g.group(0))
        row = rows[k] if k < len(rows) else sys.exit("the CSV has fewer rows than the library has leakage groups")
        val = VALUE.search(g.group(0))
        # The row must belong to this group and come from this very library.
        old = float(val.group(2)) * unit
        if (row["cell"], row["when"]) != (cell, when.group(1) if when else "") or abs(old - float(row["official_pW"])) > 2e-5 * old:
            sys.exit(f"row {k + 2} does not match {cell} {when and when.group(1)} {old:.6g} pW: {row}")
        out += [text[pos:g.start() + val.start(2)], f"{float(row['new_pW']) / unit:.6e}"]
        pos = g.start() + val.end(2)
        k += 1
    if k != len(rows):
        sys.exit(f"{len(rows)} CSV rows, but {k} leakage groups")
    new = "".join(out) + text[pos:]
    blank = lambda t: GROUP.sub(lambda g: VALUE.sub(r"\1#", g.group(0), count=1), t)
    if blank(new) != blank(text):
        sys.exit("internal error: something other than a leakage value changed")
    at = new.index("*/") + 3
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes((new[:at] + NOTE + new[at:]).encode("latin-1"))
    print(f"{dst}: {k} leakage values replaced in {len(starts)} cells")


if __name__ == "__main__":
    main()
