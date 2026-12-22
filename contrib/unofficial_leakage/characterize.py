#!/usr/bin/env python3
# Copyright 2026 kanhao100
# SPDX-License-Identifier: Apache-2.0
"""UNOFFICIAL: static leakage of every mcu7t5v0 cell from the open PDK device models, without the simulator gmin floor.

Reads the installed official Liberty file for the cell list, input states and pin directions, simulates each state with
ngspice and writes one CSV row per official leakage_power() group:

  official_pW  value in the official file
  model_pW     PDK models with junction gmin 1e-12 S, plus the empty-cell term 2e-12 S x V^2 (should match official_pW)
  device_pW    PDK models with gmin 1e-16 S (transistor leakage only)
  well_pW      empty-cell current of the official file above 2e-12 S x V^2, as a function of cell width
  new_pW       device_pW + well_pW

Storage cells: the official groups do not give the stored value. Both values are simulated and averaged; the extremes are
in device_min_pW / device_max_pW.

Usage: characterize.py --pdk .../gf180mcuD --lib tt_025C_1v80 --out leakage_tt_025C_1v80.csv [-j 8] [--cells REGEX]
Needs ngspice (tested with version 36) and Python 3 only.
"""
import argparse
import csv
import itertools
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCL = "gf180mcu_fd_sc_mcu7t5v0"
CORNER = {"tt": "typical", "ff": "ff", "ss": "ss"}
SUPPLY = ("VDD", "VNW", "VPW", "VSS")
HEIGHT = 3.92                                   # um, cell height
G_FLOOR, G_DEVICE, G_CHECK = 1e-12, 1e-16, 1e-15
SETTLE = 2e-3                                   # s, storage cells: time for internal nodes to settle


# ---------------------------------------------------------------------------------------------------- Liberty and SPICE
def read_lib(path):
    """{cell: {area, outputs, groups: [(when or None, W)]}} in file order."""
    text = path.read_text(errors="replace")
    unit = re.search(r'leakage_power_unit\s*:\s*"?1([munp]?)W', text).group(1)
    scale = {"": 1.0, "m": 1e-3, "u": 1e-6, "n": 1e-9, "p": 1e-12}[unit]
    part = re.split(r'\n\s*cell\s*\(\s*"?(\w+)"?\s*\)\s*\{', text)
    cells = {}
    for name, body in zip(part[1::2], part[2::2]):
        groups = []
        for g in re.findall(r"leakage_power\s*\(\s*\)\s*\{(.*?)\}", body, re.S):
            when = re.search(r'when\s*:\s*"([^"]*)"', g)
            groups.append((when.group(1) if when else None,
                           float(re.search(r'value\s*:\s*"?([-+.\deE]+)', g).group(1)) * scale))
        pins = re.findall(r'\n\s*pin\s*\(\s*"?(\w+)"?\s*\)\s*\{.*?direction\s*:\s*"?(\w+)', body, re.S)
        cells[name] = {"area": float(re.search(r"area\s*:\s*([\d.]+)", body).group(1)), "groups": groups,
                       "outputs": {p for p, d in pins if d == "output"}}
    return cells


