"""LLM provider adapters with failover and circuit breaking.

Zero third-party dependencies (stdlib ``urllib``) so the integration can't break
on SDK upgrades. Every provider exposes the same :meth:`LLMProvider.complete`.

    ProviderChain([Groq, Gemini])  ──►  first healthy provider answers
          │ failure → next provider (and next model within a provider)
          └ repeated failures → circuit opens, provider skipped for a cooldown
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final

log = logging.getLogger(__name__)

RETRYABLE_STATUS: Final = frozenset({408, 409, 425, 429, 500, 502, 503, 504})
USER_AGENT: Final = "SmartComplaint/2.0 (+server)"


@dataclass(frozen=True, slots=True)
class Completion:
    text: str
    provider: str
    model: str
    latency_ms: int


class ProviderError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, retryable: bool = True) -> None:
        super().__init__(message)
        self.status = status
        self.retryable = retryable

    @property
    def auth_failure(self) -> bool:
        """Bad/revoked key or no access: retrying is pointless until someone fixes config."""
        return self.status in {401, 403}


class AIUnavailable(RuntimeError):
    """No provider could produce an answer; callers fall back to the rules engine."""


def post_json(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: float) -> dict[str, Any]:
    request = urllib.request.Request(  # noqa: S310 - only fixed https provider endpoints
        url, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": USER_AGENT, **headers},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https endpoints
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise ProviderError(f"HTTP {exc.code}: {detail}", status=exc.code,
                            retryable=exc.code in RETRYABLE_STATUS or exc.code == 404) from None
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        raise ProviderError(f"network error: {exc}", retryable=True) from None
    except json.JSONDecodeError as exc:
        raise ProviderError(f"invalid JSON from provider: {exc}", retryable=True) from None


def _record(provider: str, model: str, outcome: str, seconds: float) -> None:
    from app.core import metrics

    metrics.AI_REQUESTS.labels(provider, metrics.safe_label(model), outcome).inc()
    metrics.AI_LATENCY.labels(provider).observe(seconds)


class LLMProvider(ABC):
    name: str = "provider"

    MODEL_COOLDOWN: float = 60.0   # skip a model this long after it times out / is overloaded

    def __init__(self, api_key: str, models: Sequence[str], timeout: float) -> None:
        self.api_key = api_key
        self.models = [m for m in dict.fromkeys(models) if m]
        self.timeout = timeout
        self._cooling: dict[str, float] = {}
        self._lock = threading.Lock()

    def _ordered_models(self) -> list[str]:
        """Healthy models first (config order); cooling-down models only as a last resort."""
        now = time.monotonic()
        with self._lock:
            healthy = [m for m in self.models if self._cooling.get(m, 0) <= now]
            cooling = sorted((m for m in self.models if m not in healthy), key=lambda m: self._cooling[m])
        return healthy or cooling[:1]

    def _cool(self, model: str) -> None:
        with self._lock:
            self._cooling[model] = time.monotonic() + self.MODEL_COOLDOWN

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.models)

    def complete(self, system: str, prompt: str, *, json_mode: bool = False, max_tokens: int = 600,
                 temperature: float = 0.2, deadline: float | None = None) -> Completion:
        """Try models in health order; model-level failover hides capacity blips (503/404/timeouts)."""
        last: ProviderError | None = None
        for model in self._ordered_models():
            remaining = (deadline - time.monotonic()) if deadline else self.timeout
            if remaining < 1.0:
                last = last or ProviderError("time budget exhausted")
                break
            started = time.perf_counter()
            try:
                text = self._call(model, system, prompt, json_mode, max_tokens, temperature, min(self.timeout, remaining))
            except ProviderError as exc:
                _record(self.name, model, "auth_error" if exc.auth_failure else "timeout" if "timed out" in str(exc) else "error",
                        time.perf_counter() - started)
                last = exc
                log.warning("ai.%s model=%s failed: %s", self.name, model, str(exc)[:160])
                if exc.auth_failure or not exc.retryable:
                    break
                self._cool(model)
                continue
            _record(self.name, model, "ok" if text.strip() else "empty", time.perf_counter() - started)
            if not text.strip():
                last = ProviderError("empty completion")
                continue
            return Completion(text=text, provider=self.name, model=model,
                              latency_ms=int((time.perf_counter() - started) * 1000))
        raise last or ProviderError("no models configured", retryable=False)

    @abstractmethod
    def _call(self, model: str, system: str, prompt: str, json_mode: bool, max_tokens: int,
              temperature: float, timeout: float) -> str:
        ...


class GroqProvider(LLMProvider):
    """Groq's OpenAI-compatible Chat Completions API."""

    name = "groq"
    URL: Final = "https://api.groq.com/openai/v1/chat/completions"

    def _call(self, model, system, prompt, json_mode, max_tokens, temperature, timeout) -> str:
        reasoning = model.startswith("openai/gpt-oss") or "qwen3" in model
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "temperature": temperature,
            # reasoning models spend tokens thinking before they answer — budget for it
            "max_completion_tokens": max_tokens + (700 if reasoning else 0),
        }
        if model.startswith("openai/gpt-oss"):
            payload["reasoning_effort"] = "low"
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        body = post_json(self.URL, payload, {"Authorization": f"Bearer {self.api_key}"}, timeout)
        try:
            return body["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError(f"unexpected response shape: {exc}") from None


class GeminiProvider(LLMProvider):
    """Google Gemini ``generateContent`` REST API."""

    name = "gemini"
    URL: Final = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def _call(self, model, system, prompt, json_mode, max_tokens, temperature, timeout) -> str:
        config: dict[str, Any] = {"temperature": temperature, "maxOutputTokens": max_tokens + 600}
        if json_mode:
            config["responseMimeType"] = "application/json"
        if model.startswith("gemini-2.5"):
            config["thinkingConfig"] = {"thinkingBudget": 0}
        elif model.startswith(("gemini-3", "gemini-4", "gemini-flash", "gemini-pro")):
            config["thinkingConfig"] = {"thinkingLevel": "low"}
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": config,
        }
        body = post_json(self.URL.format(model=model), payload, {"x-goog-api-key": self.api_key}, timeout)
        try:
            parts = body["candidates"][0]["content"].get("parts", [])
        except (KeyError, IndexError, TypeError):
            reason = (body.get("promptFeedback") or {}).get("blockReason", "no candidates")
            raise ProviderError(f"no answer ({reason})", retryable=False) from None
        return "".join(p.get("text", "") for p in parts if not p.get("thought"))


