"""執行軌跡記錄：每一步做了什麼、花多久、用掉多少 token。

研究人員不接受黑箱結論——必須能看到「為什麼是這些 peptide」。
Trace 同時是 UI 的可稽核面板與 eval 的量測來源。
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field, asdict


@dataclass
class Step:
    kind: str                 # llm / tool / error / final
    name: str
    detail: str = ""
    args: dict = field(default_factory=dict)
    summary: str = ""
    ms: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning: str = ""       # gpt-oss 會額外回傳思考過程

    def as_dict(self):
        return asdict(self)


class Trace:
    def __init__(self, question: str = ""):
        self.question = question
        self.steps: list[Step] = []
        self.t0 = time.time()

    def add(self, step: Step) -> Step:
        self.steps.append(step)
        return step

    def timer(self):
        return time.time()

    @property
    def total_ms(self) -> int:
        return int((time.time() - self.t0) * 1000)

    @property
    def tokens(self) -> dict:
        return {
            "prompt": sum(s.prompt_tokens for s in self.steps),
            "completion": sum(s.completion_tokens for s in self.steps),
        }

    def as_dict(self):
        return {
            "question": self.question,
            "total_ms": self.total_ms,
            "tokens": self.tokens,
            "n_steps": len(self.steps),
            "steps": [s.as_dict() for s in self.steps],
        }

    def write_jsonl(self, path: str):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(self.as_dict(), ensure_ascii=False) + "\n")
