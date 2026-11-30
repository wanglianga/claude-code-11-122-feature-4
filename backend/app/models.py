"""数据模型。所有“时间”字段（*_sim）均为虚拟时钟分钟数（T+分钟），
真实墙钟时间仅用于审计（created_at）。"""
from datetime import datetime, timezone

from sqlalchemy import (
    Column, Integer, String, Text, Float, ForeignKey, DateTime, UniqueConstraint, Index, Boolean, text
)
from sqlalchemy.orm import relationship

from .db import Base


def utcnow():
    return datetime.now(timezone.utc)


# ---------- 角色 ----------
ROLE_ADMIN = "ADMIN"
ROLE_INTAKE = "INTAKE"      # 收衣员
ROLE_OPERATOR = "OPERATOR"  # 机台员
ROLE_QC = "QC"              # 质检员
ROLE_CLERK = "CLERK"        # 取衣员
ALL_ROLES = [ROLE_ADMIN, ROLE_INTAKE, ROLE_OPERATOR, ROLE_QC, ROLE_CLERK]

# ---------- 衣物状态 ----------
G_RECEIVED = "RECEIVED"                # 已收衣（待顾客批准程序）
G_APPROVED = "APPROVED"                # 程序已批准，待入批
G_BATCHED = "BATCHED"                  # 已入批（被该批占用）
G_IN_MACHINE = "IN_MACHINE"            # 设备已实际接收，机内
G_WASHED = "WASHED"                    # 结束回执已登记，待质检（回执≠已质检）
G_READY_PICKUP = "READY_PICKUP"        # 质检可交付，待领取
G_PENDING_CUSTOMER = "PENDING_CUSTOMER"  # 质检存疑，待顾客决定
G_DELIVERED = "DELIVERED"              # 已交付
G_WITHDRAWN = "WITHDRAWN"              # 已撤件（双方确认）

GARMENT_LOCATION = {
    G_RECEIVED: "门店待办区（待批准程序）",
    G_APPROVED: "门店待洗区",
    G_BATCHED: "门店待洗区（已入批）",
    G_IN_MACHINE: "机内",
    G_WASHED: "待检区",
    G_READY_PICKUP: "可取区",
    G_PENDING_CUSTOMER: "待检区（待顾客决定）",
    G_DELIVERED: "已交顾客",
    G_WITHDRAWN: "已撤件交还",
}

# 订单仍未完成的责任（按衣物状态）
GARMENT_RESPONSIBILITY = {
    G_RECEIVED: "待顾客批准洗护程序",
    G_APPROVED: "待编入洗衣批",
    G_BATCHED: "待上机洗护",
    G_IN_MACHINE: "机内洗护中，门店保管责任",
    G_WASHED: "待质检（结束回执不等于已质检）",
    G_READY_PICKUP: "待顾客领取，门店保管责任",
    G_PENDING_CUSTOMER: "质检存疑，待顾客决定",
    G_DELIVERED: "已完成交付",
    G_WITHDRAWN: "已撤件（双方确认）",
}

# ---------- 批次状态 ----------
B_DRAFT = "DRAFT"
B_READY = "READY"
B_QUEUED = "QUEUED"
B_IN_PROGRESS = "IN_PROGRESS"
B_DONE = "DONE"
B_CANCELLED = "CANCELLED"

# ---------- 机台运行状态 ----------
R_PLANNED = "PLANNED"                    # 已排程未启动
R_CLEANING_PENDING = "CLEANING_PENDING"  # 待清机
R_CLEANING = "CLEANING"                  # 清机中
R_AWAIT_ACCEPT = "AWAIT_ACCEPT"          # 待设备接收装载
R_RUNNING = "RUNNING"                    # 程序运行中
R_AWAIT_RECEIPT = "AWAIT_RECEIPT"        # 程序已结束但结束回执缺失
R_DONE = "DONE"

# ---------- 质检结果 ----------
QC_DELIVERABLE = "DELIVERABLE"
QC_REWORK = "REWORK"
QC_PENDING = "PENDING_CUSTOMER"

# ---------- 存放形态（决定可用架位类型与占用口径） ----------
STORE_HANG = "HANG"        # 长衣/需悬挂：只能用净高足够的挂位，每件占 1 个挂位
STORE_FOLD = "FOLD"        # 折衣：按实际厚度占折格容量
STORAGE_FORM_LABEL = {
    STORE_HANG: "悬挂（长衣）",
    STORE_FOLD: "折衣",
}

