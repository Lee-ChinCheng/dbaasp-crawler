#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""以 DBAASP 官網為準，修正本地 master CSV 已過期的紀錄。

背景
----
本專案有兩份來源：

  dbaasp_dw/Monomer_10-50aa.csv   總表，較早從網站批次匯出
  mono10-50/<web_id>.csv          個別 peptide CSV，較晚逐筆爬取

兩者有 45 筆序列不一致。2026-12-23 以官網 API 逐筆核對的結果是
**45/45 個別 CSV 與官網相符、0/45 總表相符** —— 也就是總表過期，
不是爬蟲解析錯誤。本腳本把總表那 45 筆補回官網現值。

為什麼不是只改 SEQUENCE 一欄
---------------------------
部分紀錄在官網是「整筆被換掉」，不只是序列筆誤。例如 id=1126：

  總表   Neutrophil antibiotic peptide NP-1 / Ribosomal / VTCYCRR...(32)
  官網   D5Cterm-Oncocin                    / Synthetic / VDKPPYLPRPRPPRriynr(19)

只改序列會留下「Oncocin 的序列掛著 NP-1 的名字」這種比原本更糟的
內部矛盾紀錄，所以同一筆的 NAME / N TERMINUS / C TERMINUS /
SYNTHESIS TYPE / TARGET GROUP / TARGET OBJECT 一併同步。

API
---
官網前端 /js/peptide-card.js 打的是相對路徑 peptides/<numeric id>，
搭配 <base href="/"> 解析為 https://www.dbaasp.org/peptides/<id>，
回傳 JSON。numeric id 才是真正的主鍵；DBAASPR_/DBAASPS_/DBAASPN_
前綴是依 synthesisType 衍生的，本地檔名一律用 DBAASPR_ 只是
step0_crawl.py 當初寫死的結果，與資料本身無關。

用法
----
    python3 scripts/sync_from_dbaasp.py                 # 預演，不寫檔
    python3 scripts/sync_from_dbaasp.py --apply          # 實際寫入（會先備份）
    python3 scripts/sync_from_dbaasp.py --ids 1126,1709  # 只處理指定 id
