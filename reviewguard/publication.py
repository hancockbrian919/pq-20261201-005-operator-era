"""从权重变化生成有版本和可离线核对的分经营期评分发布件。"""
import json

from . import effects, periods
from .contract import array, encode, fields, fingerprint, key, number, require, score, sha


def _period(desk, actor, shop, body):
    """商家经办只能就本组织经营的期间出件；其他角色按显式经营期或当前期办理。"""
    if "period" in body:
        period = periods.find(desk, body["period"])
        require(period["shop"] == shop, "scope", "经营期不属于本商家")
        if actor.role == "seller":
            periods.seller_period(desk, actor, shop, period["id"])
        return period["id"]
    if actor.role == "seller":
        rows = periods.seller_periods(desk, actor, shop)
        require(len(rows) == 1, "scope", "该商家有多个经营期，需要指明所办理的经营期")
        return next(iter(rows))
    return periods.open_for(desk, shop)["id"]


def head(desk, shop, period=None):
    if period is None:
        period = periods.open_for(desk, shop)["id"]
    return desk.row("SELECT * FROM releases WHERE shop=? AND period=? ORDER BY cursor DESC LIMIT 1", shop, period)


def last_event(desk, shop, period=None):
    if period is None:
        period = periods.open_for(desk, shop)["id"]
    return desk.scalar("SELECT MAX(seq) FROM score_events WHERE shop=? AND period=?", shop, period) or 0


def _bound(desk, shop, period, cursor):
    if cursor:
        event = desk.find("SELECT shop,period FROM score_events WHERE seq=?", (cursor,), "评分游标")
        require(event["shop"] == shop and event["period"] == period, "scope", "评分游标不属于本经营期")


def current(desk, actor, _at, body):
    fields(body, ("shop",), ("period",))
    shop = desk.shop(body["shop"])["id"]
    actor.scope(shop)
    period = _period(desk, actor, shop, body)
    cursor = last_event(desk, shop, period)
    anchor = head(desk, shop, period)
    data = effects.projection(desk, shop, period, cursor)
    return {"shop": shop, "period": period, "cursor": cursor, **data,
            "published": anchor["digest"] if anchor else None,
            "unpublished_changes": cursor > (anchor["cursor"] if anchor else 0)}


def issue(desk, actor, at, body):
    fields(body, ("id", "shop", "cursor", "previous"), ("period",))
    id_value = key(body["id"], "发布编号")
    shop = desk.shop(body["shop"])
    actor.scope(shop["id"])
    periods.require_shop_independent(desk, actor, shop["id"])
    period = _period(desk, actor, shop["id"], body)
    cursor = number(body["cursor"], "评分游标", 1)
    prior = sha(body["previous"], "前次发布摘要") if body["previous"] is not None else None
    _bound(desk, shop["id"], period, cursor)
    previous = desk.row("SELECT * FROM releases WHERE id=?", id_value)
    if previous:
        require((previous["shop"], previous["cursor"], previous["prior"], previous["period"]) ==
                (shop["id"], cursor, prior, period), "conflict", "发布编号已经绑定其他承诺")
        return {"id": id_value, "digest": previous["digest"], "replayed": True}
    latest = head(desk, shop["id"], period)
    require(prior == (latest["digest"] if latest else None), "conflict", "前次发布已改变")
    require(cursor == last_event(desk, shop["id"], period), "stale", "尚有新的评价处置，请查当前评分")
    require(latest is None or (cursor > latest["cursor"] and at >= latest["recorded"]),
            "conflict", "评分发布没有推进")
    require(at >= (desk.scalar("SELECT MAX(recorded) FROM score_events WHERE shop=? AND period=? AND seq<=?",
                               shop["id"], period, cursor) or 0),
            "time", "发布早于评分事实")
    data = {
        "format": 2, "id": id_value, "shop": shop["id"], "period": period, "previous": prior,
        "cursor": cursor, "recorded": at, "score": effects.projection(desk, shop["id"], period, cursor),
    }
    checksum = fingerprint(data)
    desk.change("INSERT INTO releases VALUES (?,?,?,?,?,?,?,?)", id_value, shop["id"], prior,
                cursor, at, checksum, encode(data), period)
    desk.event(actor, at, "publish-score", id_value, shop=shop["id"], period=period,
               cursor=cursor, digest=checksum)
    return {"id": id_value, "digest": checksum, "period": period, "replayed": False}


