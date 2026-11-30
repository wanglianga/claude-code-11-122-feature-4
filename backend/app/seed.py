"""初始数据：账号、虚构程序、清机表、设备、虚拟时钟、仓储架位。
所有织物/程序/设备均为虚构规则，不构成真实化学处理建议。"""
from sqlalchemy.orm import Session

from .models import (
    CleaningRule, Machine, Program, SimClock, StorageSlot, StorageZone, User,
    ZONE_FOLD, ZONE_HANG, ZONE_MIX,
)
from .security import hash_password

USERS = [
    ("admin", "admin123", "店长·管理员", "ADMIN"),
    ("intake", "intake123", "收衣员·小收", "INTAKE"),
    ("operator", "operator123", "机台员·小机", "OPERATOR"),
    ("qc", "qc123", "质检员·小检", "QC"),
    ("clerk", "clerk123", "取衣员·小取", "CLERK"),
]

# (code, name, minutes, description) —— 虚构程序
PROGRAMS = [
    ("BLUE", "蓝程序", 6, "虚构程序：适用于深蓝色系织物的标准洗护（演示规则，非真实建议）"),
    ("LIGHT", "浅色程序", 6, "虚构程序：适用于浅色系织物的标准洗护（演示规则，非真实建议）"),
    ("SOFT", "柔护程序", 8, "虚构程序：轻柔洗护（演示规则，非真实建议）"),
    ("STRONG", "强净程序", 10, "虚构程序：加强洗护（演示规则，非真实建议）"),
]

# (from_code, to_code, minutes) —— 清机表：按前后程序确定
CLEANING_RULES = [
    ("BLUE", "LIGHT", 5),   # 蓝后浅需清机 5 分钟
    ("LIGHT", "BLUE", 0),   # 浅后蓝不需清机
    ("BLUE", "SOFT", 3),
    ("SOFT", "BLUE", 2),
    ("BLUE", "STRONG", 4),
    ("STRONG", "BLUE", 4),
    ("LIGHT", "SOFT", 2),
    ("SOFT", "LIGHT", 3),
    ("LIGHT", "STRONG", 4),
    ("STRONG", "LIGHT", 5),
    ("SOFT", "STRONG", 3),
    ("STRONG", "SOFT", 4),
]


def seed(db: Session) -> None:
    if db.query(User).count() == 0:
        for username, password, name, role in USERS:
            db.add(User(username=username, password_hash=hash_password(password),
                        name=name, role=role))
    if db.query(Program).count() == 0:
        for code, name, minutes, desc in PROGRAMS:
            db.add(Program(code=code, name=name, minutes=minutes, description=desc))
        db.flush()
        programs = {p.code: p for p in db.query(Program)}
        for f, t, m in CLEANING_RULES:
            db.add(CleaningRule(from_program_id=programs[f].id,
                                to_program_id=programs[t].id, minutes=m))
    if db.query(Machine).count() == 0:
        db.add(Machine(name="XY-01 星云洗护机（虚构设备）", state="IDLE", last_program_id=None))
    if db.get(SimClock, 1) is None:
        db.add(SimClock(id=1, now=0.0))
    if db.query(StorageZone).count() == 0:
        _seed_storage(db)
    db.commit()


def _seed_storage(db: Session) -> None:
    """三类区域 + 架位。挂位按净高、折格按厚度容量、混合格每件 1 格。"""
    hang = StorageZone(code="Z-HANG", name="挂架区", zone_type=ZONE_HANG,
                       note="只收悬挂长衣，挂位有净高门槛，每件 1 位")
    fold = StorageZone(code="Z-FOLD", name="折衣格区", zone_type=ZONE_FOLD,
                       note="只收折衣，按厚度占用，可多件同格密排")
    mix = StorageZone(code="Z-MIX", name="混合区", zone_type=ZONE_MIX,
                      note="每件各占 1 格，同单尽量集中、少跨区；带净高的格可挂长衣")
    db.add_all([hang, fold, mix])
    db.flush()
    # 挂位：净高（厘米，虚构单位），容量固定 1 件
    for code, height in (("H-01", 120.0), ("H-02", 120.0), ("H-03", 120.0), ("H-04", 150.0)):
        db.add(StorageSlot(code=code, zone_id=hang.id, slot_type=ZONE_HANG,
                           height=height, capacity=1.0))
    # 折格：厚度容量 2.0，两件薄折衣（各 0.5~1.0）可同格
    for code in ("F-01", "F-02", "F-03"):
        db.add(StorageSlot(code=code, zone_id=fold.id, slot_type=ZONE_FOLD,
                           height=None, capacity=2.0))
    # 混合格：每件 1 格；M-01/M-02 带净高可挂长衣，M-03/M-04 为无挂杆格（仅折衣）
    for code, height in (("M-01", 150.0), ("M-02", 150.0),
                         ("M-03", None), ("M-04", None)):
        db.add(StorageSlot(code=code, zone_id=mix.id, slot_type=ZONE_MIX,
                           height=height, capacity=1.0))
