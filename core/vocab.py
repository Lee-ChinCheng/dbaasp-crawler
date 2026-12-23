"""target_vocab：別名對齊的唯一事實來源。

本模組負責把「使用者講的名字」映射到「資料庫裡真實存在的字串」。
LLM 可以生成候選別名，但只有通過這裡比對成功的別名才允許進入 SQL 查詢。
這道關卡的目的是杜絕「LLM 給了一個資料庫沒有的別名 -> 查詢靜默回傳空結果」。

檢索策略為 hybrid：
    1. exact      canonical 完全相同
    2. lexical    FTS5 全文 + 子字串（抓得到 'coli' -> 'Escherichia coli ...'）
    3. semantic   bge-large 向量餘弦相似（抓得到 'MRSA' -> 'S. aureus ...'）
"""
from __future__ import annotations

import array
import os
import re
import unicodedata

import requests

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
EMBED_MODEL = os.environ.get("DBAASP_EMBED_MODEL", "bge-large")
EMBED_DIM = 1024

_FUNGUS = ("candida", "aspergillus", "cryptococcus", "trichophyton",
           "microsporum", "fusarium", "saccharomyces", "malassezia",
           "penicillium", "rhizopus", "epidermophyton", "mucor",
           "sporothrix", "blastomyces", "histoplasma", "yeast", "fungus")
_CELL = ("cell", "cells", "hela", "hek", "mcf", "hepg2", "a549", "caco",
         "raw 264", "3t3", "jurkat", "pc-3", "pc3", "mda-mb", "sk-", "u937",
         "k562", "erythrocyte", "rbc", "fibroblast", "keratinocyte",
         "macrophage", "lymphocyte", "carcinoma", "melanoma", "line")
_VIRUS = ("virus", "hiv", "influenza", "hsv", "sars", "hepatitis")


def canonicalize(name: str) -> str:
    """正規化成比對用的鍵：NFKC、小寫、收斂空白與標點。

    刻意不做詞幹化或縮寫展開——那是 resolve 階段的事，
    canonical 必須是可逆、可解釋的機械轉換。
    """
    if not name:
        return ""
    s = unicodedata.normalize("NFKC", name).strip().lower()
    s = s.replace("–", "-").replace("—", "-")
    s = re.sub(r"[\u00a0\s]+", " ", s)
    s = re.sub(r"\s*([,;:])\s*", r"\1 ", s)
    return s.strip(" .,;:")


_BINOMIAL = re.compile(r"\b[A-Z][a-z]{2,}\.?\s+[a-z]{3,}\b")
_ACRONYM = re.compile(r"\b[A-Z]{2,6}(?:-[A-Za-z0-9]+)?\b")


def extract_name_candidates(text: str, limit: int = 8):
    """從 LLM 的自由文字回應裡抽出可用的名稱候選。

    小模型常常不遵守「逗號分隔」的指示，直接 split(',') 會得到一整塊字串。
    與其相信模型的格式，不如用確定性規則把候選挑出來——
    這和本專案「驗證模型輸出而非信任它」的原則一致。
    """
    if not text:
        return []
    out, seen = [], set()

    def push(s):
        s = s.strip(" .,;:，、\n\t")
        if 2 < len(s) <= 60 and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)

    for part in re.split(r"[,;/\n\r]+", text):      # 先依分隔符切
        p = part.strip()
        if p and len(p.split()) <= 5:
            push(p)
    for m in _BINOMIAL.finditer(text):              # 再補抓二名法
        push(m.group(0))
    for m in _ACRONYM.finditer(text):               # 以及 MRSA / VRE 這類縮寫
        push(m.group(0))
    return out[:limit]


def split_name(display: str):
    """粗略拆出 (genus, species_epithet, strain)。

    僅為二名法的啟發式拆解，供篩選與顯示使用；
    原始字串一律保存在 species_display，拆錯不影響正確性。
    """
    if not display:
        return None, None, None
    toks = display.strip().split()
    if not toks:
        return None, None, None
    genus = toks[0] if toks[0][:1].isupper() else None
    epithet = None
    strain = None
    if genus and len(toks) > 1:
        cand = toks[1]
        if cand.islower() and cand.isalpha():
            epithet = cand
            strain = " ".join(toks[2:]) or None
        else:
            strain = " ".join(toks[1:]) or None
    elif len(toks) > 1:
        strain = " ".join(toks[1:])
    return genus, epithet, strain


def infer_kind(display: str) -> str:
    """啟發式分類，供 UI 分組用；不作為查詢正確性的依據。"""
    s = (display or "").lower()
    if any(k in s for k in _VIRUS):
        return "virus"
    if any(k in s for k in _FUNGUS):
        return "fungus"
    if any(k in s for k in _CELL):
        return "cell"
    if s and s[0].isupper() or re.match(r"^[a-z]+ [a-z]+", s):
        return "bacteria"
    return "other"


# --------------------------------------------------------------------
# embedding
# --------------------------------------------------------------------
def embed(texts, model: str = None, timeout: int = 300):
    """呼叫 Ollama 取得 embedding。keep_alive=-1 讓模型常駐本機。"""
    if isinstance(texts, str):
        texts = [texts]
    r = requests.post(
        f"{OLLAMA_URL}/api/embed",
        json={"model": model or EMBED_MODEL, "input": list(texts),
              "keep_alive": -1},
        timeout=timeout,
    )
    r.raise_for_status()
    return r.json()["embeddings"]


def pack(vec) -> bytes:
    return array.array("f", vec).tobytes()


def unpack(blob: bytes):
    a = array.array("f")
    a.frombytes(blob)
    return a
