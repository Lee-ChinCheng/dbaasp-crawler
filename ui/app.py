"""Ask AI：自然語言查詢 DBAASP，附完整執行軌跡。

啟動：
    streamlit run ui/app.py

設計原則見 docs/INTERVIEW_NOTES.md：
LLM 只負責理解意圖與展開語意，查詢與篩選一律由 SQL 執行，
每一筆結果都可回溯到 DBAASP ID。
"""
import os
import sys

import streamlit as st

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.llm import LLM, health          # noqa: E402
from agent.planner import run_agent        # noqa: E402
from core import db as dbmod               # noqa: E402

st.set_page_config(page_title="DBAASP Ask AI", layout="wide")

EXAMPLES = [
    "Find peptides active against MRSA with MIC under 10 uM and length under 30",
    "What peptides work on Klebsiella pneumoniae? Export them to csv.",
    "Compare activity against Candida albicans and Cryptococcus neoformans",
    "Short Gram-negative peptides under 20 residues with MIC below 5 uM",
]

KIND_STYLE = {
    "llm":   ("🧠", "#2d6a9f"),
    "tool":  ("🔧", "#b45309"),
    "error": ("⚠️", "#b91c1c"),
    "final": ("✅", "#15803d"),
}


def sidebar():
    st.sidebar.header("系統狀態")
    ok_db = os.path.exists(dbmod.DB_PATH)
    st.sidebar.write(f"{'✅' if ok_db else '❌'} SQLite  "
                     f"`{os.path.basename(dbmod.DB_PATH)}`")
    if not ok_db:
        st.sidebar.error("請先執行 `python3 scripts/build_db.py`")
        return False

    for name, model, ok in health():
        st.sidebar.write(f"{'✅' if ok else '❌'} {name}  `{model}`")
    st.sidebar.caption(
        "主要端點為同事 junyi 的 llama.cpp 服務；斷線時自動降級到本機 Ollama，"
        "兩者皆不可用時請改用 Classic filter（`streamlit run step1_arrange.py`）。")
    st.sidebar.divider()
    st.sidebar.caption(
        "LLM 從不接觸資料：它只能透過工具查詢，"
        "回傳的每一筆都附 DBAASP ID 可回溯。")
    return True


def render_trace(trace):
    st.subheader("執行軌跡")
    c1, c2, c3 = st.columns(3)
    c1.metric("總耗時", f"{trace.total_ms / 1000:.1f} s")
    c2.metric("步驟數", len(trace.steps))
    tk = trace.tokens
    c3.metric("Token", f"{tk['prompt'] + tk['completion']:,}",
              help=f"prompt {tk['prompt']:,} / completion {tk['completion']:,}"
                   f"（上限 8,192/請求）")

    for i, s in enumerate(trace.steps, 1):
        icon, color = KIND_STYLE.get(s.kind, ("•", "#6b7280"))
        head = f"{icon}  **{s.name}**  ·  {s.ms} ms"
        if s.summary or s.detail:
            head += f"  ·  {(s.summary or s.detail)[:90]}"
        with st.expander(f"{i}. {head}", expanded=(s.kind == "error")):
            if s.args:
                st.caption("工具參數（經 JSON Schema 驗證）")
                st.json(s.args)
            if s.summary:
                st.markdown(f"**結果**：{s.summary}")
            if s.detail and s.detail != s.summary:
                st.caption(s.detail)
            if s.reasoning:
                st.caption("模型推理過程")
                st.text(s.reasoning)
            if s.prompt_tokens or s.completion_tokens:
                st.caption(f"tokens: prompt {s.prompt_tokens:,} / "
                           f"completion {s.completion_tokens:,}")


st.title("DBAASP — Ask AI")
st.caption("用自然語言查詢抗菌胜肽資料；每個結論都可展開查看依據。")

if not sidebar():
    st.stop()

if "q" not in st.session_state:
    st.session_state.q = EXAMPLES[0]

st.write("**範例問題**")
cols = st.columns(len(EXAMPLES))
for col, ex in zip(cols, EXAMPLES):
    if col.button(ex[:38] + "…", key=ex, use_container_width=True):
        st.session_state.q = ex

question = st.text_area("你的問題", value=st.session_state.q, height=80)

if st.button("查詢", type="primary"):
    if not question.strip():
        st.error("請輸入問題。")
    else:
        with st.spinner("agent 執行中…"):
            answer, trace = run_agent(question.strip(), llm=LLM())
        st.session_state.result = (answer, trace)

if "result" in st.session_state:
    answer, trace = st.session_state.result
    st.subheader("回答")
    st.markdown(answer)
    st.divider()
    render_trace(trace)

    with st.expander("匯出這次的軌跡（供 eval 使用）"):
        st.json(trace.as_dict())
