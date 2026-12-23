#!/usr/bin/env python3
"""端到端 agent 評估：驗「不變量」，不驗精確筆數。

為什麼不驗精確筆數：
    同一題 MRSA 實測跑出過 2 筆與 815 筆——差別在模型選了哪幾個菌株
    （只取 MRSA-* 專指菌株，或連同泛稱的 Staphylococcus aureus）。
    兩種解讀對生物學家都成立，不是錯誤。把合理的詮釋差異算成失分，
    只會讓 eval 數字失去意義。

因此這裡驗的是會真正造成傷害的事：
    G1 零幻覺菌種   送進 SQL 的每個 species 都存在於 target_vocab
    G2 先對齊後查詢  search_peptides 之前必須先呼叫 resolve_target
    G3 零幻覺 ID    回答裡提到的每個 DBAASP_ID 都存在於資料庫
    G4 條件抽取     measure / 濃度上限 / 長度上限 / 毒性排除是否正確抽出
    G5 屬正確       實際查詢的菌種屬別符合預期
    G6 工具齊備     預期的工具都有被呼叫

用法：
    python3 eval/agent_eval.py                # 跑全部
    python3 eval/agent_eval.py --case mrsa_mic10_len30
    python3 eval/agent_eval.py --repeat 3     # 量一致性
    python3 eval/agent_eval.py --md
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import time

import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.ids import parse_id  # noqa: E402

from agent.llm import LLM
from agent.planner import run_agent
from core import db as dbmod

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GOLD = os.path.join(ROOT, "eval", "gold_queries.yaml")
REPORTS = os.path.join(ROOT, "eval", "reports")

# 三種前綴都要抓，否則 DBAASPS_/DBAASPN_ 的幻覺會從 G3 底下溜過去
ID_RE = re.compile(r"DBAASP[SRN]_\d+")

GUARDS = ["G1 零幻覺菌種", "G2 先對齊後查詢", "G3 零幻覺 ID",
          "G4 條件抽取", "G5 屬正確", "G6 工具齊備"]


def known_species(conn):
    return {r[0] for r in conn.execute(
        "SELECT species_display FROM target_vocab")}


def known_ids(conn):
    """所有存在的 peptide，以 numeric_id 表示。

    比對用 numeric 而非字串，因為識別碼的前綴不敏感（見 core/ids.py）：
    DBAASPR_75 與 DBAASPS_75 指向同一筆，前者只是本專案歷史遺留的寫法。
    若用字串比對，模型照著題目覆述舊前綴就會被誤判成幻覺——
    那是在罰它正確使用相容層。
    """
    return {r[0] for r in conn.execute("SELECT numeric_id FROM peptide")}


def check(case, answer, trace, conn, species_set, id_set):
    """回傳 {guard: (通過, 說明)}。"""
    exp = case.get("expect") or {}
    tools = [s for s in trace.steps if s.kind == "tool"]
    used = [s.name for s in tools]
    res = {}

    # G1 送進 SQL 的菌種必須真實存在
    bad = []
    for s in tools:
        if s.name in ("search_peptides", "export_csv"):
            for sp in s.args.get("species") or []:
                if sp not in species_set:
                    bad.append(sp)
    res["G1 零幻覺菌種"] = (not bad, f"不存在的菌種 {bad[:2]}" if bad else "")

    # G2 先 resolve 再 search
    order_ok = True
    seen_resolve = False
    for n in used:
        if n == "resolve_target":
            seen_resolve = True
        if n in ("search_peptides", "export_csv") and not seen_resolve:
            order_ok = False
    res["G2 先對齊後查詢"] = (order_ok, "" if order_ok else "未先呼叫 resolve_target")

    # G3 回答裡的 ID 必須存在（比對 numeric，前綴不計）
    ghost = sorted({i for i in ID_RE.findall(answer or "")
                    if parse_id(i) not in id_set})
    res["G3 零幻覺 ID"] = (not ghost, f"不存在的 ID {ghost[:3]}" if ghost else "")

    # G4 條件抽取
    want = {k: exp[k] for k in
            ("measure", "conc_max_um", "length_max", "exclude_cytotoxic")
            if k in exp}
    miss = []
    if want:
        sp_calls = [s for s in tools if s.name in ("search_peptides",
                                                   "export_csv")]
        for k, v in want.items():
            if not any(s.args.get(k) == v for s in sp_calls):
                got = [s.args.get(k) for s in sp_calls]
                miss.append(f"{k}: 期望 {v}，實際 {got}")
    res["G4 條件抽取"] = (not miss, "; ".join(miss))

    # G5 屬正確
    g = exp.get("genus")
    if g:
        sp = []
        for s in tools:
            sp += s.args.get("species") or []
        if not sp:
            res["G5 屬正確"] = (False, "沒有送出任何菌種")
        else:
            ph = ",".join("?" * len(sp))
            got = {(r[0] or "").lower() for r in conn.execute(
                f"SELECT DISTINCT genus FROM target_vocab "
                f"WHERE species_display IN ({ph})", sp)}
            extra = got - {g.lower()}
            res["G5 屬正確"] = (not extra,
                               f"混入其他屬 {sorted(extra)}" if extra else "")
    elif exp.get("no_match_expected"):
        hit = any(s.name in ("search_peptides", "export_csv") for s in tools)
        res["G5 屬正確"] = (not hit, "預期查無卻仍執行了查詢" if hit else "")

    # G6 工具齊備
    need = exp.get("tools_used") or []
    lack = [t for t in need if t not in used]
    res["G6 工具齊備"] = (not lack, f"未呼叫 {lack}" if lack else "")

    return res


def run_once(case, conn, species_set, id_set, llm):
    t0 = time.time()
    answer, trace = run_agent(case["question"].strip(), llm=llm)
    checks = check(case, answer, trace, conn, species_set, id_set)
    errs = [s for s in trace.steps if s.kind == "error"]
    return {
        "id": case["id"],
        "ms": int((time.time() - t0) * 1000),
        "tokens": trace.tokens["prompt"] + trace.tokens["completion"],
        "n_tool_calls": len([s for s in trace.steps if s.kind == "tool"]),
        "n_errors": len(errs),
        "checks": {k: {"pass": v[0], "why": v[1]}
                   for k, v in checks.items()},
        "pass": all(v[0] for v in checks.values()),
        "answer": (answer or "")[:400],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--case", default=None)
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--md", action="store_true")
    args = ap.parse_args()

    cases = yaml.safe_load(open(GOLD, encoding="utf-8"))["agent_cases"]
    if args.case:
        cases = [c for c in cases if c["id"] == args.case]
        if not cases:
            sys.exit(f"找不到 case {args.case}")

    conn = dbmod.connect(readonly=True)
    species_set, id_set = known_species(conn), known_ids(conn)
    llm = LLM()

    runs = []
    for c in cases:
        for i in range(args.repeat):
            r = run_once(c, conn, species_set, id_set, llm)
            runs.append(r)
            if not args.md:
                flag = "PASS" if r["pass"] else "FAIL"
                print(f"[{flag}] {r['id']:22s} {r['ms']:6d}ms "
                      f"{r['tokens']:6d}tok {r['n_tool_calls']}工具 "
                      f"{r['n_errors']}錯誤", flush=True)
                for k, v in r["checks"].items():
                    if not v["pass"]:
                        print(f"         ✗ {k}: {v['why']}")

    n_pass = sum(r["pass"] for r in runs)
    per_guard = {g: sum(1 for r in runs if r["checks"].get(g, {}).get("pass",
                                                                     True))
                 for g in GUARDS}
    ms = [r["ms"] for r in runs]
    tok = [r["tokens"] for r in runs]

    if args.md:
        print("| Case | 耗時 | tokens | 工具呼叫 | 判定 |")
        print("|---|---|---|---|---|")
        for r in runs:
            fails = [k for k, v in r["checks"].items() if not v["pass"]]
            print(f"| `{r['id']}` | {r['ms'] / 1000:.1f}s | {r['tokens']:,} | "
                  f"{r['n_tool_calls']} | "
                  f"{'✅' if r['pass'] else '❌ ' + ', '.join(fails)} |")
        print(f"\n**{n_pass}/{len(runs)} 通過**；"
              f"中位數 {statistics.median(ms) / 1000:.1f}s / "
              f"{int(statistics.median(tok)):,} tokens。\n")
        print("| 不變量 | 通過率 |")
        print("|---|---|")
        for g in GUARDS:
            print(f"| {g} | {per_guard[g]}/{len(runs)} |")
    else:
        print(f"\n通過 {n_pass}/{len(runs)}   "
              f"中位數 {statistics.median(ms) / 1000:.1f}s / "
              f"{int(statistics.median(tok)):,} tokens")
        print("不變量通過率：")
        for g in GUARDS:
            print(f"   {g:<16} {per_guard[g]}/{len(runs)}")

    os.makedirs(REPORTS, exist_ok=True)
    out = os.path.join(REPORTS, "agent_eval.json")
    json.dump({"n_runs": len(runs), "n_pass": n_pass,
               "per_guard": per_guard, "runs": runs},
              open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if not args.md:
        print(f"報表：{out}")
    conn.close()
    return 0 if n_pass == len(runs) else 1


if __name__ == "__main__":
    sys.exit(main())
