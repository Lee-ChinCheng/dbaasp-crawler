#!/usr/bin/env python3
"""讓 bge-large 常駐本機 GPU（keep_alive = -1）。

為什麼需要這支程式：
  Ollama 的 keep_alive=-1 只維持到 ollama 服務本身重啟為止。
  ghidorah 是共用機器，ollama 可能被重啟或被其他模型擠掉，
  因此由 cron 定期重新釘選，確保 resolve_target 不會在使用者查詢時
  才臨時載入模型（冷啟動約 3 秒，會直接反映成 UI 卡頓）。

用法：
    python3 scripts/pin_models.py          # 釘選並回報狀態
    python3 scripts/pin_models.py --quiet  # 給 cron 用，只在出錯時輸出
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
import urllib.error
import urllib.request

OLLAMA = "http://localhost:11434"
# 只釘選 bge-large：target_vocab 全是拉丁學名，英文表徵更銳利。
# 多語模型 bge-m3 經實測對「中文俗名 -> 拉丁學名」無效（見 INTERVIEW_NOTES
# 第 6 節），中文查詢改由上游 LLM 翻譯層處理，故不常駐。
MODELS = ["bge-large"]


def post(path: str, payload: dict, timeout: int = 120):
    req = urllib.request.Request(
        f"{OLLAMA}{path}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def get(path: str, timeout: int = 10):
    with urllib.request.urlopen(f"{OLLAMA}{path}", timeout=timeout) as r:
        return json.loads(r.read())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    failed = []
    for m in MODELS:
        try:
            # 送一次最小的 embedding 請求並帶 keep_alive=-1 即完成釘選
            post("/api/embed", {"model": m, "input": "ping", "keep_alive": -1})
        except (urllib.error.URLError, OSError, ValueError) as e:
            failed.append((m, str(e)))

    if failed:
        for m, e in failed:
            print(f"[pin_models] 釘選失敗 {m}: {e}", file=sys.stderr)
        return 1

    if not args.quiet:
        try:
            loaded = get("/api/ps").get("models", [])
        except Exception:
            loaded = []
        print(f"已釘選：{', '.join(MODELS)}")
        for m in loaded:
            # ollama 把 keep_alive=-1 表示成極遠的到期日（例如 2319 年），
            # 因此以「一年後」為門檻判定是否為常駐
            exp = m.get("expires_at", "")
            try:
                year = int(exp[:4])
            except (ValueError, TypeError):
                year = 0
            forever = year >= datetime.date.today().year + 1
            print(f"  {m['name']:24s} {m['size'] / 1e9:5.2f} GB  "
                  f"{'常駐' if forever else '到期 ' + exp[:19]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