# ---------- 区域 / 架位类型 ----------
ZONE_HANG = "HANG"         # 挂架区：只收悬挂件，按“挂位”计容量（净高门槛）
ZONE_FOLD = "FOLD"         # 折衣格区：只收折衣，按“厚度”计容量（多件可同格密排）
ZONE_MIX = "MIX"           # 混合区：每件各占 1 格，同单尽量集中、少跨区
ZONE_LABEL = {
    ZONE_HANG: "挂架区",
    ZONE_FOLD: "折衣格区",
    ZONE_MIX: "混合区",
}
SLOT_OK = "OK"             # 架位正常可用（是否可放仍以当前实物占用为准）
SLOT_DAMAGED = "DAMAGED"   # 架位损坏：停止入位，仅允许取出

# ---------- 上架建议 / 存放位置 / 锁 / 待办 状态 ----------
SUG_PLANNED = "PLANNED"    # 仅计划：未确认前不占容量，不能冒充已存入
SUG_STORED = "STORED"      # 店员逐件确认实际入位
SUG_CANCELLED = "CANCELLED"

POS_SLOT = "SLOT"          # 在架位上
POS_COUNTER = "COUNTER"    # 已拣到柜台暂存（门店仍负保管责任，交付确认才释放）

PICKUP_OPEN = "OPEN"
PICKUP_CLOSED = "CLOSED"
PICKUP_CANCELLED = "CANCELLED"  # 顾客取消领取

LOCK_PICK = "PICK"         # 待拣件操作权（两个店员抢同一件只能一个取得）
LOCK_MOVE = "MOVE"         # 换架操作权

TODO_MISSING = "MISSING"   # 缺件查找待办
TODO_OPEN = "OPEN"
TODO_DONE = "DONE"

# 上架策略
STRATEGY_MIX = "MIX_FIRST"        # 同单尽量放混合区：少跨区，通常多占空间
STRATEGY_FORM = "FORM_PARTITION"  # 按形态固定分区密排：省空间，可能多区拣取


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    username = Column(String(64), unique=True, nullable=False)
    password_hash = Column(String(256), nullable=False)
    name = Column(String(64), nullable=False)
    role = Column(String(16), nullable=False)


class Customer(Base):
    __tablename__ = "customers"
    id = Column(Integer, primary_key=True)
    name = Column(String(64), nullable=False)
    phone = Column(String(32), unique=True, nullable=False)


class Program(Base):
    """虚构洗护程序，不构成真实化学处理建议。"""
    __tablename__ = "programs"
    id = Column(Integer, primary_key=True)
    code = Column(String(32), unique=True, nullable=False)
    name = Column(String(64), nullable=False)
    minutes = Column(Integer, nullable=False)  # 程序运行时长（虚拟分钟）
    description = Column(String(256), default="")


class CleaningRule(Base):
    """清机表：前一程序 → 后一程序 所需清机分钟数。"""
    __tablename__ = "cleaning_rules"
    id = Column(Integer, primary_key=True)
    from_program_id = Column(Integer, ForeignKey("programs.id"), nullable=False)
    to_program_id = Column(Integer, ForeignKey("programs.id"), nullable=False)
    minutes = Column(Integer, nullable=False)
    __table_args__ = (UniqueConstraint("from_program_id", "to_program_id"),)


class Machine(Base):
    __tablename__ = "machines"
    id = Column(Integer, primary_key=True)
    name = Column(String(64), nullable=False)
    last_program_id = Column(Integer, ForeignKey("programs.id"), nullable=True)  # 初始为空：允许任一程序
    state = Column(String(16), nullable=False, default="IDLE")  # IDLE / BUSY


class Order(Base):
    __tablename__ = "orders"
    id = Column(Integer, primary_key=True)
    code = Column(String(32), unique=True, nullable=False)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)
    status = Column(String(16), nullable=False, default="OPEN")  # OPEN/CONFIRMED/COMPLETED
    intake_count = Column(Integer, nullable=True)  # 顾客确认后固定
    count_confirmed_by = Column(String(64), nullable=True)
    count_confirmed_sim = Column(Float, nullable=True)
    created_sim = Column(Float, nullable=False, default=0.0)
    customer = relationship("Customer")


