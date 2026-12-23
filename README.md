### Internal Team Tool: dbaasp-crawler
---
### Main Goal
Streamline access to peptide data from the DBAASP database by addressing its UI limitations in filtering key biological attributes (target cell types, concentration, gram types) to enhance team efficiency.

<p align="center">
  <img src="./other/main-concept.PNG" alt="main-concept" width="800" height="488"/>
</p>

---

### The problem this tool solves

DBAASP's web UI cannot filter by target cell type, concentration or gram type,
so the team pre-crawled every monomer peptide of length 10–50 (18,460 records)
and filtered them locally with keyword matching.

That exposed a second problem. The database stores **6,702 distinct target
species strings**, and *Staphylococcus aureus* alone is spread across dozens of
them (`Staphylococcus aureus`, `...ATCC 25923`, `...MRSA-15`, …). A researcher
typing `MRSA` got **0 results** — not because the data was missing, but because
no string in the database literally reads "MRSA".

This tool closes that gap: an LLM expands the name, and every candidate is then
**verified against the vocabulary that actually exists in the database** before
any query runs.

---

### Architecture

> **The LLM interprets intent and expands names. It never touches the data.**
> Queries and filtering run as deterministic SQL, and every returned row traces
> back to a DBAASP ID.

```
 使用者問題
      │
      ▼
 ┌──────────────┐   tool calling    ┌───────────────────────────────┐
 │  agent loop  │ ◄───────────────► │ LLM  gpt-oss-20b (llama.cpp)  │
 │ agent/       │                   │ 8,192 token context           │
 └──────┬───────┘                   └───────────────────────────────┘
        │ 只能透過工具存取資料
        ▼
 ┌────────────────────────────────────────────────────────────┐
 │ core/  確定性層（無 LLM）                                   │
 │   resolve.py  別名 → target_vocab 真實字串（hybrid 檢索）   │
 │   query.py    SQL 篩選、交叉比對、CSV 匯出                  │
 │   units.py    分子量、µg/ml ↔ µM 換算                       │
 └──────┬─────────────────────────────────────────────────────┘
        ▼
   data/dbaasp.sqlite   18,460 peptide · 139,909 assay · 6,702 target
```

<p align="center">
  <img src="./other/er_model.png" alt="ER model" width="900"/>
</p>

| 資料夾 | 內容 |
|---|---|
| `core/` | 確定性邏輯，完全不含 LLM，可在無網路環境下測試 |
| `core/ids.py` | 識別碼正規化：numeric id ↔ web id，前綴不敏感查詢 |
| `agent/` | LLM client（含降級鏈）、工具 schema、agent loop、執行軌跡 |
| `ui/` | Ask AI 介面（自然語言 + 可稽核軌跡） |
| `eval/` | gold set 與兩套評估程式 |
| `scripts/` | 建庫、向量索引、模型釘選、資料稽核 |

---

### 識別碼設計

DBAASP 的識別碼有兩種形式：

| | 例 | 性質 |
|---|---|---|
| numeric id | `1126` | 真正的主鍵。官網 API 就是 `/peptides/1126` |
| web id | `DBAASPS_1126` | 顯示用。前綴編碼 synthesisType |

前綴的意思是 **S**ynthetic / **R**ibosomal / **N**onribosomal，
另外**官網解析網址時只看數字、整個忽略前綴** ——
`/peptides/1126` 與 `/peptides/DBAASPR_1126` 回傳的位元組完全相同，
兩者都指向 `DBAASPS_1126`。

原本 `step0_crawl.py` 把 18,460 個檔案一律命名為 `DBAASPR_<num>.csv`，
那個前綴是寫死的。對照個別 CSV 內的真實 ID：

```
錯誤率   14,907 / 17,724 = 84.1%
真實分佈  DBAASPS 14,646 · DBAASPR 2,817 · DBAASPN 261
```

系統一直正常運作，是因為它從頭到尾只把這個字串當不透明的鍵在用。
真正的風險不在程式，在人看到 `DBAASPR_` 以為那是 Ribosomal。

