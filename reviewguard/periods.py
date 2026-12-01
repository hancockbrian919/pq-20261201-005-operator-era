"""独立确认同一商家的经营边界，并按边界归属消费与评价事实。"""
from .contract import fields, fingerprint, key, number, require, text


def find(desk, id_value, label="经营期"):
    return desk.find("SELECT * FROM shop_periods WHERE id=?", (key(id_value, label),), label)


def for_shop(desk, shop):
    return desk.rows("SELECT * FROM shop_periods WHERE shop=? ORDER BY sequence", shop)


def open_for(desk, shop):
    return desk.find("SELECT * FROM shop_periods WHERE shop=? AND ends IS NULL", (shop,), "当前经营期")


def at_time(desk, shop, moment):
    """返回时刻所在经营期；早于首次登记的消费归入首期。"""
    rows = for_shop(desk, shop)
    require(rows, "missing", "商家没有经营期记录")
    for row in rows:
        if moment >= row["starts"] and (row["ends"] is None or moment < row["ends"]):
            return row
    return rows[0] if moment < rows[0]["starts"] else rows[-1]


def operators(desk, shop):
    return sorted({row["operator"] for row in for_shop(desk, shop)})


def require_shop_independent(desk, actor, shop):
    """来件经办不得与同一铺位的任何经营组织重合。"""
    require(actor.organization not in operators(desk, shop), "independence",
            "该事项需由独立于该商家各经营方的组织办理")


def require_period_independent(desk, actor, shop, period):
    require_shop_independent(desk, actor, shop)
    row = find(desk, period)
    require(row["shop"] == shop, "scope", "经营期不属于该商家")
    actor.independent(row["operator"])


def seller_period_rows(desk, actor, shop):
    """商家经办实际经营的期间记录；其余期间不得查看或办理。"""
    require(actor.role == "seller" and actor.shop == shop, "scope", "该经办不具有对应商家权限")
    rows = [row for row in for_shop(desk, shop) if row["operator"] == actor.organization]
    require(rows, "scope", "该经办不属于此商家的任何经营期")
    return rows


def seller_periods(desk, actor, shop):
    return {row["id"] for row in seller_period_rows(desk, actor, shop)}


def visible_periods(desk, actor, shop):
    """卖家只能看到自己经营的期间；其他角色在商家范围内不受期间限制。"""
    actor.scope(shop)
    if actor.role == "seller":
        return seller_periods(desk, actor, shop)
    return None


def seller_period(desk, actor, shop, period):
    require(period in (visible_periods(desk, actor, shop) or set()), "permissions",
            "该经营期不属于本经办的组织")
    return find(desk, period)


def operator_of(desk, period):
    return find(desk, period)["operator"]


def handover(desk, actor, at, body):
    """由独立经办确认交接边界，关闭旧经营期并开启新经营期。"""
    fields(body, ("id", "shop", "operator", "effective", "basis"))
    id_value = key(body["id"], "经营期")
    shop = desk.shop(body["shop"])
    operator = key(body["operator"], "经营组织")
    effective = number(body["effective"], "交接时刻", 1, at)
    basis = text(body["basis"], "独立确认依据")
    require_shop_independent(desk, actor, shop["id"])
    payload = {
        "id": id_value, "shop": shop["id"], "operator": operator,
        "starts": effective, "ends": None, "basis": basis,
    }
    existing = desk.row("SELECT * FROM shop_periods WHERE id=?", id_value)
    if existing:
        require(existing["digest"] == fingerprint({**payload, "sequence": existing["sequence"]}),
                "conflict", "经营期编号已绑定其他边界")
        return {"id": id_value, "sequence": existing["sequence"], "starts": existing["starts"],
                "ends": existing["ends"], "digest": existing["digest"], "replayed": True}
    current = open_for(desk, shop["id"])
    require(current is not None, "state", "商家没有可交接的当前经营期")
    require(operator != current["operator"], "decision", "新经营组织应与当前经营组织不同")
    require(effective > current["starts"] and effective >= current["confirmed"],
            "time", "交接边界不能早于当前经营期的确认或起点")
    payload["sequence"] = current["sequence"] + 1
    digest = fingerprint(payload)
    previous = desk.row(
        "SELECT id,shop,sequence,operator,starts,ends,basis,confirmed_by,confirmed,digest "
        "FROM shop_periods WHERE id=?", current["id"])
    closed = {**previous, "ends": effective}
    closed_digest = fingerprint({name: closed[name] for name in
                                 ("id", "shop", "sequence", "operator", "starts", "ends", "basis")})
    desk.change("UPDATE shop_periods SET ends=?,digest=? WHERE id=?", effective, closed_digest, current["id"])
    desk.change("""
        INSERT INTO shop_periods(id,shop,sequence,operator,starts,ends,basis,confirmed_by,confirmed,digest)
        VALUES (?,?,?,?,?,?,?,?,?,?)
    """, id_value, shop["id"], payload["sequence"], operator, effective, None, basis, actor.id, at, digest)
    desk.event(actor, at, "handover-shop", shop["id"], period=id_value, operator=operator,
               effective=effective, digest=digest)
    return {"id": id_value, "sequence": payload["sequence"], "starts": effective,
            "ends": None, "digest": digest, "replayed": False}


def show(desk, actor, _at, body):
    fields(body, ("shop",))
    shop = desk.shop(body["shop"])["id"]
    actor.scope(shop)
    rows = [{"id": row["id"], "sequence": row["sequence"], "operator": row["operator"],
             "starts": row["starts"], "ends": row["ends"], "digest": row["digest"]}
            for row in for_shop(desk, shop)]
    if actor.role == "seller":
        owned = seller_periods(desk, actor, shop)
        rows = [row for row in rows if row["id"] in owned]
    return {"shop": shop, "items": rows}
