"""ShopEase eval demo API (deterministic evaluators D1-D5 only; no API keys, no LLM calls)."""
import json, os, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from evaluators.common import Conv
from evaluators.deterministic import DETERMINISTIC, run_deterministic

DATA = Path(__file__).parent / "data"
MAX_MSGS = 200
MAX_BYTES = 200_000

app = FastAPI(title="ShopEase eval demo", version="1.0")
origins = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "*").split(",") if o.strip()]
app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET", "POST"], allow_headers=["*"])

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
