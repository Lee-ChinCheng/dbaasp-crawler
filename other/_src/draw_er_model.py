#!/usr/bin/env python3
"""Draw the dbaasp-crawler SQLite ER model as a PNG.

欄位與實際 data/dbaasp.sqlite 的 schema 一致（W1 完成後版本）。
重跑：python3 other/_src/draw_er_model.py
"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import FancyBboxPatch, Rectangle

font_manager.fontManager.addfont(
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf")
plt.rcParams["font.family"] = ["DejaVu Sans", "Droid Sans Fallback"]
plt.rcParams["axes.unicode_minus"] = False

INK, MUTED, LINE = "#1f2933", "#6b7280", "#9aa5b1"

W = 4.80
ROW_H = 0.300
HDR_H = 0.92
YTOP = 9.30
X = {"peptide": 0.40, "activity": 6.70, "target_vocab": 13.00}

# kind: PK / FK / U / c(alc) / s(ource=DBAASP 原站提供) / ''
TABLES = {
    "peptide": {
        "accent": "#2d6a9f",
        "sub": "一列 = 一個 DBAASP peptide        18,460 列",
        "rows": [
            ("PK", "numeric_id", "INTEGER  75   官網 API 的真正鍵"),
            ("", "web_id", "TEXT   'DBAASPS_75'   顯示/連結用"),
            ("", "web_id_source", "TEXT   detail_csv/api/derived"),
            ("", "name", "TEXT   'CATH-1, Fowlicidin-1'"),
            ("", "sequence", "TEXT   'KVvvKWVvKvVK'"),
            ("", "length", "INTEGER  10–50"),
            ("", "n_terminus", "TEXT   'C16'"),
            ("", "c_terminus", "TEXT   'AMD'"),
            ("", "complexity", "TEXT   'Monomer'"),
            ("", "synthesis_type", "TEXT   Synthetic / Ribosomal"),
            ("", "target_object", "TEXT   'Lipid Bilayer'"),
            ("", "target_group_raw", "TEXT   'Gram+  Gram-  Fungus'"),
            ("", "gram_pos / gram_neg", "INTEGER  0/1   ← 由 raw 拆解"),
            ("", "has_fungus / _cancer", "INTEGER  0/1   ← 由 raw 拆解"),
            ("", "has_mammalian / _virus", "INTEGER  0/1   ← 由 raw 拆解"),
            ("c", "mol_weight", "REAL   由 sequence 計算  (15,648 筆)"),
            ("c", "mw_approx", "INTEGER  1 = 末端修飾未完全套用"),
            ("s", "net_charge", "REAL"),
            ("s", "norm_hydrophobicity", "REAL"),
            ("s", "isoelectric_point", "REAL"),
            ("s", "penetration_depth", "REAL"),
            ("s", "tilt_angle", "REAL"),
            ("s", "disordered_propensity", "REAL"),
            ("s", "linear_moment", "REAL"),
            ("s", "aggregation_propensity", "REAL"),
            ("s", "hydrophobic_angle", "REAL"),
            ("s", "amphiphilicity_index", "REAL"),
        ],
    },
    "activity": {
        "accent": "#b45309",
        "sub": "一列 = 一筆 assay 量測（事實表）     139,909 列",
        "rows": [
            ("PK", "activity_id", "INTEGER  autoincrement"),
            ("FK", "numeric_id", "→ peptide.numeric_id"),
            ("FK", "vocab_id", "→ target_vocab.vocab_id"),
            ("", "target_species_raw", "原始字串，不改寫"),
            ("", "measure", "TEXT   MIC / MBC / IC50"),
            ("", "conc_raw", "TEXT   '>100'  原樣保留"),
            ("", "conc_op", "TEXT   =  >  <  >=  <=  range"),
            ("", "conc_low / conc_high", "REAL   range 用兩端表示"),
            ("", "unit", "TEXT   µM / µg/ml"),
            ("c", "conc_um", "REAL   統一換算為 µM (121,351 筆)"),
            ("c", "conc_um_approx", "INTEGER  1 = 由近似 MW 換算"),
            ("", "ph / ionic_strength", "TEXT"),
            ("", "salt_type / medium", "TEXT   'LBB'"),
            ("", "cfu", "TEXT   '1E6'"),
            ("", "note", "TEXT"),
            ("", "source_csv", "TEXT   provenance"),
        ],
    },
    "target_vocab": {
        "accent": "#15803d",
        "sub": "一列 = 資料庫實際出現過的一個 target     6,702 列\n★ 別名對齊的唯一事實來源",
        "rows": [
            ("PK", "vocab_id", "INTEGER  autoincrement"),
            ("U", "species_canonical", "TEXT   正規化小寫鍵"),
            ("", "species_display", "TEXT   顯示用原字串"),
            ("", "genus", "TEXT   'Staphylococcus'"),
            ("", "species_epithet", "TEXT   'aureus'"),
            ("", "strain", "TEXT   'ATCC 43300'"),
            ("", "kind", "TEXT   bacteria / fungus / cell"),
            ("", "n_activities", "INTEGER  命中筆數（回傳使用者）"),
            ("c", "embedding", "BLOB   1024-d float32"),
            ("", "embedding_model", "TEXT   'bge-large'  供汰換追蹤"),
        ],
    },
}

BADGE = {
    "PK": ("#2d6a9f", "PK", 0.42), "FK": ("#b45309", "FK", 0.42),
    "U": ("#6b7280", "U", 0.42), "c": ("#7c3aed", "calc", 0.56),
    "s": ("#0e7490", "src", 0.50),
}


def badge(ax, x, y, kind):
    if not kind:
        return
    color, label, w = BADGE[kind]
    ax.add_patch(FancyBboxPatch((x, y - 0.095), w, 0.215,
                                boxstyle="round,pad=0.012,rounding_size=0.05",
                                fc=color, ec="none", zorder=4))
    ax.text(x + w / 2, y + 0.010, label, ha="center", va="center",
            fontsize=6.0, color="white", fontweight="bold", zorder=5)


def draw_table(ax, name, spec):
    x = X[name]
    n = len(spec["rows"])
    h = HDR_H + n * ROW_H + 0.16
    ybot = YTOP - h

    ax.add_patch(FancyBboxPatch((x + 0.04, ybot - 0.05), W, h,
                                boxstyle="round,pad=0,rounding_size=0.09",
                                fc="#000000", ec="none", alpha=0.07, zorder=1))
    ax.add_patch(FancyBboxPatch((x, ybot), W, h,
                                boxstyle="round,pad=0,rounding_size=0.09",
                                fc="white", ec=LINE, lw=1.0, zorder=2))
    ax.add_patch(Rectangle((x, YTOP - HDR_H), W, HDR_H,
                           fc=spec["accent"], ec="none", zorder=3))
    ax.add_patch(Rectangle((x, YTOP - 0.09), W, 0.09,
                           fc=spec["accent"], ec="none", zorder=3))

    ax.text(x + 0.22, YTOP - 0.33, name, fontsize=13, color="white",
            fontweight="bold", va="center", zorder=5)
    ax.text(x + 0.22, YTOP - 0.69, spec["sub"], fontsize=6.9,
            color="#eef2f6", va="center", zorder=5, linespacing=1.4)

    for i, (kind, col, typ) in enumerate(spec["rows"]):
        ry = YTOP - HDR_H - 0.08 - i * ROW_H - ROW_H / 2
        if i % 2 == 1:
            ax.add_patch(Rectangle((x + 0.012, ry - ROW_H / 2), W - 0.024,
                                   ROW_H, fc="#f7f9fb", ec="none", zorder=2.5))
        badge(ax, x + 0.17, ry, kind)
        ax.text(x + 0.80, ry, col, fontsize=7.6, color=INK, va="center", zorder=5)
        ax.text(x + 2.62, ry, typ, fontsize=6.5, color=MUTED, va="center", zorder=5)
    return ybot


def crowsfoot(ax, x, y, direction):
    for dy in (-0.17, 0, 0.17):
        ax.plot([x, x + 0.34 * direction], [y, y + dy], color="#4b5563",
                lw=1.3, zorder=6, solid_capstyle="round")


def relation(ax, x0, x1, y, left_card, right_card, caption, bar_at):
    ax.plot([x0, x1], [y, y], color="#4b5563", lw=1.3, zorder=6)
    bx = x0 + 0.09 if bar_at == "left" else x1 - 0.09
    ax.plot([bx, bx], [y - 0.17, y + 0.17], color="#4b5563", lw=1.3, zorder=6)
    crowsfoot(ax, x1, y, -1) if bar_at == "left" else crowsfoot(ax, x0, y, 1)
    mid = (x0 + x1) / 2
    ax.text(mid, y + 0.16, left_card, fontsize=9, color="#374151",
            ha="center", va="bottom", fontweight="bold", zorder=7)
    ax.text(mid, y - 0.20, right_card, fontsize=9, color="#374151",
            ha="center", va="top", fontweight="bold", zorder=7)
    ax.text(mid, y + 0.62, caption, fontsize=7.0, color=MUTED,
            ha="center", va="bottom", linespacing=1.4, zorder=7)


fig, ax = plt.subplots(figsize=(17.0, 9.6), dpi=185)
ax.set_xlim(0, 18.0)
ax.axis("off")
fig.patch.set_facecolor("#fdfdfe")

ax.text(0.40, 10.14, "dbaasp-crawler — SQLite ER Model",
        fontsize=17, fontweight="bold", color=INK, va="center")
ax.text(0.40, 9.76,
        "18,460 個 peptide CSV  →  正規化為三張表，建置 7 秒 / 62.6 MB。"
        "activity 為事實表，承接 peptide 與 target_vocab 的多對多關係。",
        fontsize=8.6, color=MUTED, va="center")

bottoms = {n: draw_table(ax, n, s) for n, s in TABLES.items()}

y_rel = YTOP - 3.6
relation(ax, X["peptide"] + W, X["activity"], y_rel, "1", "N",
         "一個 peptide\n可有多筆 assay", bar_at="left")
relation(ax, X["activity"] + W, X["target_vocab"], y_rel, "N", "1",
         "每筆 assay 綁定到\n一個真實 target", bar_at="right")

# 圖例
lg_y = min(bottoms.values()) - 0.52
for i, (k, (c, lab, w)) in enumerate(
        [(k, BADGE[k]) for k in ("PK", "FK", "U", "c", "s")]):
    lx = 0.40 + i * 2.75
    badge(ax, lx, lg_y, k)
    desc = {"PK": "主鍵", "FK": "外鍵", "U": "唯一鍵",
            "c": "本專案確定性計算", "s": "DBAASP 原站提供"}[k]
    ax.text(lx + w + 0.16, lg_y, desc, fontsize=7.4, color="#374151",
            va="center", zorder=5)

note = ("設計重點    ①  原始字串（target_species_raw / conc_raw）一律保留，"
        "正規化欄位另存  →  可稽核、可回溯\n"
        "②  target_vocab 是 LLM 別名展開的唯一落地目標：agent 產生的別名必須先比對到此表，"
        "才能進入 SQL 查詢  →  杜絕靜默空結果\n"
        "③  conc_um 由 mol_weight 確定性換算（µg/ml → µM，45,626 筆），"
        "LLM 不參與任何數值運算；資訊不足時留 NULL，不臆測")

fbot = lg_y - 1.52
ax.add_patch(FancyBboxPatch((0.40, fbot), 17.2, 1.16,
                            boxstyle="round,pad=0.04,rounding_size=0.09",
                            fc="#f1f5f9", ec="#dde3ea", lw=1.0, zorder=1))
ax.text(0.68, fbot + 0.58, note, fontsize=7.8, color="#374151",
        va="center", linespacing=1.85, zorder=3)

ax.set_ylim(fbot - 0.30, 10.44)

out = "/home/cclee/DBAASP/dbaasp-crawler/other/er_model.png"
fig.savefig(out, dpi=185, bbox_inches="tight",
            facecolor=fig.get_facecolor(), pad_inches=0.20)
print("saved:", out)
