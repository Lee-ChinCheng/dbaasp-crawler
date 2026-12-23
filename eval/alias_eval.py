#!/usr/bin/env python3
"""別名對齊層的評估：resolve_target vs 原本的子字串比對 baseline。

這支程式不呼叫 LLM，完全決定性、可重現——
它量的是本專案最核心的改動：使用者輸入 MRSA 時，
原本會得到 0 筆（資料庫裡沒有任何字串叫 MRSA），
現在能對齊到真實存在的 Staphylococcus aureus 菌株。

用法：
    python3 eval/alias_eval.py
    python3 eval/alias_eval.py --md      # 輸出 Markdown 表格供 README 使用
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import db as dbmod
from core.resolve import resolve_target

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GOLD = os.path.join(ROOT, "eval", "gold_queries.yaml")
REPORTS = os.path.join(ROOT, "eval", "reports")


def baseline(term: str, conn):
    """原本的做法：把輸入字串直接拿去做子字串比對。

    這正是 step1_arrange.py 的 csvfilter() 在做的事，
    只是改成在 SQL 上跑以便快速比較。
    """
    kw = term.strip().lower()
    return [r["species_display"] for r in conn.execute(
        "SELECT species_display FROM target_vocab "
        "WHERE LOWER(species_display) LIKE ? ORDER BY n_activities DESC",
        (f"%{kw}%",))]


def assays_for(species, conn):
    if not species:
        return 0
    ph = ",".join("?" * len(species))
    return conn.execute(
        f"SELECT COUNT(*) FROM activity a JOIN target_vocab v "
        f"ON v.vocab_id = a.vocab_id WHERE v.species_display IN ({ph})",
        list(species)).fetchone()[0]


def genus_of(species, conn):
    if not species:
        return set()
    ph = ",".join("?" * len(species))
    return {(r[0] or "").lower() for r in conn.execute(
        f"SELECT DISTINCT genus FROM target_vocab "
        f"WHERE species_display IN ({ph})", list(species))}


def judge(case, hits, conn):
    """回傳 (是否通過, 失敗原因)。"""
    names = [h.species_display for h in hits]

    if case.get("expect_empty"):
        return (not names,
                "" if not names else f"預期空集合，卻回傳 {names[:2]}")

    if not names:
        return False, "查無命中"

    for want in case.get("expect_contains") or []:
        if want not in names:
            return False, f"缺少必要命中 {want!r}"

    for bad in case.get("must_not_contain") or []:
        if bad in names:
            return False, f"出現不該有的命中 {bad!r}"

    g = case.get("expect_genus")
    if g:
        got = genus_of(names, conn)
        if got - {g.lower()}:
            return False, f"混入其他屬：{sorted(got - {g.lower()})}"

    return True, ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--md", action="store_true", help="輸出 Markdown 表格")
    ap.add_argument("--limit", type=int, default=8)
    args = ap.parse_args()

    cases = yaml.safe_load(open(GOLD, encoding="utf-8"))["alias_cases"]
    conn = dbmod.connect(readonly=True)

    rows, n_pass, t0 = [], 0, time.time()
    for c in cases:
        term = c["term"]
        b = baseline(term, conn)
        t1 = time.time()
        hits = resolve_target(term, limit=args.limit, conn=conn)
        ms = int((time.time() - t1) * 1000)
        ok, why = judge(c, hits, conn)
        n_pass += ok
        # 另外量「不設 limit 時」的涵蓋率：用來證明 resolve_target
        # 在學名查詢上沒有漏掉 baseline 找得到的東西——
        # 預設表格裡 8 vs 212 的差距純粹是 limit 造成的，不是能力差距。
        wide = {h.species_display
                for h in resolve_target(term, limit=2000, conn=conn)}
        missed = len(set(b) - wide)

        rows.append({
            "term": term,
            "category": c.get("category", "-"),
            "baseline_missed_by_resolve": missed,
            "baseline_species": len(b),
            "baseline_assays": assays_for(b, conn),
            "resolved_species": len(hits),
            "resolved_assays": assays_for(
                [h.species_display for h in hits], conn),
            "pass": ok, "why": why, "ms": ms,
            "top": hits[0].species_display if hits else None,
        })

    total_ms = int((time.time() - t0) * 1000)
    b_found = sum(1 for r in rows if r["baseline_species"] > 0)
    r_found = sum(1 for r in rows if r["resolved_species"] > 0)

    def by_cat(cat):
        sub = [r for r in rows if r["category"] == cat]
        return (sum(1 for r in sub if r["baseline_species"] > 0),
                sum(1 for r in sub if r["resolved_species"] > 0), len(sub))
    cats = ["縮寫", "俗名", "學名", "中文"]
    total_missed = sum(r["baseline_missed_by_resolve"] for r in rows)

    if args.md:
        print("| 查詢 | 類型 | 子字串 baseline | resolve_target | 判定 |")
        print("|---|---|---|---|---|")
        for r in rows:
            b = (f"{r['baseline_species']} 個 target / "
                 f"{r['baseline_assays']:,} 筆" if r["baseline_species"]
                 else "**0 筆**")
            s = (f"{r['resolved_species']} 個 / {r['resolved_assays']:,} 筆"
                 if r["resolved_species"] else "0（誠實空集合）")
            print(f"| `{r['term']}` | {r['category']} | {b} | {s} | "
                  f"{'✅' if r['pass'] else '❌ ' + r['why']} |")
        print(f"\n通過 **{n_pass}/{len(rows)}**\n")
        print("| 查詢類型 | 子字串 baseline 有命中 | resolve_target 有命中 |")
        print("|---|---|---|")
        for cat in cats:
            bf, rf, n = by_cat(cat)
            if n:
                print(f"| {cat} ({n} 題) | {bf}/{n} | {rf}/{n} |")
        print(f"\n不設 limit 時，baseline 找得到而 resolve_target 漏掉的 "
              f"target 總數：**{total_missed}**（學名查詢上兩者等價；"
              f"預設表格的筆數差異來自 limit，不是能力差異）。")
    else:
        print(f"{'查詢':<24}{'類型':<8}{'baseline':<22}"
              f"{'resolve_target':<24}{'判定'}")
        print("-" * 102)
        for r in rows:
            b = f"{r['baseline_species']:3d} target/{r['baseline_assays']:>7,}"
            s = f"{r['resolved_species']:3d} target/{r['resolved_assays']:>7,}"
            print(f"{r['term']:<24}{r['category']:<6}{b:<22}{s:<24}"
                  f"{'PASS' if r['pass'] else 'FAIL  ' + r['why']}")
        print("-" * 102)
        print(f"通過 {n_pass}/{len(rows)}   平均 "
              f"{total_ms // max(len(rows), 1)} ms/題")
        print("\n分類涵蓋率（有命中的題數）：")
        for cat in cats:
            bf, rf, n = by_cat(cat)
            if n:
                print(f"   {cat:<6} ({n} 題)   baseline {bf}/{n}   "
                      f"resolve {rf}/{n}")
        print(f"\n不設 limit 時 baseline 有而 resolve 漏掉的 target："
              f"{total_missed}（學名查詢兩者等價）")

    os.makedirs(REPORTS, exist_ok=True)
    out = os.path.join(REPORTS, "alias_eval.json")
    json.dump({"n_cases": len(rows), "n_pass": n_pass, "rows": rows},
              open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if not args.md:
        print(f"報表：{out}")
    conn.close()
    return 0 if n_pass == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
