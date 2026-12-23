"""SQLite schema 與連線。

三張表的設計原則（見 other/er_model.png）：
  1. 原始字串一律保留（*_raw 欄位），正規化欄位另存 -> 可稽核、可回溯
  2. target_vocab 是 LLM 別名展開的唯一落地目標
  3. 數值換算欄位由 core/units.py 確定性產生，LLM 不參與
  4. 主鍵用 numeric_id（INTEGER），顯示用 web_id —— 理由見 core/ids.py
"""
from __future__ import annotations

import os
import sqlite3

DB_PATH = os.environ.get(
    "DBAASP_DB",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                 "data", "dbaasp.sqlite"),
)

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- 一列 = 一個 DBAASP peptide -------------------------------------------
-- 主鍵刻意用 numeric_id：它是官網 API 的真正鍵（/peptides/1126），
-- 不帶語意也不會過期。web_id 的前綴編碼 synthesisType，會隨上游修訂而變
-- （實測 numeric_id=2782 就從 Synthetic 改成 Ribosomal），不適合當鍵。
CREATE TABLE IF NOT EXISTS peptide (
    numeric_id       INTEGER PRIMARY KEY,   -- 1126；官網 /peptides/<此值>
    web_id           TEXT NOT NULL,         -- 'DBAASPS_1126'；顯示與連結用
    web_id_source    TEXT,                  -- detail_csv | api | derived
    name             TEXT,
    sequence         TEXT NOT NULL,         -- 來源：dbaasp_dw/Monomer_10-50aa.csv
    sequence_detail  TEXT,                  -- 來源：mono10-50/<web_id>.csv
    sequence_conflict INTEGER DEFAULT 0,    -- 1 = 兩個來源不一致
    length           INTEGER,
    n_terminus       TEXT,
    c_terminus       TEXT,
    complexity       TEXT,
    synthesis_type   TEXT,
    target_object    TEXT,

    target_group_raw TEXT,                  -- 'Gram+  Gram-  Fungus'
    gram_pos         INTEGER DEFAULT 0,     -- 以下由 raw 拆解
    gram_neg         INTEGER DEFAULT 0,
    has_fungus       INTEGER DEFAULT 0,
    has_cancer       INTEGER DEFAULT 0,
    has_mammalian    INTEGER DEFAULT 0,
    has_virus        INTEGER DEFAULT 0,

    mol_weight       REAL,                  -- core/units.py 計算
    mw_approx        INTEGER DEFAULT 0,     -- 1 = 末端修飾未完全套用

    -- DBAASP 原站提供的理化性質，直接解析保存（非自行計算）
    norm_hydrophobicity    REAL,
    net_charge             REAL,
    isoelectric_point      REAL,
    penetration_depth      REAL,
    tilt_angle             REAL,
    disordered_propensity  REAL,
    linear_moment          REAL,
    aggregation_propensity REAL,
    hydrophobic_angle      REAL,
    amphiphilicity_index   REAL
);

-- 一列 = 資料庫實際出現過的一個 target；別名對齊的唯一事實來源 --------
CREATE TABLE IF NOT EXISTS target_vocab (
    vocab_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    species_canonical TEXT UNIQUE NOT NULL,  -- 正規化小寫鍵
    species_display   TEXT NOT NULL,         -- 顯示用原字串
    genus             TEXT,
    species_epithet   TEXT,
    strain            TEXT,
    kind              TEXT,                  -- bacteria/fungus/cell/other
    n_activities      INTEGER DEFAULT 0,     -- 命中筆數，回傳給使用者判斷
    embedding         BLOB,                  -- 1024-d float32
    embedding_model   TEXT                   -- 產生該向量的模型，供汰換追蹤
);

-- 一列 = 一筆 assay 量測（事實表）--------------------------------------
CREATE TABLE IF NOT EXISTS activity (
    activity_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    numeric_id         INTEGER NOT NULL REFERENCES peptide(numeric_id),
    vocab_id           INTEGER REFERENCES target_vocab(vocab_id),
    target_species_raw TEXT,                 -- 原始字串，不改寫

    measure            TEXT,                 -- MIC / MBC / IC50 ...
    conc_raw           TEXT,                 -- '>100' 原樣保留
    conc_op            TEXT,                 -- = > < >= <= range
    conc_low           REAL,
    conc_high          REAL,
    unit               TEXT,                 -- µM / µg/ml
    conc_um            REAL,                 -- 統一換算為 µM
    conc_um_approx     INTEGER DEFAULT 0,    -- 1 = 由近似 MW 換算而來

    ph                 TEXT,
    ionic_strength     TEXT,
    salt_type          TEXT,
    medium             TEXT,
    cfu                TEXT,
    note               TEXT,
    source_csv         TEXT                  -- provenance
);

CREATE INDEX IF NOT EXISTS idx_act_pep     ON activity(numeric_id);
CREATE INDEX IF NOT EXISTS idx_act_vocab   ON activity(vocab_id);
CREATE INDEX IF NOT EXISTS idx_act_measure ON activity(measure);
CREATE INDEX IF NOT EXISTS idx_act_um      ON activity(conc_um);
CREATE INDEX IF NOT EXISTS idx_pep_len     ON peptide(length);
CREATE INDEX IF NOT EXISTS idx_pep_seq     ON peptide(sequence);
CREATE INDEX IF NOT EXISTS idx_pep_webid   ON peptide(web_id);
CREATE INDEX IF NOT EXISTS idx_vocab_genus ON target_vocab(genus);

-- 詞彙的字面檢索；與 embedding 併用成為 hybrid retrieval
CREATE VIRTUAL TABLE IF NOT EXISTS vocab_fts USING fts5(
    species_display,
    content='target_vocab',
    content_rowid='vocab_id',
    tokenize='unicode61'
);
"""


def connect(path: str = None, readonly: bool = False) -> sqlite3.Connection:
    p = path or DB_PATH
    if readonly:
        conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    else:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        conn = sqlite3.connect(p)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


#: 這些表由 scripts/build_db.py 全量重建；schema 改版時直接丟掉重來，
#: 因為 CREATE TABLE IF NOT EXISTS 不會替既有表補欄位。
REBUILT_TABLES = ("activity", "peptide", "target_vocab", "vocab_fts")


def drop_tables(conn: sqlite3.Connection) -> None:
    """丟棄全量重建的表。embedding 也會一併消失，須重跑 embed_vocab.py。"""
    conn.execute("PRAGMA foreign_keys = OFF")
    for t in REBUILT_TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {t}")
    conn.commit()
    conn.execute("PRAGMA foreign_keys = ON")


def rebuild_fts(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO vocab_fts(vocab_fts) VALUES('rebuild')")
    conn.commit()
