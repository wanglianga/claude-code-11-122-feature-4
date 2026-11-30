"""取衣路由。

领取纪律：
- 顾客发起领取时“固定本次件集合”（PickupListItem 快照），随后不随订单状态变化；
- 店员按实物位置逐件拣取：取得操作权后衣物从架位移到柜台暂存，柜台衣物仍有明确保管人，
  交付确认才释放门店责任；
- 两个店员抢同一待拣件，由 OperationLock 部分唯一索引兜底，只一人取得操作权；
- 拣货发现实物不在系统所示位置 → 留缺件查找待办，不影响其余件；
- 扫码失败（标签不存在/不在本次集合）不产生任何状态变化；
- 顾客取消领取：已拣到柜台的衣物保留在柜台（保管人不变），不能远程恢复到原架，
  须店员事后凭“归架”操作实物放回。
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..clock import sim_now
from ..db import get_db
from ..deps import current_user, require_roles
from ..events import log_event
from ..models import (
    G_DELIVERED, G_READY_PICKUP,
    OperationLock,
    PICKUP_CANCELLED, PICKUP_CLOSED, PICKUP_OPEN,
    POS_COUNTER, POS_SLOT,
    TODO_MISSING, TODO_OPEN,
    Garment, GarmentPosition, Order, Pickup, PickupItem, PickupListItem,
    StorageSlot, StorageTodo, User,
)
from .. import storage_service as svc

router = APIRouter(prefix="/api/pickups", tags=["pickups"])


def _fixed_items(db: Session, pickup_id: int) -> list[Garment]:
    rows = db.query(PickupListItem).filter_by(pickup_id=pickup_id).order_by(PickupListItem.id).all()
    return [db.get(Garment, r.garment_id) for r in rows]


def _item_state(db: Session, g: Garment) -> dict:
    pos = db.query(GarmentPosition).filter_by(garment_id=g.id).first()
    todo = (
        db.query(StorageTodo)
        .filter_by(garment_id=g.id, status=TODO_OPEN)
        .order_by(StorageTodo.id.desc())
        .first()
    )
    if g.status == G_DELIVERED:
        state = "DELIVERED"
    elif pos and pos.location_type == POS_COUNTER:
        state = "COUNTER"
    elif pos and pos.location_type == POS_SLOT:
        state = "ON_SHELF"
    else:
        state = "NOT_STORED"
    slot = db.get(StorageSlot, pos.slot_id) if (pos and pos.slot_id) else None
    return {
        "garment_id": g.id, "tag": g.tag, "description": g.description,
        "status": g.status, "state": state,
        "slot_code": slot.code if slot else None,
        "counter_holder": pos.counter_holder if (pos and pos.location_type == POS_COUNTER) else None,
        "missing_todo_id": todo.id if todo else None,
    }


def pickup_dict(db: Session, p: Pickup) -> dict:
    items = db.query(PickupItem).filter_by(pickup_id=p.id).all()
    delivered = [db.get(Garment, it.garment_id) for it in items]
    remaining = (
        db.query(Garment)
        .filter_by(order_id=p.order_id, status=G_READY_PICKUP)
        .order_by(Garment.id)
        .all()
    )
    fixed = _fixed_items(db, p.id) if db.query(PickupListItem).filter_by(pickup_id=p.id).count() else []
    counter = [
        _item_state(db, g) for g in fixed
        if (db.query(GarmentPosition).filter_by(garment_id=g.id).first()
            and db.query(GarmentPosition).filter_by(garment_id=g.id).first().location_type == POS_COUNTER)
    ]
    return {
        "id": p.id,
        "order_id": p.order_id,
        "order_code": db.get(Order, p.order_id).code,
        "clerk": p.clerk,
        "status": p.status,
        "created_sim": p.created_sim,
        "cancelled_sim": p.cancelled_sim,
        "fixed_count": len(fixed),
        "items": [_item_state(db, g) for g in fixed],
        "counter_items": counter,
        "delivered": [
            {"id": g.id, "tag": g.tag, "description": g.description}
            for g in delivered
        ],
        "remaining_ready": [
            {"id": g.id, "tag": g.tag, "description": g.description}
            for g in remaining
        ],
    }


class PickupCreate(BaseModel):
    order_id: int
    garment_ids: list[int] | None = None  # 不传则默认固定为当前全部已就绪件


@router.post("")
def create_pickup(
    body: PickupCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("CLERK")),
):
    order = db.get(Order, body.order_id)
    if not order:
        raise HTTPException(404, "订单不存在")
    ready = db.query(Garment).filter_by(order_id=order.id, status=G_READY_PICKUP) \
        .order_by(Garment.id).all()
    if body.garment_ids is None:
        chosen = ready
    else:
        chosen = []
        for gid in body.garment_ids:
            g = db.get(Garment, gid)
            if not g or g.order_id != order.id:
                raise HTTPException(400, f"衣物 #{gid} 不属于本订单")
            if g.status != G_READY_PICKUP:
                raise HTTPException(409, f"衣物 {g.tag} 当前状态 {g.status}，不在可领取范围")
            chosen.append(g)
    if not chosen:
        raise HTTPException(400, "本次领取没有可固定的已就绪衣物")
    now = sim_now(db)
    p = Pickup(order_id=order.id, clerk=user.name, created_sim=now, status=PICKUP_OPEN)
    db.add(p)
    db.flush()
    for g in chosen:  # 固定本次件集合（快照）
        db.add(PickupListItem(pickup_id=p.id, garment_id=g.id))
    log_event(db, user.name, "PICKUP_OPEN",
              f"为订单 {order.code} 开启取衣，固定本次领取 {len(chosen)} 件："
              + "、".join(g.tag for g in chosen), order_id=order.id)
    db.commit()
    return pickup_dict(db, p)


@router.get("/{pickup_id}")
def get_pickup(pickup_id: int, db: Session = Depends(get_db), _: User = Depends(current_user)):
    p = db.get(Pickup, pickup_id)
    if not p:
        raise HTTPException(404, "取衣单不存在")
    return pickup_dict(db, p)


def _deliver_one(db: Session, p: Pickup, g: Garment, actor: str) -> None:
    """扫描交付一件。并发安全：条件更新 + pickup_items.garment_id 唯一约束。"""
    if g.order_id != p.order_id:
        raise HTTPException(400, f"衣物 {g.tag} 不属于本订单")
    now = sim_now(db)
    result = db.execute(
        update(Garment)
        .where(Garment.id == g.id, Garment.status == G_READY_PICKUP)
        .values(status=G_DELIVERED, delivered_pickup_id=p.id)
    )
    if result.rowcount == 0:
        db.rollback()
        raise HTTPException(409, f"衣物 {g.tag} 已被交付或当前不可交付（可能另一人正在交付同一件）")
    db.add(PickupItem(pickup_id=p.id, garment_id=g.id, delivered_sim=now))
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, f"衣物 {g.tag} 已被其他取衣单交付")
    # 交付确认：释放柜台位置与门店保管责任
    pos = db.query(GarmentPosition).filter_by(garment_id=g.id).first()
    if pos:
        db.delete(pos)
    log_event(db, actor, "GARMENT_DELIVER",
              f"衣物 {g.tag} 交付确认（取衣单 #{p.id}），门店保管责任释放",
              order_id=p.order_id, garment_id=g.id)
    # 订单完成只由“无未完成责任”推导，不能人工掩盖少件
    order = db.get(Order, p.order_id)
    outstanding = (
        db.query(Garment)
        .filter(Garment.order_id == order.id, Garment.status.notin_(["DELIVERED", "WITHDRAWN"]))
        .count()
    )
    if outstanding == 0 and order.status != "COMPLETED":
        order.status = "COMPLETED"
        log_event(db, actor, "ORDER_COMPLETE", f"订单 {order.code} 全部衣物已交付/撤件，订单完成",
                  order_id=order.id)


class ScanIn(BaseModel):
    tag: str


@router.post("/{pickup_id}/scan")
def scan(
    pickup_id: int,
    body: ScanIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("CLERK")),
):
    p = db.get(Pickup, pickup_id)
    if not p or p.status != PICKUP_OPEN:
        raise HTTPException(404, "取衣单不存在或已关闭")
    g = db.query(Garment).filter_by(tag=body.tag.strip()).first()
    if not g:
        # 扫码失败：标签不存在，不产生任何状态变化
        raise HTTPException(404, f"标签 {body.tag} 不存在，扫码失败（未改变任何位置/状态）")
    fixed = {x.id for x in _fixed_items(db, p.id)}
    if fixed and g.id not in fixed:
        # 不在本次固定件集合：拒绝，且无副作用
        raise HTTPException(400, f"衣物 {g.tag} 不在本次领取件集合内，扫码失败（未改变任何状态）")
    _deliver_one(db, p, g, user.name)
    db.commit()
    return pickup_dict(db, p)


@router.post("/{pickup_id}/scan-all")
def scan_all(
    pickup_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("CLERK")),
):
    """顾客一次领全部已就绪衣物。"""
    p = db.get(Pickup, pickup_id)
    if not p or p.status != PICKUP_OPEN:
        raise HTTPException(404, "取衣单不存在或已关闭")
    fixed_rows = db.query(PickupListItem).filter_by(pickup_id=p.id).all()
    if fixed_rows:
        # 有固定件集合：只交付本次固定且仍可交付的件
        ready = [
            g for g in (db.get(Garment, r.garment_id) for r in fixed_rows)
            if g and g.status == G_READY_PICKUP
        ]
    else:
        ready = (
            db.query(Garment)
            .filter_by(order_id=p.order_id, status=G_READY_PICKUP)
            .order_by(Garment.id)
            .all()
        )
    if not ready:
        raise HTTPException(400, "没有可交付的衣物")
    for g in ready:
        _deliver_one(db, p, g, user.name)
    db.commit()
    return pickup_dict(db, p)


# ---------- 拣货：架位 → 柜台暂存（操作权 + 缺件待办） ----------

class PickIn(BaseModel):
    garment_id: int


@router.post("/{pickup_id}/pick")
def pick_to_counter(
    pickup_id: int,
    body: PickIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("CLERK")),
):
    p = db.get(Pickup, pickup_id)
    if not p or p.status != PICKUP_OPEN:
        raise HTTPException(404, "取衣单不存在或已关闭")
    g = db.get(Garment, body.garment_id)
    if not g:
        raise HTTPException(404, "衣物不存在")
    fixed = {x.id for x in _fixed_items(db, p.id)}
    if g.id not in fixed:
        raise HTTPException(400, f"衣物 {g.tag} 不在本次领取件集合内")
    pos = db.query(GarmentPosition).filter_by(garment_id=g.id).first()
    if pos and pos.location_type == POS_COUNTER:
        # 已被（自己或他人）拣到柜台：不是缺件，明确冲突，避免重复拣取误报成功
        raise HTTPException(409, f"衣物 {g.tag} 已在柜台暂存（保管人 {pos.counter_holder}），无需重复拣取")
    if not pos or pos.location_type != POS_SLOT:
        # 系统所示架位上找不到实物：留缺件查找待办，不阻断其余件
        todo = StorageTodo(
            garment_id=g.id, pickup_id=p.id, type=TODO_MISSING, status=TODO_OPEN,
            note=f"取衣单 #{p.id} 拣货时未在架位找到实物", created_by=user.name,
            created_sim=sim_now(db),
        )
        db.add(todo)
        db.flush()
        log_event(db, user.name, "PICK_MISSING",
                  f"衣物 {g.tag} 拣货缺失，登记查找待办 #{todo.id}",
                  order_id=p.order_id, garment_id=g.id)
        db.commit()
        return {"garment_id": g.id, "result": "MISSING", "todo_id": todo.id}
    # 两个店员抢同一件：行锁串行化，已离架者在此得到 409
    slot_code = svc.pick_to_counter(db, g.id, user.name, p.id)  # 冲突抛 409
    log_event(db, user.name, "PICK_TO_COUNTER",
              f"衣物 {g.tag} 从 {slot_code} 拣到柜台暂存，保管人 {user.name}（交付前责任仍在门店）",
              order_id=p.order_id, garment_id=g.id)
    db.commit()
    return {"garment_id": g.id, "result": "COUNTER", "counter_holder": user.name}


@router.post("/{pickup_id}/pick-all")
def pick_all(
    pickup_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("CLERK")),
):
    """逐件拣齐本次固定集合：在架的搬到柜台，找不到的留缺件待办。"""
    p = db.get(Pickup, pickup_id)
    if not p or p.status != PICKUP_OPEN:
        raise HTTPException(404, "取衣单不存在或已关闭")
    picked, missing = [], []
    for g in _fixed_items(db, p.id):
        pos = db.query(GarmentPosition).filter_by(garment_id=g.id).first()
        if pos and pos.location_type == POS_COUNTER:
            picked.append(g.tag)
            continue
        if not pos or pos.location_type != POS_SLOT:
            todo = StorageTodo(
                garment_id=g.id, pickup_id=p.id, type=TODO_MISSING, status=TODO_OPEN,
                note=f"取衣单 #{p.id} 批量拣货时未在架位找到实物", created_by=user.name,
                created_sim=sim_now(db),
            )
            db.add(todo)
            log_event(db, user.name, "PICK_MISSING",
                      f"衣物 {g.tag} 拣货缺失，登记查找待办",
                      order_id=p.order_id, garment_id=g.id)
            db.commit()
            missing.append(g.tag)
            continue
        try:
            # 逐件提交：锁冲突时服务层内部回滚不会抹掉本批已完成的拣取
            slot_code = svc.pick_to_counter(db, g.id, user.name, p.id)
        except HTTPException:
            db.rollback()
            todo = StorageTodo(
                garment_id=g.id, pickup_id=p.id, type=TODO_MISSING, status=TODO_OPEN,
                note=f"取衣单 #{p.id} 批量拣货时该件正被他人操作/已离架", created_by=user.name,
                created_sim=sim_now(db),
            )
            db.add(todo)
            db.commit()
            missing.append(g.tag)
            continue
        log_event(db, user.name, "PICK_TO_COUNTER",
                  f"衣物 {g.tag} 从 {slot_code} 拣到柜台暂存，保管人 {user.name}",
                  order_id=p.order_id, garment_id=g.id)
        db.commit()
        picked.append(g.tag)
    return {"picked": picked, "missing": missing}


class DeliverIn(BaseModel):
    garment_id: int


@router.post("/{pickup_id}/deliver")
def deliver_counter_item(
    pickup_id: int,
    body: DeliverIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("CLERK")),
):
    """对已拣到柜台的衣物做交付确认，确认后才释放责任。"""
    p = db.get(Pickup, pickup_id)
    if not p or p.status != PICKUP_OPEN:
        raise HTTPException(404, "取衣单不存在或已关闭")
    g = db.get(Garment, body.garment_id)
    if not g:
        raise HTTPException(404, "衣物不存在")
    fixed = {x.id for x in _fixed_items(db, p.id)}
    if g.id not in fixed:
        raise HTTPException(400, f"衣物 {g.tag} 不在本次领取件集合内")
    pos = db.query(GarmentPosition).filter_by(garment_id=g.id).first()
    if not pos or pos.location_type != POS_COUNTER:
        raise HTTPException(409, f"衣物 {g.tag} 尚未拣到柜台，不能交付确认")
    _deliver_one(db, p, g, user.name)
    db.commit()
    return pickup_dict(db, p)


@router.post("/{pickup_id}/deliver-counter")
def deliver_all_counter(
    pickup_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("CLERK")),
):
    """一次性确认交付当前已在柜台的全部本次件。"""
    p = db.get(Pickup, pickup_id)
    if not p or p.status != PICKUP_OPEN:
        raise HTTPException(404, "取衣单不存在或已关闭")
    fixed = {x.id for x in _fixed_items(db, p.id)}
    counter_gs = [
        g for g in (db.get(Garment, gid) for gid in fixed)
        if (pos := db.query(GarmentPosition).filter_by(garment_id=g.id).first())
        and pos.location_type == POS_COUNTER
    ]
    if not counter_gs:
        raise HTTPException(400, "柜台没有待交付的衣物")
    for g in counter_gs:
        _deliver_one(db, p, g, user.name)
    db.commit()
    return pickup_dict(db, p)


@router.post("/{pickup_id}/cancel")
def cancel_pickup(
    pickup_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("CLERK")),
):
    """顾客取消领取。已搬到柜台的衣物保留在柜台（不远程回架），架上件不动，缺件待办保留。"""
    p = db.get(Pickup, pickup_id)
    if not p or p.status != PICKUP_OPEN:
        raise HTTPException(404, "取衣单不存在或已关闭")
    p.status = PICKUP_CANCELLED
    p.cancelled_sim = sim_now(db)
    # 仅释放仍持有的拣货操作权；不移动任何实物位置
    for lock in db.query(OperationLock).filter_by(pickup_id=p.id, active=True).all():
        lock.active = False
    counter = (
        db.query(GarmentPosition)
        .join(Garment, Garment.id == GarmentPosition.garment_id)
        .filter(Garment.order_id == p.order_id, GarmentPosition.location_type == POS_COUNTER)
        .all()
    )
    log_event(db, user.name, "PICKUP_CANCEL",
              f"取衣单 #{p.id} 顾客取消领取；{len(counter)} 件已在柜台暂存（保管人不变，不远程回架，"
              "须店员实物归架），其余件留在原架位，缺件待办继续跟踪", order_id=p.order_id)
    db.commit()
    return pickup_dict(db, p)


@router.post("/{pickup_id}/close")
def close_pickup(
    pickup_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("CLERK")),
):
    p = db.get(Pickup, pickup_id)
    if not p or p.status != PICKUP_OPEN:
        raise HTTPException(404, "取衣单不存在或已关闭")
    p.status = PICKUP_CLOSED
    p.closed_sim = sim_now(db)
    for lock in db.query(OperationLock).filter_by(pickup_id=p.id, active=True).all():
        lock.active = False
    remaining = (
        db.query(Garment)
        .filter(Garment.order_id == p.order_id, Garment.status.notin_(["DELIVERED", "WITHDRAWN"]))
        .count()
    )
    log_event(db, user.name, "PICKUP_CLOSE",
              f"取衣单 #{p.id} 关闭；订单仍有 {remaining} 件未完成，责任仍在门店",
              order_id=p.order_id)
    db.commit()
    return pickup_dict(db, p)


@router.get("/by-order/{order_id}")
def pickups_by_order(order_id: int, db: Session = Depends(get_db), _: User = Depends(current_user)):
    pickups = db.query(Pickup).filter_by(order_id=order_id).order_by(Pickup.id.desc()).all()
    return [pickup_dict(db, p) for p in pickups]