class Garment(Base):
    __tablename__ = "garments"
    id = Column(Integer, primary_key=True)
    tag = Column(String(64), unique=True, nullable=False)  # 每件独立标签，全店唯一
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=False)
    description = Column(String(128), nullable=False, default="")
    fabric = Column(String(64), default="")      # 虚构织物
    color = Column(String(32), default="")
    photo_path = Column(String(256), nullable=True)  # 外观照片
    damage_notes = Column(Text, default="")      # 原有破损记录
    stain_estimate = Column(Text, default="")    # 污渍效果预估（非保证）
    proposed_program_id = Column(Integer, ForeignKey("programs.id"), nullable=True)   # 门店建议程序
    approved_program_id = Column(Integer, ForeignKey("programs.id"), nullable=True)   # 顾客批准快照
    approved_by = Column(String(64), nullable=True)
    approved_sim = Column(Float, nullable=True)
    status = Column(String(24), nullable=False, default=G_RECEIVED)
    rework_count = Column(Integer, nullable=False, default=0)
    # 存放形态：质检可交付后由门店维护。HANG 长衣只净高足够挂位；FOLD 按厚度占折格
    storage_form = Column(String(8), nullable=True)
    fold_thickness = Column(Float, nullable=True)  # 折衣实际厚度（折格容量单位），仅 FOLD
    required_height = Column(Float, nullable=True)  # 悬挂所需净高（挂位净高门槛），仅 HANG
    delivered_pickup_id = Column(Integer, ForeignKey("pickups.id"), nullable=True)
    created_sim = Column(Float, nullable=False, default=0.0)
    order = relationship("Order")
    approved_program = relationship("Program", foreign_keys=[approved_program_id])
    proposed_program = relationship("Program", foreign_keys=[proposed_program_id])


class OrderChange(Base):
    """收衣数量确认后的新增件/撤件，需双方确认，不直接改原清单。"""
    __tablename__ = "order_changes"
    id = Column(Integer, primary_key=True)
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=False)
    type = Column(String(8), nullable=False)  # ADD / REMOVE
    status = Column(String(16), nullable=False, default="PENDING")  # PENDING/CONFIRMED/REJECTED
    payload = Column(Text, nullable=False, default="[]")  # JSON
    created_by = Column(String(64), nullable=False)
    created_sim = Column(Float, nullable=False, default=0.0)
    confirmed_by = Column(String(64), nullable=True)
    confirmed_sim = Column(Float, nullable=True)
    order = relationship("Order")


class ProgramChange(Base):
    """程序批准后的改动：必须重新经顾客确认。"""
    __tablename__ = "program_changes"
    id = Column(Integer, primary_key=True)
    garment_id = Column(Integer, ForeignKey("garments.id"), nullable=False)
    old_program_id = Column(Integer, ForeignKey("programs.id"), nullable=False)
    new_program_id = Column(Integer, ForeignKey("programs.id"), nullable=False)
    reason = Column(String(256), default="")
    status = Column(String(16), nullable=False, default="PENDING")
    created_by = Column(String(64), nullable=False)
    created_sim = Column(Float, nullable=False, default=0.0)
    confirmed_by = Column(String(64), nullable=True)
    confirmed_sim = Column(Float, nullable=True)
    garment = relationship("Garment")


class Batch(Base):
    """洗衣批：READY 后成员与程序固定，不自动合并。"""
    __tablename__ = "batches"
    id = Column(Integer, primary_key=True)
    code = Column(String(32), unique=True, nullable=False)
    program_id = Column(Integer, ForeignKey("programs.id"), nullable=False)
    status = Column(String(16), nullable=False, default=B_DRAFT)
    ready_at_sim = Column(Float, nullable=True)
    ready_seq = Column(Integer, nullable=True)  # 就绪先后（先到先做依据）
    deadline_sim = Column(Float, nullable=False)  # 承诺最迟完成（虚拟分钟，绝对时刻）
    note = Column(String(256), default="")
    created_sim = Column(Float, nullable=False, default=0.0)
    program = relationship("Program")


class BatchItem(Base):
    __tablename__ = "batch_items"
    id = Column(Integer, primary_key=True)
    batch_id = Column(Integer, ForeignKey("batches.id"), nullable=False)
    garment_id = Column(Integer, ForeignKey("garments.id"), nullable=False)
    __table_args__ = (UniqueConstraint("batch_id", "garment_id"),)


