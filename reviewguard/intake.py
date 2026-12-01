"""受理本地履约凭据和评价，限制跨商家、跨订单双重记账。"""
import json

from . import assess, effects, periods, rules
from .contract import array, choice, encode, fields, fingerprint, key, number, require, text


def delivery(desk, actor, at, body):
    fields(body, ("id", "shop", "customer", "service", "completed"))
    id_value = key(body["id"], "消费凭据")
    shop = desk.shop(body["shop"])
    actor.scope(shop["id"])
    periods.require_shop_independent(desk, actor, shop["id"])
    completed = number(body["completed"], "履约时刻", 0, at)
    period = periods.at_time(desk, shop["id"], completed)
    fact = {
        "shop": shop["id"], "customer": key(body["customer"], "消费者代号"),
        "service": key(body["service"], "服务代号"), "completed": completed,
    }
    existing = desk.row("SELECT * FROM deliveries WHERE id=?", id_value)
    if existing:
        require(existing["source"] == actor.id and all(existing[k] == v for k, v in fact.items()),
                "conflict", "同一消费凭据编号已被绑定")
        return {"id": id_value, "state": existing["state"], "period": existing["period"], "replayed": True}
    desk.change("INSERT INTO deliveries VALUES (?,?,?,?,?,?,?,?,?)", id_value, fact["shop"], fact["customer"],
                fact["service"], completed, at, actor.id, "confirmed", period["id"])
    desk.event(actor, at, "register-delivery", id_value, shop=fact["shop"], period=period["id"])
    return {"id": id_value, "state": "confirmed", "period": period["id"], "replayed": False}


def _normalize_review(body, at):
    fields(body, ("id", "shop", "customer", "service", "stars", "comment", "observed"), ("delivery",))
    return {
        "id": key(body["id"], "评价"),
        "shop": key(body["shop"], "商家"),
        "customer": key(body["customer"], "消费者代号"),
        "service": key(body["service"], "服务代号"),
        "stars": number(body["stars"], "星级", 1, 5),
        "comment": text(body["comment"], "评价", 2000),
        "observed": number(body["observed"], "评价时点", 0, at),
        "delivery": key(body["delivery"], "消费凭据") if body.get("delivery") is not None else None,
    }


def _validate_purchase(desk, review, rule):
    if review["delivery"] is not None:
        require(assess.purchase(desk, review, rule) == "verified", "purchase",
                "消费凭据的身份、商家、服务、状态或时限与评价不符")
        require(desk.scalar("SELECT 1 FROM reviews WHERE delivery=?", review["delivery"]) is None,
                "duplicate", "消费凭据已用于另一评价")


def _period_for(desk, review):
    """以可核实的消费时刻确定实际经营归属，迟来评价不按收件日改期。

    有独立消费凭据时按凭据归属；没有凭据、且评价发生在最近交接之后时，
    无法确证消费属于哪一经营期，暂缓计入已核贡献。
    """
    if review["delivery"] is not None:
        item = desk.row("SELECT period,shop,customer,service FROM deliveries WHERE id=?", review["delivery"])
        if item and (item["shop"], item["customer"], item["service"]) == (
                review["shop"], review["customer"], review["service"]):
            return item["period"], "confirmed"
    rows = periods.for_shop(desk, review["shop"])
    if len(rows) > 1 and review["observed"] >= rows[1]["starts"]:
        return None, "deferred"
    return periods.at_time(desk, review["shop"], review["observed"])["id"], "confirmed"


