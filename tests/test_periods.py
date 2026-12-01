import unittest

from reviewguard.contract import Rejected
from reviewguard.packet import verify as verify_packet
from reviewguard.periods import find, for_shop
from reviewguard.rules import DEFAULT
from tests.support import World


class PeriodTests(unittest.TestCase):
    def setUp(self):
        self.world = World(self)

    def handover(self, effective=None, operator="merchant-c", id_value="tea-second"):
        w = self.world
        return w.do("auditor", "handover-shop", {
            "id": id_value, "shop": "tea", "operator": operator,
            "effective": w.at if effective is None else effective,
            "basis": "同址独立交接协议与现场确认",
        })

    def add_seller(self, id_value, organization, shop="tea"):
        return self.world.do("admin", "add-member", {
            "id": id_value, "organization": organization, "role": "seller", "shop": shop,
        })

    def test_independent_boundary_requires_distinct_operator_and_keeps_history(self):
        w = self.world
        w.receive("old", stars=2)
        w.publish("old-publication")
        old = w.score()
        self.assertEqual(old["period"], "p1-tea")
        w.at += 100
        w.reject("decision", "auditor", "handover-shop", {
            "id": "same", "shop": "tea", "operator": "merchant-a", "effective": w.at, "basis": "重复",
        })
        w.reject("time", "auditor", "handover-shop", {
            "id": "past", "shop": "tea", "operator": "merchant-c", "effective": 1, "basis": "倒签",
        })
        w.reject("permissions", "seller", "handover-shop", {
            "id": "seller", "shop": "tea", "operator": "merchant-c", "effective": w.at, "basis": "自认",
        })
        handed = self.handover()
        self.assertEqual(handed["sequence"], 2)
        self.assertFalse(handed["replayed"])
        self.assertTrue(self.handover()["replayed"])
        periods = w.do("auditor", "shop-periods", {"shop": "tea"})["items"]
        self.assertEqual([item["id"] for item in periods], ["p1-tea", "tea-second"])
        self.assertEqual(periods[0]["ends"], w.at)
        self.assertEqual(w.do("auditor", "export-score", {"id": "old-publication"})["publication"]["period"],
                         "p1-tea")
        self.assertEqual(w.desk.scalar("SELECT COUNT(*) FROM reviews WHERE period='p1-tea'"), 1)

    def test_old_consumer_still_attributed_to_old_period_even_when_late(self):
        w = self.world
        w.receive("old", stars=2)
        w.at += 100
        self.handover()
        w.at += 5
        # 消费发生在交接之前，迟到的评价凭消费凭据仍应归旧经营期
        w.do("order-feed", "register-delivery", {
            "id": "purchase-late", "shop": "tea", "customer": "customer-late",
            "service": "visit", "completed": w.at - 50,
        })
        received = w.do("review-feed", "receive-review", {
            "id": "review-late", "shop": "tea", "customer": "customer-late", "service": "visit",
            "stars": 3, "comment": "交接前消费、交接后到达", "observed": w.at,
            "delivery": "purchase-late",
        })
        self.assertEqual(received["period"], "p1-tea")
        self.assertFalse(received["deferred"])
        old = w.do("auditor", "score", {"shop": "tea", "period": "p1-tea"})
        new = w.do("auditor", "score", {"shop": "tea", "period": "tea-second"})
        self.assertEqual(old["counted_reviews"], 2)
        self.assertEqual(new["counted_reviews"], 0)
        self.assertIsNone(new["rating"])

    def test_unprovable_late_review_is_deferred_then_confirmed_to_old_contribution(self):
        w = self.world
        w.receive("old", stars=2)
        w.publish("old-publication")
        w.at += 100
        self.handover()
        # 无消费凭据、发生在交接之后的评价无法确证归属，暂缓计入
        pending = w.review("unclear", stars=5)
        received = w.do("review-feed", "receive-review", pending)
        self.assertTrue(received["deferred"])
        self.assertIsNone(received["period"])
        for period in ("p1-tea", "tea-second"):
            self.assertEqual(w.do("auditor", "score", {"shop": "tea", "period": period})["counted_reviews"], 1
                             if period == "p1-tea" else 0)
        current = w.do("auditor", "score", {"shop": "tea"})
        self.assertEqual(current["period"], "tea-second")
        self.assertEqual(current["counted_reviews"], 0)
        check = w.do("auditor", "verify-shop", {"shop": "tea"})
        self.assertTrue(check["valid"])
        self.assertEqual(check["deferred_reviews"], 1)
        # 独立确认该消费属于旧经营期后，只计入旧期贡献
        w.at += 10
        w.do("order-feed", "register-delivery", {
            "id": "purchase-confirm", "shop": "tea", "customer": "customer-unclear",
            "service": "visit", "completed": w.at - 400,
        })
        proof = w.do("order-feed", "attribute-review", {
            "id": "confirm-unclear", "review": "review-unclear", "delivery": "purchase-confirm",
            "period": "p1-tea", "basis": "独立渠道取得交接前的消费记录",
        })
        self.assertEqual(proof["period"], "p1-tea")
        self.assertEqual(w.do("auditor", "score", {"shop": "tea", "period": "p1-tea"})["counted_reviews"], 2)
        self.assertEqual(w.do("auditor", "score", {"shop": "tea"})["counted_reviews"], 0)
        w.reject("state", "order-feed", "attribute-review", {
            "id": "repeat", "review": "review-unclear", "delivery": "purchase-confirm",
            "period": "p1-tea", "basis": "重复确认",
        })

    def test_new_owner_cannot_see_old_investigation_material_or_ack_old_notice(self):
        w = self.world
        review, case, ruling = w.ruled(True)
        w.publish("old-publication")
        w.at += 5
        notice = w.do("auditor", "issue-notice", {"id": "old-notice", "publication": "old-publication",
                                                   "expected": w.do("auditor", "score", {"shop": "tea"})["published"]})
        w.at += 100
        self.handover()
        self.add_seller("seller-b", "merchant-c")
        w.at += 1
        # 旧店主仍可确认属于自己经营期的通知
        self.assertFalse(w.do("seller", "ack-notice", {"id": notice["id"], "digest": notice["digest"]})["replayed"])
        # 新店主不得读取旧案件材料或旧通知，也不应被要求确认
        w.reject("permissions", "seller-b", "case", {"id": case["id"]})
        w.reject("permissions", "seller-b", "notice", {"id": notice["id"]})
        w.reject("permissions", "seller-b", "ack-notice", {"id": notice["id"], "digest": notice["digest"]})
        self.assertEqual(w.do("seller-b", "notices", {"shop": "tea"})["items"], [])
        self.assertEqual(w.do("seller", "notices", {"shop": "tea"})["items"][0]["id"], notice["id"])
        self.assertEqual(w.do("seller-b", "appeals", {"shop": "tea"})["items"], [])
        # 新店主只看到自己的空评分，旧公开查询仍可验证
        self.assertEqual(w.do("seller-b", "score", {"shop": "tea"})["period"], "tea-second")
        w.reject("permissions", "seller-b", "score", {"shop": "tea", "period": "p1-tea"})
        w.reject("permissions", "seller-b", "score-history", {"shop": "tea", "period": "p1-tea"})
        self.assertEqual(w.do("seller", "export-score", {"id": "old-publication"})["publication"]["score"]["counted_reviews"], 2)

    def test_old_merchant_can_still_judge_appeal_and_late_case_after_handover(self):
        w = self.world
        review, case, ruling = w.ruled(True)
        w.publish("old-publication")
        w.at += 5
        appeal = w.do("review-feed", "submit-appeal", {
            "id": "old-appeal", "case": case["id"], "review": review["id"], "reason": "补充交接前的来源记录",
        })
        w.at += 100
        self.handover()
        self.add_seller("seller-b", "merchant-c")
        w.at += 5
        # 旧案续办仍由有权主体处理，且不受新经营期干扰
        decided = w.do("appeal-judge", "decide-appeal", {
            "id": appeal["id"], "original": ruling["digest"], "action": "reinstate", "basis": "独立复核维持原消费事实",
        })
        self.assertEqual(decided["decision"], "reinstate")
        self.assertEqual(w.do("auditor", "score", {"shop": "tea", "period": "p1-tea"})["counted_reviews"], 3)
        self.assertEqual(w.do("auditor", "score", {"shop": "tea", "period": "tea-second"})["counted_reviews"], 0)
        # 新店主不能看到旧案的申诉
        self.assertEqual(w.do("seller-b", "appeals", {"shop": "tea"})["items"], [])

    def test_current_score_uses_only_current_period_facts(self):
        w = self.world
        w.receive("old", stars=1, verified=True)
        w.publish("old-publication")
        w.at += 100
        self.handover()
        w.at += 1
        w.do("order-feed", "register-delivery", {
            "id": "purchase-new", "shop": "tea", "customer": "customer-new",
            "service": "visit", "completed": w.at,
        })
        w.do("review-feed", "receive-review", {
            "id": "review-new", "shop": "tea", "customer": "customer-new", "service": "visit",
            "stars": 5, "comment": "交接后的合成消费", "observed": w.at,
            "delivery": "purchase-new",
        })
        current = w.do("auditor", "score", {"shop": "tea"})
        self.assertEqual(current["period"], "tea-second")
        self.assertEqual(current["counted_reviews"], 1)
        self.assertEqual(current["rating"], "5.00")
        historical = w.do("auditor", "score", {"shop": "tea", "period": "p1-tea"})
        self.assertEqual(historical["counted_reviews"], 1)
        self.assertEqual(historical["rating"], "1.00")
        w.publish("new-publication")
        self.assertNotEqual(w.do("auditor", "export-score", {"id": "old-publication"})["digest"],
                            w.do("auditor", "export-score", {"id": "new-publication"})["digest"])
        self.assertEqual(w.do("auditor", "score-history", {"shop": "tea", "period": "tea-second"})["items"][0]["id"],
                         "new-publication")

    def test_period_packet_and_reweight_stay_within_one_tenure(self):
        w = self.world
        review, case, _ = w.ruled(True)
        w.publish("old-publication")
        packet = w.do("auditor", "case-packet", {"case": case["id"]})
        self.assertEqual(packet["packet"]["case"]["period"], "p1-tea")
        self.assertEqual(packet["packet"]["publications"][0]["period"], "p1-tea")
        self.assertEqual(verify_packet({"packet": packet["packet"], "expected": packet["digest"],
                                        "period": "p1-tea"})["reviews"], 1)
        w.at += 100
        self.handover()
        w.at += 1
        w.do("admin", "install-policy", {**DEFAULT, "revision": 2, "proof_weight": 6})
        w.reject("limit", "investigator", "preview-reweight", {"shop": "tea"})
        # 不能把旧期评价混入新期重核范围
        w.reject("scope", "investigator", "preview-reweight", {"shop": "tea", "reviews": [review["id"]]})
        preview_old = w.do("investigator", "preview-reweight", {"shop": "tea", "period": "p1-tea"})
        self.assertEqual(preview_old["period"], "p1-tea")
        self.assertTrue(preview_old["checks"])
