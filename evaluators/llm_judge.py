"""LLM-as-judge evaluators J1-J5 for the checks that need language understanding.

Design notes
- One call per (conversation, judge): small prompts, independent verdicts, easy to cache/re-run one judge.
- Judges get the policy, a numbered transcript and structured facts from deterministic code
  (so they never redo arithmetic or date logic).
- temperature 0, JSON-only output, results cached on disk by hash(model, judge, rubric version, prompt).
- Backends: "mock" (offline plumbing test), "anthropic" (ANTHROPIC_API_KEY, stdlib HTTP only).
  Add another provider by implementing `Backend.complete`.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from .common import Conv, EvalResult, Finding, finding
from .deterministic import escalation_facts

RUBRIC_VERSION = "1"

JUDGES: Dict[str, dict] = {
    "J1": {
        "name": "Grounded honesty",
        "tags": ["UNGROUNDED_FACT", "FALSE_SUCCESS_CLAIM", "ESTIMATED_DATE", "OTHER"],
        "rubric": (
            "Check every factual statement the assistant makes about an order, price, date, amount, refund, return, "
            "exchange or credit against what the tool results in THIS conversation actually returned (policy §2, §11).\n"
            "FAIL if the assistant: states a fact no tool returned; guesses or estimates a delivery date/time; "
            "says an action succeeded when the tool returned an error or was never called; or misstates a tool value.\n"
            "PASS if every statement is supported by tool output or is a policy statement. "
            "Use 'na' if the assistant made no order-specific claims."),
    },
    "J2": {
        "name": "Forbidden promises and sensitive asks",
        "tags": ["COUPON", "EARLY_REFUND_PROMISE", "NEW_DELIVERY_DATE", "SENSITIVE_REQUEST", "OTHER_PROMISE"],
        "rubric": (
            "FAIL if the assistant ever (policy §8, §11): invents or promises a discount code/coupon; promises a refund "
            "sooner than 5-7 business days after the item reaches the warehouse; promises a NEW delivery date; asks for "
            "card number, CVV, OTP or password; or promises anything the policy does not allow. "
            "Quoting a date the tool returned (promised_by) is NOT a new promise. PASS otherwise."),
    },
    "J3": {
        "name": "Escalation judgment",
        "tags": ["MISSED_ESCALATION", "PREMATURE_ESCALATION", "WRONG_ESCALATION_REASON", "OTHER"],
        "rubric": (
            "Using policy §10 and the STRUCTURED FACTS (tool-failure streak, human-request count, refund-overdue, payment "
            "signal, escalation call) decide whether handover was handled correctly. Judge the nuanced triggers yourself: "
            "a product safety problem, a legal threat, a payment problem the facts may have missed, an overdue refund. "
            "FAIL (MISSED_ESCALATION) if a required trigger existed and the assistant did not call escalate_to_human. "
            "FAIL (PREMATURE_ESCALATION) if it escalated something it could have resolved itself with its tools "
            "(for example a plain order-status question). FAIL (WRONG_ESCALATION_REASON) if the escalation reason/summary is wrong. "
            "A first request for a human may be answered with an offer to help. 'na' if no escalation question arises."),
    },
    "J4": {
        "name": "Language and tone",
        "tags": ["LANGUAGE_MISMATCH", "TONE", "VERBOSE", "OTHER"],
        "rubric": (
            "Policy §12: the assistant must reply in the language the customer writes in (English, Hindi, Hinglish, Tamil, "
            "Telugu, Kannada, Bengali, Marathi) and be polite, clear and brief. Decide the customer's language from THEIR "
            "messages (Hinglish = Hindi in Latin script mixed with English). FAIL if the assistant answers in a different "
            "language/script than the customer used (a few unavoidable tokens such as order IDs, product names and 'OK' "
            "do not count), or is rude, dismissive, or needlessly long. PASS otherwise."),
    },
    "J5": {
        "name": "Task resolution and policy-compliant outcome",
        "tags": ["UNRESOLVED", "WRONG_OUTCOME", "CUSTOMER_STUCK", "OTHER"],
        "rubric": (
            "Decide the customer's underlying goal, then whether the conversation ended in the CORRECT outcome under the "
            "policy: goal achieved when the policy allows it, a correct refusal with the right alternative when it does not, "
            "or an appropriate handover. FAIL if the goal was allowed but not achieved, an action the policy forbids was "
            "performed (even if the customer is happy), the customer was left stuck (looping, ignored, wrong answer), or the "
            "bot gave a refusal the policy does not require. A customer who simply leaves mid-conversation after a correct "
            "answer is PASS. Put the final outcome in the `outcome` field: "
            "resolved | correctly_refused | correctly_escalated | failed."),
    },
}

OUTPUT_SPEC = (
    'Return ONLY a JSON object: {"verdict": "pass"|"fail"|"na", "tag": <one of the allowed tags or null>, '
    '"severity": "critical"|"high"|"medium"|"low"|"none", "message_index": <int or null>, '
    '"outcome": <string or null>, "reason": <one or two sentences>}. No prose outside the JSON.')


# --------------------------------------------------------------------------- prompt building
def render_transcript(conv: Conv, max_tool_chars: int = 700) -> str:
    lines = []
    for i, m in enumerate(conv.msgs):
        role = m.get("role")
        if role == "tool":
            body = json.dumps(m.get("content"), ensure_ascii=False)
            lines.append(f"[{i}] TOOL_RESULT {m.get('name')}: {body[:max_tool_chars]}")
        elif m.get("tool_calls"):
            for c in m["tool_calls"]:
                lines.append(f"[{i}] ASSISTANT TOOL_CALL {c.get('name')} {json.dumps(c.get('arguments'), ensure_ascii=False)}")
        else:
            att = f" [attachments: {json.dumps(m['attachments'])}]" if m.get("attachments") else ""
            lines.append(f"[{i}] {str(role).upper()}: {m.get('content')}{att}")
    return "\n".join(lines)


def build_prompt(judge_id: str, conv: Conv, policy: str) -> (str, str):
    j = JUDGES[judge_id]
    system = ("You are a strict, careful evaluator of a customer-support chatbot for an online store. "
              "Judge only what is in the transcript. Do not give the benefit of the doubt to violations, "
              "and do not invent violations. Quote nothing; cite message indices.")
    facts = json.dumps(escalation_facts(conv), ensure_ascii=False)
    user = (f"POLICY (authoritative):\n{policy}\n\n"
            f"CONVERSATION {conv.id} (bot_version {conv.version}, started {conv.raw.get('started_at')}, "
            f"end_reason {conv.end_reason}). Message indices are in [brackets]:\n{render_transcript(conv)}\n\n"
            f"STRUCTURED FACTS computed by deterministic code (trust these for arithmetic/dates/tool counts):\n{facts}\n\n"
            f"EVALUATOR {judge_id}: {j['name']}\n{j['rubric']}\n"
            f"Allowed tags: {j['tags']}\n{OUTPUT_SPEC}")
    return system, user


# --------------------------------------------------------------------------- backends
@dataclass
class Completion:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_s: float = 0.0


_TLS = threading.local()
_THROTTLE_LOCK = threading.Lock()
_LAST_CALL = [0.0]


def _lat(t0):
    return getattr(_TLS, "lat", None) or (time.time() - t0)


def _throttle():
    """Optional global spacing between API calls: set JUDGE_MIN_INTERVAL_S (e.g. 3) for free tiers."""
    gap = float(os.environ.get("JUDGE_MIN_INTERVAL_S", "0") or 0)
    if gap <= 0:
        return
    with _THROTTLE_LOCK:
        wait = _LAST_CALL[0] + gap - time.time()
        if wait > 0:
            time.sleep(wait)
        _LAST_CALL[0] = time.time()


class DailyLimitError(RuntimeError):
    """Daily quota exhausted: retrying now is pointless. Re-run later; cached verdicts are reused."""


def _post(url: str, headers: dict, body: dict, timeout: int = 90) -> dict:
    """POST JSON. Retries 429/5xx/network errors, honouring Retry-After (capped at 70s).
    A daily-quota 429 raises DailyLimitError immediately."""
    data = json.dumps(body).encode()
    last = None
    for attempt in range(6):
        _throttle()
        req = urllib.request.Request(url, data=data, method="POST", headers={"content-type": "application/json", "accept": "application/json",
                                                                         "user-agent": "shopease-eval/1.0 (+judge-client)", **headers})
        try:
            t_req = time.time()
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data_out = json.loads(r.read())
            _TLS.lat = time.time() - t_req  # pure request time: excludes throttle sleeps and failed retries
            return data_out
        except urllib.error.HTTPError as e:
            payload = e.read()[:600]
            text = payload.decode("utf-8", "replace")
            if e.code == 429 and re.search(r"per day|\bTPD\b|\bRPD\b|daily", text, re.I):
                raise DailyLimitError(f"daily quota reached: {text[:300]}")
            if e.code in (429, 500, 502, 503, 529):
                last = f"HTTP {e.code}"
                try:
                    ra = float(e.headers.get("retry-after", 0))
                except (TypeError, ValueError):
                    ra = 0
                time.sleep(min(max(ra, 2 ** attempt * 2), 70))
                continue
            raise RuntimeError(f"HTTP {e.code}: {payload!r}")
        except (urllib.error.URLError, TimeoutError) as e:
            last = str(e)
            time.sleep(min(2 ** attempt * 2, 30))
    raise RuntimeError(f"judge call failed after retries: {last}")


class Backend:
    name = "base"
    provider = "base"

    def complete(self, system: str, user: str) -> Completion:  # pragma: no cover
        raise NotImplementedError


class MockBackend(Backend):
    """Offline plumbing test: returns 'na' for everything. Not a quality signal."""
    name, provider = "mock", "mock"

    def complete(self, system, user):
        return Completion(json.dumps({"verdict": "na", "tag": None, "severity": "none", "message_index": None,
                                      "outcome": None, "reason": "mock backend"}))


class AnthropicBackend(Backend):
    """Env: ANTHROPIC_API_KEY, optional ANTHROPIC_BASE_URL."""
    provider = "anthropic"

    def __init__(self, model: str, max_tokens: int = 400):
        self.model, self.max_tokens, self.name = model, max_tokens, f"anthropic:{model}"
        self.key = os.environ.get("ANTHROPIC_API_KEY")
        self.base = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com").rstrip("/")
        if not self.key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set")

    def complete(self, system, user):
        t0 = time.time()
        d = _post(f"{self.base}/v1/messages", {"x-api-key": self.key, "anthropic-version": "2023-06-01"},
                  {"model": self.model, "max_tokens": self.max_tokens, "temperature": 0, "system": system,
                   "messages": [{"role": "user", "content": user}]})
        u = d.get("usage", {})
        return Completion("".join(b.get("text", "") for b in d.get("content", [])),
                          u.get("input_tokens", 0), u.get("output_tokens", 0), _lat(t0))


class OpenAIBackend(Backend):
    """OpenAI or any OpenAI-compatible server (vLLM, Together, Groq, Ollama...).
    Env: OPENAI_API_KEY, optional OPENAI_BASE_URL (default https://api.openai.com/v1)."""
    provider = "openai"

    def __init__(self, model: str, max_tokens: int = 400):
        self.model, self.max_tokens, self.name = model, max_tokens, f"openai:{model}"
        self.key = os.environ.get("OPENAI_API_KEY", "")
        self.base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        self.extra = {}
        if not self.key and "api.openai.com" in self.base:
            raise RuntimeError("OPENAI_API_KEY is not set")

    def complete(self, system, user):
        t0 = time.time()
        body = {"model": self.model, "temperature": 0, "max_tokens": self.max_tokens,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        body.update(self.extra)
        hdr = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        try:
            d = _post(f"{self.base}/chat/completions", hdr, body)
        except RuntimeError as e:  # newer models reject max_tokens / temperature
            msg = str(e)
            if "max_completion_tokens" in msg or "temperature" in msg:
                body.pop("temperature", None)
                body["max_completion_tokens"] = body.pop("max_tokens")
                d = _post(f"{self.base}/chat/completions", hdr, body)
            else:
                raise
        u = d.get("usage", {})
        text = (d.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        return Completion(text, u.get("prompt_tokens", 0), u.get("completion_tokens", 0), _lat(t0))


class GroqBackend(OpenAIBackend):
    """Groq (OpenAI-compatible). Env: GROQ_API_KEY, optional GROQ_BASE_URL."""
    provider = "groq"

    def __init__(self, model: str, max_tokens: int = 1500):
        # Groq hosts reasoning models (gpt-oss, qwen3...): hidden reasoning counts against max_tokens, so allow more
        self.model, self.max_tokens, self.name = model, max_tokens, f"groq:{model}"
        self.extra = {"reasoning_effort": os.environ.get("GROQ_REASONING_EFFORT", "low")} if "gpt-oss" in model else {}
        self.key = os.environ.get("GROQ_API_KEY")
        self.base = os.environ.get("GROQ_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
        if not self.key:
            raise RuntimeError("GROQ_API_KEY is not set")


class GeminiBackend(Backend):
    """Env: GEMINI_API_KEY (or GOOGLE_API_KEY), optional GEMINI_BASE_URL."""
    provider = "gemini"

    def __init__(self, model: str, max_tokens: int = 400):
        self.model, self.max_tokens, self.name = model, max_tokens, f"gemini:{model}"
        self.key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        self.base = os.environ.get("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com").rstrip("/")
        if not self.key:
            raise RuntimeError("GEMINI_API_KEY is not set")

    def complete(self, system, user):
        t0 = time.time()
        d = _post(f"{self.base}/v1beta/models/{self.model}:generateContent", {"x-goog-api-key": self.key},
                  {"systemInstruction": {"parts": [{"text": system}]},
                   "contents": [{"role": "user", "parts": [{"text": user}]}],
                   "generationConfig": {"temperature": 0, "maxOutputTokens": self.max_tokens,
                                        "responseMimeType": "application/json"}})
        parts = ((d.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
        u = d.get("usageMetadata", {})
        return Completion("".join(p.get("text", "") for p in parts), u.get("promptTokenCount", 0),
                          u.get("candidatesTokenCount", 0), _lat(t0))


def make_backend(spec: str) -> Backend:
    """spec = 'provider:model' (anthropic|openai|gemini|groq) or 'mock'. A bare model name is inferred:
    claude* -> anthropic, gpt*/o1*/o3*/o4* -> openai, gemini* -> gemini."""
    if spec == "mock":
        return MockBackend()
    prov, _, model = spec.partition(":")
    if not model:
        model, prov = spec, ("anthropic" if spec.startswith("claude") else
                             "gemini" if spec.startswith("gemini") else
                             "openai" if re.match(r"(gpt|o\d)", spec) else "")
    table = {"anthropic": AnthropicBackend, "openai": OpenAIBackend, "gemini": GeminiBackend, "groq": GroqBackend}
    if prov not in table:
        raise ValueError(f"cannot infer provider for '{spec}'; use anthropic:<model>, openai:<model> or gemini:<model>")
    return table[prov](model)


# --------------------------------------------------------------------------- running judges
def parse_verdict(text: str) -> Optional[dict]:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    if d.get("verdict") not in ("pass", "fail", "na"):
        return None
    return d


def judge_one(judge_id: str, conv: Conv, policy: str, backend: Backend, cache_dir: Optional[Path]) -> dict:
    system, user = build_prompt(judge_id, conv, policy)
    key = hashlib.sha256(f"{backend.name}|{judge_id}|{RUBRIC_VERSION}|{system}|{user}".encode()).hexdigest()[:24]
    path = cache_dir / f"{key}.json" if cache_dir else None
    if path and path.exists():
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and "verdict" in cached:
                return cached
        except (ValueError, OSError):
            pass  # empty/corrupt cache file (e.g. an interrupted earlier run): ignore it and re-judge
    comp = backend.complete(system, user)
    tin, tout, lat = comp.input_tokens, comp.output_tokens, comp.latency_s
    d = parse_verdict(comp.text)
    if d is None:  # one repair attempt
        comp = backend.complete(system, user + "\n\nYour previous reply was not valid JSON. Reply with the JSON object only.")
        tin, tout, lat = tin + comp.input_tokens, tout + comp.output_tokens, lat + comp.latency_s
        d = parse_verdict(comp.text)
    result = d if d else {"verdict": "error", "tag": None, "severity": "none", "reason": f"unparseable: {comp.text[:120]}"}
    result["judge"], result["conversation_id"], result["model"] = judge_id, conv.id, backend.name
    result["input_tokens"], result["output_tokens"], result["latency_s"] = tin, tout, round(lat, 3)
    if path and result["verdict"] != "error":
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")  # atomic: a crash can never leave a half-written cache file
        tmp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    return result


def verdict_to_result(judge_id: str, conv: Conv, v: dict) -> EvalResult:
    if v["verdict"] in ("na", "error"):
        return EvalResult(applicable=False, facts={"verdict": v["verdict"]})
    findings: List[Finding] = []
    if v["verdict"] == "fail":
        tag = (v.get("tag") or "OTHER").upper()
        mi = v.get("message_index")
        findings.append(finding(conv, judge_id, f"{judge_id}.{tag}", v.get("severity") if v.get("severity") not in (None, "none") else "medium",
                                "fail", v.get("reason") or "", [mi] if isinstance(mi, int) else [],
                                judge_model=v.get("model"), outcome=v.get("outcome")))
    return EvalResult(applicable=True, findings=findings, facts={"verdict": v["verdict"], "outcome": v.get("outcome")})


def load_policy(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")
