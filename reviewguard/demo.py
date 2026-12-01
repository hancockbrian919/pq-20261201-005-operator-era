"""从独立合成事实开始办理异常发现、裁决、发布及申诉。"""
import tempfile
from pathlib import Path

from . import publication, rules
from .audit import verify_segment
from .cli import operate
from .contract import Rejected, encode, require
from .ledger import Desk


def bootstrap(root, at):
    Desk.create(root, {"admin": "admin", "organization": "trust-desk"})
    with Desk(root) as desk:
        def command(name, data):
            return operate(desk, "admin", name, data, at)

        command("install-policy", rules.DEFAULT)
        command("add-shop", {"id": "tea", "organization": "merchant-a", "name": "合成街角茶馆"})
        command("add-shop", {"id": "bread", "organization": "merchant-b", "name": "合成河边面包房"})
        for id_value, organization, role, shop in (
            ("order-feed", "fulfillment", "intake", None),
            ("review-feed", "community", "intake", None),
            ("legacy-feed", "legacy-records", "intake", None),
            ("source-check", "source-verification", "intake", None),
            ("investigator", "intake-audit", "investigator", None),
            ("judge", "review-board", "adjudicator", None),
            ("appeal-judge", "second-board", "adjudicator", None),
            ("auditor", "accounting", "auditor", None),
            ("seller", "merchant-a", "seller", "tea"),
        ):
            body = {"id": id_value, "organization": organization, "role": role}
            if shop:
                body["shop"] = shop
            command("add-member", body)