def verify(body):
    fields(body, ("envelope", "expected"), ("shop", "period"))
    envelope = fields(body["envelope"], ("publication", "digest"))
    data = fields(envelope["publication"],
                  ("format", "id", "shop", "period", "previous", "cursor", "recorded", "score"))
    number(data["format"], "格式", 2, 2)
    key(data["id"], "发布编号")
    shop = key(data["shop"], "商家")
    key(data["period"], "经营期")
    if "shop" in body:
        require(shop == key(body["shop"], "预期商家"), "scope", "发布件并非预期商家")
    if "period" in body:
        require(data["period"] == key(body["period"], "预期经营期"), "scope", "发布件并非预期经营期")
    if data["previous"] is not None:
        sha(data["previous"], "前次发布摘要")
    number(data["cursor"], "评分游标", 1)
    number(data["recorded"], "发布时点")
    aggregate = fields(data["score"], ("weighted", "weight", "revisions", "counted_reviews", "rating"))
    total = number(aggregate["weighted"], "加权评分总和")
    weight = number(aggregate["weight"], "权重合计")
    revisions = number(aggregate["revisions"], "变更数", 1, data["cursor"])
    count = number(aggregate["counted_reviews"], "计分评价数", 0, revisions)
    require(weight <= total <= 5*weight and bool(count) == bool(weight) and count <= weight,
            "integrity", "公开评分数值超出合法关系")
    require(aggregate["rating"] == score(total, weight), "integrity", "公开评分与加权事实不符")
    expected = sha(body["expected"], "独立获得的预期摘要")
    require(expected == sha(envelope["digest"], "发布件摘要") == fingerprint(data),
            "integrity", "发布件摘要与独立记录不符")
    return {"digest": expected, "shop": shop, "period": data["period"],
            "cursor": data["cursor"], "score": aggregate}


def _get(desk, actor, id_value):
    row = desk.find("SELECT * FROM releases WHERE id=?", (key(id_value, "发布编号"),), "发布件")
    actor.scope(row["shop"])
    return row


def export(desk, actor, _at, body):
    fields(body, ("id",))
    row = _get(desk, actor, body["id"])
    if actor.role == "seller":
        periods.seller_period(desk, actor, row["shop"], row["period"])
    result = {"publication": json.loads(row["body"]), "digest": row["digest"]}
    verify({"envelope": result, "expected": row["digest"], "shop": row["shop"], "period": row["period"]})
    return result


def changes(desk, actor, _at, body):
    fields(body, ("prior", "next"), ("limit", "after"))
    former = _get(desk, actor, body["prior"])
    later = _get(desk, actor, body["next"])
    require(former["shop"] == later["shop"] and former["period"] == later["period"]
            and former["cursor"] < later["cursor"], "scope", "只能比较同一商家同一经营期正序发布")
    if actor.role == "seller":
        periods.seller_period(desk, actor, former["shop"], former["period"])
    limit = number(body.get("limit", 30), "页长", 1, 100)
    after = number(body.get("after", former["cursor"]), "游标", former["cursor"], later["cursor"])
    delta = desk.rows("""
        SELECT seq,review,before_weight,after_weight,stars,reason,period FROM score_events
        WHERE shop=? AND period=? AND seq>? AND seq<=? ORDER BY seq LIMIT ?
    """, later["shop"], later["period"], after, later["cursor"], limit+1)
    earlier_score = effects.projection(desk, former["shop"], former["period"], former["cursor"])
    later_score = effects.projection(desk, later["shop"], later["period"], later["cursor"])
    return {"period": later["period"], "prior": earlier_score, "later": later_score, "items": delta[:limit],
            "next": delta[limit-1]["seq"] if len(delta) > limit else None}


def history(desk, actor, _at, body):
    fields(body, ("shop",), ("after", "limit", "period"))
    shop = desk.shop(body["shop"])["id"]
    actor.scope(shop)
    period = _period(desk, actor, shop, body)
    limit = number(body.get("limit", 30), "页长", 1, 100)
    after = number(body.get("after", 0), "游标")
    rows = desk.rows("""
        SELECT id,cursor,recorded,digest,prior,period FROM releases
        WHERE shop=? AND period=? AND cursor>? ORDER BY cursor LIMIT ?
    """, shop, period, after, limit+1)
    return {"shop": shop, "period": period, "items": rows[:limit],
            "next": rows[limit-1]["cursor"] if len(rows) > limit else None}
