#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 mono10-50/ 的檔名改成官網真正的 web id。

問題
----
step0_crawl.py 當初對 18,460 個檔案一律命名為 DBAASPR_<numeric id>.csv。
那個 DBAASPR_ 前綴是寫死的，與資料無關。對照個別 CSV 內的真實 ID，
14,907 筆（84.1%）前綴是錯的：真實分佈是 DBAASPS 14,646 /
DBAASPR 2,817 / DBAASPN 261。

系統之所以沒出事，是因為檔名只被當成不透明的鍵。真正的風險是人
看到 DBAASPR_ 以為那是 Ribosomal。

web_id 的來源（依權威性排序）
---------------------------
1. detail_csv —— 個別 CSV 第一列以 DBAAS 開頭者的第 1 欄，17,724 筆
2. api        —— 官網 /peptides/<numeric id>，補那 736 個只有表頭的空殼檔
3. derived    —— 由總表 SYNTHESIS TYPE 推導。**預設不啟用**，需 --allow-derived；
                 推導在 17,724 筆中錯 1 筆，因為錯的是我們自己的來源欄位

用法
----
    python3 scripts/rename_detail_csvs.py              # 預演
    python3 scripts/rename_detail_csvs.py --apply      # 實際改名
    python3 scripts/rename_detail_csvs.py --undo data/backup/rename_map_*.csv