def exercise(root):
    time = 10_000
    bootstrap(root, time)
    with Desk(root) as desk:
        def run(actor, command, data=None):
            return operate(desk, actor, command, data or {}, time)

        for index in range(3):
            run("order-feed", "register-delivery", {
                "id": f"purchase-{index}", "shop": "tea", "customer": f"viewer-{index}",
                "service": "drink", "completed": time - 60,
            })
        current = [
            {"id": f"review-{index}", "shop": "tea", "customer": f"viewer-{index}", "service": "drink",
             "stars": stars, "comment": "合成服务体验，等候时间较长", "observed": time,
             "delivery": f"purchase-{index}"}
            for index, stars in enumerate((1, 3, 5))
        ]
        received = run("review-feed", "receive-batch", {"id": "first-intake", "reviews": current})
        require(all(item["weight"] == 4 for item in received["items"]), "demo", "已核评价权重不符")
        queue = run("investigator", "review-queue", {"shop": "tea"})
        require(all("similar-evidence" in item["signals"] for item in queue["items"]),
                "demo", "相似线索没有进入复核")
        initial = run("auditor", "score", {"shop":"tea"})
        first = run("auditor", "publish-score", {
            "id": "initial", "shop": "tea", "cursor": initial["cursor"], "previous": None,
        })
        time += 10
        opened = run("investigator", "open-case", {
            "id": "verify-cluster", "shop":"tea", "reviews": [item["id"] for item in current],
            "purpose": "检查同一时间段的相似来件",
        })
        require(run("auditor", "score", {"shop":"tea"})["cursor"] == initial["cursor"],
                "demo", "仅有相似性时不应改动评分")
        verified = run("source-check", "submit-evidence", {
            "id": "individual-proof", "case": opened["id"], "review": "review-1",
            "review_digest": received["items"][1]["fingerprint"], "kind": "source-disavowed",
            "observed": time, "note": "演练来件的来源核验回报",
        })
        decisions = []
        for captured in opened["evidence"]:
            target = captured["review"]
            item = {"review": target, "evidence": captured["digest"], "action": "retain",
                    "basis": "legitimate", "note": "对该条核查后独立确认"}
            if target == "review-1":
                item.update(action="exclude", basis="verified-ineligible", source=verified["digest"])
            decisions.append(item)
        adjudicated = run("judge", "rule-case", {"id": opened["id"], "decisions": decisions})
        interim = run("auditor", "score", {"shop":"tea"})
        require(interim["counted_reviews"] == 2 and interim["weight"] == 8,
                "demo", "裁决没有准确影响单条评价")
        middle = run("auditor", "publish-score", {
            "id": "after-ruling", "shop": "tea", "cursor": interim["cursor"], "previous": first["digest"],
        })
        time += 12
        appeal = run("review-feed", "submit-appeal", {
            "id": "clarification", "case": opened["id"], "review": "review-1", "reason": "取得新的来源核验记录",
        })
    with Desk(root) as desk:
        run("appeal-judge", "decide-appeal", {
            "id": appeal["id"], "original": adjudicated["digest"], "action": "reinstate",
            "basis": "独立复核确认原来件应恢复计分，消费依据仍匹配",
        })
        final = run("auditor", "score", {"shop":"tea"})
        require(final["weighted"] == initial["weighted"] and final["counted_reviews"] == 3,
                "demo", "申诉复核未恢复原评价贡献")
        last = run("auditor", "publish-score", {
            "id": "after-appeal", "shop": "tea", "cursor": final["cursor"], "previous": middle["digest"],
        })
        historical = run("seller", "export-score", {"id": middle["id"]})
        proof = publication.verify({"envelope": historical, "expected": middle["digest"], "shop":"tea"})
        require(proof["score"]["counted_reviews"] == 2, "demo", "更正改写了旧评分")
        journal = run("auditor", "audit-segment")
        end = verify_segment(journal["segment"])
        audit = run("auditor", "verify-shop", {"shop":"tea"})
        require(audit["valid"] and audit["journal"] == end, "demo", "历史账或审计链未通过独立核验")
        old_cursor = final["cursor"]
        # 交接前立案、交接后才到齐证据的案件仍由有权主体续办
        time += 20
        legacy_review = run("review-feed", "receive-review", {
            "id": "review-legacy", "shop": "tea", "customer": "viewer-legacy", "service": "drink",
            "stars": 2, "comment": "交接前立案的旧期来件", "observed": time,
        })
        legacy_case = run("investigator", "open-case", {
            "id": "legacy-case", "shop": "tea", "reviews": [legacy_review["id"]],
            "purpose": "交接前遗留的来件复核",
        })
        time += 5
        handover_at = time
        handed = run("auditor", "handover-shop", {
            "id": "tea-second", "shop": "tea", "operator": "merchant-c",
            "effective": handover_at, "basis": "同址独立交接协议与现场确认",
        })
        require(handed["starts"] == handover_at, "demo", "交接边界未按独立确认落实")
        run("admin", "add-member", {
            "id": "seller-new", "organization": "merchant-c", "role": "seller", "shop": "tea",
        })
        blank = run("auditor", "score", {"shop": "tea"})
        require(blank["period"] == handed["id"] and blank["counted_reviews"] == 0,
                "demo", "新经营期不应继承旧期评分")
        require(run("seller-new", "score", {"shop": "tea"})["counted_reviews"] == 0,
                "demo", "新店主只应看到本经营期的评分")
        try:
            run("seller-new", "case", {"id": legacy_case["id"]})
            raise AssertionError("新店主不应读取旧经营期案件")
        except Rejected:
            pass
        # 交接前消费、交接后才到的旧评价：凭消费凭据仍归旧经营期
        run("legacy-feed", "register-delivery", {
            "id": "purchase-late", "shop": "tea", "customer": "viewer-late",
            "service": "drink", "completed": handover_at - 30,
        })
        time += 5
        late = run("legacy-feed", "receive-review", {
            "id": "review-late", "shop": "tea", "customer": "viewer-late", "service": "drink",
            "stars": 5, "comment": "迟到提交的旧期合成消费", "observed": time,
            "delivery": "purchase-late",
        })
        require(late["period"] == "p1-tea", "demo", "迟来旧评价应仍归旧经营期")
        require(run("auditor", "score", {"shop": "tea"})["counted_reviews"] == 0,
                "demo", "迟来旧评价不应改变新经营者当前评分")
        require(run("auditor", "score", {"shop": "tea", "period": "p1-tea"})["counted_reviews"] == 5,
                "demo", "旧经营期证据没有计入历史评分")
        # 无法确证归属的迟到来件暂缓，确认后只计入旧期贡献
        unclear = run("review-feed", "receive-review", {
            "id": "review-unclear", "shop": "tea", "customer": "viewer-unclear", "service": "drink",
            "stars": 4, "comment": "无独立凭据的迟到来件", "observed": time,
        })
        require(unclear["deferred"], "demo", "无法确证归属的来件不应直接计分")
        run("order-feed", "register-delivery", {
            "id": "purchase-unclear", "shop": "tea", "customer": "viewer-unclear",
            "service": "drink", "completed": handover_at - 500,
        })
        confirmed = run("order-feed", "attribute-review", {
            "id": "confirm-unclear", "review": "review-unclear", "delivery": "purchase-unclear",
            "period": "p1-tea", "basis": "独立渠道核实交接前的消费凭据",
        })
        require(confirmed["period"] == "p1-tea", "demo", "确认归属后应计入旧经营期")
        require(run("auditor", "score", {"shop": "tea"})["counted_reviews"] == 0,
                "demo", "确认归属的旧期来件不应计入新期")
        # 交接前立案、交接后必须具备独立证据才能排除的旧案仍由有权主体续办
        time += 5
        legacy_proof = run("source-check", "submit-evidence", {
            "id": "legacy-proof", "case": legacy_case["id"], "review": legacy_review["id"],
            "review_digest": legacy_review["fingerprint"], "kind": "source-disavowed",
            "observed": time, "note": "交接后独立核验旧期来件来源",
        })
        legacy_ruling = run("judge", "rule-case", {
            "id": "legacy-case",
            "decisions": [{"review": legacy_review["id"], "evidence": legacy_case["evidence"][0]["digest"],
                           "action": "exclude", "basis": "verified-ineligible",
                           "source": legacy_proof["digest"], "note": "独立来源核验排除"}],
        })
        require(run("auditor", "score", {"shop": "tea"})["counted_reviews"] == 0,
                "demo", "旧期案件续办不应改变新期评分")
        require(run("auditor", "score", {"shop": "tea", "period": "p1-tea"})["counted_reviews"] == 5,
                "demo", "旧期案件续办应只影响旧期")
        # 历史公开查询按经营期区分，旧发布件仍可独立验真
        legacy_page = run("auditor", "score-history", {"shop": "tea", "period": "p1-tea"})
        initial_period = run("auditor", "export-score", {"id": "initial"})["publication"]["period"]
        require(initial_period == "p1-tea", "demo", "旧发布件应保留原经营期")
        require(any(row["id"] == "after-appeal" for row in legacy_page["items"]),
                "demo", "旧期发布历史不完整")
        require(run("auditor", "score-history", {"shop": "tea", "period": handed["id"]})["items"] == [],
                "demo", "新经营期不应有旧发布件")
        return {
            "before": initial["counted_reviews"], "after_exclusion": interim["counted_reviews"],
            "after_appeal": final["counted_reviews"], "publication": last["digest"],
            "old_publication": middle["digest"], "handover": handed["id"], "audited": end["seq"],
            "handover_at": handover_at, "old_cursor": old_cursor,
            "current_period": blank["period"], "old_period_reviews": 5,
        }


def main():
    with tempfile.TemporaryDirectory(prefix="review-integrity-") as folder:
        print(encode(exercise(Path(folder) / "desk")))


if __name__ == "__main__":
    main()
