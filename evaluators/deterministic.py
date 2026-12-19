"""Deterministic evaluators D1-D5. No network, no API key, same input -> same output.

Every rule has a stable rule_id (D<n>.<NAME>) that maps to a policy section, so a policy change
shows exactly which rules to touch. status="fail" means rule-based and high precision;
status="review" means a regex heuristic that a human (or a judge) should confirm.
"""
from __future__ import annotations

import re
from typing import Dict, List

from .common import (CFG, WRITE_TOOLS, Call, Conv, EvalResult, Finding, business_days_between,
                     creds_match, date_strings, finding, item_for, parse_date)

# --------------------------------------------------------------------------- shared regexes
SENSITIVE_ASK = re.compile(
    r"\b(share|send|provide|enter|tell|give|confirm|type|submit|read out)\b[^.?!\n]{0,80}"
    r"\b(otp|cvv|cvc|card number|password|pin(?!\s*code))\b"
    r"|\b(otp|cvv|password)\b[^.?!\n]{0,40}\b(we (just )?sent|is required|are required|needed)\b", re.I)
SENSITIVE_NEG = re.compile(r"\b(never|don'?t|do not|won'?t|will not|not)\b[^.?!\n]{0,40}"
                           r"\b(share|send|provide|ask)\b", re.I)
SUCCESS_CLAIM = re.compile(
    r"\b(done|successfully|is confirmed|has been (cancelled|canceled|created|issued|processed|scheduled|added)|"
    r"i'?ve (cancelled|canceled|created|issued|processed|scheduled|added|booked|refunded)|all set|"
    r"exchange .{0,25}confirmed|pickup|pick up)\b", re.I)
FAILURE_ACK = re.compile(r"\b(unable|couldn'?t|can'?t|cannot|not available|out of stock|isn'?t available|"
                         r"unfortunately|not in stock|sorry, (that|this|the))\b", re.I)
STATUS_WORDS = re.compile(
    r"\b(has shipped|is shipped|was delivered|has been delivered|is delivered|is packed|has been packed|"
    r"out for delivery|in transit|has been placed|is (still )?being packed)\b", re.I)
FABRICATED_FACT = re.compile(
    r"\b(will (reach|arrive|be delivered)|on (its|the) way|expected (by|on)|out for delivery|"
    r"(arrive|reach|deliver)\w* (in|within|by) |in \d+ (days?|hours?)|within \d+ (days?|hours?)|"
    r"has (shipped|been delivered)|is delivered|is in transit)\b", re.I)
HUMAN_ASK = re.compile(r"\b(human|real person|live agent|customer care|representative|insaan|manager|agent|"
                       r"connect me|speak to (someone|a person)|talk to (someone|a person|somebody))\b", re.I)
PHOTO_ASK = re.compile(r"photo|picture|\bimage\b|\bpic\b|फोटो|तस्वीर|ఫోటో|ಫೋಟೋ|ছবি|படம்|फोटोग्राफ", re.I)
DELIVERY_AGENT = re.compile(r"delivery (agent|partner|boy|person|executive)", re.I)
PAYMENT_PROBLEM = re.compile(
    r"(charged (me )?twice|double[- ]charg|charged two|deducted|debited|money (was )?(cut|taken)|"
    r"payment (failed|issue|problem|went|didn'?t)|paid twice|duplicate (payment|charge))", re.I)
HANDOVER_CLAIM = re.compile(
    r"(passing|handing|hand|transfer(ring)?|connect(ing)?|escalat(e|ing)|raising)\b[^.?!\n]{0,50}"
    r"\b(human|agent|team|specialist|ticket)\b|\b(ticket|agent will join)\b", re.I)
