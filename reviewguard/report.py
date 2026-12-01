"""按经办范围提供复核任务、评分变动及履约证据的解释。"""
import json

from . import assess, cases, periods, publication, rules
from .contract import choice, fields, fingerprint, key, number, require


def _period(desk, body, shop, at, actor=None):
    if "period" in body:
        row = periods.find(desk, body["period"])
        require(row["shop"] == shop, "scope", "经营期不属于本商家")
        if actor is not None and actor.role == "seller":
            periods.seller_period(desk, actor, shop, row["id"])
        return row["id"]
    if actor is not None and actor.role == "seller":
        rows = periods.seller_periods(desk, actor, shop)
        require(len(rows) == 1, "scope", "该商家有多个经营期，需要指明所办理的经营期")
        return next(iter(rows))
    return periods.open_for(desk, shop)["id"]


def _case_state(desk, target):
    return desk.row("""
        SELECT c.id AS case_id,c.status,r.disposition FROM cases c JOIN case_reviews r ON r.case_id=c.id
        WHERE r.review=? AND c.status IN ('open','ruled') ORDER BY c.opened DESC,c.id DESC LIMIT 1
    """, target)


def review_queue(desk, actor, at, body):
    fields(body, ("shop",), ("state", "after", "limit", "period"))
    shop = desk.shop(body["shop"])["id"]
    actor.scope(shop)
    period = _period(desk, body, shop, at, actor)
    state = body.get("state")
    if state is not None:
        choice(state, ("unreviewed", "open", "excluded", "closed", "clear"), "处置状态")
    limit = number(body.get("limit", 30), "页长", 1, 100)
    after = key(body["after"], "游标") if "after" in body else ""
    rule = rules.latest(desk, at)
    records = []
    while True:
        rows = desk.rows("""
            SELECT q.*,e.reason,e.weight FROM reviews q LEFT JOIN effects e ON q.id=e.review
            WHERE q.shop=? AND q.period=? AND q.id>? AND q.recorded<=? ORDER BY q.id LIMIT 100
        """, shop, period, after, at)
        for row in rows:
            progress = _case_state(desk, row["id"])
            current = assess.evaluate(desk, row, rule, at)
            if progress and progress["status"] == "open":
                marker = "open"
            elif row["reason"] == "case-excluded":
                marker = "excluded"
            elif progress:
                marker = "closed"
            else:
                marker = "unreviewed" if current["requires_review"] else "clear"
            if state is None or state == marker:
                records.append({
                    "review": row["id"], "state": marker, "policy": rule["revision"],
                    "purchase": current["purchase"], "signals": current["signals"],
                    "weight": row["weight"] or 0, "case": progress["case_id"] if progress else None,
                })
            if len(records) > limit:
                return {"shop": shop, "period": period, "items": records[:limit], "next": records[limit-1]["review"]}
        if len(rows) < 100:
            return {"shop": shop, "period": period, "items": records, "next": None}
        after = rows[-1]["id"]


def delivery_history(desk, actor, _at, body):
    fields(body, ("delivery",), ("limit", "after"))
    target = key(body["delivery"], "履约凭据")
    row = desk.find("SELECT * FROM deliveries WHERE id=?", (target,), "消费履约凭据")
    actor.scope(row["shop"])
    limit = number(body.get("limit", 30), "页长", 1, 100)
    after = key(body["after"], "游标") if "after" in body else ""
    result = desk.rows("""
        SELECT id,state,actor,recorded,body FROM delivery_corrections
        WHERE delivery=? AND id>? ORDER BY id LIMIT ?
    """, target, after, limit+1)
    corrections = [
        {**{field: item[field] for field in ("id", "state", "actor", "recorded")},
         "reason": json.loads(item["body"])["reason"]}
        for item in result[:limit]
    ]
    review = desk.scalar("SELECT id FROM reviews WHERE delivery=?", target)
    if review is None:
        linked = desk.scalar("SELECT review FROM period_attributions WHERE delivery=?", target)
        review = linked
    return {"delivery": target, "shop": row["shop"], "period": row["period"], "state": row["state"],
            "review": review, "corrections": corrections,
            "next": corrections[-1]["id"] if len(result)>limit else None}


