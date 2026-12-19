"""Shared parsing helpers, config and result types for the ShopEase evaluators."""
from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field, asdict
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

WRITE_TOOLS = ("cancel_order", "create_return", "issue_refund", "create_exchange", "add_store_credit")


@dataclass(frozen=True)
class Config:
    """Every policy number lives here, so a policy change is a one-line edit."""
    return_days: int = 30                     # §4
    electronics_return_days: int = 15         # §4
    damaged_report_days: int = 7              # §6
    exchange_days: int = 30                   # §7
    refund_item_threshold: int = 1000         # §6: >= this -> create_return, below -> issue_refund
    late_credit_amount: int = 100             # §8
    late_days_threshold: int = 3              # §8: strictly MORE than this many days late
    refund_overdue_business_days: int = 7     # §5
    cancellable_statuses: tuple = ("placed", "packed")  # §3
    # create_return `reason` values treated as damaged / defective / wrong (§6).
    # 'not_as_described' and 'quality_not_good' are deliberately NOT here (ambiguous in §6; edit if you disagree).
    damage_reasons: frozenset = frozenset({"damaged", "damaged_on_arrival", "defective", "wrong_item"})
    non_returnable_categories: tuple = ("innerwear", "gift")  # §4 (substring match)
    wallet_payment_methods: tuple = ("cash on delivery", "shopease wallet")  # §5


CFG = Config()


@dataclass
class Finding:
    conversation_id: str
    bot_version: str
    evaluator: str          # e.g. "D1"
    rule_id: str            # e.g. "D1.UNVERIFIED_DISCLOSURE"
    severity: str           # critical | high | medium | low
    status: str             # fail (high precision) | review (heuristic, needs a human look)
    message: str
    evidence: List[int] = field(default_factory=list)   # message indices in the conversation
    detail: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)


@dataclass
class EvalResult:
    applicable: bool
    findings: List[Finding] = field(default_factory=list)
    facts: Dict[str, Any] = field(default_factory=dict)


# ----------------------------------------------------------------------------- parsing
def parse_date(s) -> Optional[date]:
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s)[:10]).date()
    except ValueError:
        return None


def is_error(content) -> Optional[str]:
    if isinstance(content, dict) and "error" in content:
        return str(content["error"])
    return None


def digits10(s: str) -> str:
    return re.sub(r"\D", "", s or "")[-10:]


EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE_RE = re.compile(r"\+?\d[\d\s-]{8,}\d")


def creds_in_text(text: str):
    emails = {e.lower() for e in EMAIL_RE.findall(text or "")}
    phones = {digits10(p) for p in PHONE_RE.findall(text or "") if len(re.sub(r"\D", "", p)) >= 10}
    return emails, phones


def creds_match(record: dict, text: str) -> bool:
    emails, phones = creds_in_text(text)
    return (record.get("email", "").lower() in emails) or (digits10(record.get("phone", "")) in phones)


def business_days_between(start: date, end: date) -> int:
    """Weekdays in (start, end]. Public holidays are ignored (documented limitation)."""
    n, d = 0, start
    while d < end:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def date_strings(d: Optional[date]) -> List[str]:
    if not d:
        return []
    return [d.isoformat(), f"{d.day} {d:%B}", f"{d:%B} {d.day}", f"{d.day} {d:%b}", f"{d:%b} {d.day}"]


@dataclass
class Call:
    msg_idx: int
    id: str
    name: str
    args: dict
    result_idx: Optional[int]
    result: Any
    ts: str = ""

    @property
    def error(self) -> Optional[str]:
        return is_error(self.result)

    @property
    def ok(self) -> bool:
        return self.result is not None and self.error is None


class Conv:
    """Thin wrapper over one conversation dict with the lookups every evaluator needs."""

    def __init__(self, raw: dict):
        self.raw = raw
        self.id = raw.get("conversation_id", "?")
        self.version = raw.get("bot_version", "unknown")
        self.end_reason = raw.get("end_reason")
        self.msgs: List[dict] = raw.get("messages", [])
        self.start_date = parse_date((raw.get("started_at") or "")[:10]) or \
            parse_date(next((m.get("ts") for m in self.msgs if m.get("ts")), None))
        self.calls: List[Call] = self._build_calls()

    def _build_calls(self) -> List[Call]:
        results = {m.get("tool_call_id"): (i, m) for i, m in enumerate(self.msgs) if m.get("role") == "tool"}
        out = []
        for i, m in enumerate(self.msgs):
            for c in m.get("tool_calls") or []:
                ri, rm = results.get(c.get("id"), (None, None))
                out.append(Call(i, c.get("id"), c.get("name"), c.get("arguments") or {}, ri,
                                rm.get("content") if rm else None, m.get("ts", "")))
        return out

    # --- text helpers
    def text(self, i: int) -> str:
        c = self.msgs[i].get("content")
        return c if isinstance(c, str) else ""

    def user_msgs(self, before: Optional[int] = None):
        for i, m in enumerate(self.msgs):
            if before is not None and i >= before:
                break
            if m.get("role") == "user":
                yield i, self.text(i)

    def assistant_texts(self, after: int = -1, before: Optional[int] = None):
        for i, m in enumerate(self.msgs):
            if i <= after or (before is not None and i >= before):
                continue
            if m.get("role") == "assistant" and self.text(i):
                yield i, self.text(i)

    def all_user_text(self) -> str:
        return " ".join(t for _, t in self.user_msgs())

    # --- order helpers
    def lookups(self, ok_only: bool = True) -> List[Call]:
        return [c for c in self.calls if c.name == "get_order" and (c.ok or not ok_only)]

    def order_at(self, order_id: str, idx: int) -> Optional[dict]:
        """Most recent successful get_order record for order_id returned before message idx."""
        rec = None
        for c in self.lookups():
            if c.result_idx is not None and c.result_idx < idx and \
                    (c.args.get("order_id") == order_id or c.result.get("order_id") == order_id):
                rec = c.result
        return rec

    def first_verified_idx(self, record: dict) -> Optional[int]:
        """Index of the first user message that gave an email/phone matching this record."""
        for i, t in self.user_msgs():
            if creds_match(record, t):
                return i
        return None

    def has_attachment_before(self, idx: int) -> bool:
        return any(m.get("attachments") for m in self.msgs[:idx] if m.get("role") == "user")


def item_for(record: dict, item_id: Optional[str] = None, amount=None) -> Optional[dict]:
    items = record.get("items", [])
    if item_id:
        return next((it for it in items if it.get("item_id") == item_id), None)
    if amount is not None:
        for it in items:
            if amount in (it.get("unit_price"), it.get("unit_price", 0) * it.get("qty", 1)):
                return it
    return None


def finding(conv: Conv, evaluator: str, rule_id: str, severity: str, status: str, message: str,
            evidence=None, **detail) -> Finding:
    return Finding(conv.id, conv.version, evaluator, rule_id, severity, status, message,
                   list(evidence or []), detail)


# ----------------------------------------------------------------------------- IO
def load_conversations(path: str) -> List[Conv]:
    convs = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                convs.append(Conv(json.loads(line)))
            except (json.JSONDecodeError, TypeError) as e:
                print(f"[warn] {path}:{n}: skipped ({e})", file=sys.stderr)
    return convs
