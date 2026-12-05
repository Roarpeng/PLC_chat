"""AF V3.0 OB Numbering Allocator: ``[uu][ee][t]``.

Automation Framework V3.0 numbering (docs/31 §0). The AF V1.2 allocator in
``plc_engine/af/af_numbering.py`` is on the greenfield zero-diff freeze list
(docs/greenfield/02-architecture.md §2.3), so the V3.0 rules live here and
only borrow its ``AfObNumbers`` record.

Formula: OB Number = [uu][ee][t] (5 digits)
  uu = Unit index + 10 (unit_idx 0..22 -> 11..32)
  ee = EM index (00 = EM0 general, 01..99 = EM m)
  t  = OB Type offset:
       - For Unit:
           2 = Startup (uu002, e.g. 11002)
           3 = Main    (uu003, e.g. 11003)
           4 = ProDiag (uu004, e.g. 11004)
       - For EM m (ee=00..99):
           6 = Startup (uuee6, e.g. 11016 for EM1)
           7 = Main    (uuee7, e.g. 11017 for EM1)
           8 = ProDiag (uuee8, e.g. 11018 for EM1)
  S7-1500 OB number ceiling: 32767

System Level OBs:
  CentralFunctions: Startup=100, Main=1, ProDiag=250
  Safety:           ProDiag=251
  Global:           Main=252
"""

from __future__ import annotations

from typing import Literal

from ..af_numbering import AfObNumbers

MAX_V3_UNIT_INDEX = 22
MAX_S7_OB_NUMBER = 32767

SYSTEM_OBS_V3: dict[str, dict[str, int]] = {
    "CentralFunctions": {"Startup": 100, "Main": 1, "ProDiag": 250},
    "Safety": {"ProDiag": 251},
    "Global": {"Main": 252},
}


def get_v3_unit_ob_numbers(unit_idx: int) -> AfObNumbers:
    """Calculate AF V3.0 OB numbers ``[uu]00[t]`` for Unit ``0..22`` (``uu = unit_idx + 10``)."""
    if not (0 <= unit_idx <= MAX_V3_UNIT_INDEX):
        raise ValueError(f"unit_idx must be between 0 and {MAX_V3_UNIT_INDEX} in AF V3.0, got {unit_idx}")
    base = (unit_idx + 10) * 1000
    return AfObNumbers(
        startup=base + 2,
        main=base + 3,
        prodiag=base + 4,
    )


def get_v3_em_ob_numbers(unit_idx: int, em_idx: int) -> AfObNumbers:
    """Calculate AF V3.0 OB numbers ``[uu][ee][t]`` for EM ``0..99`` (``uu = unit_idx + 10``)."""
    if not (0 <= unit_idx <= MAX_V3_UNIT_INDEX):
        raise ValueError(f"unit_idx must be between 0 and {MAX_V3_UNIT_INDEX} in AF V3.0, got {unit_idx}")
    if not (0 <= em_idx <= 99):
        raise ValueError(f"em_idx must be between 0 and 99 in AF V3.0, got {em_idx}")
    base = (unit_idx + 10) * 1000 + em_idx * 10
    if base + 8 > MAX_S7_OB_NUMBER:
        raise ValueError(
            f"AF V3.0 OB number {base + 8} for Unit {unit_idx} EM {em_idx} exceeds S7-1500 limit {MAX_S7_OB_NUMBER}"
        )
    return AfObNumbers(
        startup=base + 6,
        main=base + 7,
        prodiag=base + 8,
    )


def validate_af_v3_ob_number(
    number: int,
    layer: Literal["system", "unit", "em"],
    unit_idx: int = 1,
    em_idx: int = 1,
) -> bool:
    """Verify whether an OB number matches the AF V3.0 ``[uu][ee][t]`` standard."""
    if layer == "unit":
        expected = get_v3_unit_ob_numbers(unit_idx)
        return number in (expected.startup, expected.main, expected.prodiag)
    elif layer == "em":
        expected = get_v3_em_ob_numbers(unit_idx, em_idx)
        return number in (expected.startup, expected.main, expected.prodiag)
    elif layer == "system":
        return any(number in obs.values() for obs in SYSTEM_OBS_V3.values())
    return False