def _receive(desk, actor, at, review, rule):
    actor.scope(review["shop"])
    periods.require_shop_independent(desk, actor, review["shop"])
    stamp = fingerprint(review)
    existing = desk.row("SELECT * FROM reviews WHERE id=?", review["id"])
    if existing:
        require(existing["fingerprint"] == stamp and existing["origin"] == actor.id, "conflict", "评价不能按原编号换内容或来源")
        return {"id": review["id"], "replayed": True, "shop": review["shop"],
                "fingerprint": stamp, "period": existing["period"],
                "deferred": existing["period"] is None}
    _validate_purchase(desk, review, rule)
    period, state = _period_for(desk, review)
    desk.change("""
        INSERT INTO reviews(id,shop,delivery,customer,service,stars,comment,observed,recorded,origin,
                            fingerprint,period,period_state)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, review["id"], review["shop"], review["delivery"], review["customer"], review["service"],
                review["stars"], review["comment"], review["observed"], at, actor.id, stamp, period, state)
    desk.event(actor, at, "receive-review", review["id"], shop=review["shop"], fingerprint=stamp,
               period=period, deferred=state == "deferred")
    return {"id": review["id"], "replayed": False, "shop": review["shop"],
            "fingerprint": stamp, "period": period, "deferred": state == "deferred"}


def _review(desk, id_value):
    return desk.find("SELECT * FROM reviews WHERE id=?", (key(id_value, "评价"),), "评价")


def _finish(desk, result, at, rule):
    row = _review(desk, result["id"])
    if not result["replayed"]:
        found = assess.save(desk, row, rule, at)
        impact = effects.normal_if_attributed(desk, row, json.loads(found["evidence"]), rule, at)
    else:
        found = assess.latest(desk, row["id"])
        impact = desk.row("SELECT * FROM effects WHERE review=?", row["id"])
    return {**result, "assessment": found["id"],
            "weight": impact["weight"] if impact else 0}


def receive(desk, actor, at, body):
    policy = rules.latest(desk, at)
    item = _normalize_review(body, at)
    return _finish(desk, _receive(desk, actor, at, item, policy), at, policy)


def receive_batch(desk, actor, at, body):
    fields(body, ("id", "reviews"))
    id_value = key(body["id"], "批次")
    reviews = [_normalize_review(item, at) for item in array(body["reviews"], "评价来件", 1, 200)]
    ids = {item["id"] for item in reviews}
    require(len(ids) == len(reviews), "duplicate", "批次内评价编号重复")
    reviews.sort(key=lambda item: item["id"])
    digest = fingerprint(reviews)
    prior = desk.row("SELECT * FROM batches WHERE id=?", id_value)
    if prior:
        require(prior["actor"] == actor.id and prior["digest"] == digest, "conflict", "批次已绑定另一来件")
        return {**json.loads(prior["result"]), "replayed": True}
    rule = rules.latest(desk, at)
    accepted = [_receive(desk, actor, at, row, rule) for row in reviews]
    results = [_finish(desk, row, at, rule) for row in accepted]
    result = {"id": id_value, "digest": digest, "items": results}
    desk.change("INSERT INTO batches VALUES (?,?,?,?)", id_value, actor.id, digest, encode(result))
    desk.event(actor, at, "receive-batch", id_value, count=len(results), digest=digest)
    return {**result, "replayed": False}


def correct_delivery(desk, actor, at, body):
    fields(body, ("id", "delivery", "state", "reason"))
    id_value = key(body["id"], "更正")
    delivery_id = key(body["delivery"], "履约凭据")
    item = desk.find("SELECT * FROM deliveries WHERE id=?", (delivery_id,), "履约凭据")
    actor.scope(item["shop"])
    periods.require_period_independent(desk, actor, item["shop"], item["period"])
    state = choice(body["state"], ("revoked", "confirmed"), "履约事实")
    reason = text(body["reason"], "更正依据")
    snapshot = {"delivery": delivery_id, "state": state, "reason": reason}
    former = desk.row("SELECT * FROM delivery_corrections WHERE id=?", id_value)
    if former:
        require(former["actor"] == actor.id and former["body"] == encode(snapshot),
                "conflict", "更正编号已绑定其他依据")
        return {"id": id_value, **snapshot, "replayed": True}
    prior_at = desk.scalar("SELECT MAX(recorded) FROM delivery_corrections WHERE delivery=?", delivery_id)
    require(at >= (item["recorded"] if prior_at is None else prior_at), "time", "更正时点不能倒退")
    require(state != item["state"], "decision", "来件没有改变履约凭据的状态")
    desk.change("INSERT INTO delivery_corrections VALUES (?,?,?,?,?,?)",
                id_value, delivery_id, state, actor.id, at, encode(snapshot))
    desk.change("UPDATE deliveries SET state=? WHERE id=?", state, delivery_id)
    review = desk.row("SELECT * FROM reviews WHERE delivery=?", delivery_id)
    if review and review["period"] is not None:
        rule = rules.latest(desk, at)
        assessment = assess.save(desk, review, rule, at)
        effect = desk.find("SELECT reason FROM effects WHERE review=?", (review["id"],), "已计影响")
        if effect["reason"] != "case-excluded":
            effects.normal_if_attributed(desk, review, json.loads(assessment["evidence"]), rule, at)
    desk.event(actor, at, "correct-delivery", id_value, shop=item["shop"], delivery=delivery_id, state=state)
    return {"id": id_value, **snapshot, "replayed": False}


def attribute_review(desk, actor, at, body):
    """对暂缓归属的迟来评价，凭独立消费凭据确认实际经营期后计入其贡献。"""
    fields(body, ("id", "review", "delivery", "period", "basis"))
    id_value = key(body["id"], "归属确认")
    review = _review(desk, body["review"])
    actor.scope(review["shop"])
    periods.require_shop_independent(desk, actor, review["shop"])
    period = periods.find(desk, body["period"])
    require(period["shop"] == review["shop"], "scope", "经营期不属于本商家")
    delivery = desk.find("SELECT * FROM deliveries WHERE id=?", (key(body["delivery"], "消费凭据"),), "消费凭据")
    basis = text(body["basis"], "归属确认依据")
    require(delivery["shop"] == review["shop"] and delivery["customer"] == review["customer"]
            and delivery["service"] == review["service"] and delivery["state"] == "confirmed",
            "purchase", "消费凭据的身份、商家、服务或状态与评价不符")
    require(delivery["period"] == period["id"], "decision", "消费凭据不能证明该经营期")
    snapshot = {"id": id_value, "review": review["id"], "delivery": delivery["id"],
                "period": period["id"], "basis": basis}
    stamp = fingerprint(snapshot)
    existing = desk.row("SELECT * FROM period_attributions WHERE id=?", id_value)
    if existing:
        require(existing["digest"] == stamp and existing["actor"] == actor.id,
                "conflict", "归属确认编号已绑定其他事实")
        return {"id": id_value, "review": review["id"], "period": period["id"], "replayed": True}
    require(review["period"] is None and review["delivery"] is None, "state", "该评价已有经营期归属")
    require(at >= review["recorded"] and at >= delivery["recorded"], "time", "归属确认不能早于既有事实")
    require(not desk.scalar("SELECT 1 FROM reviews WHERE delivery=?", delivery["id"]),
            "duplicate", "消费凭据已用于另一评价")
    desk.change("INSERT INTO period_attributions VALUES (?,?,?,?,?,?,?,?)",
                id_value, review["id"], period["id"], delivery["id"], basis, actor.id, at, stamp)
    desk.change("UPDATE reviews SET delivery=?,period=?,period_state='confirmed' WHERE id=?",
                delivery["id"], period["id"], review["id"])
    review = _review(desk, review["id"])
    rule = rules.latest(desk, at)
    assessment = assess.save(desk, review, rule, at)
    impact = effects.normal(desk, review, json.loads(assessment["evidence"]), rule, at)
    desk.event(actor, at, "attribute-review", id_value, review=review["id"], period=period["id"],
               delivery=delivery["id"], digest=stamp)
    return {"id": id_value, "review": review["id"], "period": period["id"],
            "weight": impact["weight"], "replayed": False}


def show_review(desk, actor, _at, body):
    fields(body, ("review",))
    row = _review(desk, body["review"])
    actor.scope(row["shop"])
    if actor.role == "seller":
        require(row["period"] in periods.seller_periods(desk, actor, row["shop"]),
                "permissions", "该评价不属于本经办组织的经营期")
    effect = desk.find("SELECT * FROM effects WHERE review=?", (row["id"],), "已计影响")
    result = {k: row[k] for k in ("id", "shop", "service", "stars", "observed", "recorded",
                                  "fingerprint", "period", "period_state")}
    return {**result, "weight": effect["weight"], "reason": effect["reason"]}
