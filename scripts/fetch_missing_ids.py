#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""補抓「空殼」個別 CSV 的真實 dbaaspId。

mono10-50/ 裡有 736 個 CSV 只有表頭、沒有序列列，因此讀不到真實 ID。
改名需要權威來源，所以直接打官網 API 取得，而不是用 SYNTHESIS TYPE 推導
（推導在 17,724 筆中錯 1 筆，且那筆錯是因為我們的總表過期）。

結果落盤到 data/api_cache/<numeric id>.json，與 sync_from_dbaasp.py 共用快取。
可重複執行，已抓過的會略過。
"""
import json, os, sys, time, urllib.error, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "data", "api_cache")
API = "https://www.dbaasp.org/peptides/{}"
DELAY = 1.2

def main():
    ids = [l.strip() for l in open(sys.argv[1]) if l.strip()]
    os.makedirs(CACHE, exist_ok=True)
    ok = skip = fail = 0
    failed = []
    for i, num in enumerate(ids, 1):
        path = os.path.join(CACHE, f"{num}.json")
        if os.path.exists(path) and os.path.getsize(path) > 100:
            skip += 1
            continue
        try:
            req = urllib.request.Request(
                API.format(num),
                headers={"Accept": "application/json",
                         "X-Requested-With": "XMLHttpRequest",
                         "User-Agent": "dbaasp-crawler/1.0"})
            with urllib.request.urlopen(req, timeout=40) as r:
                raw = r.read()
            data = json.loads(raw)       # 先確認可解析再落盤
            if not data.get("dbaaspId"):
                raise ValueError("JSON 無 dbaaspId")
            with open(path, "wb") as f:
                f.write(raw)
            ok += 1
        except (urllib.error.URLError, ValueError, json.JSONDecodeError,
                TimeoutError, OSError) as e:
            fail += 1
            failed.append((num, str(e)[:80]))
        if i % 50 == 0:
            print(f"  {i}/{len(ids)}  成功 {ok} 略過 {skip} 失敗 {fail}", flush=True)
        time.sleep(DELAY)
    print(f"\n完成：成功 {ok} / 略過 {skip} / 失敗 {fail}")
    for num, e in failed:
        print(f"  FAIL {num}: {e}")

if __name__ == "__main__":
    main()