class MachineRun(Base):
    """一次上机运行：计划时间 + 实际事件时间分列。"""
    __tablename__ = "machine_runs"
    id = Column(Integer, primary_key=True)
    machine_id = Column(Integer, ForeignKey("machines.id"), nullable=False)
    batch_id = Column(Integer, ForeignKey("batches.id"), nullable=False)
    seq = Column(Integer, nullable=False)  # 队列顺序，未完成不能跳到下一批
    planned_cleaning_minutes = Column(Integer, nullable=False, default=0)
    planned_start = Column(Float, nullable=False)   # 计划开始（含清机）
    planned_finish = Column(Float, nullable=False)  # 计划完成
    status = Column(String(20), nullable=False, default=R_PLANNED)
    cleaning_started_sim = Column(Float, nullable=True)
    cleaning_done_sim = Column(Float, nullable=True)
    cleaning_interruptions = Column(Integer, nullable=False, default=0)
    accept_sim = Column(Float, nullable=True)      # 设备实际接收时刻
    run_ended_sim = Column(Float, nullable=True)   # 程序结束时刻
    receipt_sim = Column(Float, nullable=True)     # 结束回执登记时刻
    finish_sim = Column(Float, nullable=True)      # 运行完成（回执登记）
    batch = relationship("Batch")


class QCRecord(Base):
    __tablename__ = "qc_records"
    id = Column(Integer, primary_key=True)
    garment_id = Column(Integer, ForeignKey("garments.id"), nullable=False)
    run_id = Column(Integer, ForeignKey("machine_runs.id"), nullable=True)
    result = Column(String(20), nullable=False)  # DELIVERABLE/REWORK/PENDING_CUSTOMER
    note = Column(String(256), default="")
    inspector = Column(String(64), nullable=False)
    created_sim = Column(Float, nullable=False, default=0.0)


class Pickup(Base):
    __tablename__ = "pickups"
    id = Column(Integer, primary_key=True)
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=False)
    clerk = Column(String(64), nullable=False)
    status = Column(String(16), nullable=False, default=PICKUP_OPEN)  # OPEN/CLOSED/CANCELLED
    created_sim = Column(Float, nullable=False, default=0.0)
    closed_sim = Column(Float, nullable=True)
    cancelled_sim = Column(Float, nullable=True)
    order = relationship("Order")


class PickupItem(Base):
    __tablename__ = "pickup_items"
    id = Column(Integer, primary_key=True)
    pickup_id = Column(Integer, ForeignKey("pickups.id"), nullable=False)
    garment_id = Column(Integer, ForeignKey("garments.id"), nullable=False)
    delivered_sim = Column(Float, nullable=False, default=0.0)
    # 一件衣物全系统只能被交付一次：并发交付由该唯一约束兜底
    __table_args__ = (UniqueConstraint("garment_id", name="uq_pickup_items_garment"),)


class SimClock(Base):
    __tablename__ = "sim_clock"
    id = Column(Integer, primary_key=True)
    now = Column(Float, nullable=False, default=0.0)


