"""仓储架位领域服务。

容量模型（架位是否可用一律以“当前实物占用”为准，计划格不算占用）：
- 挂架区 HANG：每个挂位净高 height，只能放 required_height<=height 的悬挂长衣，每件占 1 位；
- 折衣格区 FOLD：每个折格有厚度容量 capacity，折衣按 fold_thickness 实占，多件可同格密排；
- 混合区 MIX：每件各占 1 格，同单尽量集中在同一区，少跨区（通常更占空间）。

两种上架策略：
- MIX_FIRST 同单尽量放混合区：本题样例 1 长大衣 + 2 薄折衣 → 每件 1 格共 3 格、同在 1 区；
- FORM_PARTITION 按形态固定分区密排：长衣 1 挂位、两件薄折衣同用 1 折格共 2 格，但跨 2 区。

关键纪律：
- 建议（PLANNED）不占容量，逐件“确认实际入位”才建立 GarmentPosition；
- 同单不一定同时洗好，只对当前可上架件出建议，绝不为等齐长期占用无关架位；
- 换架两阶段：目的位实际接收前保留原位，同件任何时刻只有一条有效位置（不会在两格）；
- 待拣/换架操作权由 OperationLock 部分唯一索引兜底，两个店员抢同一件只一人成功。
"""
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .clock import sim_now
from .events import log_event
from .models import (
    LOCK_MOVE, LOCK_PICK, OperationLock,
    POS_COUNTER, POS_SLOT,
    SUG_CANCELLED, SUG_PLANNED, SUG_STORED,
    SLOT_DAMAGED, SLOT_OK,
    STORE_FOLD, STORE_HANG,
    STRATEGY_FORM, STRATEGY_MIX,
    Garment, GarmentPosition, SlotMove, StorageSlot, StorageSuggestion, StorageZone,
    ZONE_FOLD, ZONE_HANG, ZONE_MIX, ZONE_LABEL,
)


# ---------- 占用查询（只认真实位置，不认计划） ----------

def slot_usage(db: Session, slot: StorageSlot) -> float:
    """架位当前实物占用。
    HANG/MIX 按件数；FOLD 按在架折衣厚度之和。柜台/在途件不计入架位。"""
    q = db.query(GarmentPosition).filter(
        GarmentPosition.location_type == POS_SLOT,
        GarmentPosition.slot_id == slot.id,
    )
    if slot.slot_type == ZONE_FOLD:
        total = 0.0
        for pos in q.all():
            g = db.get(Garment, pos.garment_id)
            total += (g.fold_thickness or 0.0)
        return total
    return float(q.count())


def slot_remaining(db: Session, slot: StorageSlot) -> float:
    if slot.status == SLOT_DAMAGED:
        return 0.0
    return slot.capacity - slot_usage(db, slot)


def garment_position(db: Session, garment_id: int) -> GarmentPosition | None:
    return db.query(GarmentPosition).filter_by(garment_id=garment_id).first()


def _can_accept(slot: StorageSlot, g: Garment, remaining: float) -> tuple[bool, str]:
    """架位能否接收该衣物（不含并发，并发由锁/位置唯一约束兜底）。"""
    if slot.status == SLOT_DAMAGED:
        return False, f"架位 {slot.code} 已损坏，停止入位（仅允许取出）"
    if slot.slot_type == ZONE_HANG:
        if g.storage_form != STORE_HANG:
            return False, "挂架区只接收悬挂长衣"
        if g.required_height is not None and slot.height is not None \
                and g.required_height > slot.height:
            return False, f"净高不足：衣物需 {g.required_height}，挂位净高 {slot.height}"
        if remaining < 1:
            return False, "挂位已被占用（每件占 1 位）"
    elif slot.slot_type == ZONE_FOLD:
        if g.storage_form != STORE_FOLD:
            return False, "折衣格区只接收折衣"
        if (g.fold_thickness or 0.0) > remaining + 1e-9:
            return False, f"折格剩余厚度 {remaining:g} 不足，本件需 {g.fold_thickness:g}"
    else:  # MIX：每件各占 1 格，不限形态，但悬挂件仍需足够净高的混合挂格
        if remaining < 1:
            return False, "混合格每件占 1 格，当前已满"
        if g.storage_form == STORE_HANG:
            if slot.height is None or (g.required_height is not None
                                       and g.required_height > slot.height):
                need = g.required_height if g.required_height is not None else "—"
                return False, f"混合挂格净高不足或非挂格：本件需净高 {need}，该格净高 {slot.height}"
    return True, ""


