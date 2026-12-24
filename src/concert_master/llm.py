"""Model calls for research and semantic judgement only.

Backends:
  claude_cli     `claude -p` headless (uses the local Claude Code login; WebSearch/WebFetch allowed)
  anthropic_api  Messages API with server-side web_search/web_fetch (needs ANTHROPIC_API_KEY)
Every call is logged with its cost to local/llm-usage.jsonl.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

import requests

from .archive import now_iso
from .config import Config, secret



# A personal ~/.codex/AGENTS.md can make codex open with a self-introduction ("我是 …").
_PERSONA = re.compile(r"\A\s*(?:我是|I am |I'm )[^\n]{0,60}\n+")


def strip_persona(text: str) -> str:
    return _PERSONA.sub("", text, count=1)

class LLMError(RuntimeError):
    pass


def extract_json(text: str):
    """Return the last ```json block (or the outermost {...}) parsed."""
    blocks = re.findall(r"```json\s*(.*?)```", text, re.S)
    candidates = list(reversed(blocks))
    if not candidates:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            candidates = [text[start : end + 1]]
    for c in candidates:
        try:
            return json.loads(c)
        except json.JSONDecodeError:
            continue
    raise LLMError(f"no JSON found in model output: {text[:500]!r}")


class LLM:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.s = cfg.section("llm")

    def _log(self, kind: str, model: str, cost: float | None, seconds: float, meta: dict) -> None:
        rec = {"at": now_iso(), "kind": kind, "model": model, "cost_usd": cost, "seconds": round(seconds, 1), **meta}
        with open(self.cfg.local_dir / "llm-usage.jsonl", "a") as f:
            f.write(json.dumps(rec) + "\n")

    def ask(self, prompt: str, *, kind: str, research: bool, want_json: bool = True):
        model = self.s["model_research"] if research else self.s["model_extract"]
        backend = self.s.get("backend", "claude_cli")
        t0 = time.time()
        if backend == "claude_cli":
            text, cost = self._claude_cli(prompt, model, research)
        elif backend == "anthropic_api":
            text, cost = self._anthropic(prompt, model, research)
        elif backend == "codex":
            model = self.s.get("codex_model") or "codex-default"
            text, cost = self._codex(prompt, research)
        else:
            raise LLMError(f"unknown llm backend {backend}")
        self._log(kind, model, cost, time.time() - t0, {"backend": backend})
        return extract_json(text) if want_json else text

    def _claude_cli(self, prompt: str, model: str, web: bool) -> tuple[str, float | None]:
        cmd = [
            self.s.get("claude_bin", "claude"), "-p", "--output-format", "json",
            "--model", model, "--strict-mcp-config", "--setting-sources", "",
            "--no-session-persistence",
        ]
        if web:
            cmd += ["--tools", "WebSearch,WebFetch", "--allowedTools", "WebSearch,WebFetch"]
        else:
            cmd += ["--tools", ""]
        # Run outside the repo so no project instructions or files leak into the call.
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                cmd, input=prompt, capture_output=True, text=True, cwd=tmp,
                timeout=int(self.s.get("timeout_seconds", 1800)),
            )
        if proc.returncode != 0:
            raise LLMError(f"claude -p failed ({proc.returncode}): {proc.stderr[-2000:] or proc.stdout[-2000:]}")
        try:
            out = json.loads(proc.stdout)
        except json.JSONDecodeError as e:
            raise LLMError(f"claude -p returned non-JSON: {proc.stdout[:500]}") from e
        if out.get("is_error"):
            raise LLMError(f"claude -p error: {out.get('result')}")
        return out.get("result", ""), out.get("total_cost_usd")

    def _codex(self, prompt: str, web: bool) -> tuple[str, float | None]:
        """`codex exec` headless: read-only sandbox, web search on for research, final message from a file."""
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "last-message.txt"
            # `--search` is a global flag and must precede `exec` (verified against codex-cli 0.161).
            cmd = [self.s.get("codex_bin", "codex")] + (["--search"] if web else []) + [
                "exec", "--skip-git-repo-check", "--sandbox", "read-only", "--output-last-message", str(out)]
            if self.s.get("codex_model"):
                cmd += ["--model", self.s["codex_model"]]
            cmd += list(self.s.get("codex_extra_args") or []) + ["-"]  # prompt from stdin
            proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=tmp,
                                  timeout=int(self.s.get("timeout_seconds", 1800)))
            if proc.returncode != 0:
                raise LLMError(f"codex exec failed ({proc.returncode}): {(proc.stderr or proc.stdout)[-2000:]}")
            text = out.read_text() if out.exists() else proc.stdout
        if not text.strip():
            raise LLMError("codex exec returned no final message")
        return strip_persona(text), None

    def _anthropic(self, prompt: str, model: str, web: bool) -> tuple[str, float | None]:
        key = secret("ANTHROPIC_API_KEY")
        body = {"model": model, "max_tokens": 32000, "messages": [{"role": "user", "content": prompt}]}
        if web:
            # The Messages API caches nothing without a cache point. With web tools a call can
            # stop at pause_turn and be continued below with the same prompt and turns in front;
            # the top-level point sits on the last block, so each continuation reads all that from
            # cache. Without web tools the prompt is sent once and never again: storing it would
            # only add the write price.
            body["cache_control"] = {"type": "ephemeral"}
            body["tools"] = [
                {"type": "web_search_20250305", "name": "web_search", "max_uses": 30},
                {"type": "web_fetch_20250910", "name": "web_fetch", "max_uses": 30},
            ]
        headers = {
            "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json",
            "anthropic-beta": "web-fetch-2025-09-10",
        }
        base = os.environ.get("ANTHROPIC_API_BASE", "https://api.anthropic.com")
        texts: list[str] = []
        messages = body["messages"]
        for _ in range(10):  # continue through pause_turn on long server-tool loops
            r = requests.post(f"{base}/v1/messages", headers=headers, json=body, timeout=900)
            if r.status_code >= 400:
                raise LLMError(f"anthropic api {r.status_code}: {r.text[:1000]}")
            data = r.json()
            texts = [b["text"] for b in data["content"] if b.get("type") == "text"]
            if data.get("stop_reason") != "pause_turn":
                break
            messages = messages + [{"role": "assistant", "content": data["content"]}]
            body["messages"] = messages
        return "\n".join(texts), None
