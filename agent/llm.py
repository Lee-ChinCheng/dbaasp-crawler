"""LLM client：OpenAI 相容介面 + 降級鏈。

主要端點是同事 junyi 在 ghidorah 上長期運行的 llama.cpp 服務
（port 8082, gpt-oss-20b, 已驗證支援 tool calling）。
那是別人的服務、沒有 SLA，隨時可能重啟或換模型，
因此設計成 provider 抽象 + 降級鏈：

    1. junyi 的 8082 (gpt-oss-20b)   零 VRAM 成本、已常駐、162 tok/s
    2. 本機 Ollama (gpt-oss:20b)      自有備援
    3. 呼叫端自行降級為確定性關鍵字模式

重要限制：8082 每個請求上限 8,192 tokens（32768 KV cache / 4 slots）。
這個架構天生不受影響，因為資料從不進入 prompt——
工具只回摘要，完整結果由 SQL 直接出檔。
"""
from __future__ import annotations

import json
import os
import time

import requests


class Provider:
    def __init__(self, name, base_url, model, api_key=None, timeout=120):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout = timeout

    def chat(self, messages, tools=None, temperature=0.0, max_tokens=800):
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        r = requests.post(f"{self.base_url}/chat/completions",
                          headers=headers, json=payload, timeout=self.timeout)
        r.raise_for_status()
        return r.json()


DEFAULT_PROVIDERS = [
    Provider("junyi-8082",
             os.environ.get("DBAASP_LLM_URL", "http://localhost:8082/v1"),
             os.environ.get("DBAASP_LLM_MODEL", "gpt-oss-20b")),
    Provider("ollama-local",
             os.environ.get("DBAASP_LLM_FALLBACK_URL",
                            "http://localhost:11434/v1"),
             os.environ.get("DBAASP_LLM_FALLBACK_MODEL", "gpt-oss:20b")),
]


class LLMUnavailable(RuntimeError):
    """所有 provider 都失敗——呼叫端應降級為確定性模式。"""


class LLM:
    def __init__(self, providers=None):
        self.providers = providers or DEFAULT_PROVIDERS
        self.last_provider = None

    def chat(self, messages, tools=None, **kw):
        """依序嘗試每個 provider，回傳 (response, provider_name, ms)。"""
        errors = []
        for p in self.providers:
            t0 = time.time()
            try:
                resp = p.chat(messages, tools=tools, **kw)
                self.last_provider = p.name
                return resp, p.name, int((time.time() - t0) * 1000)
            except Exception as e:                      # noqa: BLE001
                errors.append(f"{p.name}: {type(e).__name__}: {e}")
        raise LLMUnavailable("; ".join(errors))

    @staticmethod
    def parse(resp):
        """抽出 (content, tool_calls, usage, reasoning)。"""
        ch = resp["choices"][0]
        msg = ch.get("message", {})
        calls = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function", {})
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {"__raw": fn.get("arguments")}
            calls.append({"id": tc.get("id"), "name": fn.get("name"),
                          "args": args})
        return (msg.get("content") or "", calls, resp.get("usage") or {},
                msg.get("reasoning_content") or "")


def health():
    """回報各 provider 是否可用，給 UI 顯示。"""
    out = []
    for p in DEFAULT_PROVIDERS:
        try:
            r = requests.get(f"{p.base_url}/models", timeout=3)
            out.append((p.name, p.model, r.status_code == 200))
        except Exception:                               # noqa: BLE001
            out.append((p.name, p.model, False))
    return out
