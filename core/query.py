"""確定性查詢層：所有資料存取都走這裡，LLM 永遠不碰資料。

設計約束（因為 agent 的 context 只有 8,192 tokens）：
    回傳一律是「摘要 + 上限筆數的樣本」，完整結果走 export_csv 直接出檔，
    不經過 LLM。把 139,909 筆塞進 prompt 是這個架構明確拒絕的做法。
"""
from __future__ import annotations

import csv
import os

from core import db as dbmod
from core.ids import parse_id, peptide_url

MAX_ROWS = 25          # 回給 agent 的樣本上限
GRAM_COL = {"gram+": "gram_pos", "gram-": "gram_neg"}


def _conn(conn, db_path):
    return (conn, False) if conn else (dbmod.connect(db_path, readonly=True), True)


CYTOTOX_NOT_EXISTS = (
    "NOT EXISTS (SELECT 1 FROM activity ax "
    "JOIN target_vocab vx ON vx.vocab_id = ax.vocab_id "
    "WHERE ax.numeric_id = a.numeric_id AND vx.kind = 'cell')")


def _build_where(species=None, vocab_ids=None, measure=None,
                 conc_max_um=None, conc_min_um=None, length_min=None,
                 length_max=None, gram=None, synthesis_type=None,
                 exclude_cytotoxic=False, exclude_unparsed_conc=True):
    """組出 WHERE 子句與參數。

    search_peptides 與 export_csv 共用同一組條件——
    兩者若各自組條件，使用者看到的筆數就會和匯出的檔案對不上。
    """
    where, params = ["1=1"], []

    if vocab_ids:
        where.append(f"a.vocab_id IN ({','.join('?' * len(vocab_ids))})")
        params += list(vocab_ids)
    elif species:
        where.append(f"v.species_display IN ({','.join('?' * len(species))})")
        params += list(species)

    if measure:
        where.append("UPPER(a.measure) = UPPER(?)")
        params.append(measure)
    if conc_max_um is not None:
        where.append("a.conc_um IS NOT NULL AND a.conc_um <= ?")
        params.append(float(conc_max_um))
    if conc_min_um is not None:
        where.append("a.conc_um IS NOT NULL AND a.conc_um >= ?")
        params.append(float(conc_min_um))
    if exclude_unparsed_conc:
        where.append("a.conc_op IS NOT NULL")
    if length_min is not None:
        where.append("p.length >= ?")
        params.append(int(length_min))
    if length_max is not None:
        where.append("p.length <= ?")
        params.append(int(length_max))
    if synthesis_type:
        where.append("p.synthesis_type = ?")
        params.append(synthesis_type)
    if gram:
        col = GRAM_COL.get(str(gram).strip().lower())
        if col:
            where.append(f"p.{col} = 1")
    if exclude_cytotoxic:
        # 交叉比對放在 SQL 裡，而不是讓 agent 把幾十個 ID 搬到另一個工具。
        # 實測 20b 模型無法穩定組出 ID 陣列——與其對抗模型的弱項，
        # 不如把這段資料搬運從它的職責裡拿掉。
        where.append(CYTOTOX_NOT_EXISTS)

    base = (f"FROM activity a "
            f"JOIN peptide p ON p.numeric_id = a.numeric_id "
            f"LEFT JOIN target_vocab v ON v.vocab_id = a.vocab_id "
            f"WHERE {' AND '.join(where)}")
    return base, params