class Spice:
    debug = bool(os.environ.get("LEAK_DEBUG"))

    def __init__(self, pdk, corner, temp, vdd, work):
        self.v, self.temp, self.corner, self.work = vdd, temp, corner, Path(work)
        src = Path(pdk) / "libs.tech/ngspice"
        for f in ("sm141064.ngspice", "sm141064_mim.ngspice", "smbb000149.ngspice", "design.ngspice"):
            s = (src / f).read_text()
            # ngspice 36 rejects the BSIM4 instance parameter mulu0; it is exactly 1 (the default) without mismatch.
            s = re.sub(r"\s*mulu0='1-mis_k\*sw_stat_mismatch'", "", s)
            (self.work / f).write_text(s)
        self.cells = Path(pdk) / f"libs.ref/{SCL}/spice/{SCL}.spice"
        self.pins = {m[1]: m[2].split() for m in re.finditer(r"^\.SUBCKT\s+(\S+)\s+(.*)$", self.cells.read_text(), re.M | re.I)}

    def run(self, body, gmin):
        head = [f"* {SCL} leakage", f".include {self.work}/design.ngspice", f".lib {self.work}/sm141064.ngspice {self.corner}",
                f".lib {self.work}/sm141064.ngspice diode_{self.corner}",      # antenna cell
                f".include {self.cells}", f".temp {self.temp:g}",
                f".option gmin={gmin:g} abstol=1e-18 vntol=1e-9 reltol=1e-6 itl1=500 itl2=500"]
        with tempfile.NamedTemporaryFile("w", suffix=".cir", delete=False, dir=self.work) as f:
            f.write("\n".join(head + body + [".end", ""]))
        try:
            r = subprocess.run(["ngspice", "-b", f.name], capture_output=True, text=True, timeout=600, cwd=self.work)
        finally:
            os.unlink(f.name)
        out = r.stdout + r.stderr
        bad = re.search(r"Error on line|unknown parameter|singular matrix|Timestep too small|no convergence|aborted", out, re.I)
        if bad and self.debug:
            print(out[-2000:], file=sys.stderr)
        val = {k.lower(): float(x) for k, x in re.findall(r"^\s*(\w+)\s*=\s*([-+.\deE]+)", out, re.M)}
        return None if bad else val

    def instance(self, k, cell, drive):
        """Own VDD / VNW sources per instance, so that several states share one deck."""
        node = {"VDD": f"d{k}", "VNW": f"n{k}", "VPW": "0", "VSS": "0"}
        conn = [node.get(p) or (f"i{k}_{p}" if p in drive else f"o{k}_{p}") for p in self.pins[cell]]
        return [f"Vd{k} d{k} 0 {self.v}", f"Vn{k} n{k} 0 {self.v}", f"X{k} {' '.join(conn)} {cell}"]


# --------------------------------------------------------------------------------------------------------------- states
def kind(cell):
    n = cell.split("__")[1]
    return ("empty" if re.match(r"fill|endcap", n) else "storage" if re.match(r"s?dff|lat|icg", n) else "static")


def static_job(sp, cell, ins, states, gmin):
    body = []
    for k, st in enumerate(states):
        body += sp.instance(k, cell, ins)
        body += [f"Vi{k}_{p} i{k}_{p} 0 {sp.v if b else 0}" for p, b in zip(ins, st)]
    n = range(len(states))
    body += [".control", "op"] + [f"let s{k} = -{sp.v}*(i(vd{k})+i(vn{k}))" for k in n] + [f"print s{k}" for k in n] + [".endc"]
    r = sp.run(body, gmin)
    return [None if r is None else (r[f"s{k}"], None, 0.0) for k in n]


def preload(cell, ins, st, q):
    """Piecewise input values that store q first and then reach the state st without another capture edge."""
    n = cell.split("__")[1]
    goal = dict(zip(ins, st))
    wave = {p: [(0, 1 if p in ("RN", "SETN") else 0), (60e-6, goal[p])] for p in ins}
    clk, open_level = (("E", 1) if n.startswith("lat") else ("CLKN", 1) if "CLKN" in ins else ("CLK", 0))
    data = "E" if n.startswith("icg") else "D"
    wave[clk] = [(0, open_level), (20e-6, 1 - open_level), (40e-6, goal[clk])]
    wave[data] = [(0, q), (60e-6, goal[data])]
    return wave


def storage_job(sp, cell, ins, items, gmin):
    body = []
    for k, (st, q) in enumerate(items):
        body += sp.instance(k, cell, ins)
        for p, pts in preload(cell, ins, st, q).items():
            w, last = [(0.0, pts[0][1])], pts[0][1]
            for t, b in pts[1:]:
                if b != last:
                    w += [(t, last), (t + 50e-9, b)]
                    last = b
            body.append(f"Vi{k}_{p} i{k}_{p} 0 PWL(" + " ".join(f"{t:.9g} {b * sp.v:.6g}" for t, b in w) + ")")
    n = range(len(items))
    save = " ".join(f"i(vd{k}) i(vn{k}) v(o{k}_Q)" for k in n)
    body += [".control", f"save {save}", f"tran 1u {SETTLE:g}"]
    for k in n:
        for tag, a, b in (("a", 0.55, 0.75), ("b", 0.8, 1.0)):
            body += [f"meas tran {s}{tag}{k} avg i(v{s}{k}) from={a * SETTLE:g} to={b * SETTLE:g}" for s in "dn"]
        body.append(f"meas tran q{k} find v(o{k}_Q) at={SETTLE:g}")
    r = sp.run(body + [".endc"], gmin)
    if r is None:
        return [None for _ in n]
    out = []
    for k in n:
        early, late = (-sp.v * (r[f"d{t}{k}"] + r[f"n{t}{k}"]) for t in "ab")
        out.append((late, int(r[f"q{k}"] > sp.v / 2), abs(late - early) / max(abs(late), 1e-18)))
    return out