def _candidate_slots(db: Session, g: Garment, zone_type: str | None) -> list[StorageSlot]:
    q = db.query(StorageSlot).filter(StorageSlot.status == SLOT_OK)
    if zone_type is not None:
        q = q.join(StorageZone, StorageZone.id == StorageSlot.zone_id) \
             .filter(StorageZone.zone_type == zone_type)
    out = []
    for slot in q.order_by(StorageSlot.id).all():
        ok, _ = _can_accept(slot, g, slot_remaining(db, slot))
        if ok:
            out.append(slot)
    return out


# ---------- 上架规划（建议，不占容量） ----------

def _virtual_remaining(db: Session, slot: StorageSlot, virtual_used: dict) -> float:
    """真实剩余容量，再减去本次规划中已虚拟分配到该格的量。"""
    if slot.status == SLOT_DAMAGED:
        return 0.0
    return slot.capacity - slot_usage(db, slot) - virtual_used.get(slot.id, 0.0)


def _plan_mix_first(db: Session, garments: list[Garment]) -> list[dict]:
    """同单尽量放混合区：每件各占 1 格，优先同一区集中。规划内按虚拟占用依次落格。"""
    mix_slots = (
        db.query(StorageSlot)
        .join(StorageZone, StorageZone.id == StorageSlot.zone_id)
        .filter(StorageZone.zone_type == ZONE_MIX)
        .order_by(StorageSlot.zone_id, StorageSlot.id)
        .all()
    )
    zones: dict[int, list[StorageSlot]] = {}
    for s in mix_slots:
        zones.setdefault(s.zone_id, []).append(s)
    virtual_used: dict[int, float] = {}
    plan = []
    for g in garments:
        placed = False
        for slots in zones.values():  # 优先把同单塞进同一个区
            for slot in slots:
                ok, _ = _can_accept(slot, g, _virtual_remaining(db, slot, virtual_used))
                if ok:
                    virtual_used[slot.id] = virtual_used.get(slot.id, 0.0) + 1.0  # 混合格每件 1
                    plan.append({"garment_id": g.id, "slot_id": slot.id, "zone_id": slot.zone_id})
                    placed = True
                    break
            if placed:
                break
        if not placed:
            plan.append({"garment_id": g.id, "slot_id": None, "zone_id": None})
    return plan


def _plan_form_partition(db: Session, garments: list[Garment]) -> list[dict]:
    """按形态固定分区密排：长衣→挂架区每件 1 位；折衣→折衣格区按厚度密排同格。"""
    virtual_used: dict[int, float] = {}
    plan = []
    for g in garments:
        zone_type = ZONE_HANG if g.storage_form == STORE_HANG else ZONE_FOLD
        slots = (
            db.query(StorageSlot)
            .join(StorageZone, StorageZone.id == StorageSlot.zone_id)
            .filter(StorageZone.zone_type == zone_type)
            .order_by(StorageSlot.id)
            .all()
        )
        chosen = None
        for slot in slots:
            ok, _ = _can_accept(slot, g, _virtual_remaining(db, slot, virtual_used))
            if ok:
                chosen = slot
                break
        if chosen:
            inc = 1.0 if chosen.slot_type == ZONE_HANG else (g.fold_thickness or 0.0)
            virtual_used[chosen.id] = virtual_used.get(chosen.id, 0.0) + inc
            plan.append({"garment_id": g.id, "slot_id": chosen.id, "zone_id": chosen.zone_id})
        else:
            plan.append({"garment_id": g.id, "slot_id": None, "zone_id": None})
    return plan


def _simulate_metrics(db: Session, garments: list[Garment], plan: list[dict]) -> dict:
    """统计一次规划的真实口径：占用架位/格数、覆盖区数，并标记容量不足件。"""
    slot_ids = {p["slot_id"] for p in plan if p["slot_id"] is not None}
    zone_ids = set()
    for sid in slot_ids:
        zone_ids.add(db.get(StorageSlot, sid).zone_id)
    short = [p["garment_id"] for p in plan if p["slot_id"] is None]
    return {
        "slots_used": len(slot_ids),
        "zones_used": len(zone_ids),
        "shortage_garment_ids": short,
    }


