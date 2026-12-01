"""保存可撤回的单条评价权重及其不可变变化序列。"""
from . import rules
from .contract import require, score


def apply(desk, review, at, weight, reason, policy=None):
    period = review["period"]
    require(period is not None, "integrity", "评价缺少经营期归属")
    if policy is None:
        policy = rules.latest(desk, at)["revision"]
    previous = desk.row("SELECT * FROM effects WHERE review=?", review["id"])
    before = previous["weight"] if previous else 0
    if previous:
        require(previous["changed"] <= at, "time", "评价处置时点不能倒退")
        if (before, previous["reason"], previous["policy"]) == (weight, reason, policy):
            return previous
    version = previous["version"] + 1 if previous else 1
    desk.change("""
        INSERT INTO effects VALUES(?,?,?,?,?,?,?)
        ON CONFLICT(review) DO UPDATE SET weight=excluded.weight,reason=excluded.reason,
        changed=excluded.changed,version=excluded.version,policy=excluded.policy
        """, review["id"], weight, review["stars"], reason, at, version, policy)
    desk.change("""
        INSERT INTO score_events(shop,review,before_weight,after_weight,stars,reason,recorded,version,policy,period)
        VALUES (?,?,?,?,?,?,?,?,?,?)
        """, review["shop"], review["id"], before, weight, review["stars"], reason, at, version, policy, period)
    return {"review": review["id"], "weight": weight, "stars": review["stars"], "period": period,
            "reason": reason, "changed": at, "version": version, "policy": policy}


def normal(desk, row, evidence, rule, at):
    verified = evidence["purchase"] == "verified"
    weight = rule["proof_weight"] if verified else rule["unverified_weight"]
    return apply(desk, row, at, weight, "purchase-verified" if verified else "purchase-unverified", rule["revision"])


def apply_if_attributed(desk, review, at, weight, reason, policy=None):
    """未确认经营期归属的评价暂不作为已核贡献，不计入任何经营期评分。"""
    if review["period"] is None:
        return None
    return apply(desk, review, at, weight, reason, policy)


def normal_if_attributed(desk, row, evidence, rule, at):
    if row["period"] is None:
        return None
    return normal(desk, row, evidence, rule, at)


def projection(desk, shop, period, cursor):
    """按经营期汇总到游标为止的实际贡献，旧期与当前期互不串算。"""
    data = desk.row("""
        SELECT COALESCE(SUM((after_weight-before_weight)*stars),0) AS weighted,
            COALESCE(SUM(after_weight-before_weight),0) AS weight,
            COUNT(*) AS revisions
        FROM score_events WHERE shop=? AND period=? AND seq<=?
        """, shop, period, cursor)
    counted = desk.scalar("""
        SELECT COUNT(*) FROM (
            SELECT review,SUM(after_weight-before_weight) AS net
            FROM score_events WHERE shop=? AND period=? AND seq<=? GROUP BY review HAVING net>0
        )
        """, shop, period, cursor)
    return {**data, "counted_reviews": counted, "rating": score(data["weighted"], data["weight"])}
