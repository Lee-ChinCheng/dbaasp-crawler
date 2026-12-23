"""resolve_target：把「使用者講的名字」對齊到資料庫真實存在的 target。

這是本專案最核心的正確性機制。原先的做法是直接拿關鍵字做子字串比對，
使用者輸入 MRSA 會得到 0 筆——不是因為資料庫沒有抗藥金黃葡萄球菌，
而是因為資料庫把它寫成 'Staphylococcus aureus ATCC 43300' 之類的字串。

這裡採 hybrid retrieval，三路併行後合併：
    exact    canonical 完全相同            -> score 1.00
    lexical  FTS5 全文 + LIKE 子字串        -> score 0.80 / 0.72
    semantic bge-large 向量餘弦相似          -> score = cosine

重要：本模組不呼叫 LLM。LLM 的職責是「產生候選別名字串」，
把那些候選餵進這裡逐一比對；只有比對成功的才允許進入 SQL 查詢。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, asdict

from core import db as dbmod
from core.vocab import canonicalize, embed, unpack


@dataclass
class Match:
    vocab_id: int
    species_display: str
    n_activities: int
    kind: str
    score: float
    via: str              # exact / fts / like / vector

    def as_dict(self):
        return asdict(self)


_cache = {"rows": None, "vecs": None, "db": None}


def _load_vectors(conn, db_key):
    """把 6,700 筆向量一次載進記憶體（約 27 MB），之後查詢走純 numpy。"""
    if _cache["db"] == db_key and _cache["vecs"] is not None:
        return _cache["rows"], _cache["vecs"]

    rows = conn.execute(
        "SELECT vocab_id, species_display, n_activities, kind, embedding "
        "FROM target_vocab WHERE embedding IS NOT NULL "
        "ORDER BY vocab_id").fetchall()
    try:
        import numpy as np
        mat = np.array([unpack(r["embedding"]) for r in rows], dtype="float32")
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        mat = mat / norms
    except ImportError:
        mat = None
    meta = [(r["vocab_id"], r["species_display"], r["n_activities"], r["kind"])
            for r in rows]
    _cache.update(rows=meta, vecs=mat, db=db_key)
    return meta, mat


_STOP = {"sp", "spp", "strain", "subsp", "var", "the", "and"}


def _fts_query(term: str) -> str:
    """把自由文字轉成安全的 FTS5 查詢（去除運算子，各詞前綴比對）。

    長度 <= 2 的 token 一律丟棄：前綴比對 's'* 會命中半個資料庫，
    實測 "baker's yeast" 就是被這個碎片污染的。
    """
    toks = [t for t in re.findall(r"[0-9a-zA-Z\u4e00-\u9fff]+", term)
            if len(t) >= 3 and t.lower() not in _STOP]
    return " OR ".join(f'"{t}"*' for t in toks) if toks else ""


def _query_genus(term: str):
    """抓出查詢字串裡的屬名（二名法第一個詞），用於跨屬誤命中的懲罰。"""
    toks = re.findall(r"[A-Za-z]+", term or "")
    if not toks:
        return None
    first = toks[0]
    if len(first) >= 4 and first[0].isupper() and first[1:].islower():
        return first.lower()
    return None


GENUS_LOCK_MIN = 0.80      # 首位命中要多有把握，才足以當作屬的錨點


def resolve_target(term: str, limit: int = 15, min_score: float = 0.62,
                   genus_lock: bool = True, conn=None, db_path: str = None):
    """把 term 對齊到 target_vocab，回傳命中清單（依 score 排序）。

    回傳的每一筆都是資料庫裡確實存在的字串，且附 n_activities，
    讓使用者（或 agent）能當場判斷這個對齊是否合理。
    """
    own = conn is None
    conn = conn or dbmod.connect(db_path, readonly=True)
    try:
        hits: dict[int, Match] = {}

        def add(vid, disp, n, kind, score, via):
            cur = hits.get(vid)
            if cur is None or score > cur.score:
                hits[vid] = Match(vid, disp, n, kind, round(float(score), 4), via)

        canon = canonicalize(term)
        if not canon:
            return []

        # 1) exact ----------------------------------------------------
        for r in conn.execute(
                "SELECT vocab_id, species_display, n_activities, kind "
                "FROM target_vocab WHERE species_canonical = ?", (canon,)):
            add(r["vocab_id"], r["species_display"], r["n_activities"],
                r["kind"], 1.0, "exact")

        # 2) lexical --------------------------------------------------
        q = _fts_query(term)
        if q:
            try:
                fts = conn.execute(
                    "SELECT v.vocab_id, v.species_display, v.n_activities,"
                    " v.kind, bm25(vocab_fts) AS rank FROM vocab_fts f "
                    "JOIN target_vocab v ON v.vocab_id = f.rowid "
                    "WHERE vocab_fts MATCH ? "
                    "ORDER BY rank LIMIT 50", (q,)).fetchall()
                # bm25 越小越相關；壓到 0.86 ~ 0.70 之間，避免平手分數
                # 蓋過語意檢索的真命中
                for i, r in enumerate(fts):
                    add(r["vocab_id"], r["species_display"],
                        r["n_activities"], r["kind"],
                        0.86 - 0.16 * (i / max(len(fts) - 1, 1)), "fts")
            except Exception:
                pass          # FTS 不可用時靜默降級到 LIKE

        for r in conn.execute(
                "SELECT vocab_id, species_display, n_activities, kind "
                "FROM target_vocab WHERE species_canonical LIKE ? "
                "ORDER BY n_activities DESC LIMIT 50", (f"%{canon}%",)):
            add(r["vocab_id"], r["species_display"], r["n_activities"],
                r["kind"], 0.72, "like")

        # 3) semantic -------------------------------------------------
        meta, mat = _load_vectors(conn, db_path or dbmod.DB_PATH)
        if mat is not None and len(meta):
            import numpy as np
            qv = np.array(embed(term)[0], dtype="float32")
            nrm = float(np.linalg.norm(qv)) or 1.0
            sims = mat @ (qv / nrm)
            top = np.argsort(-sims)[:max(limit * 3, 30)]
            for i in top:
                s = float(sims[i])
                if s < min_score:
                    break
                vid, disp, n, kind = meta[i]
                add(vid, disp, n, kind, s, "vector")

        # 跨屬懲罰：查詢明確指名某個屬時，別屬的候選降權。
        # 'Klebsiella pneumoniae' 不該因為共用 pneumoniae 這個種小名
        # 就把 Streptococcus pneumoniae 排到前面——那是完全不同的菌。
        qg = _query_genus(term)
        if qg:
            vg = {r["vocab_id"]: (r["genus"] or "").lower()
                  for r in conn.execute(
                      "SELECT vocab_id, genus FROM target_vocab")}
            for m in hits.values():
                g = vg.get(m.vocab_id, "")
                if g and g != qg and m.via != "exact":
                    m.score = round(m.score * 0.82, 4)
                    m.via += "/xgenus"

        out = [m for m in hits.values() if m.score >= min_score]
        out.sort(key=lambda m: (-m.score, -m.n_activities))

        # 屬鎖定：向量檢索會把「知名病原菌」彼此拉近——查 MRSA 時
        # Candida albicans 也拿到 0.778。對人類使用者只是雜訊，
        # 但 agent 會照單全收送進 SQL，實測會讓 24% 的結果是 Candida。
        # 因此當首位命中夠有把握時，鎖定它的屬，丟掉跨屬候選。
        # 門檻 0.80 是刻意的：像 "baker's yeast" 這種首位只有 0.777 的
        # 模糊查詢不該被鎖死，Saccharomyces 與 Pichia 都該保留。
        if genus_lock and out:
            vg = {r["vocab_id"]: (r["genus"] or "").lower()
                  for r in conn.execute(
                      "SELECT vocab_id, genus FROM target_vocab")}
            anchor = vg.get(out[0].vocab_id, "")
            if anchor and out[0].score >= GENUS_LOCK_MIN:
                kept = [m for m in out
                        if vg.get(m.vocab_id, "") == anchor or m.via == "exact"]
                if kept:
                    out = kept
        return out[:limit]
    finally:
        if own:
            conn.close()


def total_activities(matches) -> int:
    return sum(m.n_activities for m in matches)
