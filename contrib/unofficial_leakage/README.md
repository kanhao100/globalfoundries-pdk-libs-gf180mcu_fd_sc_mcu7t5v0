# Unofficial 25 °C leakage estimates for `gf180mcu_fd_sc_mcu7t5v0`

**Not foundry data and not measured on silicon.** These are ngspice estimates from the open PDK device models. The
official Liberty files in this repository are unchanged.

## Why

In the official 25 °C and -40 °C Liberty files, the `leakage_power` values are almost entirely a numerical floor
consistent with a simulator `gmin` of 1e-12 S, not transistor leakage. Empty cells without any transistor report exactly
2e-12 S × VDD². See
[issue #3](https://github.com/fossi-foundation/globalfoundries-pdk-libs-gf180mcu_fd_sc_mcu7t5v0/issues/3).

This is irrelevant when dynamic power dominates. It matters for always-on circuits in the nanowatt range.

## Use

```bash
python3 apply.py <PDK>/libs.ref/gf180mcu_fd_sc_mcu7t5v0/lib/gf180mcu_fd_sc_mcu7t5v0__tt_025C_1v80.lib \
    leakage_tt_025C_1v80.csv gf180mcu_fd_sc_mcu7t5v0__tt_025C_1v80__unofficial_leakage.lib
```

The output is the official file with only the leakage values replaced, plus a comment that marks it as modified. Timing,
internal power and capacitances are untouched. The generated file is not stored here because it is 20 MB.

To repeat the simulations (ngspice 36, Python 3, about 3 minutes on 14 threads):

```bash
python3 characterize.py --pdk <PDK> --lib tt_025C_1v80 --out leakage_tt_025C_1v80.csv
```

`<PDK>` is the installed `gf180mcuD` folder. The data were made with open_pdks `54435919`.

## Method

Every input state of all 229 cells is simulated with the cell netlists and BSIM4 models of the PDK.

| CSV column | Meaning |
|---|---|
| `official_pW` | value in the official file |
| `model_pW` | models with junction gmin 1e-12 S, plus the empty-cell value; should reproduce `official_pW` |
| `device_pW` | models with gmin 1e-16 S: transistor leakage |
| `device_min_pW`, `device_max_pW` | the two stored values of a storage cell |
| `well_pW` | empty-cell current above 2e-12 S × VDD², from the official fill cells (about 0.001 pW) |
| `new_pW` | `device_pW + well_pW`, the value that `apply.py` writes |

The official groups do not state the stored value of a flip-flop or latch. `new_pW` is the average over both. Groups
without `when` keep the official convention, the maximum over the states.

## Result at tt, 25 °C, 1.8 V

For cells other than fill, tap, tie and antenna cells, the new values are typically 2.3 % of the official ones
(5th to 95th percentile: 0.8 % to 4.1 %).

## Checks

| Check | Groups | `model_pW` / `official_pW` |
|---|---:|---|
| Combinational cells, tt 25 °C 1.8 V | 2,043 | 0.992 – 1.010 |
| Storage cells, state set by the inputs, tt 25 °C 1.8 V | 468 | 0.998 – 1.006 |
| Combinational cells, ff 125 °C 1.98 V (23-cell sample) | 109 | 0.997 – 1.000 |
| Storage cells, state set by the inputs, ff 125 °C 1.98 V (sample) | 24 | 0.999 – 1.000 |

The ff 125 °C library is the important check, because real leakage dominates there and the floor is only a few percent
([data](validation_ff_125C_1v98.csv)). In that library, each of the 24 sampled states in which a storage cell holds its
value matches the simulation of **one** of the two stored values within 0.2 %. The average that is used here differs from
the official value by up to 28 %.

## Known gaps

- At 25 °C the official values of states in which a storage cell holds its value (336 groups) are up to 2.6× higher than
  `model_pW` for either stored value. The cause is not known. It does not enter `new_pW`.
- `hold` with `Z` = 1 and three of the six `antenna` groups are not reproduced either.
- `nor4_2`, `nor4_4`, `oai33_*` and `or4_4` needed gmin 1e-15 S to converge. This adds about 4 %, at most 14 %, to their
  values. For all other cells the remaining gmin adds less than 2 %.
- Four input states of `dffnsnq_*` were still drifting by up to 4 % at the end of the 2 ms simulation.
- The netlists are schematic level: no layout parasitics. No mismatch and no other process corners.
- The models are checked against the foundry library at 125 °C. At 25 °C they are an extrapolation.
- Only `tt_025C_1v80` is provided. The -40 °C libraries have the same floor, but the simulations are less stable there.

## License

Apache-2.0, as the rest of this repository.
