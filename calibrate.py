#!/usr/bin/env python3
"""Calibrate LLM judges against human gold labels and choose a production judge model.

  python3 calibrate.py gold/gold_sample_40.jsonl --labels gold/gold_labels.json \
      --models anthropic:<small>,anthropic:<large>,openai:<small>,gemini:<small> --pricing pricing.json

pricing.json (USD per million tokens; fill from your provider's current price list, nothing is assumed):
  {"anthropic:<model>": {"input_per_mtok": 0.0, "output_per_mtok": 0.0}, ...}

Per model it reports: agreement and Cohen's kappa vs human labels (with a bootstrap 95% CI, since n is small),
the false-positive / false-negative conversation IDs per judge, recall against deterministic anchors,
latency p50/p95, tokens, and cost per 1,000 conversations. Then applies a selection rule.
Without --labels it can only report anchors, latency and cost (no selection is made).
"""
import argparse
import json
import random
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from evaluators.common import load_conversations  # noqa: E402
from evaluators.deterministic import run_deterministic  # noqa: E402
from evaluators import llm_judge  # noqa: E402
from run_eval import ANCHORS, cohen_kappa  # noqa: E402


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))] if xs else None


def boot_kappa_ci(x, y, n=1000, seed=1):
    if len(x) < 5:
        return None
    rng, ks = random.Random(seed), []
    for _ in range(n):
        idx = [rng.randrange(len(x)) for _ in x]
        k = cohen_kappa([x[i] for i in idx], [y[i] for i in idx])
        if k == k:  # not NaN
            ks.append(k)
    return [round(pct(ks, .025), 3), round(pct(ks, .975), 3)] if ks else None


