"""仓储架位路由：看板、存放形态、上架建议与逐件确认、换架、损坏/修复、待办。"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..clock import sim_now
from ..db import get_db
from ..deps import current_user, require_roles
from ..events import log_event
from ..models import (
    TODO_DONE, TODO_OPEN,
    SUG_PLANNED, SLOT_OK,
    STORE_FOLD, STORE_HANG, STRATEGY_FORM, STRATEGY_MIX,
    Garment, SlotMove, StorageSlot, StorageSuggestion, StorageTodo, StorageZone,
    ZONE_FOLD, ZONE_HANG, ZONE_MIX, ZONE_LABEL, User,
)
from .. import storage_service as svc

router = APIRouter(prefix="/api/storage", tags=["storage"])


# ---------- 看板 ----------

@router.get("/zones")
def list_zones(db: Session = Depends(get_db), _: User = Depends(current_user)):
    zones = db.query(StorageZone).order_by(StorageZone.id).all()
    return [svc.zone_dict(db, z) for z in zones]


@router.get("/garments/{garment_id}/position")
def get_position(garment_id: int, db: Session = Depends(get_db),
                 _: User = Depends(current_user)):
    g = db.get(Garment, garment_id)
    if not g:
        raise HTTPException(404, "衣物不存在")
    pos = svc.garment_position(db, garment_id)
    if not pos:
        return {"garment_id": garment_id, "location_type": None, "slot": None,
                "counter_holder": None}
    slot = db.get(StorageSlot, pos.slot_id) if pos.slot_id else None
    return {
        "garment_id": garment_id,
        "location_type": pos.location_type,
        "slot": svc.slot_dict(db, slot) if slot else None,
        "counter_holder": pos.counter_holder,
        "entered_sim": pos.entered_sim,
    }


# ---------- 区域 / 架位维护 ----------

class ZoneIn(BaseModel):
    code: str
    name: str
    zone_type: str  # HANG / FOLD / MIX
    note: str = ""


@router.post("/zones")
def create_zone(body: ZoneIn, db: Session = Depends(get_db),
                user: User = Depends(require_roles("CLERK"))):
    if body.zone_type not in (ZONE_HANG, ZONE_FOLD, ZONE_MIX):
        raise HTTPException(400, "区域类型须为 HANG / FOLD / MIX")
    if db.query(StorageZone).filter_by(code=body.code).count():
        raise HTTPException(409, "区域编码已存在")
    z = StorageZone(code=body.code, name=body.name, zone_type=body.zone_type, note=body.note)
    db.add(z)
    db.flush()
    log_event(db, user.name, "ZONE_CREATE", f"新建{ZONE_LABEL[body.zone_type]} {body.code}")
    db.commit()
    return svc.zone_dict(db, z)


class SlotIn(BaseModel):
    code: str
    zone_id: int
    height: float | None = None       # 挂位净高
    capacity: float = 1.0             # FOLD=厚度容量；HANG/MIX=件数


@router.post("/slots")
def create_slot(body: SlotIn, db: Session = Depends(get_db),
                user: User = Depends(require_roles("CLERK"))):
    zone = db.get(StorageZone, body.zone_id)
    if not zone:
        raise HTTPException(404, "区域不存在")
    if db.query(StorageSlot).filter_by(code=body.code).count():
        raise HTTPException(409, "架位编码已存在")
    if body.capacity <= 0:
        raise HTTPException(400, "容量必须为正数")
    slot = StorageSlot(
        code=body.code, zone_id=zone.id, slot_type=zone.zone_type,
        height=body.height, capacity=body.capacity, status=SLOT_OK,
    )
    db.add(slot)
    db.flush()
    log_event(db, user.name, "SLOT_CREATE",
              f"新建架位 {body.code}（{ZONE_LABEL[zone.zone_type]}，容量 {body.capacity}）")
    db.commit()
    return svc.slot_dict(db, slot)


@router.post("/slots/{slot_id}/damage")
def damage_slot(slot_id: int, db: Session = Depends(get_db),
                user: User = Depends(require_roles("CLERK"))):
    slot = svc.mark_slot_damaged(db, slot_id, user.name)
    db.commit()
    return svc.slot_dict(db, slot)


@router.post("/slots/{slot_id}/repair")
def repair_slot(slot_id: int, db: Session = Depends(get_db),
                user: User = Depends(require_roles("CLERK"))):
    slot = svc.repair_slot(db, slot_id, user.name)
    db.commit()
    return svc.slot_dict(db, slot)


# ---------- 存放形态 ----------

class FormIn(BaseModel):
    storage_form: str                       # HANG / FOLD
    fold_thickness: float | None = None
    required_height: float | None = None


@router.post("/garments/{garment_id}/form")
def set_form(garment_id: int, body: FormIn, db: Session = Depends(get_db),
             user: User = Depends(require_roles("CLERK", "QC"))):
    g = db.get(Garment, garment_id)
    if not g:
        raise HTTPException(404, "衣物不存在")
    if body.storage_form == STORE_HANG:
        if body.required_height is None or body.required_height <= 0:
            raise HTTPException(400, "悬挂长衣需填写所需净高")
        g.storage_form = STORE_HANG
        g.required_height = body.required_height
        g.fold_thickness = None
    elif body.storage_form == STORE_FOLD:
        if body.fold_thickness is None or body.fold_thickness <= 0:
            raise HTTPException(400, "折衣需填写实际厚度")
        g.storage_form = STORE_FOLD
        g.fold_thickness = body.fold_thickness
        g.required_height = None
    else:
        raise HTTPException(400, "存放形态须为 HANG 或 FOLD")
    log_event(db, user.name, "STORAGE_FORM",
              f"衣物 {g.tag} 存放形态：{body.storage_form}"
              + (f"，厚度 {body.fold_thickness}" if body.storage_form == STORE_FOLD
                 else f"，需净高 {body.required_height}"),
              order_id=g.order_id, garment_id=g.id)
    db.commit()
    return {"id": g.id, "storage_form": g.storage_form,
            "fold_thickness": g.fold_thickness, "required_height": g.required_height}


# ---------- 上架建议（计划，不占容量） ----------

class SuggestIn(BaseModel):
    order_id: int
    strategy: str = STRATEGY_MIX     # MIX_FIRST / FORM_PARTITION


@router.post("/suggestions")
def create_suggestions(body: SuggestIn, db: Session = Depends(get_db),
                       user: User = Depends(require_roles("CLERK"))):
    if body.strategy not in (STRATEGY_MIX, STRATEGY_FORM):
        raise HTTPException(400, "策略须为 MIX_FIRST 或 FORM_PARTITION")
    result = svc.build_suggestions(db, body.order_id, body.strategy, user.name)
    db.commit()
    return result


@router.get("/suggestions")
def list_suggestions(status: str = SUG_PLANNED, db: Session = Depends(get_db),
                     _: User = Depends(current_user)):
    q = db.query(StorageSuggestion)
    q = q.filter_by(status=status) if status else q
    out = []
    for s in q.order_by(StorageSuggestion.id.desc()).all():
        g = db.get(Garment, s.garment_id)
        slot = db.get(StorageSlot, s.slot_id)
        out.append({
            "id": s.id, "garment_id": g.id, "tag": g.tag,
            "description": g.description, "order_id": g.order_id,
            "slot_id": slot.id, "slot_code": slot.code,
            "zone_id": slot.zone_id, "strategy": s.strategy, "status": s.status,
        })
    return out


@router.post("/suggestions/{suggestion_id}/confirm")
def confirm_suggestion(suggestion_id: int, db: Session = Depends(get_db),
                       user: User = Depends(require_roles("CLERK"))):
    pos = svc.confirm_stored(db, suggestion_id, user.name)
    db.commit()
    slot = db.get(StorageSlot, pos.slot_id)
    return {"garment_id": pos.garment_id, "slot_code": slot.code, "status": "STORED"}


@router.post("/suggestions/{suggestion_id}/cancel")
def cancel_suggestion(suggestion_id: int, db: Session = Depends(get_db),
                      user: User = Depends(require_roles("CLERK"))):
    svc.cancel_suggestion(db, suggestion_id, user.name)
    db.commit()
    return {"id": suggestion_id, "status": "CANCELLED"}


# ---------- 直接入位（补录） ----------

class PlaceIn(BaseModel):
    slot_id: int


@router.post("/garments/{garment_id}/place")
def place_garment(garment_id: int, body: PlaceIn, db: Session = Depends(get_db),
                  user: User = Depends(require_roles("CLERK"))):
    pos = svc.place_direct(db, garment_id, body.slot_id, user.name)
    db.commit()
    slot = db.get(StorageSlot, pos.slot_id)
    return {"garment_id": pos.garment_id, "slot_code": slot.code}


class ReturnIn(BaseModel):
    slot_id: int


@router.post("/garments/{garment_id}/return-to-shelf")
def return_to_shelf(garment_id: int, body: ReturnIn, db: Session = Depends(get_db),
                    user: User = Depends(require_roles("CLERK"))):
    """取消领取后，店员凭实物把柜台衣物放回架位（系统不能远程自动回架）。"""
    pos = svc.return_to_shelf(db, garment_id, body.slot_id, user.name)
    db.commit()
    slot = db.get(StorageSlot, pos.slot_id)
    return {"garment_id": pos.garment_id, "slot_code": slot.code}


# ---------- 换架（两阶段） ----------

class MoveIn(BaseModel):
    garment_id: int
    to_slot_id: int


@router.post("/moves")
def start_move(body: MoveIn, db: Session = Depends(get_db),
               user: User = Depends(require_roles("CLERK"))):
    move = svc.start_move(db, body.garment_id, body.to_slot_id, user.name)
    db.commit()
    return _move_dict(db, move)


@router.post("/moves/{move_id}/complete")
def complete_move(move_id: int, db: Session = Depends(get_db),
                  user: User = Depends(require_roles("CLERK"))):
    pos = svc.complete_move(db, move_id, user.name)
    db.commit()
    slot = db.get(StorageSlot, pos.slot_id)
    return {"garment_id": pos.garment_id, "slot_code": slot.code, "status": "DONE"}


@router.post("/moves/{move_id}/cancel")
def cancel_move(move_id: int, db: Session = Depends(get_db),
                user: User = Depends(require_roles("CLERK"))):
    svc.cancel_move(db, move_id, user.name)
    db.commit()
    return {"id": move_id, "status": "CANCELLED"}


@router.get("/moves")
def list_moves(status: str = "IN_TRANSIT", db: Session = Depends(get_db),
               _: User = Depends(current_user)):
    q = db.query(SlotMove)
    if status:
        q = q.filter_by(status=status)
    return [_move_dict(db, m) for m in q.order_by(SlotMove.id.desc()).all()]


def _move_dict(db: Session, m: SlotMove) -> dict:
    g = db.get(Garment, m.garment_id)
    frm = db.get(StorageSlot, m.from_slot_id)
    to = db.get(StorageSlot, m.to_slot_id)
    return {
        "id": m.id, "garment_id": g.id, "tag": g.tag, "order_id": g.order_id,
        "from_slot": frm.code, "to_slot": to.code, "status": m.status,
        "created_by": m.created_by,
    }


# ---------- 缺件查找待办 ----------

@router.get("/todos")
def list_todos(status: str = TODO_OPEN, db: Session = Depends(get_db),
               _: User = Depends(current_user)):
    q = db.query(StorageTodo)
    if status:
        q = q.filter_by(status=status)
    out = []
    for t in q.order_by(StorageTodo.id.desc()).all():
        g = db.get(Garment, t.garment_id)
        out.append({
            "id": t.id, "garment_id": g.id, "tag": g.tag,
            "description": g.description, "order_id": g.order_id,
            "pickup_id": t.pickup_id, "type": t.type, "status": t.status,
            "note": t.note, "created_by": t.created_by, "created_sim": t.created_sim,
        })
    return out


@router.post("/todos/{todo_id}/resolve")
def resolve_todo(todo_id: int, db: Session = Depends(get_db),
                 user: User = Depends(require_roles("CLERK"))):
    t = db.get(StorageTodo, todo_id)
    if not t or t.status != TODO_OPEN:
        raise HTTPException(409, "待办不存在或已处理")
    t.status = TODO_DONE
    t.resolved_sim = sim_now(db)
    log_event(db, user.name, "TODO_RESOLVE",
              f"缺件查找待办 #{t.id}（衣物 {db.get(Garment, t.garment_id).tag}）已处理",
              garment_id=t.garment_id)
    db.commit()
    return {"id": t.id, "status": TODO_DONE}