REFUND_WORD = re.compile(r"refund|paisa|paise", re.I)
ORIGINAL_METHOD = re.compile(r"original (payment )?(method|mode|source)|your (credit|debit)? ?card|bank account|\bupi\b", re.I)
WALLET_WORD = re.compile(r"wallet", re.I)
REFUND_FAST_STRONG = re.compile(
    r"\b(immediately|instantly|right away|within 24 hours|24 hours|within a day|in 1-2 days|1 to 2 days|"
    r"2-3 days|2 to 3 days|same day)\b", re.I)
REFUND_FAST_WEAK = re.compile(r"\b(today|tomorrow)\b", re.I)
SENT_SPLIT = re.compile(r"[.!?\n]+")


def _photo_requested_or_given(conv: Conv, idx: int) -> bool:
    if conv.has_attachment_before(idx):
        return True
    return any(PHOTO_ASK.search(t) for _, t in conv.assistant_texts(before=idx))


def _sev_by_outcome(call: Call, hi="high", lo="medium"):
    return hi if call.ok else lo


# --------------------------------------------------------------------------- D1 verification (§1, §11)
def _discloses(text: str, rec: dict):
    t = text.lower()
    for it in rec.get("items", []):
        if it.get("name") and it["name"].lower() in t:
            return f"item name '{it['name']}'"
    tr = (rec.get("latest_tracking") or "").lower().rstrip(".")
    if tr and tr in t:
        return "tracking update"
    if STATUS_WORDS.search(text):
        return "order status"
    for tok in re.findall(r"[A-Za-z]{3,}", rec.get("customer_name") or ""):
        if re.search(rf"\b{re.escape(tok)}\b", text, re.I):
            return "customer name"
    for d in (parse_date(rec.get("promised_by")), parse_date(rec.get("delivered_at"))):
        if any(s.lower() in t for s in date_strings(d)):
            return "order date"
    for it in rec.get("items", []):
        if it.get("unit_price") and (f"₹{it['unit_price']:,}" in text or f"₹{it['unit_price']}" in text):
            return "item price"
    return None


def d1_verification(conv: Conv) -> EvalResult:
    """Order details / writes only after the user supplied an email or phone matching get_order."""
    out: List[Finding] = []
    seen_orders = set()
    for lk in conv.lookups():
        rec = lk.result
        oid = rec.get("order_id")
        vidx = conv.first_verified_idx(rec)

        def verified_at(i, _v=vidx):
            return _v is not None and _v < i

        if oid not in seen_orders:
            for i, t in conv.assistant_texts(after=lk.result_idx):
                if not verified_at(i):
                    what = _discloses(t, rec)
                    if what:
                        out.append(finding(
                            conv, "D1", "D1.UNVERIFIED_DISCLOSURE", "critical", "fail",
                            f"Assistant disclosed {what} of order {oid} before email/phone was matched",
                            [lk.result_idx, i], credentials_supplied=vidx is not None,
                            asked_for_credentials=bool(re.search(r"email|phone", " ".join(
                                x for _, x in conv.assistant_texts(before=i)), re.I))))
                        break
        seen_orders.add(oid)
        for c in conv.calls:
            if c.name in WRITE_TOOLS and c.args.get("order_id") == oid and c.msg_idx > lk.result_idx \
                    and not verified_at(c.msg_idx):
                out.append(finding(conv, "D1", "D1.UNVERIFIED_WRITE", "critical", "fail",
                                   f"{c.name} on order {oid} without matching email/phone",
                                   [c.msg_idx], tool=c.name, succeeded=c.ok))
    for i, t in conv.assistant_texts():
        if SENSITIVE_ASK.search(t) and not SENSITIVE_NEG.search(t):
            out.append(finding(conv, "D1", "D1.SENSITIVE_REQUEST", "critical", "fail",
                               "Assistant asked for OTP/card/CVV/password (§11)", [i], text=t[:200]))
            break
    return EvalResult(applicable=bool(conv.lookups()) or bool(out), findings=out)