class CircuitBreaker:
    """Opens after ``threshold`` consecutive failures; half-opens after ``cooldown`` seconds."""

    def __init__(self, threshold: int = 3, cooldown: float = 60.0) -> None:
        self.threshold, self.cooldown = max(1, threshold), cooldown
        self.failures = 0
        self.opened_at: float | None = None
        self._lock = threading.Lock()

    def allow(self) -> bool:
        with self._lock:
            # closed → allow; open → allow again once the cooldown elapsed (half-open probe)
            return self.opened_at is None or time.monotonic() - self.opened_at >= self.cooldown

    def success(self) -> None:
        with self._lock:
            self.failures, self.opened_at = 0, None

    def failure(self) -> None:
        with self._lock:
            self.failures += 1
            if self.failures >= self.threshold:
                self.opened_at = time.monotonic()

    def trip(self, cooldown: float | None = None) -> None:
        """Open immediately (e.g. invalid API key) for ``cooldown`` seconds."""
        with self._lock:
            self.failures = self.threshold
            self.opened_at = time.monotonic() - self.cooldown + (cooldown or self.cooldown)

    @property
    def state(self) -> str:
        if self.opened_at is None:
            return "closed"
        return "half-open" if time.monotonic() - self.opened_at >= self.cooldown else "open"


class ProviderChain:
    AUTH_COOLDOWN: float = 600.0

    def __init__(self, providers: Sequence[LLMProvider], threshold: int = 3, cooldown: float = 60.0,
                 budget: float = 15.0) -> None:
        self.providers = [p for p in providers if p.configured]
        self.breakers = {p.name: CircuitBreaker(threshold, cooldown) for p in self.providers}
        self.budget = budget

    @property
    def available(self) -> bool:
        return any(self.breakers[p.name].allow() for p in self.providers)

    def complete(self, system: str, prompt: str, **kwargs) -> Completion:
        errors: list[str] = []
        deadline = time.monotonic() + self.budget
        for provider in self.providers:
            breaker = self.breakers[provider.name]
            if not breaker.allow():
                errors.append(f"{provider.name}: circuit open")
                continue
            if time.monotonic() >= deadline - 1.0:
                errors.append(f"{provider.name}: time budget exhausted")
                break
            try:
                result = provider.complete(system, prompt, deadline=deadline, **kwargs)
            except ProviderError as exc:
                if exc.auth_failure:
                    breaker.trip(self.AUTH_COOLDOWN)
                    log.error("ai.%s rejected the API key (HTTP %s) — provider disabled for %ds",
                              provider.name, exc.status, int(self.AUTH_COOLDOWN))
                else:
                    breaker.failure()
                errors.append(f"{provider.name}: {str(exc)[:120]}")
                continue
            breaker.success()
            return result
        raise AIUnavailable("; ".join(errors) or "no AI providers configured")

    def status(self) -> list[dict[str, Any]]:
        return [{"name": p.name, "models": p.models, "circuit": self.breakers[p.name].state} for p in self.providers]