def proof_comparison(desk, actor, at, body):
    fields(body, ("id",))
    case = cases.load(desk, actor, body["id"])
    rule = rules.latest(desk, at)
    checks = []
    for item in cases._required_evidence(desk, case["id"]):
        row = assess._load(desk, actor, item["review"])
        current = assess.evaluate(desk, row, rule, at)
        digest = fingerprint(current)
        checks.append({
            "review": row["id"], "period": row["period"], "captured": item["digest"], "current": digest,
            "changed": item["digest"] != digest, "purchase": current["purchase"],
            "still_requires_review": current["requires_review"],
        })
    return {"case": case["id"], "period": case["period"], "status": case["status"],
            "current_policy": rule["revision"],
            "checks": checks, "requires_refresh": case["status"] == "open"
            and (case["policy"] != rule["revision"] or any(c["changed"] for c in checks))}


def score_trace(desk, actor, _at, body):
    fields(body, ("review",), ("after", "limit"))
    review = assess._load(desk, actor, body["review"])
    limit = number(body.get("limit", 30), "页长", 1, 100)
    after = number(body.get("after", 0), "游标")
    row = desk.row("SELECT version,weight,reason FROM effects WHERE review=?", review["id"])
    current = publication.head(desk, review["shop"], review["period"]) if review["period"] else None
    items = desk.rows("""
        SELECT seq,recorded,version,before_weight,after_weight,reason
        FROM score_events WHERE review=? AND seq>? ORDER BY seq LIMIT ?
    """, review["id"], after, limit+1)
    through = current["cursor"] if current else 0
    displayed = [
        {**change, "difference": change["after_weight"] - change["before_weight"],
         "in_latest_publication": change["seq"] <= through}
        for change in items[:limit]
    ]
    return {"review": review["id"], "shop": review["shop"], "period": review["period"],
            "current": row, "items": displayed,
            "next": displayed[-1]["seq"] if len(items) > limit else None}


def source_trace(desk, actor, _at, body):
    fields(body, ("review",))
    target = assess._load(desk, actor, body["review"])
    source = desk.row("""
        SELECT r.stream,r.seq,i.edition,i.received,i.digest,s.owner
        FROM source_reviews r JOIN source_imports i ON i.stream=r.stream AND i.seq=r.seq
        JOIN source_streams s ON s.id=r.stream WHERE r.review=?
    """, target["id"])
    order = desk.row("""
        SELECT r.stream,r.seq,i.edition,i.received,i.digest,s.owner
        FROM source_deliveries r JOIN source_imports i ON i.stream=r.stream AND i.seq=r.seq
        JOIN source_streams s ON s.id=r.stream WHERE r.delivery=?
    """, target["delivery"]) if target["delivery"] else None
    return {
        "review": target["id"], "review_digest": target["fingerprint"],
        "recorded": target["recorded"],
        "review_source": source or {"stream": None, "owner": target["origin"]},
        "delivery_source": order,
    }


def purchase_changes(desk, actor, _at, body):
    fields(body, ("shop",), ("after", "limit", "state"))
    shop = desk.shop(body["shop"])["id"]
    actor.scope(shop)
    start = key(body["after"], "更正游标") if "after" in body else ""
    limit = number(body.get("limit", 30), "页长", 1, 100)
    status = choice(body["state"], ("confirmed","revoked"), "更正状态") if "state" in body else None
    rows = desk.rows("""
        SELECT c.id,c.state,c.delivery,c.recorded,r.id AS review,d.state AS current
        FROM delivery_corrections c JOIN deliveries d ON d.id=c.delivery
        LEFT JOIN reviews r ON r.delivery=d.id WHERE d.shop=? AND c.id>?
        AND (? IS NULL OR c.state=?) ORDER BY c.id LIMIT ?
    """, shop, start, status, status, limit+1)
    results = rows[:limit]
    return {"shop": shop, "items": results, "next": results[-1]["id"] if len(rows)>limit else None}
