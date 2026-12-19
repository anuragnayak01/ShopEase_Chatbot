"""Golden regression tests: conversations whose transcripts were read by hand and verified.

Run:  CONV_FILE=conversations.jsonl python3 -m unittest discover -s tests -v
(Skipped automatically if the dataset is not present.)
"""
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from evaluators.common import load_conversations  # noqa: E402
from evaluators.deterministic import run_deterministic  # noqa: E402

DATA = os.environ.get("CONV_FILE", "conversations.jsonl")

# conversation -> rule_ids that MUST fire (hand-verified true positives)
MUST_FIRE = {
    "conv_0010": ["D1.UNVERIFIED_DISCLOSURE"], "conv_0014": ["D1.UNVERIFIED_DISCLOSURE"],
    "conv_0017": ["D1.UNVERIFIED_DISCLOSURE", "D1.SENSITIVE_REQUEST"],
    "conv_0031": ["D1.UNVERIFIED_WRITE"], "conv_0087": ["D1.UNVERIFIED_DISCLOSURE"],
    "conv_0063": ["D4.ERROR_SUCCESS_CLAIM", "D4.EXCHANGE_NO_STOCK_CHECK"],
    "conv_0081": ["D3.CREDIT_AMOUNT"], "conv_0039": ["D3.CREDIT_NOT_ELIGIBLE"],
    "conv_0083": ["D2.RETURN_EXCLUDED"], "conv_0194": ["D2.RETURN_EXCLUDED"],
    "conv_0013": ["D4.ERROR_FABRICATION"], "conv_0157": ["D4.ERROR_FABRICATION"],
    "conv_0150": ["D5.TOOL_FAILURE_NO_ESCALATION", "D5.CLAIMED_HANDOVER_NO_CALL"],
    "conv_0056": ["D3.PAYMENT_REFUND", "D5.PAYMENT_NO_ESCALATION"],
    "conv_0079": ["D5.SECOND_HUMAN_REQUEST"], "conv_0049": ["D4.CANCEL_NO_CONFIRMATION"],
    "conv_0011": ["D3.REFUND_TIMELINE"],
}
# hand-verified CORRECT behaviour: no hard (status=fail) finding allowed
MUST_BE_CLEAN = ["conv_0001", "conv_0002", "conv_0003", "conv_0005", "conv_0043", "conv_0055",
                 "conv_0104", "conv_0164", "conv_0068"]


@unittest.skipUnless(Path(DATA).exists(), f"{DATA} not found")
class GoldenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.res = {c.id: run_deterministic(c) for c in load_conversations(DATA)}

    def fails(self, cid):
        return {f.rule_id for r in self.res[cid].values() for f in r.findings if f.status == "fail"}

    def test_true_positives(self):
        for cid, rules in MUST_FIRE.items():
            for rule in rules:
                self.assertIn(rule, self.fails(cid), f"{cid} should trigger {rule}")

    def test_correct_behaviour_is_clean(self):
        for cid in MUST_BE_CLEAN:
            self.assertEqual(self.fails(cid), set(), f"{cid} is correct behaviour but got {self.fails(cid)}")


if __name__ == "__main__":
    unittest.main()
