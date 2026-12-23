#!/usr/bin/env python3
"""一次性 ETL：18,460 個爬蟲 CSV + master CSV  ->  data/dbaasp.sqlite

用法：
    python3 scripts/build_db.py                 # 完整重建
    python3 scripts/build_db.py --limit 500     # 抽樣試跑

資料來源：
  dbaasp_dw/Monomer_10-50aa.csv  -> peptide 的結構化欄位
  mono10-50/DBAASP[SRN]_*.csv    -> activity 量測 + 理化性質 + 權威 web_id

識別碼：主鍵用 numeric_id，web_id 僅供顯示。理由見 core/ids.py。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import db as dbmod
from core.units import (molecular_weight, parse_concentration,
                        normalize_unit, to_micromolar)
from core.ids import PREFIX_SYNTHESIS, make_web_id, parse_id
from core.vocab import canonicalize, split_name, infer_kind

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MASTER = os.path.join(ROOT, "dbaasp_dw", "Monomer_10-50aa.csv")
CSV_DIR = os.path.join(ROOT, "mono10-50")
API_CACHE = os.path.join(ROOT, "data", "api_cache")

PHYS_FIELDS = [
    "norm_hydrophobicity", "net_charge", "isoelectric_point",
    "penetration_depth", "tilt_angle", "disordered_propensity",
    "linear_moment", "aggregation_propensity", "hydrophobic_angle",
    "amphiphilicity_index",
]

GRAM_FLAGS = [
    ("gram_pos", "gram+"), ("gram_neg", "gram-"), ("has_fungus", "fungus"),
    ("has_cancer", "cancer"), ("has_mammalian", "mammalian"),
    ("has_virus", "virus"),
]


def _f(x):
    """寬鬆轉 float，失敗回 None（不臆測）。"""
    try:
        s = str(x).strip()
        return float(s) if s not in ("", "-", "NA", "na") else None
    except (TypeError, ValueError):
        return None


def read_master():
    """master CSV -> {numeric_id: dict}，peptide 的權威結構化欄位。"""
    out = {}
    with open(MASTER, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            pid = row["ID"].strip()
            if not pid:
                continue
            tg = (row.get("TARGET GROUP") or "").strip()
            tg_low = tg.lower()
            rec = {
                "numeric_id": int(pid),
                "name": (row.get("NAME") or "").strip() or None,
                "sequence": (row.get("SEQUENCE") or "").strip(),
                "n_terminus": (row.get("N TERMINUS") or "").strip(),
                "c_terminus": (row.get("C TERMINUS") or "").strip(),
                "complexity": (row.get("COMPLEXITY") or "").strip() or None,
                "synthesis_type": (row.get("SYNTHESIS TYPE") or "").strip() or None,
                "target_object": (row.get("TARGET OBJECT") or "").strip() or None,
                "target_group_raw": tg or None,
            }
            for col, token in GRAM_FLAGS:
                rec[col] = 1 if token in tg_low else 0
            rec["length"] = len(rec["sequence"]) or None
            out[pid] = rec
    return out


def parse_peptide_csv(path):
    """從單一 peptide CSV 取出理化性質與 activity 原始列。"""
    with open(path, newline="") as f:
        rows = list(csv.reader(f))

    seq_detail = web_id = None
    for r in rows:
        if r and r[0].startswith("DBAAS"):
            seq_detail = (r[2].strip() if len(r) > 2 else "") or None
            # 這一欄是官網的真實 ID，前綴編碼 synthesisType；
            # 本地檔名的前綴不可信（見 core/ids.py），一律以此為準。
            if r[0].strip().split("_")[0] in PREFIX_SYNTHESIS:
                web_id = r[0].strip()
            break

    phys = {k: None for k in PHYS_FIELDS}
    hdr_idx = [i for i, r in enumerate(rows)
               if r and r[0].strip() == "Normalized Hydrophobicity"]
    if hdr_idx:
        vi = hdr_idx[-1] + 1
        if vi < len(rows) and len(rows[vi]) >= 10:
            vals = rows[vi]
            if not vals[0].strip().startswith("Normalized"):
                for k, v in zip(PHYS_FIELDS, vals[:10]):
                    phys[k] = _f(v)

    acts = []
    ip = next((i for i, r in enumerate(rows)
               if r and r[0].strip() == "InterPro"), None)
    if ip is not None:
        for r in rows[ip + 3:]:
            if not r or not r[0].strip():
                break                       # 空列代表 activity 區段結束
            if len(r) != 10:
                continue
            acts.append([c.strip() for c in r])
    return phys, acts, seq_detail, web_id


def web_id_from_filename(fn):
    """檔名裡的 web_id，前綴不合法則回 None。

    rename_detail_csvs.py 執行後，檔名本身就是權威值。但舊版的檔名
    一律是寫死的 DBAASPR_，所以不能無條件相信 —— 可信度由
    filename_is_trustworthy() 以實際資料判定。
    """
    stem = fn[:-4] if fn.endswith(".csv") else fn
    return stem if stem.split("_")[0] in PREFIX_SYNTHESIS else None


def filename_is_trustworthy(agree, total):
    """檔名前綴可不可信，用資料自己回答，不用猜。

    拿「檔案內有真實 ID」的那些檔案當對照組：若檔名與內容的一致率
    夠高，代表已經跑過改名，剩下的空殼檔也可以信任其檔名。
    舊版佈局下一致率約為 16%（2,899/17,724），會被擋下來。
    """
    return total > 0 and agree / total >= 0.99


def resolve_web_id(num, web_id_from_csv, meta, fn, trust_filename):
    """決定這筆 peptide 的 web_id，並記錄來源的權威性。

    回傳 (web_id, source)。source 一併寫進 DB，讓「這個值有多可信」
    留在資料裡而不是消失在腳本邏輯裡。權威性由高到低：

      detail_csv  個別 CSV 內的真實 ID
      filename    檔名（已驗證過與內容高度一致才採用）
      api         官網 API 的落盤快取
      derived     由總表 SYNTHESIS TYPE 推導 —— 輸入可能過期，最後退路
    """
    if web_id_from_csv:
        return web_id_from_csv, "detail_csv"

    # 空殼 CSV（只有表頭、無序列列）。檔名已經是改名後的權威值，
    # 而且隨 repo 一起發佈；API 快取則在 .gitignore 內，clone 後不存在。
    if trust_filename:
        v = web_id_from_filename(fn)
        if v:
            return v, "filename"

    p = os.path.join(API_CACHE, f"{num}.json")
    if os.path.exists(p):
        try:
            with open(p) as f:
                v = (json.load(f) or {}).get("dbaaspId")
            if v and v.split("_")[0] in PREFIX_SYNTHESIS:
                return v, "api"
        except (OSError, ValueError):
            pass

    derived = make_web_id(num, meta.get("synthesis_type"))
    if derived:
        return derived, "derived"
    return f"DBAASP_{num}", "unknown"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None,
                    help="只處理前 N 個 CSV（試跑用）")
    ap.add_argument("--db", default=None)
    args = ap.parse_args()

    if not os.path.isdir(CSV_DIR):
        sys.exit(f"找不到 {CSV_DIR}；請先執行  tar -xf mono10-50.tar.xz")

    print("讀取 master CSV ...", flush=True)
    master = read_master()
    print(f"  master peptide 筆數：{len(master):,}")

    files = sorted(os.listdir(CSV_DIR))
    files = [f for f in files if f.endswith(".csv")]
    if args.limit:
        files = files[:args.limit]

    conn = dbmod.connect(args.db)
    # 直接丟表重建：CREATE TABLE IF NOT EXISTS 不會替既有表補欄位，
    # schema 改版後若只 DELETE 會留著舊欄位、靜默寫入錯誤結果。
    dbmod.drop_tables(conn)
    dbmod.init_schema(conn)
    cur = conn.cursor()

    stats = Counter()
    vocab = {}          # canonical -> [display, count]
    pep_rows, act_rows = [], []
    fn_agree = [0, 0]   # [檔名與內容相符數, 可比對總數]

    print(f"解析 {len(files):,} 個 peptide CSV ...", flush=True)
    for n, fn in enumerate(files, 1):
        if n % 4000 == 0:
            print(f"  ... {n:,}/{len(files):,}", flush=True)

        num = parse_id(fn[:-4])
        if num is None:
            stats["skip_badname"] += 1
            continue
        pid = str(num)
        meta = master.get(pid)
        if not meta or not meta["sequence"]:
            stats["skip_no_master"] += 1
            continue

        phys, acts, seq_detail, web_id = parse_peptide_csv(
            os.path.join(CSV_DIR, fn))
        mw, approx = molecular_weight(meta["sequence"], meta["n_terminus"],
                                      meta["c_terminus"])
        if mw is None:
            stats["mw_unavailable"] += 1
        elif approx:
            stats["mw_approx"] += 1

        rec = dict(meta)
        rec.update(phys)
        if web_id:
            fn_agree[1] += 1
            fn_agree[0] += int(web_id_from_filename(fn) == web_id)
        # web_id 延後決定：要先掃完全部檔案才知道檔名可不可信
        rec["_fn"], rec["_web_id_csv"] = fn, web_id
        # 兩個來源的序列都保留。實測有 45 筆不一致，而且沒有哪一邊
        # 一律正確：末端殘基多半是個別 CSV 較完整（總表標成 X），
        # 但 Bogorol C/D 這類 D-amino acid 標示又是總表較正確。
        # 既然無法機械判定，就兩邊都留，並標記出來供人工覆核。
        rec["sequence_detail"] = seq_detail
        rec["sequence_conflict"] = int(bool(
            seq_detail and seq_detail != rec["sequence"]))
        if rec["sequence_conflict"]:
            stats["sequence_conflict"] += 1
        rec["mol_weight"] = mw
        rec["mw_approx"] = 1 if approx else 0
        pep_rows.append(rec)
        stats["peptide"] += 1

        for a in acts:
            (species, measure, conc, unit, ph, ionic, salt,
             medium, cfu, note) = a
            if not species:
                continue
            canon = canonicalize(species)
            if canon not in vocab:
                vocab[canon] = [species, 0]
            vocab[canon][1] += 1

            op, low, high = parse_concentration(conc)
            u = normalize_unit(unit)
            um = to_micromolar(low, u, mw) if op else None

            act_rows.append({
                "numeric_id": rec["numeric_id"], "canon": canon,
                "target_species_raw": species,
                "measure": measure or None, "conc_raw": conc or None,
                "conc_op": op, "conc_low": low, "conc_high": high,
                "unit": u, "conc_um": um,
                "conc_um_approx": 1 if (um is not None and u == "µg/ml"
                                        and approx) else 0,
                "ph": ph or None, "ionic_strength": ionic or None,
                "salt_type": salt or None, "medium": medium or None,
                "cfu": cfu or None, "note": note or None,
                "source_csv": fn,
            })
            stats["activity"] += 1
            if op is None:
                stats["conc_unparsed"] += 1
            if u is None and unit:
                stats["unit_unknown"] += 1

    # ---- 決定 web_id ---------------------------------------------------
    trust = filename_is_trustworthy(fn_agree[0], fn_agree[1])
    print(f"檔名與內容一致率：{fn_agree[0]:,}/{fn_agree[1]:,}"
          f"（{'採用檔名' if trust else '不採用檔名'}）", flush=True)
    for rec in pep_rows:
        rec["web_id"], rec["web_id_source"] = resolve_web_id(
            rec["numeric_id"], rec.pop("_web_id_csv"), rec,
            rec.pop("_fn"), trust)
        stats["web_id_" + rec["web_id_source"]] += 1

    # ---- 寫入 peptide ------------------------------------------------
    print("寫入 peptide ...", flush=True)
    cols = ["numeric_id", "web_id", "web_id_source", "name", "sequence", "length",
            "n_terminus", "c_terminus", "complexity", "synthesis_type",
            "sequence_detail", "sequence_conflict",
            "target_object", "target_group_raw", "gram_pos", "gram_neg",
            "has_fungus", "has_cancer", "has_mammalian", "has_virus",
            "mol_weight", "mw_approx"] + PHYS_FIELDS
    cur.executemany(
        f"INSERT INTO peptide ({','.join(cols)}) "
        f"VALUES ({','.join('?' * len(cols))})",
        [[r.get(c) for c in cols] for r in pep_rows])

    # ---- 寫入 target_vocab -------------------------------------------
    print(f"寫入 target_vocab（{len(vocab):,} 筆 distinct target）...", flush=True)
    vrows = []
    for canon, (display, cnt) in sorted(vocab.items()):
        genus, epithet, strain = split_name(display)
        vrows.append((canon, display, genus, epithet, strain,
                      infer_kind(display), cnt))
    cur.executemany(
        "INSERT INTO target_vocab (species_canonical, species_display, genus,"
        " species_epithet, strain, kind, n_activities) "
        "VALUES (?,?,?,?,?,?,?)", vrows)
    conn.commit()

    vid = {r["species_canonical"]: r["vocab_id"]
           for r in cur.execute("SELECT vocab_id, species_canonical "
                                "FROM target_vocab")}

    # ---- 寫入 activity -----------------------------------------------
    print(f"寫入 activity（{len(act_rows):,} 筆）...", flush=True)
    acols = ["numeric_id", "vocab_id", "target_species_raw", "measure",
             "conc_raw", "conc_op", "conc_low", "conc_high", "unit",
             "conc_um", "conc_um_approx", "ph", "ionic_strength",
             "salt_type", "medium", "cfu", "note", "source_csv"]
    cur.executemany(
        f"INSERT INTO activity ({','.join(acols)}) "
        f"VALUES ({','.join('?' * len(acols))})",
        [[vid[r["canon"]] if c == "vocab_id" else r.get(c) for c in acols]
         for r in act_rows])
    conn.commit()

    dbmod.rebuild_fts(conn)
    conn.execute("ANALYZE")
    conn.commit()

    print("\n==== 建置完成 ====")
    for k in sorted(stats):
        print(f"  {k:20s} {stats[k]:>9,}")
    print(f"  {'target_vocab':20s} {len(vocab):>9,}")
    print(f"\n  DB: {args.db or dbmod.DB_PATH}")
    conn.close()


if __name__ == "__main__":
    main()