**修正後的三層設計**（`core/ids.py`）：

1. **主鍵用 `numeric_id`（INTEGER）** —— 不帶語意、不會過期。
   web id 的前綴會隨上游修訂而變（實測 `numeric_id=2782` 就從
   Synthetic 改成 Ribosomal），不適合當鍵。
2. **`web_id` 從權威來源讀取，不推導**，並記錄 `web_id_source`
   （`detail_csv` / `api` / `derived`），讓「這個值有多可信」留在資料裡。
   用 SYNTHESIS TYPE 推導在 17,724 筆中錯 1 筆 —— 錯的正是我們自己的來源欄位。
3. **對外一律顯示 `web_id`**；檔名也已改成 `<web_id>.csv`。

第 4 點是讓這件事從破壞性遷移降級成相容性問題的關鍵：

4. **所有查詢入口前綴不敏感** —— `DBAASPR_75`、`DBAASPS_75`、`75`
   都打到同一筆。同仁手上既有的筆記與舊匯出檔不會失效；
   `get_peptide` 會額外回一個 `requested_as` 欄位，明講我們實際回了哪一筆，
   而不是默默替換。

```bash
python3 scripts/rename_detail_csvs.py           # 預演
python3 scripts/rename_detail_csvs.py --apply   # 改名（對照表可 --undo）
```

---

### Setup

1. 環境：python 3.11.7、streamlit 1.51.0、selenium 4.38.0、requests 2.32.5、
   numpy、pyyaml，以及一個可用的 Ollama（`bge-large`，用於別名對齊）。
   LLM 走 OpenAI 相容端點，預設 `http://localhost:8082/v1`
   （可用 `DBAASP_LLM_URL` / `DBAASP_LLM_MODEL` 覆寫），
   斷線時自動降級到本機 Ollama。

2. 取得並解壓專案：
```bash
wget https://github.com/Lee-ChinCheng/dbaasp-crawler/archive/refs/heads/main.zip
unzip main.zip && cd dbaasp-crawler-main
tar -xf mono10-50_20261223.tar.xz
```

> 壓縮檔內的檔名是官網真實 web id（`DBAASPS_` / `DBAASPR_` / `DBAASPN_`），
> 不是舊版一律寫死的 `DBAASPR_`。見「識別碼設計」。

3. 建資料庫（約 7 秒）與向量索引（約 2 分鐘）：
```bash
python3 scripts/build_db.py
python3 scripts/embed_vocab.py
python3 scripts/pin_models.py     # 讓 bge-large 常駐 GPU，避免查詢時冷啟動
```

4. 啟動介面：
```bash
streamlit run ui/app.py           # Ask AI：自然語言 + 執行軌跡
streamlit run step1_arrange.py    # Classic filter：關鍵字篩選（含別名對齊）
```

---

### Ask AI 模式

輸入自然語言，例如
`Find non-hemolytic peptides against Candida albicans with MIC below 5 uM`，
agent 會依序：解析別名 → 對齊到資料庫真實菌種 → 組 SQL 條件 →
排除有細胞毒性紀錄的 peptide → 回報結果。

每一步都可在「執行軌跡」面板展開，看到工具參數、耗時、token 數與模型的推理過程。
研究用途不接受黑箱結論，所以結果必須能回推到 SQL 條件與 DBAASP 原始連結。

Classic filter 模式保留原本的關鍵字流程，供需要重現性的既有工作流使用。

---

### Evaluation

兩套評估，報表輸出至 `eval/reports/`。

#### 1. 別名對齊層（`python3 eval/alias_eval.py`）

不含 LLM，完全決定性可重現。對照組是原本的子字串比對。