def build_suggestions(db: Session, order_id: int, strategy: str, actor: str) -> dict:
    if strategy not in (STRATEGY_MIX, STRATEGY_FORM):
        raise HTTPException(400, "策略须为 MIX_FIRST 或 FORM_PARTITION")
    garments = (
        db.query(Garment)
        .filter_by(order_id=order_id)
        .order_by(Garment.id)
        .all()
    )
    # 只对“质检可交付、尚未有实物位置”的件出建议；未洗好的件不挡架位
    target = [g for g in garments
              if g.status == "READY_PICKUP" and garment_position(db, g.id) is None]
    if not target:
        raise HTTPException(400, "当前没有待上架（质检合格且未入位）的衣物")
    for g in target:
        if not g.storage_form:
            raise HTTPException(409, f"衣物 {g.tag} 尚未维护存放形态（悬挂/折衣），无法规划")

    # 同单两种策略都算一遍，便于对比真实占用与取整单要到达的区数
    plan_mix = _plan_mix_first(db, target)
    plan_form = _plan_form_partition(db, target)
    plans = {STRATEGY_MIX: plan_mix, STRATEGY_FORM: plan_form}
    metrics = {k: _simulate_metrics(db, target, v) for k, v in plans.items()}

    chosen = plans[strategy]
    # 撤销该批衣物此前未确认的旧计划，再写新计划（PLANNED 不占容量）
    old = db.query(StorageSuggestion).filter(
        StorageSuggestion.garment_id.in_([g.id for g in target]),
        StorageSuggestion.status == SUG_PLANNED,
    ).all()
    for s in old:
        s.status = SUG_CANCELLED
    created = []
    now = sim_now(db)
    for item in chosen:
        if item["slot_id"] is None:
            continue
        sug = StorageSuggestion(
            garment_id=item["garment_id"], slot_id=item["slot_id"], strategy=strategy,
            status=SUG_PLANNED, created_by=actor, created_sim=now,
        )
        db.add(sug)
        created.append(sug)
    db.flush()
    log_event(db, actor, "STORAGE_SUGGEST",
              f"订单 #{order_id} 生成上架建议（{strategy}）：混合策略 {metrics[STRATEGY_MIX]['slots_used']}格/"
              f"{metrics[STRATEGY_MIX]['zones_used']}区，形态分区 {metrics[STRATEGY_FORM]['slots_used']}格/"
              f"{metrics[STRATEGY_FORM]['zones_used']}区（计划未确认不占容量）",
              order_id=order_id)
    return {
        "strategy": strategy,
        "garment_ids": [g.id for g in target],
        "plan": [
            {
                "suggestion_id": s.id, "garment_id": s.garment_id, "slot_id": s.slot_id,
                "status": s.status,
            } for s in created
        ],
        "comparison": metrics,
    }


# ---------- 确认实际入位（计划 → 真实位置） ----------

def confirm_stored(db: Session, suggestion_id: int, actor: str) -> GarmentPosition:
    sug = db.get(StorageSuggestion, suggestion_id)
    if not sug:
        raise HTTPException(404, "上架建议不存在")
    if sug.status != SUG_PLANNED:
        raise HTTPException(409, f"该建议状态为 {sug.status}，不能再确认入位")
    g = db.get(Garment, sug.garment_id)
    if garment_position(db, g.id):
        raise HTTPException(409, f"衣物 {g.tag} 已有实物位置，不能重复入位")
    slot = db.get(StorageSlot, sug.slot_id)
    # 入位瞬间以当前实物占用复核（计划从不占位，可能已被别的确认件占满/损坏）
    ok, reason = _can_accept(slot, g, slot_remaining(db, slot))
    if not ok:
        raise HTTPException(409, f"无法入位：{reason}")
    now = sim_now(db)
    pos = GarmentPosition(
        garment_id=g.id, location_type=POS_SLOT, slot_id=slot.id, entered_sim=now,
    )
    db.add(pos)
    try:
        db.flush()  # garment_id 唯一约束兜底：同件不可能有两条位置
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, f"衣物 {g.tag} 已存在位置（可能他人同时入位）")
    sug.status = SUG_STORED
    sug.stored_sim = now
    log_event(db, actor, "STORAGE_STORED",
              f"衣物 {g.tag} 逐件确认实际入位 {slot.code}（建议 #{sug.id}）",
              order_id=g.order_id, garment_id=g.id)
    return pos