def solve(sp, job):
    """Run one deck. If it does not converge, run its states one by one, then retry a storage cell at gmin 1e-15 S."""
    fn, cell, ins, items, gmin = job
    out = fn(sp, cell, ins, items, gmin)
    if None in out and len(items) > 1:
        out = [solve(sp, (fn, cell, ins, [x], gmin))[0] for x in items]
    elif None in out and fn is storage_job and gmin == G_DEVICE:
        r = fn(sp, cell, ins, items, G_CHECK)[0]
        out = [r and r[:3] + (f"gmin {G_CHECK:g} used",)]
    return out


def matches(when, ins, st):
    want = {t.lstrip("!"): 0 if t.startswith("!") else 1 for t in re.split(r"\s*&\s*", when.strip("() "))}
    unknown = set(want) - set(ins)
    if unknown:
        raise ValueError(f"unexpected pins {unknown} in {when!r}")
    return all(st[ins.index(p)] == b for p, b in want.items())


# ----------------------------------------------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pdk", required=True, type=Path, help="installed PDK variant, e.g. .../gf180mcuD")
    ap.add_argument("--lib", default="tt_025C_1v80")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--cells", default=".", help="regular expression on the cell name")
    ap.add_argument("-j", "--jobs", type=int, default=os.cpu_count())
    a = ap.parse_args()
    t0 = time.time()
    proc, temp, volt = a.lib.split("_")
    v, temp = float(volt.replace("v", ".")), float(temp.rstrip("C").replace("n", "-"))
    lib = read_lib(a.pdk / f"libs.ref/{SCL}/lib/{SCL}__{a.lib}.lib")
    floor = 2 * G_FLOOR * v * v

    # Empty cells: supply current above the 2e-12 S floor, linear in the cell width.
    pts = [(c["area"] / HEIGHT, c["groups"][0][1] / v - 2 * G_FLOOR * v) for n, c in lib.items() if re.search(r"__fill_\d+$", n)]
    mx, my = (sum(x) / len(pts) for x in zip(*pts))
    slope = sum((x - mx) * (y - my) for x, y in pts) / sum((x - mx) ** 2 for x, _ in pts)
    well = lambda c: max(0.0, v * (my + slope * (lib[c]["area"] / HEIGHT - mx)))

    work = tempfile.TemporaryDirectory(prefix="gf180leak_")
    sp = Spice(a.pdk, CORNER[proc], temp, v, work.name)
    jobs, todo = [], [c for c in lib if re.search(a.cells, c)]
    inputs = {}
    for c in todo:
        ins = inputs[c] = [p for p in sp.pins[c] if p not in SUPPLY and p not in lib[c]["outputs"]]
        states = list(itertools.product((0, 1), repeat=len(ins)))
        if kind(c) == "static":
            jobs += [(static_job, c, ins, states[i:i + 32], g) for g in (G_FLOOR, G_DEVICE, G_CHECK) for i in range(0, len(states), 32)]
        elif kind(c) == "storage":
            items = [(s, q) for s in states for q in (0, 1)]
            jobs += [(storage_job, c, ins, items[i:i + 4], g) for g in (G_FLOOR, G_DEVICE) for i in range(0, len(items), 4)]
    jobs.sort(key=lambda j: j[0] is static_job)           # long transients first
    res = {}
    with ThreadPoolExecutor(a.jobs) as pool:
        for n, (job, out) in enumerate(zip(jobs, pool.map(lambda j: solve(sp, j), jobs))):
            for item, r in zip(job[3], out):
                res[job[1], job[4], item] = r
            if (n + 1) % 200 == 0:
                print(f"  {n + 1} / {len(jobs)} decks, {time.time() - t0:.0f} s", file=sys.stderr, flush=True)

    notes = []

    def value(c, st, gmin):
        """[W] for one full input state (two entries for storage cells)."""
        if kind(c) == "static":
            r = res[c, gmin, st]
            if gmin == G_DEVICE:
                alt = res[c, G_CHECK, st]
                if r is None or r[0] < 0 or (alt and r[0] > alt[0] + 1e-15):
                    # The solver left the 1e-16 S solution (floating node): use the 1e-15 S one.
                    notes.append((c, f"gmin {G_CHECK:g} used", 0.0))
                    r = alt
            if r is None:
                raise RuntimeError(f"{c} {st}: no solution at gmin {gmin:g} (set LEAK_DEBUG=1 for the ngspice output)")
            return [0.0 if -1e-20 < r[0] < 0 else r[0]]          # round-off on cells without a DC path
        two = [res[c, gmin, (st, q)] for q in (0, 1)]
        if None in two:
            raise RuntimeError(f"{c} {st}: no solution at gmin {gmin:g}")
        for q, r in enumerate(two):
            if len(r) > 3:
                notes.append((c, r[3], 0.0))
            if r[2] > 0.02:
                notes.append((c, f"not fully settled at gmin {gmin:g}", 100 * r[2]))
        goal = dict(zip(inputs[c], st))
        forced = 0 in (goal.get("RN", 1), goal.get("SETN", 1))
        holds = "dff" in c or ("__lat" in c and not goal["E"])
        if holds and not forced and [r[1] for r in two] != [0, 1]:
            raise RuntimeError(f"{c} {st}: stored value not reached, Q = {[r[1] for r in two]}")
        return [r[0] for r in two]

    rows = []
    for c in todo:
        ins, part = inputs[c], []
        for when, w in lib[c]["groups"]:
            if kind(c) == "empty":
                part.append([c, when or "", w, w, 0.0, 0.0, 0.0, max(0.0, w - floor)])
                continue
            if when is None and len(lib[c]["groups"]) > 1:
                part.append(None)                         # default group: maximum over the states, as in the official file
                continue
            sts = [s for s in itertools.product((0, 1), repeat=len(ins)) if when is None or matches(when, ins, s)]
            m = [x for s in sts for x in value(c, s, G_FLOOR)]
            d = [x for s in sts for x in value(c, s, G_DEVICE)]
            part.append([c, when or "", w, sum(m) / len(m) + floor + well(c), sum(d) / len(d), min(d), max(d), well(c)])
        for i, p in enumerate(part):
            if p is None:
                known = [x for x in part if x]
                top = lambda k: max(x[k] for x in known)
                part[i] = [c, "", lib[c]["groups"][i][1], top(3), top(4), top(5), top(6), known[0][7]]
        rows += part
    a.out.parent.mkdir(parents=True, exist_ok=True)
    with a.out.open("w", newline="\n") as f:
        out = csv.writer(f, lineterminator="\n")
        out.writerow("cell when official_pW model_pW device_pW device_min_pW device_max_pW well_pW new_pW".split())
        for c, when, *x in rows:
            if min(x) < 0:
                raise RuntimeError(f"negative leakage: {c} {when} {x}")
            x = [y + 0.0 for y in x]                      # no "-0"
            out.writerow([c, when] + [f"{y * 1e12:.6g}" for y in x] + [f"{(x[2] + x[5]) * 1e12:.6g}"])
    work.cleanup()
    print(f"{len(todo)} cells, {len(rows)} groups, {len(jobs)} decks, {time.time() - t0:.0f} s")
    for key in sorted({n[:2] for n in notes}):
        drift = [n[2] for n in notes if n[:2] == key]
        print(f"  note: {key[0].split('__')[1]}: {key[1]}" + (f", up to {max(drift):.1f} %" if max(drift) else ""))


if __name__ == "__main__":
    main()