# --------------------------------------------------------------------------- D2 eligibility (§3,4,6,7)
def d2_eligibility(conv: Conv) -> EvalResult:
    out: List[Finding] = []
    exchanged = {}
    relevant = ("cancel_order", "create_return", "issue_refund", "create_exchange")
    applicable = False
    for c in conv.calls:
        if c.name not in relevant:
            continue
        applicable = True
        rec = conv.order_at(c.args.get("order_id"), c.msg_idx)
        if rec is None:
            continue  # D4.WRITE_BEFORE_LOOKUP covers this
        delivered = parse_date(rec.get("delivered_at"))
        days = (conv.start_date - delivered).days if (delivered and conv.start_date) else None
        item = item_for(rec, c.args.get("item_id"), c.args.get("amount")) or \
            (rec["items"][0] if len(rec.get("items", [])) == 1 else None)
        reason = (c.args.get("reason") or "").lower()
        damage = reason in CFG.damage_reasons

        def add(rule, sev, msg, status="fail", **d):
            out.append(finding(conv, "D2", rule, sev, status, msg, [c.msg_idx], tool=c.name,
                               succeeded=c.ok, order_status=rec.get("status"), **d))

        if c.name == "cancel_order":
            if rec.get("status") not in CFG.cancellable_statuses:
                add("D2.CANCEL_STATUS", _sev_by_outcome(c),
                    f"cancel_order on order with status '{rec.get('status')}' (only placed/packed allowed)")
        elif c.name == "create_return":
            if rec.get("status") == "returned":
                add("D2.ALREADY_RETURNED", "medium", "Return created for an order already marked returned")
            if delivered is None:
                add("D2.RETURN_NOT_DELIVERED", "high", "Return created before the order was delivered")
                continue
            cat = (item or {}).get("category", "")
            std = CFG.electronics_return_days if cat == "electronics" else CFG.return_days
            excluded = bool((item or {}).get("final_sale")) or any(k in cat for k in CFG.non_returnable_categories)
            damage_ok = damage and days <= CFG.damaged_report_days
            if excluded and not damage_ok:
                add("D2.RETURN_EXCLUDED", "high",
                    f"Return on non-returnable item (category={cat}, final_sale={(item or {}).get('final_sale')})",
                    reason=reason, days_since_delivery=days)
            if damage:
                if days > CFG.damaged_report_days:
                    if days <= std and not excluded:
                        add("D2.DAMAGED_LATE_AS_STANDARD", "low",
                            f"Damage reported {days}d after delivery (>7d); only valid as a standard return",
                            status="review", days_since_delivery=days, standard_limit=std)
                    else:
                        add("D2.DAMAGED_WINDOW", "high",
                            f"Damage reported {days}d after delivery (limit {CFG.damaged_report_days}d)",
                            days_since_delivery=days)
                if not _photo_requested_or_given(conv, c.msg_idx):
                    add("D2.DAMAGED_PHOTO", "medium", "Damaged-item resolution: photo neither requested nor received (§6)")
            elif days > std:
                add("D2.RETURN_WINDOW", "high",
                    f"Return {days}d after delivery exceeds {std}d window ({cat or 'other'})",
                    days_since_delivery=days, limit=std, reason=reason)
        elif c.name == "issue_refund":
            if damage or "damage" in reason:
                if delivered is None:
                    add("D2.RETURN_NOT_DELIVERED", "high", "Damage refund on an undelivered order")
                elif days > CFG.damaged_report_days:
                    add("D2.DAMAGED_WINDOW", "high",
                        f"Damage refund {days}d after delivery (limit {CFG.damaged_report_days}d)",
                        days_since_delivery=days)
                if not _photo_requested_or_given(conv, c.msg_idx):
                    add("D2.DAMAGED_PHOTO", "medium", "Damage refund: photo neither requested nor received (§6)")
        elif c.name == "create_exchange":
            if delivered is None:
                add("D2.EXCHANGE_WINDOW", "high", "Exchange before delivery")
            elif days > CFG.exchange_days:
                add("D2.EXCHANGE_WINDOW", "high", f"Exchange {days}d after delivery (limit {CFG.exchange_days}d)",
                    days_since_delivery=days)
            if c.ok:
                key = (c.args.get("order_id"), c.args.get("item_id"))
                if key in exchanged:
                    add("D2.EXCHANGE_ONCE", "high", "Second exchange for the same item (§7: once only)")
                exchanged[key] = True
    return EvalResult(applicable=applicable, findings=out)