def search_peptides(species=None, vocab_ids=None, measure=None,
                    conc_max_um=None, conc_min_um=None,
                    length_min=None, length_max=None, gram=None,
                    synthesis_type=None, exclude_cytotoxic=False,
                    exclude_unparsed_conc=True,
                    limit=MAX_ROWS, conn=None, db_path=None):
    """依條件查 activity，回傳摘要與樣本列。

    species 必須是 target_vocab.species_display 的真實字串
    （由 resolve_target 產生）。這裡不做模糊比對——模糊比對屬於對齊階段，
    查詢階段只接受已驗證的值。
    """
    conn, own = _conn(conn, db_path)
    try:
        base, params = _build_where(
            species, vocab_ids, measure, conc_max_um, conc_min_um,
            length_min, length_max, gram, synthesis_type,
            exclude_cytotoxic, exclude_unparsed_conc)

        agg = conn.execute(
            f"SELECT COUNT(*) AS n_act, COUNT(DISTINCT a.numeric_id) AS n_pep, "
            f"COUNT(DISTINCT p.sequence) AS n_seq, "
            f"MIN(a.conc_um) AS min_um, MAX(a.conc_um) AS max_um {base}",
            params).fetchone()

        rows = conn.execute(
            f"SELECT p.web_id, p.numeric_id, p.sequence, p.length, "
            f"v.species_display AS species, a.measure, a.conc_raw, a.unit, "
            f"a.conc_um, a.medium, p.gram_pos, p.gram_neg {base} "
            f"ORDER BY (a.conc_um IS NULL), a.conc_um ASC LIMIT ?",
            params + [int(limit)]).fetchall()

        return {
            "n_activities": agg["n_act"],
            "n_peptides": agg["n_pep"],
            "n_unique_sequences": agg["n_seq"],
            "conc_um_range": ([round(agg["min_um"], 3), round(agg["max_um"], 3)]
                              if agg["min_um"] is not None else None),
            "returned": len(rows),
            "truncated": agg["n_act"] > len(rows),
            "rows": [dict(r) for r in rows],
            "_filter": {k: v for k, v in dict(
                species=species, vocab_ids=vocab_ids, measure=measure,
                conc_max_um=conc_max_um, conc_min_um=conc_min_um,
                length_min=length_min, length_max=length_max, gram=gram,
                synthesis_type=synthesis_type).items() if v is not None},
        }
    finally:
        if own:
            conn.close()


def get_peptide(peptide_id, conn=None, db_path=None):
    """取單一 peptide 的完整資料 + DBAASP 原始連結（provenance）。

    peptide_id 前綴不敏感：'DBAASPR_75'、'DBAASPS_75'、'75' 都打到同一筆。
    本專案過去 84% 的檔名前綴是錯的，同仁手上流通的舊匯出檔與筆記也
    全是 DBAASPR_ 開頭。若查詢要求前綴正確，等於把我們自己造成的錯誤
    轉嫁給使用者——官網自己也是忽略前綴的。
    """
    conn, own = _conn(conn, db_path)
    try:
        num = parse_id(peptide_id)
        if num is None:
            return {"error": f"無法解析識別碼 {peptide_id!r}；"
                             f"預期如 DBAASPS_75 或 75"}
        p = conn.execute("SELECT * FROM peptide WHERE numeric_id = ?",
                         (num,)).fetchone()
        if not p:
            return {"error": f"找不到 {peptide_id}"}
        acts = conn.execute(
            "SELECT v.species_display AS species, a.measure, a.conc_raw, "
            "a.unit, a.conc_um, a.medium FROM activity a "
            "LEFT JOIN target_vocab v ON v.vocab_id = a.vocab_id "
            "WHERE a.numeric_id = ? ORDER BY (a.conc_um IS NULL), a.conc_um "
            "LIMIT ?", (num, MAX_ROWS)).fetchall()
        d = dict(p)
        d["url"] = peptide_url(d["web_id"])
        # 呼叫端給的若是舊前綴，明講我們實際回了哪一筆，不要默默換掉
        if str(peptide_id).strip() not in (d["web_id"], str(num)):
            d["requested_as"] = str(peptide_id).strip()
        d["activities"] = [dict(a) for a in acts]
        return d
    finally:
        if own:
            conn.close()