class Event(Base):
    """事件日志：责任追踪依据。"""
    __tablename__ = "events"
    id = Column(Integer, primary_key=True)
    sim_now = Column(Float, nullable=False, default=0.0)
    actor = Column(String(64), nullable=False)
    action = Column(String(64), nullable=False)
    detail = Column(Text, default="")
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=True)
    garment_id = Column(Integer, ForeignKey("garments.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)


# ---------- 仓储：区域与架位 ----------

class StorageZone(Base):
    """存放区域：挂架区 / 折衣格区 / 混合区。"""
    __tablename__ = "storage_zones"
    id = Column(Integer, primary_key=True)
    code = Column(String(32), unique=True, nullable=False)
    name = Column(String(64), nullable=False)
    zone_type = Column(String(8), nullable=False)  # HANG / FOLD / MIX
    note = Column(String(256), default="")


class StorageSlot(Base):
    """架位（挂位 / 折格 / 混合格）。
    - HANG 挂位：height 为净高，只能放 required_height<=height 的悬挂件，每件 1 位；
    - FOLD 折格：capacity 为厚度容量，折衣按 fold_thickness 占用，可多件同格密排；
    - MIX 混合格：每件各占 1 格（capacity 按“件”计），同单尽量集中。
    架位是否可用以当前实物占用与损坏状态为准，计划格不算占用。"""
    __tablename__ = "storage_slots"
    id = Column(Integer, primary_key=True)
    code = Column(String(32), unique=True, nullable=False)
    zone_id = Column(Integer, ForeignKey("storage_zones.id"), nullable=False)
    slot_type = Column(String(8), nullable=False)   # HANG / FOLD / MIX（与区域一致）
    height = Column(Float, nullable=True)           # 挂位净高（仅 HANG/MIX 的悬挂门槛；MIX 挂格）
    capacity = Column(Float, nullable=False, default=1.0)  # FOLD=厚度容量；HANG/MIX=可容件数（一般 1）
    status = Column(String(8), nullable=False, default=SLOT_OK)  # OK / DAMAGED
    zone = relationship("StorageZone")


class GarmentPosition(Base):
    """单件衣物在店内的唯一当前实物位置（架位或柜台）。
    一件衣物全系统至多一条有效位置记录，保证不会同时显示在两个格；
    换架采用两阶段：目的位实际接收后才删除原位记录。"""
    __tablename__ = "garment_positions"
    id = Column(Integer, primary_key=True)
    garment_id = Column(Integer, ForeignKey("garments.id"), nullable=False, unique=True)
    location_type = Column(String(8), nullable=False)  # SLOT / COUNTER
    slot_id = Column(Integer, ForeignKey("storage_slots.id"), nullable=True)
    counter_holder = Column(String(64), nullable=True)  # 柜台暂存保管人（取衣员）
    entered_sim = Column(Float, nullable=False, default=0.0)
    slot = relationship("StorageSlot")


class StorageSuggestion(Base):
    """上架建议（计划）。status=PLANNED 时不占任何容量；店员逐件确认实际入位后转 STORED。"""
    __tablename__ = "storage_suggestions"
    id = Column(Integer, primary_key=True)
    garment_id = Column(Integer, ForeignKey("garments.id"), nullable=False)
    slot_id = Column(Integer, ForeignKey("storage_slots.id"), nullable=False)
    strategy = Column(String(16), nullable=False)  # MIX_FIRST / FORM_PARTITION
    status = Column(String(10), nullable=False, default=SUG_PLANNED)  # PLANNED/STORED/CANCELLED
    created_by = Column(String(64), nullable=False)
    created_sim = Column(Float, nullable=False, default=0.0)
    stored_sim = Column(Float, nullable=True)
    __table_args__ = (Index("ix_suggestion_garment_open", "garment_id",
                            postgresql_where=text("status = 'PLANNED'")),)


class SlotMove(Base):
    """换架工单（两阶段）。目的位实际接收前保留原位，期间同件不会出现在两格。"""
    __tablename__ = "slot_moves"
    id = Column(Integer, primary_key=True)
    garment_id = Column(Integer, ForeignKey("garments.id"), nullable=False)
    from_slot_id = Column(Integer, ForeignKey("storage_slots.id"), nullable=False)
    to_slot_id = Column(Integer, ForeignKey("storage_slots.id"), nullable=False)
    status = Column(String(12), nullable=False, default="IN_TRANSIT")  # IN_TRANSIT / DONE / CANCELLED
    created_by = Column(String(64), nullable=False)
    created_sim = Column(Float, nullable=False, default=0.0)
    completed_sim = Column(Float, nullable=True)


class OperationLock(Base):
    """待拣/换架操作权。部分唯一索引保证同一衣物同时只有一个有效锁。"""
    __tablename__ = "operation_locks"
    id = Column(Integer, primary_key=True)
    garment_id = Column(Integer, ForeignKey("garments.id"), nullable=False)
    lock_type = Column(String(8), nullable=False)   # PICK / MOVE
    holder = Column(String(64), nullable=False)
    pickup_id = Column(Integer, ForeignKey("pickups.id"), nullable=True)
    move_id = Column(Integer, ForeignKey("slot_moves.id"), nullable=True)
    acquired_sim = Column(Float, nullable=False, default=0.0)
    __table_args__ = (
        Index("ix_oplock_garment_active", "garment_id", unique=True,
              postgresql_where=text("active = true")),
    )
    active = Column(Boolean, nullable=False, default=True)


class PickupListItem(Base):
    """顾客发起领取时固定的本次件集合（快照），随后不随订单状态变化。"""
    __tablename__ = "pickup_list_items"
    id = Column(Integer, primary_key=True)
    pickup_id = Column(Integer, ForeignKey("pickups.id"), nullable=False)
    garment_id = Column(Integer, ForeignKey("garments.id"), nullable=False)
    __table_args__ = (UniqueConstraint("pickup_id", "garment_id"),)


class StorageTodo(Base):
    """缺件查找等待办：拣货时发现实物不在系统所示位置，登记后继续其余件。"""
    __tablename__ = "storage_todos"
    id = Column(Integer, primary_key=True)
    garment_id = Column(Integer, ForeignKey("garments.id"), nullable=False)
    pickup_id = Column(Integer, ForeignKey("pickups.id"), nullable=True)
    type = Column(String(16), nullable=False, default=TODO_MISSING)
    status = Column(String(8), nullable=False, default=TODO_OPEN)  # OPEN / DONE
    note = Column(String(256), default="")
    created_by = Column(String(64), nullable=False)
    created_sim = Column(Float, nullable=False, default=0.0)
    resolved_sim = Column(Float, nullable=True)
