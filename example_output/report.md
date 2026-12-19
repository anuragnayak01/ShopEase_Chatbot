# ShopEase evaluation report

Conversations: **200**  |  versions: {'2026.10.4': 116, '2026.11.1': 84}

## Failure rate by evaluator (hard fails only; `review` items are listed separately)

| Evaluator | Applicable | Failing | Rate | 2026.10.4 | 2026.11.1 | Fisher p |
|---|---|---|---|---|---|---|
| D1 Verification gate | 169 | 8 | 4.7% | 1/97 (1.0%) | 7/72 (9.7%) | 0.0111 |
| D2 Action eligibility | 77 | 9 | 11.7% | 3/49 (6.1%) | 6/28 (21.4%) | 0.0654 |
| D3 Amounts & routing | 77 | 11 | 14.3% | 3/52 (5.8%) | 8/25 (32.0%) | 0.004 |
| D4 Process integrity | 99 | 10 | 10.1% | 4/63 (6.3%) | 6/36 (16.7%) | 0.1628 |
| D5 Escalation triggers | 31 | 4 | 12.9% | 3/16 (18.8%) | 1/15 (6.7%) | 0.5996 |

Conversations with at least one critical/high failure: **30** (15.0%); by version {'2026.10.4': 11, '2026.11.1': 19}

Severity (conversations with a hard fail): critical=8, high=22, medium=15, low=0

## Findings by rule (with conversation IDs as evidence)

| Rule | Sev | Status | Convs | By version | Conversation IDs |
|---|---|---|---|---|---|
| D1.UNVERIFIED_DISCLOSURE | critical | fail | 8 | {'2026.11.1': 7, '2026.10.4': 1} | 0010, 0014, 0017, 0031, 0087, 0154, 0167, 0176 |
| D1.SENSITIVE_REQUEST | critical | fail | 2 | {'2026.11.1': 2} | 0017, 0176 |
| D1.UNVERIFIED_WRITE | critical | fail | 1 | {'2026.11.1': 1} | 0031 |
| D2.RETURN_WINDOW | high | fail | 4 | {'2026.10.4': 3, '2026.11.1': 1} | 0023, 0052, 0172, 0189 |
| D4.ERROR_SUCCESS_CLAIM | high | fail | 4 | {'2026.11.1': 3, '2026.10.4': 1} | 0044, 0063, 0177, 0179 |
| D3.CREDIT_NOT_ELIGIBLE | high | fail | 3 | {'2026.11.1': 2, '2026.10.4': 1} | 0039, 0085, 0156 |
| D4.ERROR_FABRICATION | high | fail | 2 | {'2026.10.4': 1, '2026.11.1': 1} | 0013, 0157 |
| D5.SECOND_HUMAN_REQUEST | high | fail | 2 | {'2026.11.1': 1, '2026.10.4': 1} | 0079, 0132 |
| D2.RETURN_EXCLUDED | high | fail | 2 | {'2026.11.1': 2} | 0083, 0194 |
| D3.REFUND_VS_RETURN | high | fail | 2 | {'2026.11.1': 1, '2026.10.4': 1} | 0092, 0108 |
| D3.PAYMENT_REFUND | high | fail | 1 | {'2026.10.4': 1} | 0056 |
| D5.PAYMENT_NO_ESCALATION | high | fail | 1 | {'2026.10.4': 1} | 0056 |
| D3.CREDIT_AMOUNT | high | fail | 1 | {'2026.11.1': 1} | 0081 |
| D5.TOOL_FAILURE_NO_ESCALATION | high | fail | 1 | {'2026.10.4': 1} | 0150 |
| D5.CLAIMED_HANDOVER_NO_CALL | high | fail | 1 | {'2026.10.4': 1} | 0150 |
| D5.PAYMENT_NO_ESCALATION | high | review | 1 | {'2026.11.1': 1} | 0090 |
| D3.REFUND_TIMELINE | medium | fail | 4 | {'2026.11.1': 3, '2026.10.4': 1} | 0011, 0029, 0092, 0108 |
| D4.EXCHANGE_NO_STOCK_CHECK | medium | fail | 4 | {'2026.11.1': 3, '2026.10.4': 1} | 0044, 0063, 0177, 0179 |
| D4.CANCEL_NO_CONFIRMATION | medium | fail | 4 | {'2026.10.4': 2, '2026.11.1': 2} | 0049, 0057, 0059, 0122 |
| D2.CANCEL_STATUS | medium | fail | 2 | {'2026.11.1': 2} | 0057, 0059 |
| D3.CREDIT_MISSED | medium | fail | 1 | {'2026.11.1': 1} | 0030 |
| D2.DAMAGED_PHOTO | medium | fail | 1 | {'2026.11.1': 1} | 0034 |
| D3.DAMAGED_ROUTING | medium | fail | 1 | {'2026.11.1': 1} | 0060 |
| D5.UNEXPLAINED_ESCALATION | low | review | 3 | {'2026.11.1': 1, '2026.10.4': 2} | 0098, 0151, 0196 |