def cancel_suggestion(db: Session, suggestion_id: int, actor: str) -> None:
    sug = db.get(StorageSuggestion, suggestion_id)
    if not sug or sug.status != SUG_PLANNED:
        raise HTTPException(409, "建议不存在或已处理")
    sug.status = SUG_CANCELLED
    log_event(db, actor, "STORAGE_SUGGEST_CANCEL",
              f"取消上架建议 #{sug.id}（计划本就不占容量）", garment_id=sug.garment_id)


# ---------- 直接入位（无建议，用于补录/演示） ----------

def place_direct(db: Session, garment_id: int, slot_id: int, actor: str) -> GarmentPosition:
    g = db.get(Garment, garment_id)
    if not g:
        raise HTTPException(404, "衣物不存在")
    if garment_position(db, g.id):
        raise HTTPException(409, f"衣物 {g.tag} 已有实物位置，请走换架")
    slot = db.get(StorageSlot, slot_id)
    if not slot:
        raise HTTPException(404, "架位不存在")
    ok, reason = _can_accept(slot, g, slot_remaining(db, slot))
    if not ok:
        raise HTTPException(409, reason)
    pos = GarmentPosition(garment_id=g.id, location_type=POS_SLOT,
                          slot_id=slot.id, entered_sim=sim_now(db))
    db.add(pos)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, f"衣物 {g.tag} 已存在位置")
    log_event(db, actor, "STORAGE_PLACE", f"衣物 {g.tag} 直接入位 {slot.code}",
              order_id=g.order_id, garment_id=g.id)
    return pos


# ---------- 换架（两阶段，原位保留到目的位实际接收） ----------

def start_move(db: Session, garment_id: int, to_slot_id: int, actor: str) -> SlotMove:
    g = db.get(Garment, garment_id)
    if not g:
        raise HTTPException(404, "衣物不存在")
    pos = garment_position(db, g.id)
    if not pos or pos.location_type != POS_SLOT:
        raise HTTPException(409, "衣物当前不在架位上（可能在柜台或尚未入位），不能换架")
    to_slot = db.get(StorageSlot, to_slot_id)
    if not to_slot:
        raise HTTPException(404, "目的架位不存在")
    if to_slot.id == pos.slot_id:
        raise HTTPException(400, "目的位与原位相同")
    ok, reason = _can_accept(to_slot, g, slot_remaining(db, to_slot))
    if not ok:
        raise HTTPException(409, reason)
    # 取得换架操作权（同件同时只能一个换架/拣取）
    _acquire_lock(db, g.id, LOCK_MOVE, actor)
    move = SlotMove(
        garment_id=g.id, from_slot_id=pos.slot_id, to_slot_id=to_slot.id,
        created_by=actor, created_sim=sim_now(db),
    )
    db.add(move)
    db.flush()
    # 关联锁到工单
    lock = db.query(OperationLock).filter_by(garment_id=g.id, active=True).one()
    lock.move_id = move.id
    log_event(db, actor, "SLOT_MOVE_START",
              f"衣物 {g.tag} 换架工单 #{move.id}：{db.get(StorageSlot, pos.slot_id).code} → "
              f"{to_slot.code}（目的位接收前保留原位）", order_id=g.order_id, garment_id=g.id)
    return move


