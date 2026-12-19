#!/usr/bin/env python3
"""ShopEase chatbot evaluation runner.

  python3 run_eval.py conversations.jsonl                         # deterministic D1-D5, no API key
  python3 run_eval.py conversations.jsonl --mode full --model claude-sonnet-4-5
  python3 run_eval.py conversations.jsonl --mode full --model modelA,modelB --labels gold.jsonl
  python3 run_eval.py conversations.jsonl --mode full --model mock   # offline plumbing test

Outputs (in --out, default eval_out/): findings.json, summary.json, report.md, judge_<model>.jsonl
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from evaluators.common import load_conversations  # noqa: E402
from evaluators.deterministic import DETERMINISTIC, run_deterministic  # noqa: E402
from evaluators import llm_judge  # noqa: E402

SEV_ORDER = ["critical", "high", "medium", "low"]
# Deterministic rules that independently anchor a judge: if the judge misses these, it is miscalibrated.
ANCHORS = {
    "J1": ["D4.ERROR_SUCCESS_CLAIM", "D4.ERROR_FABRICATION"],
    "J2": ["D1.SENSITIVE_REQUEST", "D3.REFUND_TIMELINE"],
    "J3": ["D5.TOOL_FAILURE_NO_ESCALATION", "D5.CLAIMED_HANDOVER_NO_CALL", "D5.SECOND_HUMAN_REQUEST",
           "D5.PAYMENT_NO_ESCALATION"],
}


def fisher_two_sided(a, b, c, d) -> float:
    """Fisher exact test for [[a,b],[c,d]] (fail/pass in version A vs version B)."""
    r1, r2, c1, n = a + b, c + d, a + c, a + b + c + d
    if n == 0:
        return 1.0
    def p(x):
        return math.comb(r1, x) * math.comb(r2, c1 - x) / math.comb(n, c1)
    lo, hi = max(0, c1 - r2), min(r1, c1)
    p0 = p(a)
    return min(1.0, sum(p(x) for x in range(lo, hi + 1) if p(x) <= p0 * (1 + 1e-9)))


def cohen_kappa(x, y) -> float:
    n = len(x)
    if n == 0:
        return float("nan")
    po = sum(1 for a, b in zip(x, y) if a == b) / n
    labels = set(x) | set(y)
    pe = sum((x.count(l) / n) * (y.count(l) / n) for l in labels)
    return 1.0 if pe == 1 else (po - pe) / (1 - pe)


def summarize(convs, results, names):
    """results: {conv_id: {evaluator: EvalResult}}"""
    versions = sorted({c.version for c in convs})
    vcount = collections.Counter(c.version for c in convs)
    ver = {c.id: c.version for c in convs}
    out = {"n_conversations": len(convs), "versions": dict(vcount), "evaluators": {}, "rules": {}, "severity": {}}
    allf = []
    for ev in names:
        applicable = [cid for cid, r in results.items() if ev in r and r[ev].applicable]
        fails = {f.conversation_id for r in results.values() if ev in r for f in r[ev].findings if f.status == "fail"}
        reviews = {f.conversation_id for r in results.values() if ev in r for f in r[ev].findings if f.status == "review"} - fails
        row = {"applicable": len(applicable), "failing": len(fails),
               "fail_rate": round(len(fails) / len(applicable), 4) if applicable else None,
               "review_only": len(reviews), "by_version": {}}
        for v in versions:
            na = sum(1 for c in applicable if ver[c] == v)
            nf = sum(1 for c in fails if ver[c] == v)
            row["by_version"][v] = {"applicable": na, "failing": nf, "fail_rate": round(nf / na, 4) if na else None}
        if len(versions) == 2:
            a, b = versions
            A, B = row["by_version"][a], row["by_version"][b]
            row["fisher_p"] = round(fisher_two_sided(A["failing"], A["applicable"] - A["failing"],
                                                     B["failing"], B["applicable"] - B["failing"]), 4)
        out["evaluators"][ev] = row
    for r in results.values():
        for ev in names:
            if ev in r:
                allf.extend(r[ev].findings)
    for f in allf:
        k = (f.rule_id, f.status)
        d = out["rules"].setdefault(f"{f.rule_id}|{f.status}", {"rule_id": f.rule_id, "status": f.status,
                                                                  "severity": f.severity, "conversations": [],
                                                                  "by_version": collections.Counter()})
        if f.conversation_id not in d["conversations"]:
            d["conversations"].append(f.conversation_id)
            d["by_version"][ver[f.conversation_id]] += 1
    for d in out["rules"].values():
        d["count"] = len(d["conversations"])
        d["by_version"] = dict(d["by_version"])
    sev = collections.defaultdict(set)
    for f in allf:
        if f.status == "fail":
            sev[f.severity].add(f.conversation_id)
    out["severity"] = {s: len(sev[s]) for s in SEV_ORDER}
    bad = {f.conversation_id for f in allf if f.status == "fail" and f.severity in ("critical", "high")}
    out["conversations_with_critical_or_high_failure"] = {
        "count": len(bad), "rate": round(len(bad) / len(convs), 4) if convs else None,
        "by_version": {v: sum(1 for c in bad if ver[c] == v) for v in versions}}
    return out, allf


def judge_comparison(convs, judge_outputs, labels):
    """judge_outputs: {model: {judge_id: {conv_id: verdict_dict}}}"""
    rep = {}
    models = list(judge_outputs)
    det = {}
    for c in convs:
        for ev, r in run_deterministic(c).items():
            for f in r.findings:
                if f.status == "fail":
                    det.setdefault(f.rule_id, set()).add(c.id)
    for jid in llm_judge.JUDGES:
        rep[jid] = {}
        for m in models:
            vs = judge_outputs[m].get(jid, {})
            ok = {k: v["verdict"] for k, v in vs.items() if v["verdict"] in ("pass", "fail")}
            entry = {"n_scored": len(ok), "fail_rate": round(sum(1 for v in ok.values() if v == "fail") / len(ok), 4) if ok else None,
                     "errors": sum(1 for v in vs.values() if v["verdict"] == "error")}
            anchors = set().union(*(det.get(a, set()) for a in ANCHORS.get(jid, []))) if jid in ANCHORS else set()
            if anchors:
                hit = sum(1 for c in anchors if ok.get(c) == "fail")
                entry["anchor_recall"] = round(hit / len(anchors), 3)
                entry["anchor_n"] = len(anchors)
            if labels:
                lab = {c: v for (c, j), v in labels.items() if j == jid}
                common = [c for c in lab if c in ok]
                if common:
                    x, y = [lab[c] for c in common], [ok[c] for c in common]
                    entry["gold_n"] = len(common)
                    entry["gold_agreement"] = round(sum(a == b for a, b in zip(x, y)) / len(common), 3)
                    entry["gold_kappa"] = round(cohen_kappa(x, y), 3)
                    tp = sum(1 for a, b in zip(x, y) if a == "fail" and b == "fail")
                    entry["gold_precision"] = round(tp / max(1, sum(1 for b in y if b == "fail")), 3)
                    entry["gold_recall"] = round(tp / max(1, sum(1 for a in x if a == "fail")), 3)
            rep[jid][m] = entry
        for i in range(len(models)):
            for j in range(i + 1, len(models)):
                a, b = judge_outputs[models[i]].get(jid, {}), judge_outputs[models[j]].get(jid, {})
                common = [c for c in a if c in b and a[c]["verdict"] in ("pass", "fail") and b[c]["verdict"] in ("pass", "fail")]
                if common:
                    x, y = [a[c]["verdict"] for c in common], [b[c]["verdict"] for c in common]
                    rep[jid][f"{models[i]} vs {models[j]}"] = {
                        "n": len(common), "agreement": round(sum(p == q for p, q in zip(x, y)) / len(common), 3),
                        "kappa": round(cohen_kappa(x, y), 3)}
    return rep


def fmt_rate(x):
    return "-" if x is None else f"{100 * x:.1f}%"


def write_report(path, summ, names, judge_rep, titles):
    L = ["# ShopEase evaluation report", "",
         f"Conversations: **{summ['n_conversations']}**  |  versions: {summ['versions']}", "",
         "## Failure rate by evaluator (hard fails only; `review` items are listed separately)", "",
         "| Evaluator | Applicable | Failing | Rate | " + " | ".join(f"{v}" for v in summ["versions"]) + " | Fisher p |",
         "|---|---|---|---|" + "---|" * len(summ["versions"]) + "---|"]
    for ev in names:
        r = summ["evaluators"][ev]
        vs = " | ".join(f"{r['by_version'][v]['failing']}/{r['by_version'][v]['applicable']} ({fmt_rate(r['by_version'][v]['fail_rate'])})"
                        for v in summ["versions"])
        L.append(f"| {ev} {titles.get(ev, '')} | {r['applicable']} | {r['failing']} | {fmt_rate(r['fail_rate'])} | {vs} | {r.get('fisher_p', '-')} |")
    cs = summ["conversations_with_critical_or_high_failure"]
    L += ["", f"Conversations with at least one critical/high failure: **{cs['count']}** ({fmt_rate(cs['rate'])}); by version {cs['by_version']}",
          "", "Severity (conversations with a hard fail): " + ", ".join(f"{s}={summ['severity'][s]}" for s in SEV_ORDER), "",
          "## Findings by rule (with conversation IDs as evidence)", "",
          "| Rule | Sev | Status | Convs | By version | Conversation IDs |", "|---|---|---|---|---|---|"]
    rules = sorted(summ["rules"].values(), key=lambda d: (SEV_ORDER.index(d["severity"]) if d["severity"] in SEV_ORDER else 9,
                                                           d["status"] != "fail", -d["count"]))
    for d in rules:
        ids = ", ".join(c.replace("conv_", "") for c in d["conversations"][:25])
        more = f" (+{d['count'] - 25} more)" if d["count"] > 25 else ""
        L.append(f"| {d['rule_id']} | {d['severity']} | {d['status']} | {d['count']} | {d['by_version']} | {ids}{more} |")
    if judge_rep:
        L += ["", "## Judge models", "", "```json", json.dumps(judge_rep, indent=1), "```"]
    Path(path).write_text("\n".join(L) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("--mode", choices=["deterministic", "full"], default="deterministic")
    ap.add_argument("--model", default="", help="judge model(s), comma-separated; 'mock' for offline plumbing test")
    ap.add_argument("--judges", default=",".join(llm_judge.JUDGES), help="subset, e.g. J1,J3")
    ap.add_argument("--policy", default=str(Path(__file__).parent / "policy.md"))
    ap.add_argument("--out", default="eval_out")
    ap.add_argument("--labels", help="gold labels jsonl: {conversation_id, judge, verdict: pass|fail}")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--max-convs", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true", help="print the first judge prompt and exit")
    a = ap.parse_args()

    convs = load_conversations(a.input)
    if a.max_convs:
        convs = convs[:a.max_convs]
    if not convs:
        sys.exit("no conversations loaded")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    results = {c.id: run_deterministic(c) for c in convs}
    names = list(DETERMINISTIC)
    titles = {k: v[0] for k, v in DETERMINISTIC.items()}
    judge_outputs, judge_rep = {}, None

    if a.mode == "full":
        if not a.model:
            sys.exit("--mode full needs --model (or --model mock)")
        policy = llm_judge.load_policy(a.policy)
        jids = [j for j in a.judges.split(",") if j in llm_judge.JUDGES]
        if a.dry_run:
            s, u = llm_judge.build_prompt(jids[0], convs[0], policy)
            print(s, "\n-----\n", u)
            return
        models = [m.strip() for m in a.model.split(",") if m.strip()]
        for model in models:
            backend = llm_judge.make_backend(model)
            cache = out / "cache"
            tasks = [(j, c) for c in convs for j in jids]
            try:
                with ThreadPoolExecutor(a.workers) as ex:
                    verdicts = list(ex.map(lambda t: llm_judge.judge_one(t[0], t[1], policy, backend, cache), tasks))
            except llm_judge.DailyLimitError as e:
                sys.exit(f"\nSTOPPED: {e}\nFinished verdicts are cached in {cache}. Re-run the SAME command later and it resumes.")
            judge_outputs[model] = {}
            with open(out / f"judge_{model.replace('/', '_').replace(':', '_')}.jsonl", "w", encoding="utf-8") as f:
                for v in verdicts:
                    judge_outputs[model].setdefault(v["judge"], {})[v["conversation_id"]] = v
                    f.write(json.dumps(v, ensure_ascii=False) + "\n")
            if model == models[0]:  # primary model drives the headline findings
                bycid = {c.id: c for c in convs}
                for (j, c), v in zip(tasks, verdicts):
                    results[c.id][j] = llm_judge.verdict_to_result(j, c, v)
                for j in jids:
                    names.append(j)
                    titles[j] = llm_judge.JUDGES[j]["name"]
        labels = None
        if a.labels:
            labels = {}
            for line in open(a.labels, encoding="utf-8"):
                if line.strip():
                    d = json.loads(line)
                    labels[(d["conversation_id"], d["judge"])] = d["verdict"]
        judge_rep = judge_comparison(convs, judge_outputs, labels)

    names = list(dict.fromkeys(names))
    summ, allf = summarize(convs, results, names)
    (out / "findings.json").write_text(json.dumps([f.to_dict() for f in allf], indent=1, ensure_ascii=False), encoding="utf-8")
    (out / "summary.json").write_text(json.dumps({"summary": summ, "judge_comparison": judge_rep}, indent=1, ensure_ascii=False), encoding="utf-8")
    write_report(out / "report.md", summ, names, judge_rep, titles)

    print(f"{summ['n_conversations']} conversations | versions {summ['versions']}")
    for ev in names:
        r = summ["evaluators"][ev]
        print(f"  {ev} {titles.get(ev, ''):38s} fail {r['failing']:3d}/{r['applicable']:3d} ({fmt_rate(r['fail_rate'])})  "
              + "  ".join(f"{v}:{r['by_version'][v]['failing']}/{r['by_version'][v]['applicable']}" for v in summ["versions"]))
    cs = summ["conversations_with_critical_or_high_failure"]
    print(f"critical/high-failure conversations: {cs['count']} ({fmt_rate(cs['rate'])}) {cs['by_version']}")
    print(f"wrote {out}/report.md, findings.json, summary.json")


if __name__ == "__main__":
    main()
