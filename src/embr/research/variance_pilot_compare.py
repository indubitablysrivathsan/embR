"""Numerical comparison of two pilot output folders (determinism check). Run-specific metadata (the run id) is ignored; numbers are compared with a relative tolerance."""
from __future__ import annotations

import csv
import math
from pathlib import Path


def _run_id(d: Path) -> str:
    return d.name.split("variance_pilot_", 1)[-1]


def _eq(a: str, b: str, rel_tol: float) -> tuple[bool, float]:
    if a == b:
        return True, 0.0
    try:
        x, y = float(a), float(b)
    except ValueError:
        return False, math.inf
    if math.isnan(x) and math.isnan(y):
        return True, 0.0
    if math.isnan(x) or math.isnan(y):
        return False, math.inf
    rel = abs(x - y) / max(abs(x), abs(y), 1e-300)
    return rel <= rel_tol, rel


def compare_runs(dir_a: Path, dir_b: Path, rel_tol: float = 1e-12) -> list[dict]:
    dir_a, dir_b = Path(dir_a), Path(dir_b)
    ra, rb = _run_id(dir_a), _run_id(dir_b)
    names = sorted({p.name for p in dir_a.iterdir()} | {p.name for p in dir_b.iterdir()})
    out = []
    for n in names:
        pa, pb = dir_a / n, dir_b / n
        rec = dict(file=n, status="", n_rows_a=0, n_rows_b=0, n_cells=0, n_mismatches=0, max_rel_diff=0.0, first_mismatch="", record_a="", record_b="")
        if not pa.exists() or not pb.exists():
            rec["status"] = "only_in_a" if pa.exists() else "only_in_b"
            out.append(rec)
            continue
        if n.endswith(".md"):
            ta = pa.read_text(encoding="utf-8").replace(ra, "<RUN>")
            tb = pb.read_text(encoding="utf-8").replace(rb, "<RUN>")
            rec["status"] = "identical" if ta == tb else "different"
            rec["n_mismatches"] = 0 if ta == tb else 1
            out.append(rec)
            continue
        with open(pa, newline="", encoding="utf-8") as fa, open(pb, newline="", encoding="utf-8") as fb:
            A, B = list(csv.reader(fa)), list(csv.reader(fb))
        rec["n_rows_a"], rec["n_rows_b"] = len(A) - 1, len(B) - 1
        if A[:1] != B[:1]:
            rec.update(status="different", n_mismatches=1, first_mismatch=f"header {A[:1]} vs {B[:1]}")
        elif len(A) != len(B):
            rec.update(status="different", n_mismatches=abs(len(A) - len(B)), first_mismatch="row count")
        else:
            exact = True
            for i, (x, y) in enumerate(zip(A[1:], B[1:]), 1):
                for j, (u, v) in enumerate(zip(x, y)):
                    rec["n_cells"] += 1
                    u, v = u.replace(ra, "<RUN>"), v.replace(rb, "<RUN>")
                    ok, rel = _eq(u, v, rel_tol)
                    if u != v:
                        exact = False
                    if not ok:
                        rec["n_mismatches"] += 1
                        if not rec["first_mismatch"]:
                            rec["first_mismatch"] = f"row {i}, column {A[0][j]}: {u!r} vs {v!r}"
                            rec["record_a"] = "; ".join(f"{h}={c}" for h, c in zip(A[0], x))
                            rec["record_b"] = "; ".join(f"{h}={c}" for h, c in zip(A[0], y))
                    elif rel > rec["max_rel_diff"]:
                        rec["max_rel_diff"] = rel
                    if math.isinf(rel) and not ok:
                        rec["max_rel_diff"] = math.inf
            rec["status"] = "different" if rec["n_mismatches"] else ("identical" if exact else "numerically_equal")
            if rec["n_mismatches"] and sorted(tuple(c.replace(ra, "<RUN>") for c in r) for r in A[1:]) == sorted(tuple(c.replace(rb, "<RUN>") for c in r) for r in B[1:]):
                rec["first_mismatch"] += " [same rows, different order; still reported as different]"
        out.append(rec)
    return out
