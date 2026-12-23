"""Agent loop：規劃 → 呼叫工具 → 讀結果 → 再規劃 → 收斂。

為什麼需要 agent 而不是一張查詢表單：
  「長度 < 30、對 MRSA 的 MIC < 10 µM、且無細胞毒性」這種需求的
  步驟數不固定，而且後續步驟取決於前一步的結果
  （先解析別名才知道要查哪些菌；先查到 ID 才能交叉比對毒性）。

三層防護：
  1. 工具參數以 JSON Schema 宣告並在 tools.run_tool 內驗證
  2. 別名必須先經 resolve_target 落地到 target_vocab 才能進入 SQL
  3. 任何一步失敗都有確定性降級路徑（見 UI 的 fallback）
"""
from __future__ import annotations

import json
import time

from agent.llm import LLM, LLMUnavailable
from agent.tools import TOOLS, ToolError, run_tool
from agent.trace import Step, Trace

MAX_STEPS = 8
MAX_TOKENS = 1100          # gpt-oss 的 reasoning 會吃掉輸出額度，留寬一點
TOOL_RESULT_CHARS = 2600      # 單一工具回傳塞進 context 的上限

SYSTEM = """You are a research assistant for the DBAASP antimicrobial peptide database.

Rules you must follow:
1. NEVER invent peptide IDs, sequences, species names, or concentration values.
   Every fact you state must come from a tool result.
2. ALWAYS call resolve_target before search_peptides. The 'species' argument of
   search_peptides must be copied verbatim from resolve_target's matches.
3. If resolve_target returns no match, say so plainly and suggest the scientific
   name. Do not guess a different organism.
4. Concentrations: the database mixes µM and µg/ml. conc_um is the normalised
   value; use it for comparisons. Never do unit arithmetic yourself.
5. When the user wants the data (not just a count), call export_csv.
6. Keep your final answer short. Report counts, name a few example peptides with
   their DBAASP IDs, and state which species were actually searched.

You have at most 8 tool calls. Be direct."""


def _truncate(obj, limit=TOOL_RESULT_CHARS):
    s = json.dumps(obj, ensure_ascii=False)
    if len(s) <= limit:
        return s
    return s[:limit] + f'... (truncated, {len(s)} chars total)'


def _summarise(name, result):
    """給 trace 面板看的一行摘要。"""
    if name == "resolve_target":
        n = result.get("n_matches", 0)
        if not n:
            return "查無可信對應"
        top = ", ".join(m["species"] for m in result["matches"][:3])
        return f"{n} 個 target（共 {result.get('total_assays', 0):,} 筆）：{top}"
    if name == "search_peptides":
        return (f"{result.get('n_activities', 0):,} 筆 assay / "
                f"{result.get('n_peptides', 0):,} peptide / "
                f"{result.get('n_unique_sequences', 0):,} unique seq")
    if name == "check_cytotoxicity":
        return (f"{result.get('n_with_toxicity_records', 0)}/"
                f"{result.get('n_checked', 0)} 有毒性紀錄")
    if name == "export_csv":
        return (f"輸出 {result.get('n_rows', 0):,} 列 / "
                f"{result.get('n_sequences', 0):,} 序列 → {result.get('path')}")
    if name == "get_peptide":
        return result.get("web_id", "")
    return ""


def run_agent(question: str, llm: LLM = None, db_path: str = None,
              max_steps: int = MAX_STEPS) -> tuple[str, Trace]:
    """執行一次查詢，回傳 (最終回答, Trace)。"""
    llm = llm or LLM()
    trace = Trace(question)
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": question}]
    failed: dict = {}          # (tool, args) -> 錯誤訊息，用於阻擋重複失敗

    for _ in range(max_steps):
        try:
            resp, provider, ms = llm.chat(messages, tools=TOOLS,
                                          max_tokens=MAX_TOKENS)
        except LLMUnavailable as e:
            trace.add(Step(kind="error", name="llm", detail=str(e)[:300]))
            return ("LLM 服務無法連線，請改用 Classic filter 模式。", trace)

        content, calls, usage, reasoning = LLM.parse(resp)
        trace.add(Step(
            kind="llm", name=provider,
            detail=f"{len(calls)} 個工具呼叫" if calls else "產生最終回答",
            ms=ms,
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
            reasoning=reasoning[:600]))

        if not calls:
            if content.strip():
                trace.add(Step(kind="final", name="answer",
                               summary=content[:200]))
                return content, trace
            # gpt-oss 會把 token 花在 reasoning 上，偶爾導致 content 為空。
            # 補一次明確指示要它直接作答，而不是讓使用者看到空白畫面。
            trace.add(Step(kind="error", name="empty_response",
                           detail="模型未產生內容，要求重新作答"))
            messages.append({
                "role": "user",
                "content": ("Write the final answer now in plain text, based "
                            "only on the tool results above. Do not call any "
                            "more tools.")})
            try:
                resp2, provider2, ms2 = llm.chat(messages, max_tokens=1200)
                content2, _, usage2, _ = LLM.parse(resp2)
            except LLMUnavailable as e:
                trace.add(Step(kind="error", name="llm", detail=str(e)[:200]))
                content2 = ""
                provider2, ms2, usage2 = "-", 0, {}
            trace.add(Step(
                kind="final" if content2.strip() else "error",
                name=provider2, ms=ms2, summary=content2[:200],
                prompt_tokens=usage2.get("prompt_tokens", 0),
                completion_tokens=usage2.get("completion_tokens", 0)))
            return (content2 or
                    "模型未能產生結論，但工具結果已完整記錄在下方執行軌跡中。",
                    trace)

        messages.append({
            "role": "assistant", "content": content,
            "tool_calls": [{"id": c["id"], "type": "function",
                            "function": {"name": c["name"],
                                         "arguments": json.dumps(c["args"])}}
                           for c in calls]})

        for c in calls:
            t0 = trace.timer()
            sig = (c["name"], json.dumps(c["args"], sort_keys=True))
            if sig in failed:
                # 同樣的錯誤呼叫重複出現：再讓它試只會燒掉 context。
                # 實測模型會把同一個缺參數的呼叫連犯三次。
                result = {"error": (
                    f"You already called {c['name']} with these exact "
                    f"arguments and it failed: {failed[sig]}. Do not retry "
                    f"it. Either fix the arguments or answer with what you "
                    f"already have.")}
                trace.add(Step(kind="error", name=c["name"], args=c["args"],
                               summary="重複的失敗呼叫，已阻擋"))
                messages.append({"role": "tool", "tool_call_id": c["id"],
                                 "content": _truncate(result)})
                continue
            try:
                result = run_tool(c["name"], c["args"], db_path=db_path)
                err = None
            except ToolError as e:
                result, err = {"error": str(e)}, str(e)
            except Exception as e:                       # noqa: BLE001
                result, err = {"error": f"{type(e).__name__}: {e}"}, str(e)

            if err:
                failed[sig] = err
            trace.add(Step(
                kind="error" if err else "tool",
                name=c["name"], args=c["args"],
                summary=err or _summarise(c["name"], result),
                ms=int((time.time() - t0) * 1000)))

            messages.append({"role": "tool", "tool_call_id": c["id"],
                             "content": _truncate(result)})

    trace.add(Step(kind="error", name="max_steps",
                   detail=f"超過 {max_steps} 步仍未收斂"))
    return ("查詢步驟過多未能收斂，請把問題拆得更具體一些。", trace)