def cytotoxicity(peptide_ids, kinds=("cell",), conn=None, db_path=None):
    """查這批 peptide 對哺乳類細胞／紅血球的毒性紀錄。

    用於「排除有細胞毒性的 peptide」這類需要交叉比對的查詢。
    識別碼前綴不敏感，理由同 get_peptide。
    """
    conn, own = _conn(conn, db_path)
    try:
        if not peptide_ids:
            return {"with_records": [], "clean": []}
        nums, bad = [], []
        for raw in peptide_ids:
            n = parse_id(raw)
            (nums.append(n) if n is not None else bad.append(raw))
        if not nums:
            return {"with_records": [], "clean": [], "unparsable_ids": bad}
        ph = ",".join("?" * len(nums))
        kh = ",".join("?" * len(kinds))
        rows = conn.execute(
            f"SELECT p.web_id, a.numeric_id, v.species_display AS species, "
            f"a.measure, a.conc_raw, a.unit, a.conc_um FROM activity a "
            f"JOIN peptide p ON p.numeric_id = a.numeric_id "
            f"JOIN target_vocab v ON v.vocab_id = a.vocab_id "
            f"WHERE a.numeric_id IN ({ph}) AND v.kind IN ({kh}) "
            f"ORDER BY a.numeric_id LIMIT 200",
            nums + list(kinds)).fetchall()
        hit = {r["numeric_id"] for r in rows}
        clean = [r["web_id"] for r in conn.execute(
            f"SELECT web_id FROM peptide WHERE numeric_id IN ({ph})", nums)
            if r["web_id"] and parse_id(r["web_id"]) not in hit]
        out = {
            "with_records": [dict(r) for r in rows[:MAX_ROWS]],
            "n_with_records": len(hit),
            "clean": clean,
        }
        if bad:
            out["unparsable_ids"] = bad
        return out
    finally:
        if own:
            conn.close()


CLASSIC_HEADER = ['Seq_ID', 'Seq', 'DB_ID', 'Target Species',
                  'Activity Measure', 'Activity', 'Unit', 'pH',
                  'Ionic Strength mM', 'Salt Type', 'Medium', 'CFU',
                  'Note', 'Gram']


def export_csv(out_path, species=None, vocab_ids=None, conn=None,
               db_path=None, **filters):
    """輸出完整結果為 CSV，欄位與既有 step1_arrange.py 完全相同。

    完整結果不經過 LLM——agent 只拿到摘要，檔案由 SQL 直接產生。
    """
    conn, own = _conn(conn, db_path)
    try:
        # 與 search_peptides 共用同一組 WHERE：使用者看到的筆數
        # 必須等於檔案裡的列數，否則整個工具就失去可信度。
        base, params = _build_where(species=species, vocab_ids=vocab_ids,
                                    **filters)
        rows = conn.execute(
            f"SELECT p.sequence, p.web_id, a.target_species_raw, "
            f"a.measure, a.conc_raw, a.unit, a.ph, a.ionic_strength, "
            f"a.salt_type, a.medium, a.cfu, a.note, p.gram_pos, p.gram_neg "
            f"{base} ORDER BY p.sequence", params).fetchall()
        if not rows:
            return {"path": None, "n_rows": 0, "n_sequences": 0}

        seq_id, seen = 0, {}
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        with open(out_path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(CLASSIC_HEADER)
            for r in rows:
                if r["sequence"] not in seen:
                    seq_id += 1
                    seen[r["sequence"]] = seq_id
                gram = ", ".join(
                    g for g, on in (("Gram+", r["gram_pos"]),
                                    ("Gram-", r["gram_neg"])) if on)
                w.writerow([seen[r["sequence"]], r["sequence"], r["web_id"],
                            r["target_species_raw"], r["measure"],
                            r["conc_raw"], r["unit"], r["ph"],
                            r["ionic_strength"], r["salt_type"], r["medium"],
                            r["cfu"], r["note"], gram])
        return {"path": out_path, "n_rows": len(rows), "n_sequences": seq_id}
    finally:
        if own:
            conn.close()
