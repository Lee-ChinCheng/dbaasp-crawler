#!/usr/bin/env python3
"""匯出兩個資料來源序列不一致的 peptide，供人工覆核。

兩個來源：
  A = dbaasp_dw/Monomer_10-50aa.csv     （總表，一個檔案 18,460 列）
  B = mono10-50/<web_id>.csv            （個別檔，每個 peptide 一個）

實測 45 筆不一致，其中大多數只是端點殘基被總表標成 X，
但有數筆是真正的衝突（長度不同、D/L 構型標示不同），需要領域判斷。
本程式預設只匯出「需人工判斷」那幾筆；--all 可匯出全部 45 筆。

用法：
    python3 scripts/export_seq_conflicts.py            # 只匯出需覆核的
    python3 scripts/export_seq_conflicts.py --all      # 全部 45 筆
"""
from __future__ import annotations

import argparse
import csv
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import db as dbmod
from core.ids import peptide_url

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "other")

HEADER = ["DBAASP_ID", "檔名_個別CSV", "NAME", "SYNTHESIS_TYPE",
          "N_TERMINUS", "C_TERMINUS",
          "序列_總表", "長度_總表", "序列_個別CSV", "長度_個別CSV",
          "差異類型", "需人工判斷", "DBAASP連結"]


def classify(a: str, b: str) -> tuple[str, bool]:
    """回傳 (差異類型, 是否需人工判斷)。a=總表, b=個別CSV"""
    if len(a) != len(b):
        return f"長度不同 ({len(a)} vs {len(b)})", True
    d = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
    if all(a[i].lower() == b[i].lower() for i in d):
        return f"僅大小寫 ({len(d)} 處)", False
    if len(d) > 1:
        return f"{len(d)} 處殘基不同", True
    i = d[0]
    pos = "首位" if i == 0 else ("末位" if i == len(a) - 1 else f"第 {i+1} 位")
    # 總表標 X 代表「未指定/非標準殘基」，個別 CSV 給出具體殘基：
    # 這類資訊量差異可機械判定，不需人工介入。
    if a[i].upper() == "X" and b[i].upper() != "X":
        return f"{pos}：總表為 X，個別 CSV 有具體殘基 ({b[i]})", False
    if b[i].upper() == "X" and a[i].upper() != "X":
        return f"{pos}：個別 CSV 為 X，總表有具體殘基 ({a[i]})", False
    return f"{pos}殘基衝突 ({a[i]} vs {b[i]})", True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="匯出全部 45 筆")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    conn = dbmod.connect(readonly=True)
    rows = conn.execute(
        "SELECT web_id, numeric_id, name, synthesis_type, n_terminus, "
        "c_terminus, sequence, sequence_detail FROM peptide "
        "WHERE sequence_conflict = 1 ORDER BY numeric_id").fetchall()

    out = []
    for r in rows:
        a, b = r["sequence"], r["sequence_detail"]
        kind, need = classify(a, b)
        if not args.all and not need:
            continue
        out.append([
            r["web_id"], f"{r['web_id']}.csv",
            r["name"] or "", r["synthesis_type"] or "",
            r["n_terminus"] or "", r["c_terminus"] or "",
            a, len(a), b, len(b), kind, "是" if need else "否",
            peptide_url(r["web_id"]),
        ])

    name = ("sequence_conflicts_all.csv" if args.all
            else "sequence_conflicts_review.csv")
    path = args.out or os.path.join(OUT_DIR, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        w.writerows(out)

    print(f"不一致總數：{len(rows)} 筆")
    print(f"本次匯出：{len(out)} 筆 → {path}")
    for o in out:
        print(f"  {o[0]:14s} {o[10]}")
    conn.close()


if __name__ == "__main__":
    main()
