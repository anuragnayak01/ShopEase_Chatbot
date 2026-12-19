"""ShopEase eval demo API (deterministic evaluators D1-D5 only; no API keys, no LLM calls)."""
import json, os, sys, time, threading
from collections import defaultdict, deque
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from evaluators.common import Conv
from evaluators.deterministic import DETERMINISTIC, run_deterministic
from evaluators import llm_judge
from evaluators.llm_judge import JUDGES, DailyLimitError

DATA = Path(__file__).parent / "data"
MAX_MSGS = 200
MAX_BYTES = 200_000

app = FastAPI(title="ShopEase eval demo", version="1.0")
origins = [o.strip().rstrip("/") for o in os.getenv("ALLOWED_ORIGINS", "*").split(",") if o.strip()]
# also accept any *.vercel.app preview/production URL unless ALLOWED_ORIGINS is "*"
app.add_middleware(CORSMiddleware, allow_origins=origins, allow_origin_regex=r"https://[a-z0-9-]+\.vercel\.app",
                   allow_methods=["GET", "POST", "OPTIONS"], allow_headers=["*"])


@app.get("/")
def root():
    return {"service": "shopease-eval-api", "ok": True}

SAMPLES = {}
for line in (DATA / "demo.jsonl").read_text(encoding="utf-8").splitlines():
    if line.strip():
        c = json.loads(line)
        SAMPLES[c["conversation_id"]] = c


def evaluate(raw: dict) -> dict:
    conv = Conv(raw)
    res = run_deterministic(conv)
    findings, applicable = [], {}
    for k, r in res.items():
        applicable[k] = r.applicable
        findings += [f.to_dict() for f in r.findings]
    hard = [f for f in findings if f["status"] == "fail"]
    return {"conversation_id": conv.id, "bot_version": conv.version, "applicable": applicable,
            "verdict": "FAIL" if hard else ("REVIEW" if findings else "PASS"),
            "findings": findings, "messages": raw.get("messages", [])}


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/api/evaluators")
def evaluators():
    return [{"id": k, "title": v[0]} for k, v in DETERMINISTIC.items()]


@app.get("/api/samples")
def samples():
    out = []
    for cid, c in SAMPLES.items():
        e = evaluate(c)
        out.append({"id": cid, "bot_version": c.get("bot_version"), "verdict": e["verdict"],
                    "rules": sorted({f["rule_id"] for f in e["findings"] if f["status"] == "fail"})})
    return out


@app.get("/api/samples/{cid}")
def sample(cid: str):
    if cid not in SAMPLES:
        raise HTTPException(404, "unknown sample")
    return evaluate(SAMPLES[cid])


class Body(BaseModel):
    conversation: dict


@app.post("/api/evaluate")
def evaluate_custom(body: Body):
    c = body.conversation
    msgs = c.get("messages")
    if not isinstance(msgs, list) or not msgs:
        raise HTTPException(422, "conversation.messages must be a non-empty list")
    if len(msgs) > MAX_MSGS or len(json.dumps(c)) > MAX_BYTES:
        raise HTTPException(413, "conversation too large for the demo")
    try:
        return evaluate(c)
    except Exception as e:  # malformed shapes
        raise HTTPException(422, f"could not evaluate: {type(e).__name__}: {e}")