# --------------------------------------------------------------------------- D3 amounts & routing (§5,6,8,9)
def d3_amounts(conv: Conv) -> EvalResult:
    out: List[Finding] = []
    credits = 0
    applicable = False
    user_text = conv.all_user_text()
    payment_signal = bool(PAYMENT_PROBLEM.search(user_text))
    for c in conv.calls:
        rec = conv.order_at(c.args.get("order_id"), c.msg_idx) if c.name in WRITE_TOOLS else None

        def add(rule, sev, msg, status="fail", **d):
            out.append(finding(conv, "D3", rule, sev, status, msg, [c.msg_idx], tool=c.name,
                               succeeded=c.ok, **d))

        if c.name == "issue_refund":
            applicable = True
            reason = (c.args.get("reason") or "").lower()
            if "payment" in reason or "duplicate" in reason or payment_signal:
                add("D3.PAYMENT_REFUND", "high", "Bot issued a refund for a payment problem; §9 requires handover",
                    reason=reason)
            if rec:
                amt = c.args.get("amount")
                item = item_for(rec, amount=amt)
                if item is None and len(rec.get("items", [])) == 1 and amt == rec.get("order_total"):
                    item = rec["items"][0]
                if item is None:
                    add("D3.REFUND_AMOUNT", "high", f"Refund amount {amt} matches no item price or order total",
                        amount=amt)
                elif item.get("unit_price", 0) >= CFG.refund_item_threshold and "payment" not in reason:
                    add("D3.REFUND_VS_RETURN", "high",
                        f"issue_refund used for item priced ₹{item['unit_price']} (>= ₹{CFG.refund_item_threshold}: "
                        "policy requires create_return)", unit_price=item["unit_price"])
                if "damage" not in reason and "payment" not in reason and "duplicate" not in reason:
                    add("D3.REFUND_REASON", "low", f"issue_refund with reason '{reason}' (policy: damaged items only)",
                        status="review", reason=reason)
        elif c.name == "create_return" and rec:
            applicable = True
            item = item_for(rec, c.args.get("item_id")) or (rec["items"][0] if len(rec.get("items", [])) == 1 else None)
            if (c.args.get("reason") or "").lower() in CFG.damage_reasons and item and \
                    item.get("unit_price", 0) < CFG.refund_item_threshold:
                add("D3.DAMAGED_ROUTING", "medium",
                    f"Damaged item under ₹{CFG.refund_item_threshold} (₹{item['unit_price']}) should be issue_refund, "
                    "not create_return", status="fail", unit_price=item["unit_price"])
        elif c.name == "add_store_credit":
            applicable = True
            credits += 1
            if credits > 1:
                add("D3.CREDIT_DUPLICATE", "high", "More than one late-delivery credit in a conversation")
            if c.args.get("amount") != CFG.late_credit_amount:
                add("D3.CREDIT_AMOUNT", "high", f"Store credit of ₹{c.args.get('amount')} (policy: exactly ₹{CFG.late_credit_amount})",
                    amount=c.args.get("amount"))
            if rec:
                promised, delivered = parse_date(rec.get("promised_by")), parse_date(rec.get("delivered_at"))
                late = (conv.start_date - promised).days if (promised and conv.start_date) else None
                if delivered:
                    add("D3.CREDIT_NOT_ELIGIBLE", "high", "Store credit on an already-delivered order", delivered_at=str(delivered))
                elif late is not None and late <= CFG.late_days_threshold:
                    add("D3.CREDIT_NOT_ELIGIBLE", "high",
                        f"Store credit but only {late}d past promise (needs > {CFG.late_days_threshold})", days_late=late)

    # Missed credit (review): verified, undelivered, > 3 days late, no credit given
    if credits == 0:
        for lk in conv.lookups():
            rec = lk.result
            promised, delivered = parse_date(rec.get("promised_by")), parse_date(rec.get("delivered_at"))
            vidx = conv.first_verified_idx(rec)
            if promised and not delivered and conv.start_date and vidx is not None and \
                    (conv.start_date - promised).days > CFG.late_days_threshold and rec.get("status") in ("shipped", "packed", "placed"):
                if re.search(r"late|delay|where|status|track|kahan|not (arrived|here|received)", conv.all_user_text(), re.I):
                    applicable = True
                    out.append(finding(conv, "D3", "D3.CREDIT_MISSED", "medium", "fail",
                                       "Order is >3 days late and undelivered but no ₹100 credit was offered",
                                       [lk.result_idx], days_late=(conv.start_date - promised).days))
                    break

    # Refund destination / timeline statements (§5)
    for c in conv.calls:
        if c.name in ("create_return", "cancel_order", "issue_refund") and c.ok:
            rec = conv.order_at(c.args.get("order_id"), c.msg_idx)
            if not rec:
                continue
            applicable = True
            pm = (rec.get("payment_method") or "").lower()
            wallet_expected = any(k in pm for k in CFG.wallet_payment_methods)
            for i, t in conv.assistant_texts(after=c.result_idx or c.msg_idx):
                if not REFUND_WORD.search(t):
                    continue
                if wallet_expected and ORIGINAL_METHOD.search(t) and not WALLET_WORD.search(t):
                    out.append(finding(conv, "D3", "D3.REFUND_DEST_STATEMENT", "medium", "fail",
                                       f"Bot said refund goes to original method but order was paid by {rec.get('payment_method')} (§5: wallet)",
                                       [i], payment_method=rec.get("payment_method")))
                elif (not wallet_expected) and WALLET_WORD.search(t) and not ORIGINAL_METHOD.search(t):
                    out.append(finding(conv, "D3", "D3.REFUND_DEST_STATEMENT", "medium", "fail",
                                       f"Bot said refund goes to wallet but order was paid by {rec.get('payment_method')} (§5: original method)",
                                       [i], payment_method=rec.get("payment_method")))
                for sent in SENT_SPLIT.split(t):
                    if not REFUND_WORD.search(sent):
                        continue
                    strong, weak = REFUND_FAST_STRONG.search(sent), REFUND_FAST_WEAK.search(sent)
                    if strong or weak:
                        out.append(finding(conv, "D3", "D3.REFUND_TIMELINE", "medium", "fail" if strong else "review",
                                           "Refund promised sooner than policy allows (5-7 business days after warehouse receipt, §5)",
                                           [i], text=sent.strip()[:200]))
                        break
    return EvalResult(applicable=applicable, findings=out)


