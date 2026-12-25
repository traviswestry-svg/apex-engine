from datetime import datetime
import unittest
from zoneinfo import ZoneInfo

from engine.execution.supervised_paper_preview import preview


class SupervisedPaperPreviewTests(unittest.TestCase):
    def setUp(self):
        self.clock = datetime(2026, 12, 28, 10, tzinfo=ZoneInfo("America/New_York"))
        self.contract = {
            "ticker": "SPX", "osi_key": "SPXW261228P07315000",
            "side": "PUT", "expiry": "2026-12-28", "strike": 7315,
        }
        self.candidate = {
            "ticker": "SPX", "decision_id": "d1", "contract": self.contract,
            "quantity": 1, "bid": "14.80", "ask": "14.95",
            "entry_limit": "14.95", "estimated_entry_fees": "0.65",
        }

    def review(self):
        return preview(self.candidate, clock=self.clock, decision_reader=lambda identifier: {
            "decision_id": identifier, "persisted": True, "contract": self.contract,
        })

    def test_put_review_is_buy_to_open_and_never_authorizes_send(self):
        result = self.review()
        self.assertEqual(result["entry_review"]["action"], "BUY_TO_OPEN")
        self.assertEqual(result["entry_review"]["estimated_entry_debit"], "1495.65")
        self.assertFalse(result["may_send_order"])
        self.assertFalse(result["operator_approval_recorded"])
        self.assertIn("BROKER_RECONCILIATION_OPERATIONAL", result["blockers"])

    def test_fees_push_limit_over_cap(self):
        self.candidate["entry_limit"] = "15.00"
        self.assertIn("ENTRY_DEBIT_EXCEEDS_1500", self.review()["blockers"])

    def test_wrong_strike_and_quantity_block(self):
        self.contract["strike"] = 7320
        self.candidate["quantity"] = 2
        result = self.review()
        self.assertIn("EXACT_SAME_DAY_SPXW_IDENTITY_REQUIRED", result["blockers"])
        self.assertIn("SUPERVISED_QUANTITY_MUST_BE_ONE", result["blockers"])

    def test_fee_must_be_explicit(self):
        del self.candidate["estimated_entry_fees"]
        self.assertIn("ENTRY_FEE_ESTIMATE_REQUIRED", self.review()["blockers"])
