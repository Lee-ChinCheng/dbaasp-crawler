"""DBAASP 識別碼的單一事實來源。

為什麼需要這個模組
------------------
DBAASP 的識別碼有兩種形式，過去本專案把它們混為一談：

  numeric id   1126          真正的主鍵。官網 API 就是 /peptides/1126
  web id       DBAASPS_1126  顯示用。前綴編碼 synthesisType，不是紀錄種類

關鍵事實：**官網解析網址時只看數字，前綴整個忽略**。
實測 /peptides/1126 與 /peptides/DBAASPR_1126 回傳的位元組完全相同，
兩者都指向 DBAASPS_1126。也就是說前綴是裝飾，不是識別碼的一部分。

本專案原本把 18,460 個檔案一律命名為 DBAASPR_<num>.csv，那個前綴
100% 是 step0_crawl.py 寫死的結果。對照個別 CSV 內的真實 ID，
其中 14,907 筆（84.1%）前綴是錯的。系統之所以一直正常運作，
是因為它從頭到尾只把這個字串當成不透明的鍵在用——
真正的風險不在程式，在人看到 DBAASPR_ 以為那是 Ribosomal。

設計
----
1. 內部一律用 numeric id（INTEGER）。不帶語意、永不過期。
2. web_id 從權威來源讀取，不推導（見下）。
3. 所有對外顯示用 web_id。
4. 所有查詢入口前綴不敏感：DBAASPR_75 / DBAASPS_75 / 75 都打到同一筆，
   這樣同仁手上既有的筆記與舊匯出檔不會失效。

為什麼 web_id 不用推導的
-----------------------
前綴確實是 synthesisType 的函數（S=Synthetic/R=Ribosomal/N=Nonribosomal），
但推導的輸入是我們自己那份可能過期的 SYNTHESIS TYPE 欄位。
實測 17,724 筆中推導錯 1 筆（numeric_id=2782：我們寫 Synthetic，
官網是 Ribosomal/DBAASPR_2782）——錯的是我們的來源資料。
推導會把上游的過期放大成 ID 錯誤，所以：讀，不要推。
"""
from __future__ import annotations

import re

#: 合法前綴 -> 對應的 synthesisType
PREFIX_SYNTHESIS = {
    "DBAASPS": "Synthetic",
    "DBAASPR": "Ribosomal",
    "DBAASPN": "Nonribosomal",
}
SYNTHESIS_PREFIX = {v: k for k, v in PREFIX_SYNTHESIS.items()}

#: 'DBAASPS_1126' / 'dbaaspr_1126' / '1126' / ' DBAASPN_1126 '
_ID_RE = re.compile(r"^\s*(?:(DBAASP[SRN])[_-]?)?(\d+)\s*$", re.IGNORECASE)

PEPTIDE_URL = "https://www.dbaasp.org/peptide-card?id={}"


def parse_id(raw):
    """任何形式的 peptide 識別碼 -> numeric id (int)，無法解析回 None。

    前綴不敏感，這是刻意的：官網本身就忽略前綴，而同仁手上流通的舊
    匯出檔與筆記全是 DBAASPR_ 開頭。若查詢要求前綴正確，等於把我們
    自己造成的錯誤轉嫁給使用者。

    >>> parse_id("DBAASPR_75"), parse_id("DBAASPS_75"), parse_id(75)
    (75, 75, 75)
    >>> parse_id("DBAASPX_75") is None, parse_id("") is None
    (True, True)
    """
    if raw is None:
        return None
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw if raw > 0 else None
    m = _ID_RE.match(str(raw))
    if not m:
        return None
    return int(m.group(2))


def make_web_id(numeric_id, synthesis_type):
    """由 synthesisType 組出 web_id。**僅供無權威來源時的最後退路。**

    呼叫端必須把結果標記為 derived，讓不確定性留在資料裡而不是消失。
    回不出來時回 None，不猜。
    """
    prefix = SYNTHESIS_PREFIX.get((synthesis_type or "").strip())
    if prefix is None or numeric_id is None:
        return None
    return f"{prefix}_{numeric_id}"


def peptide_url(web_id_or_numeric):
    """官網連結。前綴錯了官網也會導到正確紀錄，但我們仍送出正確的值。"""
    return PEPTIDE_URL.format(web_id_or_numeric)


def synthesis_of(web_id):
    """從 web_id 反推 synthesisType，用於一致性檢查。未知前綴回 None。"""
    m = _ID_RE.match(str(web_id or ""))
    if not m or not m.group(1):
        return None
    return PREFIX_SYNTHESIS.get(m.group(1).upper())
