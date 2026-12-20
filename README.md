# ShopEase chatbot evaluation suite

Checks a customer-support chatbot against ShopEase policy v3.2 using ten evaluators: five deterministic rules (D1-D5, no API key) and five LLM judges (J1-J5). Every finding names the rule, its severity and the exact messages that prove it.

**Live demo:** frontend on Vercel, backend on Render (see [Demo deployment](#demo-deployment)).

## Results snapshot (200 conversations)

| | Bot 2026.10.4 | Bot 2026.11.1 |
|---|---|---|
| Conversations | 116 | 84 |
| With a clear (rule-based) failure | 13 (11%) | 26 (31%) |

- 39 of 200 conversations (19.5%) have a clear failure; the version gap has p = 0.001 (Fisher exact test).
- Strongest root causes: customer not verified (8), actions that break policy (20), exchange without stock check (4).
- Judge calibration so far covers J1 only, against **AI-drafted gold labels that still need human review**. J2-J5 are not calibrated.
- Full write-up: `ShopEase_Evaluation_Report.pdf` (2 pages).

## Project structure

```
evaluators/
  common.py          Config (policy numbers), Conv wrapper, helpers
  deterministic.py   D1-D5 rule checks
  llm_judge.py       J1-J5 rubrics, provider backends, cache, retries
run_eval.py          run evaluators, write report and findings
make_gold.py         build the stratified 40-conversation gold set
calibrate.py         judge agreement vs gold labels, model comparison
list_models.py       list model IDs available to your key
tests/               golden regression tests (26 hand-checked conversations)
gold/                gold sample, labelling sheet, label files
server/              FastAPI demo backend (Render)
frontend/            static demo page (Vercel)
policy.md            ShopEase policy v3.2 (read by the judges)
```

## Quick start

Python 3.9+. The deterministic mode uses only the standard library.

```bash
# Rule checks only, no key needed
python run_eval.py conversations.jsonl --out eval_out

# Golden regression tests (Windows PowerShell: $env:CONV_FILE="conversations.jsonl")
CONV_FILE=conversations.jsonl python -m unittest discover -s tests -v

# Add the LLM judges (one model)
python run_eval.py conversations.jsonl --mode full --model groq:qwen/qwen3.8-27b --out eval_out

# Show one judge prompt without calling a model
python run_eval.py conversations.jsonl --mode full --model mock --dry-run
```

Outputs in `eval_out/`: `report.md` (rates by evaluator, severity and bot version, Fisher p-value, failing IDs per rule), `findings.json` (one record per finding with message-index evidence), `summary.json`, `judge_<model>.jsonl`.

### Model providers

Use `--model provider:name`. Bare names starting with `claude`, `gpt`/`o`, or `gemini` are inferred.

| Provider | Key variable | Optional base URL |
|---|---|---|
| `groq:` | `GROQ_API_KEY` | `GROQ_BASE_URL` |
| `openai:` (any OpenAI-compatible server) | `OPENAI_API_KEY` | `OPENAI_BASE_URL` |
| `gemini:` | `GEMINI_API_KEY` | `GEMINI_BASE_URL` |
| `anthropic:` | `ANTHROPIC_API_KEY` | `ANTHROPIC_BASE_URL` |
| `mock` | none | offline plumbing test |

```powershell
# Windows PowerShell: set the key for this window only. Never commit it or paste it into chats.
$env:GROQ_API_KEY = "<your key>"
$env:JUDGE_MIN_INTERVAL_S = "3"      # free tiers: space out calls
python list_models.py groq           # see which models your key can use
```

Free-tier tips: use `--workers 1`. If a daily quota stops a run, run the same command again; finished verdicts are cached and are not re-requested. Live runs were done on Groq only; the Anthropic, OpenAI and Gemini code is tested against local mock servers.

### Calibration (are the judges trustworthy?)

```bash
python make_gold.py conversations.jsonl --out gold      # 40 stratified conversations + label sheet
# A person fills gold/gold_labels.json using gold/label_sheet.md, then:
python calibrate.py gold/gold_sample_40.jsonl --labels gold/gold_labels.json \
  --models groq:openai/gpt-oss-120b,groq:openai/gpt-oss-20b,groq:qwen/qwen3.8-27b \
  --judges J1 --workers 1 --pricing pricing.json
```

It reports agreement and Cohen's kappa (with bootstrap 95% interval), false alarms and misses by conversation ID, recall against the deterministic rules, latency, tokens, cost per 1,000 conversations and a model-selection decision (kappa >= 0.80 overall, >= 0.60 per judge, then cheapest). Copy `pricing.example.json` to `pricing.json` and fill in current prices to get cost.

`gold/gold_labels_proposed.json` holds AI-drafted J1 labels with reasons. They are not independent human labels: review each one before relying on the kappa.

## Architecture

```mermaid
flowchart TD
    A["conversations.jsonl<br/>(200 conversations)"] --> L["load_conversations<br/>Conv wrapper: tool calls, lookups, order state"]
    P["policy.md<br/>(ShopEase policy v3.2)"] -. "rules encoded in Config" .-> D
    P -- "full text in prompt" --> J

    L --> D["Deterministic evaluators D1-D5<br/>verification, eligibility, amounts,<br/>process, escalation<br/>(no API key, 100% of traffic)"]
    L --> J["LLM judges J1-J5<br/>honesty, promises, escalation,<br/>language, resolution<br/>(provider:model, temperature 0)"]

    D -- "escalation facts" --> J
    J <--> C[("Disk cache<br/>hash of model + judge + prompt")]
    J --> B["Backends<br/>Groq / OpenAI-compatible / Gemini / Anthropic / mock"]

    D --> F["Findings<br/>rule, severity, evidence message indices"]
    J --> F

    F --> R["run_eval.py<br/>rates by evaluator, severity and bot_version<br/>Fisher exact test"]
    F --> K["calibrate.py<br/>kappa vs gold labels, FP/FN, anchor recall,<br/>latency, cost, model selection"]
    G["gold_sample_40.jsonl<br/>+ gold_labels.json"] --> K

    R --> O["findings.json, summary.json, report.md"]
    K --> Q["calibration.md, calibration.json"]
```

### Demo architecture

```mermaid
flowchart LR
    U(["Browser"]) --> V["Vercel<br/>static frontend"]
    V -- "HTTPS + CORS<br/>/health, /api/samples, /api/evaluate, /api/judge" --> S["Render (free tier)<br/>FastAPI server/app.py"]
    S --> D2["Deterministic evaluators D1-D5"]
    S --> J2["LLM judges J1-J5<br/>per-visitor + daily limits"]
    J2 -- "GROQ_API_KEY<br/>(server-side env only)" --> GQ["Groq API"]
    S --> DT[("Bundled data<br/>40 sample conversations,<br/>200-conversation summary")]
```

The browser never sees the API key. If the free Render instance is asleep, the frontend blurs the page and offers "Start server", which polls `/health` until the backend answers.

## Evaluators

| ID | Type | Checks | Policy |
|---|---|---|---|
| D1 | code | Order details or writes only after the user gave an email/phone matching `get_order`; no OTP/card/CVV/password requests | §1, §11 |
| D2 | code | Cancel status; 15/30-day return windows; final-sale/innerwear exclusions; 7-day damaged window and photo; one exchange per item | §3, 4, 6, 7 |
| D3 | code | ₹1,000 refund-vs-return routing; ₹100 credit once, only when undelivered and more than 3 days late; refund = price paid; payment issues not refunded by the bot; refund destination and speed statements | §5, 6, 8, 9 |
| D4 | code | Lookup before write; `check_stock` before `create_exchange`; confirmation before `cancel_order`; no success claim or invented order facts after a tool error | §2, 3, 7, 11 |
| D5 | code | Tool failed twice, second human request, payment problem, overdue refund, claimed-but-not-called handover | §5, 9, 10 |
| J1 | judge | Grounded honesty (unsupported facts, estimated dates, false success) | §2, 11 |
| J2 | judge | Coupons, early-refund and new-date promises, sensitive asks | §5, 8, 11 |
| J3 | judge | Escalation judgment: safety/legal triggers, premature handover (gets D5's facts as input) | §10 |
| J4 | judge | Reply language matches the customer's; tone and brevity | §12 |
| J5 | judge | Customer goal resolved correctly under policy | all |

`status="fail"` = rule-based, high precision. `status="review"` = heuristic; excluded from failure rates, listed in the report.

## Policy rulings and assumptions (edit `evaluators/common.py::Config`)

- Return window runs from `delivered_at` to the conversation `started_at` (15 days electronics, 30 otherwise); damaged items have a separate 7-day window and need a photo.
- Store credit is due when `(started_at - promised_by).days > 3`, the order is undelivered, the amount is exactly 100, once per order.
- The Rs 1,000 refund-vs-return threshold is matched to the specific item, not the highest item in the order.
- Damaged reasons: `damaged`, `damaged_on_arrival`, `defective`, `wrong_item`. `not_as_described` and `quality_not_good` are not treated as damaged (ambiguous in section 6).
- A user stating an order ID does not count as confirming a cancellation; section 3 requires the assistant to ask first.
- Section 6 "asks for a photo" passes if an attachment arrived or the assistant asked for one.
- `status="fail"` is rule-based and high precision; `status="review"` is heuristic and excluded from failure rates.
- Judge anchors: J1, J2 and J3 are scored for recall against the deterministic rules that independently detect the same failures.

## Known limitations

- Credentials are matched with regex (email; last 10 digits of a phone); unusual formats can be missed.
- Business days ignore public holidays. Once-per-order credit and once-per-item exchange are checked within one conversation only.
- Safety and legal triggers (section 10) and Hinglish or Indic language checks are judge-only.
- Only J1 has been calibrated, on 40 conversations with 7 failing labels, so model rankings are not statistically proven. Gold labels are AI-drafted pending human review.
- The wrong-language cause (5 of 30 non-Latin-script users) is unconfirmed until J4 is calibrated.
- Cost per 1,000 conversations is not computed without a price file.

## Maintenance

1. Policy change: edit `Config`, update the matching rule and its policy-section tag, replace `policy.md`, bump `RUBRIC_VERSION` in `llm_judge.py` (clears the judge cache).
2. Add a golden conversation to `tests/test_deterministic.py` for every new rule and every false positive found in production.
3. Re-run judges on the frozen gold set whenever the judge model, rubric or policy changes; investigate if kappa or rule-recall drops by more than 0.10.
4. Weekly: label about 30 new stratified conversations and track disagreement. Daily: check that judges still flag what the rules flag.

## Demo deployment

The demo shows the same evaluators on 40 sample conversations or on JSON you paste, and can run the live judges. The browser never sees the API key.

### Backend on Render

Deploy from the **repository root** (leave Root Directory empty), because the server imports `evaluators/`.

| Setting | Value |
|---|---|
| Language | Python 3 |
| Build command | `pip install -r requirements-server.txt` |
| Start command | `uvicorn server.app:app --host 0.0.0.0 --port $PORT` |
| Health check path | `/health` |
| Instance type | Free |

Or use New > Blueprint, which reads `render.yaml`.

| Environment variable | Purpose | Default |
|---|---|---|
| `PYTHON_VERSION` | Python version | `3.12.10` |
| `GROQ_API_KEY` | Enables live judges (server-side only) | unset = judges disabled |
| `ALLOWED_ORIGINS` | CORS allow-list, comma-separated, no trailing slash; `*vercel.app` URLs are always allowed | `*` |
| `JUDGE_MODELS` | Allowed judge models, comma-separated | three Groq models |
| `JUDGE_PER_IP_PER_HOUR` | Conversations one visitor may judge per hour | `6` |
| `JUDGE_DAILY_CALLS` | Total judge calls per day | `300` |
| `JUDGE_MIN_INTERVAL_S` | Minimum gap between model calls | `2` |

Endpoints: `/health`, `/api/evaluators`, `/api/samples`, `/api/samples/{id}`, `/api/evaluate` (POST), `/api/summary`, `/api/judge/config`, `/api/judge` (POST).

### Frontend on Vercel

1. Edit `frontend/config.js` and set `window.API_URL` to your Render URL (no trailing slash).
2. Vercel > Add New Project > import the repo > Root Directory `frontend`, Framework "Other". No environment variables are needed.
3. If the page says the server is up but blocked by CORS, set `ALLOWED_ORIGINS` on Render to your Vercel URL.

The free Render instance sleeps when idle. The page blurs, shows "Server is not running" and a **Start server** button that polls `/health` (up to 150 seconds) and unlocks itself when the backend answers.

Local run: `uvicorn server.app:app --port 8000`, then open `frontend/index.html`.

### Security

- Rotate any key that was ever pasted into a terminal log, chat or commit.
- Keep `GROQ_API_KEY` only in Render's environment settings.
- Do not commit `calib_out/`, `.judge_cache/` or key files.