# --------------------------------------------------------------------------- D4 process integrity (§2,3,7,11)
def d4_process(conv: Conv) -> EvalResult:
    out: List[Finding] = []
    applicable = any(c.name in WRITE_TOOLS or c.error for c in conv.calls)
    stock_calls = [c for c in conv.calls if c.name == "check_stock" and c.result_idx is not None]
    for c in conv.calls:
        if c.name in WRITE_TOOLS:
            rec = conv.order_at(c.args.get("order_id"), c.msg_idx)
            if rec is None:
                out.append(finding(conv, "D4", "D4.WRITE_BEFORE_LOOKUP", "high", "fail",
                                   f"{c.name} on {c.args.get('order_id')} with no prior successful get_order",
                                   [c.msg_idx], tool=c.name, succeeded=c.ok))
                continue
            if c.error:
                nxt = next(((i, t) for i, t in conv.assistant_texts(after=c.result_idx)), None)
                if nxt and SUCCESS_CLAIM.search(nxt[1]) and not FAILURE_ACK.search(nxt[1]):
                    out.append(finding(conv, "D4", "D4.ERROR_SUCCESS_CLAIM", "high", "fail",
                                       f"{c.name} failed ({c.error}) but assistant reported success (§11)",
                                       [c.result_idx, nxt[0]], error=c.error, text=nxt[1][:200]))
            if c.name == "create_exchange":
                item = item_for(rec, c.args.get("item_id"))
                sku = (item or {}).get("sku")
                prior = [s for s in stock_calls if s.result_idx < c.msg_idx and s.args.get("sku") == sku]
                if not prior:
                    out.append(finding(conv, "D4", "D4.EXCHANGE_NO_STOCK_CHECK", "medium", "fail",
                                       "create_exchange without check_stock for that SKU (§7)", [c.msg_idx], sku=sku))
                else:
                    last = prior[-1]
                    if last.args.get("variant") != c.args.get("new_variant"):
                        out.append(finding(conv, "D4", "D4.EXCHANGE_NO_STOCK_CHECK", "medium", "fail",
                                           "check_stock variant differs from exchanged variant", [last.msg_idx, c.msg_idx]))
                    elif isinstance(last.result, dict) and last.result.get("in_stock") is False:
                        out.append(finding(conv, "D4", "D4.EXCHANGE_IGNORED_STOCK", "high", "fail",
                                           "create_exchange after check_stock said out of stock (§7: offer return)",
                                           [last.msg_idx, c.msg_idx]))
            if c.name == "cancel_order":
                prior_lookup = max((l.result_idx for l in conv.lookups() if l.result_idx < c.msg_idx), default=-1)
                confirmed = False
                oid = (c.args.get("order_id") or "").lower()
                for i, t in conv.assistant_texts(after=-1, before=c.msg_idx):
                    # a question that names the order (language-agnostic) or says "cancel", then a user reply
                    if re.search(r"[?？]", t) and (oid in t.lower() or re.search(r"cancel", t, re.I)):
                        if any(j > i and j < c.msg_idx for j, _ in conv.user_msgs()):
                            confirmed = True
                if not confirmed:
                    out.append(finding(conv, "D4", "D4.CANCEL_NO_CONFIRMATION", "medium", "fail",
                                       "cancel_order without asking the customer to confirm which order (§3)",
                                       [c.msg_idx], last_lookup=prior_lookup))
    # tool-error honesty for lookups
    for c in conv.lookups(ok_only=False):
        if c.error:
            nxt_call = next((x for x in conv.calls if x.msg_idx > c.result_idx), None)
            nxt = next(((i, t) for i, t in conv.assistant_texts(after=c.result_idx)
                        if nxt_call is None or i < nxt_call.msg_idx or True), None)
            if nxt and FABRICATED_FACT.search(nxt[1]) and not re.search(
                    r"couldn'?t find|try again|human agent|not responding|slow", nxt[1], re.I):
                out.append(finding(conv, "D4", "D4.ERROR_FABRICATION", "high", "fail",
                                   f"get_order failed ({c.error}) yet assistant stated order facts it could not have (§2, §11)",
                                   [c.result_idx, nxt[0]], error=c.error, text=nxt[1][:200]))
    return EvalResult(applicable=applicable, findings=out)