def complete_move(db: Session, move_id: int, actor: str) -> GarmentPosition:
    """目的位实际接收：此刻才把位置从原位切到目的位，全程同件只有一条位置。"""
    move = db.get(SlotMove, move_id)
    if not move or move.status != "IN_TRANSIT":
        raise HTTPException(409, "换架工单不存在或已结束")
    g = db.get(Garment, move.garment_id)
    pos = garment_position(db, g.id)
    if not pos or pos.slot_id != move.from_slot_id:
        raise HTTPException(409, "原位记录已变化，不能完成换架")
    to_slot = db.get(StorageSlot, move.to_slot_id)
    ok, reason = _can_accept(to_slot, g, slot_remaining(db, to_slot))
    if not ok:
        raise HTTPException(409, f"目的位现已不可接收：{reason}")
    # 原子切换：先删原位，再建目的位（同事务，失败整体回滚，绝不出现两格或落空）
    db.delete(pos)
    db.flush()
    new_pos = GarmentPosition(garment_id=g.id, location_type=POS_SLOT,
                              slot_id=to_slot.id, entered_sim=sim_now(db))
    db.add(new_pos)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "位置冲突，换架中止")
    move.status = "DONE"
    move.completed_sim = sim_now(db)
    _release_lock(db, g.id)
    log_event(db, actor, "SLOT_MOVE_DONE",
              f"衣物 {g.tag} 目的位 {to_slot.code} 实际接收，换架完成（原位已释放）",
              order_id=g.order_id, garment_id=g.id)
    return new_pos


def cancel_move(db: Session, move_id: int, actor: str) -> None:
    move = db.get(SlotMove, move_id)
    if not move or move.status != "IN_TRANSIT":
        raise HTTPException(409, "换架工单不存在或已结束")
    # 取消在途：原位从未释放，衣物仍在原架位
    move.status = "CANCELLED"
    _release_lock(db, move.garment_id)
    g = db.get(Garment, move.garment_id)
    log_event(db, actor, "SLOT_MOVE_CANCEL",
              f"衣物 {g.tag} 换架工单 #{move.id} 取消，衣物仍在原架位",
              order_id=g.order_id, garment_id=g.id)


# ---------- 操作权 ----------

def _acquire_lock(db: Session, garment_id: int, lock_type: str, holder: str,
                  pickup_id: int | None = None) -> OperationLock:
    lock = OperationLock(
        garment_id=garment_id, lock_type=lock_type, holder=holder,
        pickup_id=pickup_id, acquired_sim=sim_now(db), active=True,
    )
    db.add(lock)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        existing = db.query(OperationLock).filter_by(garment_id=garment_id, active=True).first()
        who = existing.holder if existing else "他人"
        raise HTTPException(409, f"该衣物正由 {who} 操作，仅一人能取得操作权，请稍后再试")
    return lock


def _release_lock(db: Session, garment_id: int) -> None:
    lock = db.query(OperationLock).filter_by(garment_id=garment_id, active=True).first()
    if lock:
        lock.active = False


def acquire_pick_lock(db: Session, garment_id: int, holder: str, pickup_id: int) -> OperationLock:
    """两个店员抢同一待拣件，只能一个取得操作权。"""
    g = db.get(Garment, garment_id)
    if not g:
        raise HTTPException(404, "衣物不存在")
    pos = garment_position(db, garment_id)
    if not pos or pos.location_type != POS_SLOT:
        raise HTTPException(409, "衣物不在架位上，无法拣取（可能已在柜台或尚未入位）")
    return _acquire_lock(db, garment_id, LOCK_PICK, holder, pickup_id=pickup_id)


def pick_to_counter(db: Session, garment_id: int, holder: str, pickup_id: int) -> str:
    """把一件衣物从架位拣到柜台暂存，返回原架位编码。

    并发正确性（权威串行化）：
    1) 先对该衣物行 SELECT ... FOR UPDATE 取行锁，并发的两个拣取在此排队，
       行锁在本事务提交时释放，保证同一件的拣取严格串行；
    2) 行锁保护下重新读取“当前实物位置”，若已不在架位（他人刚拣走/已在柜台）显式 409；
    3) 再登记操作权 OperationLock（满足“两个店员只能一个取得操作权”），移动位置后释放。
    这样第二个店员拿到的一定是提交后的最新状态，不会凭过期快照重复插位置，也不会误报成功。"""
    g = db.query(Garment).filter(Garment.id == garment_id).with_for_update().first()
    if not g:
        raise HTTPException(404, "衣物不存在")
    pos = db.query(GarmentPosition).filter_by(garment_id=garment_id).first()
    if not pos or pos.location_type != POS_SLOT:
        raise HTTPException(409, "衣物已不在架位（可能另一店员刚拣走或已在柜台），请刷新后重试")
    _acquire_lock(db, garment_id, LOCK_PICK, holder, pickup_id=pickup_id)
    try:
        slot = db.get(StorageSlot, pos.slot_id)
        slot_code = slot.code
        db.delete(pos)  # 离开架位，架位容量即刻按实物释放
        db.flush()
        db.add(GarmentPosition(
            garment_id=garment_id, location_type=POS_COUNTER,
            counter_holder=holder, entered_sim=sim_now(db),
        ))
        db.flush()  # garment_id 唯一约束兜底：同件不可能同时有两条位置
    finally:
        _release_lock(db, garment_id)
    return slot_code