| 查詢 | 類型 | 子字串 baseline | resolve_target |
|---|---|---|---|
| `MRSA` | 縮寫 | 3 個 target / 25 筆 | 8 個 / **2,898 筆** |
| `E. coli` | 縮寫 | **0 筆** | 8 個 / 2,208 筆 |
| `golden staph` | 俗名 | **0 筆** | 8 個 / 3,231 筆 |
| `baker's yeast` | 俗名 | **0 筆** | 8 個 / 361 筆 |
| `Klebsiella pneumoniae` | 學名 | 212 個 target / 5,509 筆 | 8 個 / 1,090 筆 |
| `綠膿桿菌` | 中文 | **0 筆** | 0（誠實空集合） |

通過 **12/12**，平均 371 ms/題。

| 查詢類型 | baseline 有命中 | resolve_target 有命中 |
|---|---|---|
| 縮寫 (3 題) | 2/3 | **3/3** |
| 俗名 (2 題) | 0/2 | **2/2** |
| 學名 (5 題) | 5/5 | 5/5 |
| 中文 (2 題) | 0/2 | 0/2 |

兩點必須講清楚，否則上表會被誤讀：

- **學名查詢兩者等價。** 表中 `Klebsiella pneumoniae` 的 212 vs 8 是
  `limit` 參數造成的，不是能力差異。把 limit 放開後，
  **baseline 找得到而 resolve_target 漏掉的 target 數量為 0**。
- **中文兩者皆 0，而這是刻意的。** 詳見下方「刻意不做的決策」。

#### 2. 端到端 agent（`python3 eval/agent_eval.py --repeat 3`）

不驗精確筆數——同一題 MRSA 實測跑出過 2 筆與 815 筆，差別在模型選了
「只取 MRSA-* 專指菌株」或「連同泛稱的 *S. aureus*」。兩種解讀對生物學家
都成立。把合理的詮釋差異算成失分，只會讓 eval 數字失去意義。

因此驗的是會真正造成傷害的不變量：

| 不變量 | 通過率 |
|---|---|
| G1 送進 SQL 的菌種都存在於 `target_vocab`（零幻覺菌種） | 24/24 |
| G2 `search_peptides` 之前必先呼叫 `resolve_target` | 24/24 |
| G3 回答裡的 DBAASP ID 都存在於資料庫（零幻覺 ID） | 24/24 |
| G4 濃度／長度／measure／毒性排除條件抽取正確 | 24/24 |
| G5 實際查詢的菌種屬別正確 | 24/24 |
| G6 預期工具都有被呼叫 | 24/24 |

8 題 × 3 次重複，**24/24 通過**，中位數 **4.9 秒 / 5,202 tokens**。

---

### 刻意不用 LLM 的地方

這些是設計決策，不是還沒做：

1. **不做資料篩選。** 所有 WHERE 條件由 `core/query.py` 以 SQL 執行。
   LLM 只決定「要篩什麼」，不決定「哪幾筆符合」。

2. **不做數值運算。** µg/ml ↔ µM 換算需要分子量，由 `core/units.py` 從序列
   計算（139,909 筆中 121,351 筆可跨單位比較，其中 45,626 筆由 µg/ml 換算）。
   資訊不足時留 NULL，不臆測。

3. **不做資料搬運。** 「排除有細胞毒性的 peptide」原本設計成兩步：
   先查 ID 再餵給另一個工具。但 20b 模型連續三次用空參數呼叫該工具，
   燒掉 38 秒與 33,633 tokens。改成 `search_peptides` 的一個布林參數後，
   降到 **8.8 秒 / 5,618 tokens / 零錯誤**。
   與其對抗模型的弱項，不如把弱項從它的職責裡移除。

4. **不對整個資料庫做向量檢索。** 資料本質是結構化數值（MIC、單位、菌株），
   SQL 才是對的工具。向量只用在 `target_vocab` 的別名對齊。

5. **不讓 LLM 的輸出直接進入查詢。** LLM 產生的別名必須先通過
   `resolve_target` 對齊到 `target_vocab`。實測它會虛構 `SAUREUS`（已擋下）
   也會拼錯成 `Klepsiella pneumoniae`（向量比對救回真實菌名）。