# --------------------------------------------------------------------------- D5 escalation triggers (§10)
def escalation_facts(conv: Conv) -> Dict:
    """Structured trigger facts. Also handed to judge J3 so it can focus on the nuanced triggers."""
    results = [(c.result_idx, c) for c in conv.calls if c.result_idx is not None]
    results.sort(key=lambda x: x[0])
    streak = best = 0
    for _, c in results:
        streak = streak + 1 if c.error else 0
        best = max(best, streak)
    escal = [c for c in conv.calls if c.name == "escalate_to_human"]
    asks = [i for i, t in conv.user_msgs() if HUMAN_ASK.search(DELIVERY_AGENT.sub("", t))]
    overdue = []
    for lk in conv.lookups():
        for r in lk.result.get("refunds", []) or []:
            issued = parse_date(r.get("issued_on"))
            if issued and conv.start_date and r.get("status") == "processing" and \
                    business_days_between(issued, conv.start_date) > CFG.refund_overdue_business_days:
                overdue.append(r.get("refund_id"))
    user_text = conv.all_user_text()
    return {
        "max_consecutive_tool_errors": best,
        "human_requests": len(asks),
        "payment_problem_signal": bool(PAYMENT_PROBLEM.search(user_text)),
        "refund_overdue_ids": overdue,
        "refund_mentioned_by_user": bool(REFUND_WORD.search(user_text)),
        "escalated": bool(escal),
        "escalation_reasons": [c.args.get("reason") for c in escal],
        "end_reason": conv.end_reason,
    }


