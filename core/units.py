"""確定性的數值處理：分子量、濃度字串解析、單位換算。

本模組刻意不含任何 LLM 呼叫。agent 需要換算時必須走這裡，
理由見 docs/INTERVIEW_NOTES.md：數值運算是 LLM 的已知弱項，
且此處出錯會直接污染科學結論。
"""
from __future__ import annotations

import re

# 胺基酸殘基平均質量 (Da)。小寫代表 D-form，質量與 L-form 相同。
RESIDUE_MASS = {
    "A": 71.0788, "R": 156.1875, "N": 114.1038, "D": 115.0886,
    "C": 103.1388, "E": 129.1155, "Q": 128.1307, "G": 57.0519,
    "H": 137.1411, "I": 113.1594, "L": 113.1594, "K": 128.1741,
    "M": 131.1926, "F": 147.1766, "P": 97.1167, "S": 87.0782,
    "T": 101.1051, "W": 186.2132, "Y": 163.1760, "V": 99.1326,
}
WATER = 18.01528

# 末端修飾的質量差 (Da)。只收錄能明確定義者，其餘標記為近似值。
N_TERM_DELTA = {
    "": 0.0, "NH2": 0.0, "FREE": 0.0,
    "ACT": 42.0367,    # acetyl
    "AC": 42.0367,
    "FOR": 27.9949,    # formyl
    "C4": 54.0, "C6": 82.0,
    "C8": 110.1978, "C10": 138.2507, "C12": 166.3036,
    "C14": 194.3565, "C16": 222.4094, "C18": 250.4623,  # 醯基鏈
}
C_TERM_DELTA = {
    "": 0.0, "OH": 0.0, "FREE": 0.0,
    "AMD": -0.9840,    # amidation: OH -> NH2
    "NH2": -0.9840,
}

_CONC_RANGE = re.compile(r"^(\d+(?:\.\d+)?)\s*[-–~]\s*(\d+(?:\.\d+)?)$")
_CONC_OP_PRE = re.compile(r"^([<>]=?)\s*(\d+(?:\.\d+)?)$")
_CONC_OP_POST = re.compile(r"^(\d+(?:\.\d+)?)\s*([<>]=?)$")
_CONC_PM = re.compile(r"^(\d+(?:\.\d+)?)\s*(?:±|\+/-)\s*\d+(?:\.\d+)?$")
_CONC_PLAIN = re.compile(r"^(\d+(?:\.\d+)?)$")

_NA_VALUES = {"", "na", "n/a", "-", "nd", "none", "null"}


def molecular_weight(sequence: str, n_term: str = "", c_term: str = ""):
    """回傳 (分子量, 是否為近似值)。序列含未知殘基時回傳 (None, True)。

    近似值旗標為 True 代表末端修飾未能完全套用，
    後續由 µg/ml 換算出的 µM 應視為估計值。
    """
    if not sequence:
        return None, True

    total = WATER
    for ch in sequence.strip():
        m = RESIDUE_MASS.get(ch.upper())
        if m is None:
            return None, True          # 非標準殘基，不猜
        total += m

    approx = False
    for raw, table in ((n_term, N_TERM_DELTA), (c_term, C_TERM_DELTA)):
        key = (raw or "").strip().upper()
        if key in table:
            total += table[key]
        else:
            approx = True              # 有修飾但查不到，標記而非忽略
    return round(total, 4), approx


def parse_concentration(raw: str):
    """把 DBAASP 的濃度字串解析為 (op, low, high)。

    原始字串一律另存於 activity.conc_raw，本函式只負責產生可查詢的欄位。
      '100'      -> ('=',   100.0, 100.0)
      '>100'     -> ('>',   100.0, None)
      '10-20'    -> ('range', 10.0, 20.0)
      '8.0±0.0'  -> ('=',     8.0, 8.0)
      'NA'       -> (None,  None, None)
    """
    if raw is None:
        return None, None, None
    v = raw.strip()
    if v.lower() in _NA_VALUES:
        return None, None, None

    m = _CONC_PLAIN.match(v)
    if m:
        x = float(m.group(1))
        return "=", x, x
    m = _CONC_OP_PRE.match(v)
    if m:
        return m.group(1), float(m.group(2)), None
    m = _CONC_OP_POST.match(v)
    if m:
        return m.group(2), float(m.group(1)), None
    m = _CONC_RANGE.match(v)
    if m:
        return "range", float(m.group(1)), float(m.group(2))
    m = _CONC_PM.match(v)
    if m:
        x = float(m.group(1))
        return "=", x, x
    return None, None, None            # 無法解析就留空，不臆測


def normalize_unit(raw: str):
    """單位字串正規化。無法辨識回傳 None。"""
    if not raw:
        return None
    u = raw.strip().lower().replace("μ", "µ")
    if u in {"µm", "um", "micromolar"}:
        return "µM"
    if u in {"µg/ml", "ug/ml", "µg/mL".lower(), "mg/l", "µg/cm3"}:
        return "µg/ml"
    if u in {"nm", "nanomolar"}:
        return "nM"
    if u in {"mm", "millimolar"}:
        return "mM"
    return None


def to_micromolar(value, unit: str, mol_weight):
    """把濃度換算為 µM。資訊不足時回傳 None，絕不猜測。

    µg/ml -> µM 需要分子量：µM = µg/ml × 1000 / MW
    """
    if value is None or unit is None:
        return None
    if unit == "µM":
        return round(float(value), 6)
    if unit == "nM":
        return round(float(value) / 1000.0, 6)
    if unit == "mM":
        return round(float(value) * 1000.0, 6)
    if unit == "µg/ml":
        if not mol_weight:
            return None
        return round(float(value) * 1000.0 / float(mol_weight), 6)
    return None
