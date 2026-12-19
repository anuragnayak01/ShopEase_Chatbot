# ShopEase chatbot evaluation suite

Ten evaluators over conversation JSONL: five deterministic (D1-D5, no API key) and five LLM judges (J1-J5).

```bash
python3 run_eval.py conversations.jsonl                      # D1-D5 only. Python 3.9+, stdlib only.
python3 run_eval.py conversations.jsonl --mode full --model anthropic:<model>   # + J1-J5
python3 run_eval.py conversations.jsonl --mode full --model modelA,modelB --labels gold.jsonl   # compare judge models
python3 run_eval.py conversations.jsonl --mode full --model mock --dry-run   # print one judge prompt, no calls
CONV_FILE=conversations.jsonl python3 -m unittest discover -s tests -v       # golden regression tests

python3 make_gold.py conversations.jsonl --out gold        # stratified 40-conv gold sample + labelling kit
# a human fills gold/gold_labels.json using gold/label_sheet.md, then:
python3 calibrate.py gold/gold_sample_40.jsonl --labels gold/gold_labels.json \
    --models anthropic:<m1>,openai:<m2>,gemini:<m3> --pricing pricing.json   # kappa, FP/FN, latency, cost, selection
```

Providers (`--model provider:name`; bare `claude*`, `gpt*`/`o*`, `gemini*` names are inferred): `ANTHROPIC_API_KEY`
(`ANTHROPIC_BASE_URL`), `OPENAI_API_KEY` (`OPENAI_BASE_URL`, works with any OpenAI-compatible server), `GEMINI_API_KEY`
(`GEMINI_BASE_URL`), `GROQ_API_KEY` (`groq:<model>`). Free tiers: set `JUDGE_MIN_INTERVAL_S=3`, use `--workers 1`;
a daily-quota stop is safe to resume by re-running the same command (verdicts are cached). The HTTP code is tested against a local mock server only, not the live APIs.

Outputs in `eval_out/`: `report.md` (rates by evaluator, severity and `bot_version`, with a Fisher p-value for the
version split, and every failing conversation ID per rule), `findings.json` (one record per finding with message-index
evidence), `summary.json`, `judge_<model>.jsonl`.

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

- Return window runs from `delivered_at` to the conversation `started_at`; credit is late when `(started_at - promised_by).days > 3` and the order is undelivered.
- Damaged reasons: `damaged`, `damaged_on_arrival`, `defective`, `wrong_item`. `not_as_described` and `quality_not_good` are NOT treated as damaged (ambiguous in §6).
- A user stating an order ID is not treated as confirming a cancellation: §3 requires the assistant to ask first.
- §6 "asks for a photo": passes if an attachment arrived or the assistant asked for one.
- Judge calibration anchors: J1/J2/J3 are scored for recall against the deterministic rules that independently detect the same failures.

## Known limitations

- Credentials are matched with regex (email; last 10 digits of a phone). Unusual formats could be missed.
- Business days ignore public holidays. Once-per-order credit and once-per-item exchange are checked within a conversation only (order records carry no credit/exchange history).
- Safety and legal triggers (§10) and Hinglish/Indic language checks are judge-only; the judges have not been run against a live model in this repo's tests (only the mock backend and a stub).

## Maintenance

1. Policy change: edit `Config`, update the matching rule and its policy-section tag, replace `policy.md`, bump `RUBRIC_VERSION` in `llm_judge.py` (invalidates the judge cache).
2. Add a golden conversation to `tests/test_deterministic.py` for every new rule and every false positive found in production.
3. Re-run judges on the frozen gold set whenever the judge model, rubric or policy changes; investigate if kappa or anchor recall drops.

## Demo deployment (Render backend + Vercel frontend)

Backend (`server/`, deterministic D1-D5 only, no keys): Render > New > Blueprint (uses `render.yaml`), or Web Service with build `pip install -r requirements-server.txt` and start `uvicorn server.app:app --host 0.0.0.0 --port $PORT`.
Frontend (`frontend/`, static): edit `frontend/config.js` to the Render URL, then Vercel > Add New Project > set Root Directory to `frontend`, Framework "Other". Afterwards set Render env `ALLOWED_ORIGINS` to the Vercel URL.
Local: `uvicorn server.app:app --port 8000` and open `frontend/index.html`.

**Live judges on the demo:** set `GROQ_API_KEY` in the Render dashboard (Environment). Optional: `JUDGE_MODELS` (comma-separated allow-list), `JUDGE_PER_IP_PER_HOUR` (default 6), `JUDGE_DAILY_CALLS` (default 300), `JUDGE_MIN_INTERVAL_S` (default 2 in render.yaml). The key never reaches the browser.
