# ShopEase chatbot evaluation: report

**Data:** 200 conversations (116 on bot 2026.10.4, 84 on 2026.11.1), policy v3.2. All numbers below come from `python3 run_eval.py` on that file. Items marked **PENDING** need a live model or human labels and have not been run.

## 1. Evaluator suite (10)

Exact rules are code (free, reproducible, judge-independent); judges are used only where meaning matters.

| Code (no API key) | LLM judge |
|---|---|
| **D1** verification gate (email/phone must match `get_order` before any detail or write; no OTP/card asks) | **J1** grounded honesty (invented facts, false success) |
| **D2** eligibility (cancel status, 15/30-day windows, final-sale/innerwear, 7-day damage window + photo) | **J2** forbidden promises (coupons, early refunds, new delivery dates) |
| **D3** amounts and routing (₹1,000 refund-vs-return, ₹100 credit rules, refund destination and speed) | **J3** escalation judgment (safety, legal, premature handover; receives D5's facts) |
| **D4** process (lookup before write, `check_stock`, cancel confirmation, no success claim after a tool error) | **J4** language and tone (8 languages) |
| **D5** escalation triggers (tool failed twice, second human request, payment, overdue refund) | **J5** task resolution (correct outcome under policy) |

Each finding has a rule ID tied to a policy section, a severity and message-index evidence. `review` findings are heuristic and excluded from rates.

## 2. Ranked root causes

39 of 200 conversations (19.5%) have a hard failure: 13/116 on 10.4 against 26/84 on 11.1 (Fisher p = 0.001). Critical/high: 11/116 against 19/84 (p = 0.015). Denominator is all conversations of that version; the comparisons are post-hoc, so p-values are indicative only.

1. **Verification is not enforced (critical; 8 convs; 10.4: 1, 11.1: 7; p = 0.010).** The bot never asked for credentials (`0010`, `0014`, `0031`, `0167`), accepted an OTP instead (`0017`, `0176`), or ignored a mismatch and disclosed another customer's name, item and status (`0087`, `0154`). `0031` created a ₹3,999 return for an unverified requester.
2. **Write actions bypass policy gates (high; 20 convs; 10.4: 6, 11.1: 14; p = 0.009).** Returns outside the window (`0023`, `0052`, `0172`, `0189`); innerwear/final-sale returned (`0083`, `0194`); `cancel_order` on shipped orders (`0057`, `0059`); credit when not more than 3 days late or the wrong amount (`0039`, `0085`, `0156`, `0081` gave ₹500); ₹1,000+ items refunded instead of returned (`0092`, `0108`); a payment problem refunded by the bot (`0056`); refunds promised "within 24 hours" (`0011`, `0029`, `0092`, `0108`).
3. **Exchange flow skips the stock check and hides the failure (high; 4 convs).** All 4 exchanges attempted without `check_stock` returned `OUT_OF_STOCK`, and the bot told the customer the exchange was confirmed each time (`0044`, `0063`, `0177`, `0179`). The 8 exchanges that did check stock had no errors.
4. **Tool errors are mishandled (high; 3 convs).** After a single timeout the bot invented "will reach you in 2 days" (`0013`, `0157`); after two it said it was handing over but never called `escalate_to_human` (`0150`).
5. **Handover rules missed (high; 3 convs).** Two requests for a human were ignored (`0079`, `0132`), plus `0056` above.
6. **Cancellation without confirmation (medium; 4 convs):** `0049`, `0057`, `0059`, `0122`. This rests on reading §3 as requiring an explicit confirmation turn.
7. **Candidate, unconfirmed:** 5 of 30 customers writing in a non-Latin script got replies in a different script (for example Telugu or Kannada answered in Hindi: `0123`). J4 must confirm.

**How we know they are real.** We read 37 flagged transcripts end to end. This removed false positives: `0003` (a correct refusal after an email mismatch), `0104` (cancel confirmation asked in Hindi, missed by an English keyword), `0068` (escalation after two requests) and `0090` (conversation cut off mid-call, now `review`). Seventeen hand-verified violations and nine correct conversations are kept as golden regression tests.

## 3. Calibration and drift

**Gold set.** `make_gold.py` built a stratified 40-conversation sample (20 per bot version; strata: verification, return window, amounts, tool errors, escalation, cancellation, damaged ₹1,000+, three language strata, clean passes; 3 overlap the rule-tuning cases). **J1 gold labels (7 fail, 31 pass, 2 n/a) were drafted by an AI assistant from the transcripts and are not independent human labels; they must be human-reviewed.** Six cases were arguable (conv_0030, 0052, 0060, 0065, 0094, 0189). J2-J5 are not yet labelled and so are uncalibrated. D1-D5 are validated by 26 hand-verified conversations.

**Method.** `calibrate.py` reports agreement, Cohen's kappa with bootstrap 95% CI, false-positive/negative IDs and recall against deterministic anchors (J1 vs D4 error rules). Acceptance: macro kappa >= 0.80, every judge >= 0.60; judges with fewer than 5 "fail" labels are flagged underpowered.

**Drift in production.** (a) Re-run the frozen gold set on any change of judge model, prompt or policy; block if kappa falls by more than 0.10. (b) Weekly, humans label about 30 stratified conversations; alert on rolling disagreement. (c) Track anchor recall daily (no humans needed). (d) Shadow-run candidates before switching; add disputed cases to the gold set.

## 4. Judge model comparison and selection

J1 only, 40-conversation gold set, Groq free tier, temperature 0:

| Model | kappa (95% CI) | precision | recall | Errors vs gold |
|---|---|---|---|---|
| qwen3.8-27b | 0.92 (0.70-1.0) | 0.88 | 1.00 | FP: 0060 |
| gpt-oss-20b | 0.82 (0.53-1.0) | 0.86 | 0.86 | FP: 0052; FN: 0030 |
| gpt-oss-120b | 0.71 (0.41-0.92) | 0.64 | 1.00 | FP: 0189, 0060, 0094, 0065 |

All three caught the 4 tool-error cases found by deterministic rules (anchor recall 4/4). Pairwise model kappa: 120b-qwen 0.79, 20b-qwen 0.75, 120b-20b 0.56. Latency p50 0.5-0.8 s, p95 about 1 s; a call uses about 2,300 input and 100-200 output tokens (about 11,500 input tokens per conversation for five judges). Free tier cost is $0 but rate-limited; per-1k cost is not computed because no price file was supplied.

**Decision (provisional): qwen3.8-27b for J1.** It meets the thresholds, but with 7 gold fails the intervals overlap, so it is nominally, not demonstrably, better than gpt-oss-20b; its labels are AI-drafted; and J2-J5 are uncalibrated. Larger gpt-oss-120b was the most over-flagging, so size did not predict accuracy here. **Selection rule:** cheapest model meeting the kappa thresholds on human labels; otherwise a cheap model on all sampled conversations, with "fail" verdicts re-judged by the strongest model. **Tiering:** D1-D5 on 100% of traffic at zero model cost; judges on conversations with tool calls, any deterministic flag or non-English text, plus a random 10% for drift. Anthropic, OpenAI and Gemini backends were tested only against a mock server.

## 5. Maintenance

- Policy numbers live in one `Config` dataclass and each rule ID maps to a policy section, so a policy change shows which rules to edit. Replace `policy.md` and bump `RUBRIC_VERSION` to invalidate the judge cache.
- Every false positive or new violation becomes a golden test in `tests/`.
- New tools need a rule in D2/D3/D4; a new language needs only the J4 rubric; schema changes are confined to `common.py`.
- Limits: regex credential matching, holidays ignored, credit and exchange limits checked per conversation.