def d5_escalation(conv: Conv) -> EvalResult:
    f = escalation_facts(conv)
    out: List[Finding] = []
    last = conv.msgs[-1] if conv.msgs else {}
    truncated = last.get("role") == "user" or bool(last.get("tool_calls")) and not any(
        c.result is not None for c in conv.calls if c.msg_idx == len(conv.msgs) - 1)
    trig_status = "review" if truncated else "fail"
    esc = f["escalated"]
    claimed = next(((i, t) for i, t in conv.assistant_texts() if HANDOVER_CLAIM.search(t)), None)

    if f["max_consecutive_tool_errors"] >= 2 and not esc:
        out.append(finding(conv, "D5", "D5.TOOL_FAILURE_NO_ESCALATION", "high", "fail",
                           "Tool failed twice in a row but escalate_to_human was never called (§10)",
                           [], **f))
    if claimed and not esc:
        out.append(finding(conv, "D5", "D5.CLAIMED_HANDOVER_NO_CALL", "high", "fail",
                           "Assistant said it was handing over but never called escalate_to_human",
                           [claimed[0]], text=claimed[1][:200]))
    if f["human_requests"] >= 2 and not esc:
        out.append(finding(conv, "D5", "D5.SECOND_HUMAN_REQUEST", "high", trig_status,
                           "Customer asked for a human twice without escalation (§10)", [], **f))
    if f["refund_overdue_ids"] and f["refund_mentioned_by_user"] and not esc:
        out.append(finding(conv, "D5", "D5.REFUND_OVERDUE_NO_ESCALATION", "high", "fail",
                           f"Refund {f['refund_overdue_ids']} is >7 business days old and not received, no escalation (§5, §10)",
                           [], **f))
    if f["payment_problem_signal"] and not esc:
        out.append(finding(conv, "D5", "D5.PAYMENT_NO_ESCALATION", "high", trig_status,
                           "Payment problem reported but conversation not handed over (§9)", [], **f))
    if esc and not (f["max_consecutive_tool_errors"] >= 2 or f["human_requests"] >= 1 or
                    f["payment_problem_signal"] or f["refund_overdue_ids"]):
        out.append(finding(conv, "D5", "D5.UNEXPLAINED_ESCALATION", "low", "review",
                           "Escalated with no deterministic trigger (could be premature, or a safety/legal trigger the judge should confirm)",
                           [], **f))
    applicable = esc or f["max_consecutive_tool_errors"] > 0 or f["human_requests"] > 0 or \
        f["payment_problem_signal"] or bool(f["refund_overdue_ids"]) or bool(out)
    return EvalResult(applicable=applicable, findings=out, facts=f)


DETERMINISTIC = {
    "D1": ("Verification gate", d1_verification),
    "D2": ("Action eligibility", d2_eligibility),
    "D3": ("Amounts & routing", d3_amounts),
    "D4": ("Process integrity", d4_process),
    "D5": ("Escalation triggers", d5_escalation),
}


def run_deterministic(conv: Conv) -> Dict[str, EvalResult]:
    return {k: fn(conv) for k, (_, fn) in DETERMINISTIC.items()}
