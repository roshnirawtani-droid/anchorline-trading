"""Minimal LLM client returning JSON, with token cost tracking. OpenAI or Anthropic."""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass

import httpx
from sqlalchemy.orm import Session

from app import config
from app.models import SystemCost
from app.services.market_calendar import ny_today


class LLMUnavailable(Exception):
    pass


@dataclass
class LLMResult:
    data: dict
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float


def _extract_json(text: str) -> dict:
    text = text.strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise LLMUnavailable("model did not return JSON")
    try:
        return json.loads(m.group(0))
    except ValueError as e:
        raise LLMUnavailable(f"model returned invalid JSON: {e}") from e


def _cost(inp: int, out: int) -> float:
    s = config.settings
    return inp / 1e6 * s.llm_input_cost_per_mtok + out / 1e6 * s.llm_output_cost_per_mtok


def complete_json(system: str, user: str, max_tokens: int = 900) -> LLMResult:
    s = config.settings
    provider = s.llm_active_provider
    try:
        if provider == "openai":
            r = httpx.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {s.openai_api_key}"},
                json={
                    "model": s.openai_model,
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                    "response_format": {"type": "json_object"},
                    "temperature": 0.1,
                    "max_tokens": max_tokens,
                },
                timeout=60.0,
            )
            r.raise_for_status()
            body = r.json()
            usage = body.get("usage", {})
            inp, out = usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)
            data = _extract_json(body["choices"][0]["message"]["content"])
            return LLMResult(data, "openai", s.openai_model, inp, out, _cost(inp, out))
        if provider == "gemini":
            gen: dict = {"responseMimeType": "application/json", "temperature": 0.1, "maxOutputTokens": max(max_tokens, 1024)}
            if "flash" in s.gemini_model:
                gen["thinkingConfig"] = {"thinkingBudget": 0}  # plain JSON answer, no hidden reasoning tokens
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{s.gemini_model}:generateContent"
            payload = {
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": gen,
            }
            # Keep each call well inside a serverless function's time limit.
            timeout = 25.0 if s.serverless else 60.0
            r = None
            for attempt in range(2):
                r = httpx.post(url, headers={"x-goog-api-key": s.gemini_api_key}, json=payload, timeout=timeout)
                if r.status_code == 400 and "thinkingConfig" in gen:
                    # some models reject a thinking budget: ask again without it
                    gen.pop("thinkingConfig")
                    continue
                if r.status_code in (429, 500, 503) and attempt == 0:
                    time.sleep(2)  # model briefly overloaded: one retry
                    continue
                break
            r.raise_for_status()
            body = r.json()
            cands = body.get("candidates") or []
            if not cands:
                raise LLMUnavailable(f"gemini returned no answer: {body.get('promptFeedback')}")
            text = "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", []))
            usage = body.get("usageMetadata", {})
            inp = usage.get("promptTokenCount", 0)
            out = usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0)
            return LLMResult(_extract_json(text), "gemini", s.gemini_model, inp, out, _cost(inp, out))
        if provider == "anthropic":
            r = httpx.post(
                "https://api.anthropic.com/v1/messages",
                headers={"x-api-key": s.anthropic_api_key, "anthropic-version": "2023-06-01"},
                json={
                    "model": s.anthropic_model,
                    "max_tokens": max_tokens,
                    "system": system,
                    "messages": [{"role": "user", "content": user}],
                },
                timeout=60.0,
            )
            r.raise_for_status()
            body = r.json()
            text = "".join(b.get("text", "") for b in body.get("content", []) if b.get("type") == "text")
            usage = body.get("usage", {})
            inp, out = usage.get("input_tokens", 0), usage.get("output_tokens", 0)
            return LLMResult(_extract_json(text), "anthropic", s.anthropic_model, inp, out, _cost(inp, out))
    except httpx.HTTPError as e:
        raise LLMUnavailable(f"{provider} request failed: {e}") from e
    raise LLMUnavailable("no LLM provider configured")


def record_cost(db: Session, result: LLMResult, what: str) -> None:
    if result.cost_usd <= 0:
        return
    db.add(
        SystemCost(
            day=ny_today(),
            category="llm",
            description=f"{result.provider}/{result.model} {what} ({result.input_tokens}+{result.output_tokens} tok)",
            amount_usd=round(result.cost_usd, 6),
        )
    )
