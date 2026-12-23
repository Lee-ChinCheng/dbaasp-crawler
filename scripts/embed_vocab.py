#!/usr/bin/env python3
"""為 target_vocab 的每一筆 target 產生 bge-large embedding 並寫回 DB。

這是「別名對齊」的索引建置步驟：使用者輸入 MRSA 時，
agent 必須能在這 6,700 筆真實字串裡找到對應的 S. aureus 菌株。

用法：
    python3 scripts/embed_vocab.py            # 只補沒有 embedding 的
    python3 scripts/embed_vocab.py --force    # 全部重算
"""
from __future__ import annotations

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import db as dbmod
from core.vocab import EMBED_DIM, EMBED_MODEL, embed, pack

BATCH = 128


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="重算全部")
    ap.add_argument("--batch", type=int, default=BATCH)
    ap.add_argument("--db", default=None)
    ap.add_argument("--model", default=None, help="覆寫 embedding 模型")
    args = ap.parse_args()

    conn = dbmod.connect(args.db)
    cur = conn.cursor()

    model = args.model or EMBED_MODEL
    where = ("" if args.force else
             " WHERE embedding IS NULL OR embedding_model IS NOT ?")
    params = () if args.force else (model,)
    rows = cur.execute(
        f"SELECT vocab_id, species_display FROM target_vocab{where} "
        f"ORDER BY vocab_id", params).fetchall()
    if not rows:
        print("沒有需要計算的項目。")
        return

    print(f"模型 {model}（keep_alive=-1，常駐本機）")
    print(f"待計算 {len(rows):,} 筆，批次大小 {args.batch}")

    t0 = time.time()
    done = 0
    for i in range(0, len(rows), args.batch):
        chunk = rows[i:i + args.batch]
        vecs = embed([r["species_display"] for r in chunk], model=model)
        if len(vecs) != len(chunk):
            sys.exit(f"回傳數量不符：{len(vecs)} != {len(chunk)}")
        if len(vecs[0]) != EMBED_DIM:
            sys.exit(f"維度不符：{len(vecs[0])} != {EMBED_DIM}")
        cur.executemany(
            "UPDATE target_vocab SET embedding=?, embedding_model=? "
            "WHERE vocab_id=?",
            [(pack(v), model, r["vocab_id"]) for v, r in zip(vecs, chunk)])
        conn.commit()
        done += len(chunk)
        el = time.time() - t0
        print(f"  {done:,}/{len(rows):,}  "
              f"({done / el:.0f} 筆/秒, 已用 {el:.0f}s)", flush=True)

    n = cur.execute("SELECT COUNT(*) FROM target_vocab "
                    "WHERE embedding IS NOT NULL").fetchone()[0]
    total = cur.execute("SELECT COUNT(*) FROM target_vocab").fetchone()[0]
    print(f"\n完成：{n:,}/{total:,} 筆已有 embedding，"
          f"耗時 {time.time() - t0:.1f}s")
    conn.close()


if __name__ == "__main__":
    main()
