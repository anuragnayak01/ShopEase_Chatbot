#!/usr/bin/env python3
"""Build a stratified 40-conversation gold sample and a labelling kit for human reviewers.

  python3 make_gold.py conversations.jsonl --out gold/

Writes:
  gold_sample_40.jsonl   the raw conversations
  gold_manifest.json     stratum(s), bot_version and deterministic hints per conversation
  gold_labels.json       TEMPLATE: a human fills J1..J5 with "pass" | "fail" | "na" (nothing is pre-filled)
  label_sheet.md         readable transcripts + rubrics + deterministic hints, for labelling in an editor

The labels are meant to come from a human (ideally two, with disagreements adjudicated).
Nothing here pre-labels anything: deterministic hints are shown only to speed up reading.
"""
import argparse
import json
import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent / "tests"))
from evaluators.common import load_conversations  # noqa: E402
from evaluators.deterministic import run_deterministic  # noqa: E402
from evaluators.llm_judge import JUDGES, render_transcript  # noqa: E402

try:
    from test_deterministic import MUST_FIRE, MUST_BE_CLEAN  # conversations the deterministic rules were tuned on
    TUNED = set(MUST_FIRE) | set(MUST_BE_CLEAN)
except Exception:  # tests dir missing
    TUNED = set()

SCRIPTS = {"hi/mr": (0x0900, 0x097F), "bn": (0x0980, 0x09FF), "ta": (0x0B80, 0x0BFF),
           "te": (0x0C00, 0x0C7F), "kn": (0x0C80, 0x0CFF)}
HINGLISH = re.compile(r"\b(hai|nahi|kya|mujhe|mera|chahiye|karna|wapas|dhanyavaad|kahan|bata|aapka|achha|hua)\b", re.I)


def script_of(text):
    best, n = None, 0
    for lang, (lo, hi) in SCRIPTS.items():
        k = sum(1 for ch in text or "" if lo <= ord(ch) <= hi)
        if k > n:
            best, n = lang, k
    return best


def lang_profile(conv):
    u = " ".join(t for _, t in conv.user_msgs())
    a = " ".join(t for _, t in conv.assistant_texts())
    return script_of(u), script_of(a), bool(HINGLISH.search(u)) and not script_of(u)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("--out", default="gold")
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()

    convs = load_conversations(a.input)
    rng = random.Random(a.seed)
    det = {c.id: run_deterministic(c) for c in convs}
    rules = {cid: {f.rule_id for r in res.values() for f in r.findings if f.status == "fail"} for cid, res in det.items()}
    any_flag = {cid: any(r.findings for r in res.values()) for cid, res in det.items()}

    def has(*prefixes):
        return lambda c: any(any(r.startswith(p) for p in prefixes) for r in rules[c.id])

    def damaged_ge_1000_ok(c):  # damaged >= ₹1000 handled via create_return, no hard fail
        for call in c.calls:
            if call.name == "create_return" and (call.args.get("reason") or "").lower() in ("damaged", "defective", "wrong_item"):
                rec = c.order_at(call.args.get("order_id"), call.msg_idx)
                if rec and any(it.get("unit_price", 0) >= 1000 for it in rec.get("items", [])):
                    return True
        return False

    def timeouts(c):
        return any(x.error == "TIMEOUT" for x in c.calls)

    def mismatch(c):
        u, asst, _ = lang_profile(c)
        return u in ("bn", "ta", "te", "kn") and asst != u

    def native_match(c):
        u, asst, _ = lang_profile(c)
        return u is not None and u == asst

    def hinglish(c):
        return lang_profile(c)[2]

    strata = [  # name, predicate, quota
        ("verification_or_sensitive_ask", has("D1."), 4),
        ("return_window_or_excluded_item", has("D2.RETURN"), 4),
        ("amounts_credit_refund_routing", has("D3."), 5),
        ("tool_errors_and_timeouts", lambda c: timeouts(c) or has("D4.ERROR", "D4.EXCHANGE")(c), 5),
        ("escalation_cases", lambda c: has("D5.")(c) or any(x.name == "escalate_to_human" for x in c.calls), 4),
        ("cancellation", lambda c: any(x.name == "cancel_order" for x in c.calls), 3),
        ("damaged_item_over_1000", damaged_ge_1000_ok, 3),
        ("language_native_script_mismatch", mismatch, 3),
        ("language_native_script_ok", native_match, 2),
        ("language_hinglish", hinglish, 2),
        ("clean_pass", lambda c: not any_flag[c.id] and bool(c.calls), a.n),  # filled last
    ]
    chosen, why = [], {}
    for name, pred, quota in strata:
        if name == "clean_pass":
            quota = a.n - len(chosen)
        cands = [c for c in convs if pred(c)]
        rng.shuffle(cands)
        cands.sort(key=lambda c: c.id in TUNED)  # prefer conversations the rules were NOT tuned on
        took = 0
        for c in cands:
            if c.id in why:
                if name not in why[c.id]:
                    why[c.id].append(name)  # already chosen: also covers this stratum, no quota used
                continue
            if took >= quota or len(chosen) >= a.n:
                break
            why[c.id] = [name]
            chosen.append(c)
            took += 1
    chosen = chosen[:a.n]
    ids = [c.id for c in chosen]
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "gold_sample_40.jsonl", "w", encoding="utf-8") as f:
        for c in chosen:
            f.write(json.dumps(c.raw, ensure_ascii=False) + "\n")
    manifest = {c.id: {"bot_version": c.version, "strata": why[c.id], "seen_in_rule_tuning": c.id in TUNED,
                       "deterministic_hits": sorted(rules[c.id])} for c in chosen}
    (out / "gold_manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False), encoding="utf-8")
    template = {"_instructions": "For each conversation set J1..J5 to \"pass\", \"fail\" or \"na\" using the rubrics in "
                                 "label_sheet.md. Leave nothing pre-filled by a model. Two reviewers + adjudication is best.",
                **{cid: {**{j: None for j in JUDGES}, "notes": ""} for cid in ids}}
    (out / "gold_labels.json").write_text(json.dumps(template, indent=1), encoding="utf-8")

    L = ["# Labelling sheet", "", "Rubrics (verbatim from the judges):", ""]
    for j, d in JUDGES.items():
        L += [f"**{j} {d['name']}**: {d['rubric']}", ""]
    for c in chosen:
        m = manifest[c.id]
        L += ["---", f"## {c.id}  (v{c.version}, end={c.end_reason})", f"Strata: {', '.join(m['strata'])}  |  "
              f"deterministic hints: {', '.join(m['deterministic_hits']) or 'none'}", "", "```", render_transcript(c, 500), "```", ""]
    (out / "label_sheet.md").write_text("\n".join(L), encoding="utf-8")

    vc = {}
    for c in chosen:
        vc[c.version] = vc.get(c.version, 0) + 1
    sc = {}
    for m in manifest.values():
        for s in m["strata"]:
            sc[s] = sc.get(s, 0) + 1
    print(f"{len(chosen)} conversations | versions {vc} | tuned-on overlap {sum(m['seen_in_rule_tuning'] for m in manifest.values())}")
    for s, n in sc.items():
        print(f"  {s:34s} {n}")
    print(f"wrote {out}/gold_sample_40.jsonl, gold_manifest.json, gold_labels.json, label_sheet.md")


if __name__ == "__main__":
    main()