"""

import argparse
import csv
import datetime as dt
import io
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MASTER = os.path.join(ROOT, "dbaasp_dw", "Monomer_10-50aa.csv")
CSV_DIR = os.path.join(ROOT, "mono10-50")
CONFLICTS = os.path.join(ROOT, "other", "sequence_conflicts_all.csv")
CACHE = os.path.join(ROOT, "data", "api_cache")
BACKUP_DIR = os.path.join(ROOT, "data", "backup")

API = "https://www.dbaasp.org/peptides/{}"
DELAY = 1.2          # 對公開資料庫保持禮貌的間隔（秒）

# 總表欄位 -> 從 API JSON 取值的方式
FIELD_MAP = [
    ("NAME",           lambda d: d.get("name") or ""),
    ("N TERMINUS",     lambda d: (d.get("NTerminus") or {}).get("name") or ""),
    ("SEQUENCE",       lambda d: d.get("sequence") or ""),
    ("C TERMINUS",     lambda d: (d.get("CTerminus") or {}).get("name") or ""),
    ("SYNTHESIS TYPE", lambda d: (d.get("synthesisType") or {}).get("name") or ""),
    ("COMPLEXITY",     lambda d: (d.get("complexity") or {}).get("name") or ""),
    # 總表用 4 個空白串接，沿用既有慣例，否則 build_db 的 gram 旗標會讀不到
    ("TARGET GROUP",   lambda d: "    ".join(
        g.get("name", "") for g in (d.get("targetGroups") or []))),
    ("TARGET OBJECT",  lambda d: "    ".join(
        o.get("name", "") for o in (d.get("targetObjects") or []))),
]


def fetch(numeric_id, use_cache=True):
    """抓單筆 peptide JSON，預設走本地快取，避免重跑時重複打網站。"""
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, f"{numeric_id}.json")
    if use_cache and os.path.exists(path) and os.path.getsize(path) > 100:
        with open(path, "rb") as f:
            return json.loads(f.read()), True

    req = urllib.request.Request(
        API.format(numeric_id),
        headers={"Accept": "application/json",
                 "X-Requested-With": "XMLHttpRequest",
                 "User-Agent": "dbaasp-crawler/1.0"})
    with urllib.request.urlopen(req, timeout=40) as r:
        raw = r.read()
    if not raw.strip():
        raise ValueError("API 回傳空內容")
    data = json.loads(raw)          # 先確定能解析再落盤，免得快取壞資料
    with open(path, "wb") as f:
        f.write(raw)
    time.sleep(DELAY)
    return data, False


def detail_csv_path(numeric_id):
    """個別 CSV 的路徑。檔名前綴已改為官網真實 web id，所以三種都要試。"""
    for prefix in ("DBAASPS", "DBAASPR", "DBAASPN"):
        p = os.path.join(CSV_DIR, f"{prefix}_{numeric_id}.csv")
        if os.path.exists(p):
            return p
    return None


def detail_seq(numeric_id):
    """個別 CSV 裡的序列：第一列以 DBAAS 開頭者的第 3 欄（與 build_db.py 同邏輯）。"""
    path = detail_csv_path(numeric_id)
    if path is None:
        return None, None
    with open(path, newline="") as f:
        for r in csv.reader(f):
            if r and r[0].startswith("DBAAS"):
                return (r[2].strip() if len(r) > 2 else ""), r[0].strip()
    return None, None


def target_ids(args):
    if args.ids:
        return [s.strip().split("_")[-1] for s in args.ids.split(",") if s.strip()]
    if not os.path.exists(CONFLICTS):
        sys.exit(f"找不到 {CONFLICTS}；請先執行 scripts/export_seq_conflicts.py --all")
    with io.open(CONFLICTS, encoding="utf-8-sig") as f:
        return [r["DBAASP_ID"].split("_")[-1] for r in csv.DictReader(f)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true",
                    help="實際寫入總表（預設只預演）")
    ap.add_argument("--ids", default=None,
                    help="逗號分隔的 id，例如 1126,1709；預設讀衝突清單全部")
    ap.add_argument("--no-cache", action="store_true", help="略過本地 API 快取")
    args = ap.parse_args()

    ids = target_ids(args)
    print(f"目標 {len(ids)} 筆\n")

    # --- 1. 抓官網現值 --------------------------------------------------
    api = {}
    cached = 0
    for i, num in enumerate(ids, 1):
        try:
            d, hit = fetch(num, use_cache=not args.no_cache)
        except (urllib.error.URLError, ValueError, json.JSONDecodeError) as e:
            print(f"  [{i}/{len(ids)}] id={num} 抓取失敗：{e}")
            continue
        api[num] = d
        cached += hit
        if not hit:
            print(f"  [{i}/{len(ids)}] id={num} 已抓取", flush=True)
    print(f"  官網 {len(api)}/{len(ids)} 筆取得（快取命中 {cached}）\n")
    if not api:
        sys.exit("沒有任何資料可用，中止。")

    # --- 2. 先驗證個別 CSV 是否與官網一致 --------------------------------
    print("核對 mono10-50/ 個別 CSV：")
    det_ok = det_bad = det_missing = 0
    for num, d in api.items():
        seq, real_id = detail_seq(num)
        if seq is None:
            det_missing += 1
            print(f"  ! id={num} 找不到個別 CSV")
        elif seq == (d.get("sequence") or ""):
            det_ok += 1
        else:
            det_bad += 1
            print(f"  ! id={num} 個別 CSV 與官網不符："
                  f"{seq!r} vs {d.get('sequence')!r}")
    print(f"  相符 {det_ok} / 不符 {det_bad} / 缺檔 {det_missing}")
    if det_bad == 0 and det_missing == 0:
        print("  -> 個別 CSV 全數與官網一致，無須修改\n")
    else:
        print("  -> 有不一致，個別 CSV 需另行重爬（本腳本不改個別 CSV）\n")

    # --- 3. 比對並改寫總表 ----------------------------------------------
    with io.open(MASTER, encoding="utf-8-sig", newline="") as f:
        rd = csv.DictReader(f)
        header = rd.fieldnames
        rows = list(rd)
    print(f"總表 {len(rows):,} 列，欄位 {header}\n")

    changes = []          # (id, 欄位, 舊值, 新值)
    touched = set()
    for row in rows:
        num = (row.get("ID") or "").strip()
        d = api.get(num)
        if not d:
            continue
        for col, getter in FIELD_MAP:
            if col not in row:
                continue
            new = getter(d).strip()
            old = (row[col] or "").strip()
            if old != new:
                changes.append((num, col, old, new))
                row[col] = new
                touched.add(num)

    print(f"需異動 {len(touched)} 筆紀錄、共 {len(changes)} 個欄位值\n")
    by_col = {}
    for _, col, _, _ in changes:
        by_col[col] = by_col.get(col, 0) + 1
    for col, n in sorted(by_col.items(), key=lambda kv: -kv[1]):
        print(f"  {col:<16} {n:>3}")
    print()
    for num, col, old, new in changes:
        if col == "SEQUENCE":
            print(f"  id={num:<6} {old}  ->  {new}")
    print()

    if not args.apply:
        print("預演結束。確認無誤後加上 --apply 實際寫入。")
        return

    if not changes:
        print("無異動，不寫檔。")
        return

    # 備份（data/ 已在 .gitignore，不會進版控）
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    bak = os.path.join(BACKUP_DIR, f"Monomer_10-50aa.{stamp}.csv")
    shutil.copy2(MASTER, bak)
    print(f"已備份 -> {bak}")

    # 只重寫有異動的那幾行，其餘位元組原樣保留。
    #
    # 不要整檔 DictWriter 重寫：原檔有 17 列的引號本來就是壞的
    # （例如 NAME 欄位寫成 ""Temporin-A like""），csv 讀進來再寫出去
    # 會把它們改寫成別的形狀，等於順手改爛 17 筆無關紀錄。
    # 原檔也沒有結尾換行，一併保留。
    new_by_id = {(r.get("ID") or "").strip(): r for r in rows
                 if (r.get("ID") or "").strip() in touched}

    with io.open(MASTER, encoding="utf-8-sig", newline="") as f:
        raw = f.read()
    lines = raw.split("\n")
    trailing_nl = raw.endswith("\n")
    if trailing_nl:
        lines = lines[:-1]

    rewritten = 0
    for i, line in enumerate(lines):
        if not line.startswith('"'):
            continue
        pid = line.split('",', 1)[0].lstrip('"')
        row = new_by_id.get(pid)
        if row is None:
            continue
        buf = io.StringIO()
        csv.writer(buf, quoting=csv.QUOTE_ALL,
                   lineterminator="").writerow([row[c] for c in header])
        lines[i] = buf.getvalue()
        rewritten += 1

    if rewritten != len(touched):
        sys.exit(f"中止：預期改寫 {len(touched)} 行，實際命中 {rewritten} 行")

    tmp = MASTER + ".tmp"
    with io.open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write("\n".join(lines) + ("\n" if trailing_nl else ""))
    shutil.copymode(MASTER, tmp)
    os.replace(tmp, MASTER)
    print(f"已改寫 {rewritten} 行（其餘 {len(lines) - rewritten:,} 行位元組未動）")
    print(f"已寫入 -> {MASTER}")
    print(f"\n完成：{len(touched)} 筆紀錄已同步為官網現值。")
    print("下一步：python3 scripts/build_db.py   然後   "
          "python3 scripts/export_seq_conflicts.py --all")


if __name__ == "__main__":
    main()