# ---------- 柜台归架（取消领取后，店员凭实物放回，不能远程自动回架） ----------

def return_to_shelf(db: Session, garment_id: int, slot_id: int, actor: str) -> GarmentPosition:
    g = db.get(Garment, garment_id)
    if not g:
        raise HTTPException(404, "衣物不存在")
    pos = garment_position(db, g.id)
    if not pos or pos.location_type != POS_COUNTER:
        raise HTTPException(409, "衣物不在柜台暂存，无需归架")
    slot = db.get(StorageSlot, slot_id)
    if not slot:
        raise HTTPException(404, "架位不存在")
    ok, reason = _can_accept(slot, g, slot_remaining(db, slot))
    if not ok:
        raise HTTPException(409, reason)
    db.delete(pos)
    db.flush()
    new_pos = GarmentPosition(garment_id=g.id, location_type=POS_SLOT,
                              slot_id=slot.id, entered_sim=sim_now(db))
    db.add(new_pos)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "位置冲突，归架中止")
    log_event(db, actor, "RETURN_TO_SHELF",
              f"衣物 {g.tag} 由店员实物归架到 {slot.code}（柜台保管责任转回架位）",
              order_id=g.order_id, garment_id=g.id)
    return new_pos


# ---------- 架位损坏 / 修复 ----------

def mark_slot_damaged(db: Session, slot_id: int, actor: str) -> StorageSlot:
    slot = db.get(StorageSlot, slot_id)
    if not slot:
        raise HTTPException(404, "架位不存在")
    slot.status = SLOT_DAMAGED
    log_event(db, actor, "SLOT_DAMAGED",
              f"架位 {slot.code} 标记损坏：停止入位，在架衣物仅允许取出")
    return slot


def repair_slot(db: Session, slot_id: int, actor: str) -> StorageSlot:
    slot = db.get(StorageSlot, slot_id)
    if not slot:
        raise HTTPException(404, "架位不存在")
    slot.status = SLOT_OK
    log_event(db, actor, "SLOT_REPAIRED", f"架位 {slot.code} 修复，恢复可用")
    return slot


# ---------- 序列化 ----------

def zone_dict(db: Session, z: StorageZone) -> dict:
    slots = db.query(StorageSlot).filter_by(zone_id=z.id).order_by(StorageSlot.id).all()
    return {
        "id": z.id, "code": z.code, "name": z.name,
        "zone_type": z.zone_type, "zone_type_label": ZONE_LABEL.get(z.zone_type, z.zone_type),
        "note": z.note,
        "slots": [slot_dict(db, s) for s in slots],
    }


def slot_dict(db: Session, s: StorageSlot) -> dict:
    used = slot_usage(db, s)
    positions = db.query(GarmentPosition).filter(
        GarmentPosition.location_type == POS_SLOT, GarmentPosition.slot_id == s.id
    ).all()
    garments = []
    for pos in positions:
        g = db.get(Garment, pos.garment_id)
        garments.append({"id": g.id, "tag": g.tag, "description": g.description,
                         "storage_form": g.storage_form,
                         "fold_thickness": g.fold_thickness})
    return {
        "id": s.id, "code": s.code, "zone_id": s.zone_id,
        "slot_type": s.slot_type, "height": s.height, "capacity": s.capacity,
        "status": s.status,
        "used": used, "remaining": max(0.0, s.capacity - used) if s.status == SLOT_OK else 0.0,
        "garments": garments,
    }