"""
import argparse
import csv
import datetime as dt
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.ids import PREFIX_SYNTHESIS, make_web_id, parse_id   # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CSV_DIR = os.path.join(ROOT, "mono10-50")
MASTER = os.path.join(ROOT, "dbaasp_dw", "Monomer_10-50aa.csv")
CACHE = os.path.join(ROOT, "data", "api_cache")
BACKUP_DIR = os.path.join(ROOT, "data", "backup")


def web_id_from_file(path):
    """個別 CSV 內的真實 dbaaspId；空殼檔回 None。"""
    try:
        with open(path, newline="") as f:
            for r in csv.reader(f):
                if r and r[0].startswith("DBAAS"):
                    v = r[0].strip()
                    return v if v.split("_")[0] in PREFIX_SYNTHESIS else None
    except OSError:
        return None
    return None


def web_id_from_cache(num):
    p = os.path.join(CACHE, f"{num}.json")
    if not os.path.exists(p):
        return None
    try:
        with open(p) as f:
            v = (json.load(f) or {}).get("dbaaspId")
    except (OSError, ValueError):
        return None
    return v if v and v.split("_")[0] in PREFIX_SYNTHESIS else None


def read_master_synthesis():
    out = {}
    with io.open(MASTER, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            out[(r.get("ID") or "").strip()] = (r.get("SYNTHESIS TYPE") or "").strip()
    return out


def build_map(allow_derived=False):
    """-> (plan, stats)；plan 為 [(舊檔名, 新檔名, 來源)]，只含需改名者。"""
    synthesis = read_master_synthesis() if allow_derived else {}
    plan, stats, unresolved = [], {"detail_csv": 0, "api": 0, "derived": 0,
                                   "already_correct": 0, "unresolved": 0}, []
    seen_targets = {}

    files = sorted(f for f in os.listdir(CSV_DIR) if f.endswith(".csv"))
    for fn in files:
        num = parse_id(fn[:-4])
        if num is None:
            stats["unresolved"] += 1
            unresolved.append((fn, "檔名無法解析出 numeric id"))
            continue

        web = web_id_from_file(os.path.join(CSV_DIR, fn))
        src = "detail_csv"
        if web is None:
            web = web_id_from_cache(num)
            src = "api"
        if web is None and allow_derived:
            web = make_web_id(num, synthesis.get(str(num)))
            src = "derived"
        if web is None:
            stats["unresolved"] += 1
            unresolved.append((fn, "個別 CSV 無序列列且 API 快取缺此筆"))
            continue

        # web_id 的數字必須與檔名一致，否則代表來源對錯筆了
        if parse_id(web) != num:
            stats["unresolved"] += 1
            unresolved.append((fn, f"web_id {web} 的數字與檔名 {num} 不符"))
            continue

        new = f"{web}.csv"
        if new in seen_targets:
            unresolved.append((fn, f"目標檔名與 {seen_targets[new]} 衝突"))
            stats["unresolved"] += 1
            continue
        seen_targets[new] = fn

        if new == fn:
            stats["already_correct"] += 1
            continue
        stats[src] += 1
        plan.append((fn, new, src))

    return plan, stats, unresolved


def do_undo(map_path):
    with io.open(map_path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    done = 0
    for r in rows:
        src = os.path.join(CSV_DIR, r["new"])
        dst = os.path.join(CSV_DIR, r["old"])
        if os.path.exists(src) and not os.path.exists(dst):
            os.rename(src, dst)
            done += 1
    print(f"已還原 {done}/{len(rows)} 個檔名")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="實際改名（預設預演）")
    ap.add_argument("--allow-derived", action="store_true",
                    help="允許由 SYNTHESIS TYPE 推導（不建議，見檔頭說明）")
    ap.add_argument("--undo", metavar="MAP_CSV", help="依對照表還原檔名")
    args = ap.parse_args()

    if args.undo:
        return do_undo(args.undo)

    if not os.path.isdir(CSV_DIR):
        sys.exit(f"找不到 {CSV_DIR}")

    plan, stats, unresolved = build_map(args.allow_derived)

    total = sum(stats.values())
    print(f"掃描 {total:,} 個檔案\n")
    print(f"  已經正確            {stats['already_correct']:>6,}")
    print(f"  改名（來源 個別CSV）{stats['detail_csv']:>6,}")
    print(f"  改名（來源 API）    {stats['api']:>6,}")
    if args.allow_derived:
        print(f"  改名（來源 推導）  {stats['derived']:>6,}")
    print(f"  無法決定            {stats['unresolved']:>6,}")
    print()

    by_prefix = {}
    for _, new, _ in plan:
        by_prefix[new.split("_")[0]] = by_prefix.get(new.split("_")[0], 0) + 1
    if by_prefix:
        print("  改名後前綴分佈：", ", ".join(
            f"{k} {v:,}" for k, v in sorted(by_prefix.items())))
        print()
    for fn, new, src in plan[:5]:
        print(f"    {fn}  ->  {new}   [{src}]")
    if len(plan) > 5:
        print(f"    ... 共 {len(plan):,} 個")
    print()

    if unresolved:
        print(f"無法決定的 {len(unresolved)} 個（維持原檔名不動）：")
        for fn, why in unresolved[:10]:
            print(f"    {fn}: {why}")
        if len(unresolved) > 10:
            print(f"    ... 共 {len(unresolved)} 個")
        print()

    if not args.apply:
        print("預演結束。確認無誤後加上 --apply。")
        return
    if not plan:
        print("無須改名。")
        return

    # 先確認沒有任何目標檔名已存在，避免覆蓋
    clash = [new for _, new, _ in plan
             if os.path.exists(os.path.join(CSV_DIR, new))]
    if clash:
        sys.exit(f"中止：{len(clash)} 個目標檔名已存在，例如 {clash[:3]}")

    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    map_path = os.path.join(BACKUP_DIR, f"rename_map_{stamp}.csv")
    with io.open(map_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["old", "new", "source"])
        w.writerows(plan)
    print(f"對照表（可用於 --undo）-> {map_path}")

    done = 0
    for fn, new, _ in plan:
        os.rename(os.path.join(CSV_DIR, fn), os.path.join(CSV_DIR, new))
        done += 1
        if done % 4000 == 0:
            print(f"  ... {done:,}/{len(plan):,}", flush=True)
    print(f"\n完成：{done:,} 個檔案已改名。")
    print("下一步：python3 scripts/build_db.py && python3 scripts/embed_vocab.py")


if __name__ == "__main__":
    main()