6. **中文不靠 embedding 解決。** 實測下載 bge-m3 多語模型重算全部向量後，
   正確率只從 3/10 到 4/10，英文反而退步，且拿掉門檻後正確答案根本不在
   top-3——它把「綠膿桿菌」的第一名給了 *E. coli*。中文俗名 → 拉丁學名是
   知識任務而非語意相似度任務，只有 LLM 能補。`resolve_target` 因此誠實
   回傳空集合，中文交由上游 LLM 翻譯層處理。

**8,192 token 的 context 限制從未構成問題**，最重的一題也只用 6,573 tokens
（上限的 80%）。因為資料從不進入 prompt：工具只回摘要與最多 25 列樣本，
完整結果由 SQL 直接寫檔。

---

### 資料一致性：兩來源交叉比對

`dbaasp_dw/Monomer_10-50aa.csv`（總表，較早批次匯出）與
`mono10-50/<web_id>.csv`（個別檔，較晚逐筆爬取）原本有
**45 筆序列不一致**（0.24%）。

這類衝突無法靠規則推斷哪邊對，所以不猜，改為回官網逐筆核對。
官網前端打的 API 是 `https://www.dbaasp.org/peptides/<numeric id>`，
回傳 JSON；核對結果是 **45/45 個別檔與官網相符、0/45 總表相符** ——
亦即總表整份較舊，不是爬蟲解析錯誤。

修正已套用（2026-12-23），`sequence_conflict` 現為 0 筆：

```bash
python3 scripts/sync_from_dbaasp.py            # 預演，列出每一筆的新舊值
python3 scripts/sync_from_dbaasp.py --apply    # 寫入（自動備份至 data/backup/）
python3 scripts/build_db.py && python3 scripts/embed_vocab.py
python3 scripts/export_seq_conflicts.py --all  # 驗證 → 0 筆
```

稽核紀錄：`other/sequence_conflicts_resolved_20261223.csv`（45 筆的修正前後對照）。

有 3 筆不只是序列有誤，而是官網整筆換掉，例如 `numeric_id=1126`：

| | NAME | SYNTHESIS | SEQUENCE |
|---|---|---|---|
| 總表（舊） | Neutrophil antibiotic peptide NP-1 | Ribosomal | `VTCYCRR…`（32） |
| 官網（現值） | D5Cterm-Oncocin | Synthetic | `VDKPPYLPRPRPPRriynr`（19） |

所以同步時不只改 `SEQUENCE`，而是連 NAME / 端點修飾 / SYNTHESIS TYPE /
TARGET GROUP 一併對齊；只改序列會留下「Oncocin 的序列掛著 NP-1 的名字」
這種比原本更糟的矛盾紀錄。

寫入採逐行改寫而非整檔 `DictWriter` 重建：原檔有 17 列的 CSV 引號本來就
是壞的（例如 NAME 寫成 `""Temporin-A like""`），整檔來回一次會順手改爛
那 17 筆無關紀錄。實測 diff 為剛好 45 insertions / 45 deletions。

---

### Classic filter（原流程）

保留原本的關鍵字子字串比對，供需要重現性的既有工作流使用，
並已接上別名對齊：輸入 `MRSA` 會先列出資料庫中真實存在的菌株與各自筆數，
可一鍵帶入關鍵字欄位。輸出 CSV 欄位格式不變。

<p align="center">
  <img src="./other/ui_initial.png" alt="ui_initial" width="700" height="664"/>
</p>

<p align="center">
  <img src="./other/ui_filter.png" alt="ui_filter" width="700" height="828"/>
</p>

輸出格式：

<p align="center">
  <img src="./other/output_format.png" alt="output_format" width="800" height="135"/>
</p>

範例 `KVvvKWVvKvVK`（Seq_ID: 11）對應
https://www.dbaasp.org/peptide-card?id=DBAASPS_75

（`DB_ID` 欄位現在輸出官網真實 ID。舊檔的 `DBAASPR_75` 指向同一筆，
查詢時兩種寫法都接受 —— 見「識別碼設計」。）

<p align="center">
  <img src="./other/DBID_75.png" alt="DBID_75" width="800" height="146"/>
</p>

### Future Work: MCP design