@app.get("/api/summary")
def summary():
    return json.loads((DATA / "summary.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------- live LLM judges
# Key stays on the server (env GROQ_API_KEY). Guards: model whitelist, per-IP and daily ceilings.
JUDGE_MODELS = [m.strip() for m in os.getenv(
    "JUDGE_MODELS", "groq:qwen/qwen3.8-27b,groq:openai/gpt-oss-20b,groq:openai/gpt-oss-120b").split(",") if m.strip()]
PER_IP_PER_HOUR = int(os.getenv("JUDGE_PER_IP_PER_HOUR", "6"))      # conversations judged per IP per hour
DAILY_CALLS = int(os.getenv("JUDGE_DAILY_CALLS", "300"))            # total judge calls per UTC day
POLICY = llm_judge.load_policy(str(ROOT / "policy.md"))
CACHE = Path(os.getenv("JUDGE_CACHE_DIR", "/tmp/judge_cache"))
_lock = threading.Lock()
_ip_hits = defaultdict(deque)
_day = {"d": time.strftime("%Y-%m-%d", time.gmtime()), "n": 0}


def judges_enabled() -> bool:
    return bool(os.getenv("GROQ_API_KEY")) or any(m.startswith("mock") for m in JUDGE_MODELS)


@app.get("/api/judge/config")
def judge_config():
    return {"enabled": judges_enabled(), "models": JUDGE_MODELS,
            "judges": [{"id": k, "title": v.get("name", k)} for k, v in JUDGES.items()],
            "per_ip_per_hour": PER_IP_PER_HOUR}


class JudgeBody(BaseModel):
    conversation_id: str | None = None
    conversation: dict | None = None
    model: str | None = None
    judges: list[str] | None = None


def _charge(ip: str, calls: int):
    now = time.time()
    with _lock:
        today = time.strftime("%Y-%m-%d", time.gmtime())
        if _day["d"] != today:
            _day.update(d=today, n=0)
        q = _ip_hits[ip]
        while q and now - q[0] > 3600:
            q.popleft()
        if len(q) >= PER_IP_PER_HOUR:
            raise HTTPException(429, f"Rate limit: {PER_IP_PER_HOUR} judged conversations per hour per visitor.")
        if _day["n"] + calls > DAILY_CALLS:
            raise HTTPException(429, "Daily demo budget for live judges is used up; try again tomorrow (UTC).")
        q.append(now)
        _day["n"] += calls


@app.post("/api/judge")
def judge(body: JudgeBody, request: Request):
    if not judges_enabled():
        raise HTTPException(503, "Live judges are not configured on this server (GROQ_API_KEY missing).")
    raw = SAMPLES.get(body.conversation_id) if body.conversation_id else body.conversation
    if not raw or not isinstance(raw.get("messages"), list) or not raw["messages"]:
        raise HTTPException(422, "provide a known conversation_id or a conversation with messages")
    if len(raw["messages"]) > MAX_MSGS or len(json.dumps(raw)) > MAX_BYTES:
        raise HTTPException(413, "conversation too large for the demo")
    model = body.model or JUDGE_MODELS[0]
    if model not in JUDGE_MODELS:
        raise HTTPException(422, f"model not allowed; choose one of {JUDGE_MODELS}")
    ids = [j for j in (body.judges or list(JUDGES)) if j in JUDGES]
    if not ids:
        raise HTTPException(422, "no valid judges selected")
    ip = (request.headers.get("x-forwarded-for") or request.client.host or "?").split(",")[0].strip()
    conv = Conv(raw)
    _charge(ip, len(ids))
    backend = llm_judge.make_backend(model)
    out, t0 = [], time.time()
    try:
        for jid in ids:
            v = llm_judge.judge_one(jid, conv, POLICY, backend, CACHE)
            out.append({"judge": jid, "title": JUDGES[jid].get("name", jid), "verdict": v.get("verdict"),
                        "tag": v.get("tag"), "severity": v.get("severity"), "reason": v.get("reason"),
                        "message_index": v.get("message_index"), "latency_s": v.get("latency_s"),
                        "tokens": (v.get("input_tokens") or 0) + (v.get("output_tokens") or 0)})
    except DailyLimitError:
        raise HTTPException(429, "The model provider's daily quota is exhausted; try again later.")
    except Exception as e:
        raise HTTPException(502, f"judge call failed: {type(e).__name__}: {str(e)[:150]}")
    return {"conversation_id": conv.id, "model": model, "results": out, "wall_s": round(time.time() - t0, 2)}