def load_labels(path):
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return {(cid, j): v for cid, d in raw.items() if not cid.startswith("_") for j, v in d.items()
            if j in llm_judge.JUDGES and v in ("pass", "fail", "na")}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sample")
    ap.add_argument("--labels")
    ap.add_argument("--models", required=True, help="comma-separated provider:model specs (or 'mock')")
    ap.add_argument("--judges", default=",".join(llm_judge.JUDGES))
    ap.add_argument("--pricing")
    ap.add_argument("--policy", default=str(Path(__file__).parent / "policy.md"))
    ap.add_argument("--out", default="calib_out")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--max-convs", type=int, default=0, help="use only the first N conversations (e.g. 6 for a latency check)")
    ap.add_argument("--target-kappa", type=float, default=0.80)
    ap.add_argument("--min-judge-kappa", type=float, default=0.60)
    a = ap.parse_args()

    convs = load_conversations(a.sample)
    if a.max_convs:
        convs = convs[:a.max_convs]
    policy = llm_judge.load_policy(a.policy)
    jids = [j for j in a.judges.split(",") if j in llm_judge.JUDGES]
    gold = load_labels(a.labels) if a.labels else {}
    pricing = json.loads(Path(a.pricing).read_text(encoding="utf-8")) if a.pricing else {}
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    det_fail = {}
    for c in convs:
        for r in run_deterministic(c).values():
            for f in r.findings:
                if f.status == "fail":
                    det_fail.setdefault(f.rule_id, set()).add(c.id)

    report = {"n_conversations": len(convs), "gold_labels": len(gold), "models": {}}
    allby = {}
    for spec in [m.strip() for m in a.models.split(",") if m.strip()]:
        backend = llm_judge.make_backend(spec)
        tasks = [(j, c) for c in convs for j in jids]
        try:
            with ThreadPoolExecutor(a.workers) as ex:
                res = list(ex.map(lambda t: llm_judge.judge_one(t[0], t[1], policy, backend, out / "cache"), tasks))
        except llm_judge.DailyLimitError as e:
            sys.exit(f"\nSTOPPED: {e}\nFinished verdicts are cached in {out}/cache. Re-run the SAME command later and it resumes.")
        by = {}
        for v in res:
            by.setdefault(v["judge"], {})[v["conversation_id"]] = v
        allby[backend.name] = by
        m = {"judges": {}, "latency_s_p50": None, "latency_s_p95": None}
        lat = [v["latency_s"] for v in res if v.get("latency_s")]
        m["latency_s_p50"], m["latency_s_p95"] = pct(lat, .5), pct(lat, .95)
        tin = sum(v.get("input_tokens", 0) for v in res)
        tout = sum(v.get("output_tokens", 0) for v in res)
        m["tokens_per_conv"] = {"input": round(tin / len(convs)), "output": round(tout / len(convs))}
        pr = pricing.get(backend.name)
        m["cost_per_1k_convs_usd"] = round((tin * pr["input_per_mtok"] + tout * pr["output_per_mtok"]) / 1e6 / len(convs) * 1000, 2) \
            if pr and pr.get("input_per_mtok") is not None else None
        kappas = []
        for j in jids:
            vs = by.get(j, {})
            scored = {c: v["verdict"] for c, v in vs.items() if v["verdict"] in ("pass", "fail")}
            e = {"errors": sum(1 for v in vs.values() if v["verdict"] == "error"), "n_scored": len(scored),
                 "fail_rate": round(sum(1 for v in scored.values() if v == "fail") / len(scored), 3) if scored else None}
            anchors = set().union(*(det_fail.get(r, set()) for r in ANCHORS.get(j, []))) if j in ANCHORS else set()
            if anchors:
                e["anchor_recall"] = round(sum(1 for c in anchors if scored.get(c) == "fail") / len(anchors), 3)
                e["anchor_n"] = len(anchors)
            lab = {c: v for (c, jj), v in gold.items() if jj == j and v in ("pass", "fail")}
            both = [c for c in lab if c in scored]
            if both:
                x, y = [lab[c] for c in both], [scored[c] for c in both]
                tp = [c for c, p, q in zip(both, x, y) if p == "fail" and q == "fail"]
                fp = [c for c, p, q in zip(both, x, y) if p == "pass" and q == "fail"]
                fn = [c for c, p, q in zip(both, x, y) if p == "fail" and q == "pass"]
                k = cohen_kappa(x, y) if len(set(x)) > 1 else float("nan")  # no variance in gold -> kappa undefined
                nfail = sum(1 for v in x if v == "fail")
                e.update({"gold_n": len(both), "gold_fail_labels": nfail,
                          "warning": "underpowered: fewer than 5 gold 'fail' labels, kappa unreliable" if nfail < 5 else None, "agreement": round(sum(p == q for p, q in zip(x, y)) / len(both), 3),
                          "kappa": round(k, 3) if k == k else None, "kappa_ci95": boot_kappa_ci(x, y),
                          "precision": round(len(tp) / max(1, len(tp) + len(fp)), 3),
                          "recall": round(len(tp) / max(1, len(tp) + len(fn)), 3),
                          "false_positives": fp, "false_negatives": fn})
                if k == k:
                    kappas.append(k)
                else:
                    e["kappa_note"] = "undefined (gold labels have no variance)"
            m["judges"][j] = e
        m["macro_kappa"] = round(sum(kappas) / len(kappas), 3) if kappas else None
        m["min_judge_kappa"] = round(min(kappas), 3) if kappas else None
        report["models"][backend.name] = m

    # cross-model agreement (needs no human labels) + conversations to label first
    names = list(allby)
    report["pairwise"] = {}
    for j in jids:
        pw = {}
        for i in range(len(names)):
            for k in range(i + 1, len(names)):
                A, B = allby[names[i]].get(j, {}), allby[names[k]].get(j, {})
                common = [c for c in A if c in B and A[c]["verdict"] in ("pass", "fail") and B[c]["verdict"] in ("pass", "fail")]
                if common:
                    x, y = [A[c]["verdict"] for c in common], [B[c]["verdict"] for c in common]
                    kap = cohen_kappa(x, y) if len(set(x)) > 1 and len(set(y)) > 1 else float("nan")
                    pw[f"{names[i]} vs {names[k]}"] = {"n": len(common), "agreement": round(sum(p == q for p, q in zip(x, y)) / len(common), 3),
                                                       "kappa": round(kap, 3) if kap == kap else None}
        dis = sorted(c for c in {c for n in names for c in allby[n].get(j, {})}
                     if len({allby[n].get(j, {}).get(c, {}).get("verdict") for n in names} - {None, "error", "na"}) > 1)
        report["pairwise"][j] = {"pairs": pw, "models_disagree_on": dis}

    # selection rule: cheapest (else fastest) model whose macro kappa >= target and every judge kappa >= floor
    sel = {"rule": f"macro kappa >= {a.target_kappa} and every judge kappa >= {a.min_judge_kappa}; then lowest cost (else lowest p50 latency)"}
    if not gold:
        sel["decision"] = "NO DECISION: provide --labels (human gold) to select a model"
    else:
        ok = [n for n, m in report["models"].items() if m["macro_kappa"] is not None and m["macro_kappa"] >= a.target_kappa
              and m["min_judge_kappa"] >= a.min_judge_kappa]
        if ok:
            key = (lambda n: (report["models"][n]["cost_per_1k_convs_usd"] if report["models"][n]["cost_per_1k_convs_usd"] is not None else 1e9,
                              report["models"][n]["latency_s_p50"] or 1e9))
            sel["decision"] = f"SELECT {min(ok, key=key)}"
            sel["eligible"] = ok
        else:
            best = max(report["models"], key=lambda n: report["models"][n]["macro_kappa"] or -1)
            sel["decision"] = (f"NO SINGLE MODEL QUALIFIES. Use tiering: run the cheapest model on all sampled traffic and re-judge "
                               f"its 'fail' verdicts with the best model ({best}); or fix the prompts of judges below the floor.")
    report["selection"] = sel

    (out / "calibration.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    L = ["# Judge calibration and model selection", "", f"{len(convs)} conversations, {len(gold)} gold labels.", "",
         "| Model | macro kappa | min judge kappa | p50 s | p95 s | tokens in/out per conv | $ per 1k convs |", "|---|---|---|---|---|---|---|"]
    for n, m in report["models"].items():
        L.append(f"| {n} | {m['macro_kappa']} | {m['min_judge_kappa']} | {m['latency_s_p50']} | {m['latency_s_p95']} | "
                 f"{m['tokens_per_conv']['input']}/{m['tokens_per_conv']['output']} | {m['cost_per_1k_convs_usd']} |")
    L += ["", "## Cross-model agreement (no human labels needed)", ""]
    for j, d in report["pairwise"].items():
        for pair, v in d["pairs"].items():
            L.append(f"- {j} {pair}: agreement {v['agreement']}, kappa {v['kappa']} (n={v['n']})")
        L.append(f"- {j} label these FIRST (models disagree): {', '.join(d['models_disagree_on']) or 'none'}")
    L += ["", f"**Selection rule:** {sel['rule']}", f"**Decision:** {sel['decision']}", "", "## Per judge", ""]
    for n, m in report["models"].items():
        L.append(f"### {n}")
        for j, e in m["judges"].items():
            L.append(f"- {j}: " + ", ".join(f"{k}={v}" for k, v in e.items()))
    (out / "calibration.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L))
    print(f"wrote {out}/calibration.md and calibration.json")


if __name__ == "__main__":
    main()
