"""仓储架位与拣货交付场景测试：
容量/净高/厚度密排、两种策略对比（3格1区 vs 2格2区）、计划不占容量、
逐件确认入位、两阶段换架无双格、并发拣取锁、架位损坏、扫码失败、
取消不远程回架、缺件待办、未洗好不挡架。
"""
import threading

import pytest
from fastapi.testclient import TestClient

from app.db import SessionLocal
from app.models import (
    Garment, GarmentPosition, OperationLock, Order, StorageSlot, StorageZone,
    G_READY_PICKUP, STORE_FOLD, STORE_HANG, POS_COUNTER, POS_SLOT,
)
from app import storage_service as svc


def auth(client: TestClient, username="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def load_storage_demo(client, h):
    r = client.post("/api/demo/storage-scenario", headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def garment_by_tag(tag):
    db = SessionLocal()
    try:
        g = db.query(Garment).filter_by(tag=tag).one()
        return g.id, g.order_id
    finally:
        db.close()


def slot_by_code(code):
    db = SessionLocal()
    try:
        return db.query(StorageSlot).filter_by(code=code).one().id
    finally:
        db.close()


def position_of(garment_id):
    db = SessionLocal()
    try:
        pos = db.query(GarmentPosition).filter_by(garment_id=garment_id).first()
        if not pos:
            return None
        slot = db.get(StorageSlot, pos.slot_id) if pos.slot_id else None
        return {"type": pos.location_type, "slot": slot.code if slot else None,
                "holder": pos.counter_holder}
    finally:
        db.close()


def make_ready_garment(tag, form, thickness=None, height=None):
    """直接构造一件质检合格、维护好存放形态、但尚未入位的衣物。"""
    db = SessionLocal()
    try:
        order = db.query(Order).first()
        g = Garment(tag=tag, order_id=order.id, description=tag, status=G_READY_PICKUP,
                    storage_form=form, fold_thickness=thickness, required_height=height,
                    created_sim=0.0)
        db.add(g)
        db.commit()
        return g.id
    finally:
        db.close()


# ---------- 1. 种子：三类区域与架位容量模型 ----------

def test_seed_zones_and_capacity_model(client):
    h = auth(client)
    zones = client.get("/api/storage/zones", headers=h).json()
    types = {z["zone_type"]: z for z in zones}
    assert set(types) == {"HANG", "FOLD", "MIX"}
    hang_slots = types["HANG"]["slots"]
    assert all(s["capacity"] == 1.0 and s["height"] for s in hang_slots)  # 挂位每件1位、有净高
    fold = next(s for s in types["FOLD"]["slots"] if s["code"] == "F-01")
    assert fold["capacity"] == 2.0 and fold["used"] == 0.0  # 折格按厚度
    mix = types["MIX"]["slots"]
    assert {s["code"]: s["height"] for s in mix} == {"M-01": 150.0, "M-02": 150.0,
                                                      "M-03": None, "M-04": None}


# ---------- 2. 存放形态校验 ----------

def test_storage_form_validation(client):
    h = auth(client)
    load_storage_demo(client, h)
    coat_id, _ = garment_by_tag("ST-COAT-1")
    # 悬挂不填净高 → 400；折衣不填厚度 → 400
    assert client.post(f"/api/storage/garments/{coat_id}/form", headers=h,
                       json={"storage_form": "HANG"}).status_code == 400
    assert client.post(f"/api/storage/garments/{coat_id}/form", headers=h,
                       json={"storage_form": "FOLD"}).status_code == 400
    r = client.post(f"/api/storage/garments/{coat_id}/form", headers=h,
                    json={"storage_form": "HANG", "required_height": 140.0})
    assert r.status_code == 200 and r.json()["required_height"] == 140.0


# ---------- 3. 两种策略对比：3格/1区 vs 2格/2区（题目样例） ----------

def test_strategy_comparison_mix_vs_form(client):
    h = auth(client)
    demo = load_storage_demo(client, h)
    order_id = demo["order_id"]
    r = client.post("/api/storage/suggestions", headers=h,
                    json={"order_id": order_id, "strategy": "MIX_FIRST"})
    assert r.status_code == 200, r.text
    data = r.json()
    cmp = data["comparison"]
    # 混合区：每件 1 格共 3 格，同在 1 区
    assert cmp["MIX_FIRST"]["slots_used"] == 3 and cmp["MIX_FIRST"]["zones_used"] == 1
    # 形态分区：长衣 1 挂位 + 两薄衣同用 1 折格 = 2 格，跨 2 区
    assert cmp["FORM_PARTITION"]["slots_used"] == 2 and cmp["FORM_PARTITION"]["zones_used"] == 2
    # 混合策略的计划全部落在混合区
    zones = {z["code"]: z for z in client.get("/api/storage/zones", headers=h).json()}
    mix_slot_ids = {s["id"] for s in zones["Z-MIX"]["slots"]}
    assert all(p["slot_id"] in mix_slot_ids for p in data["plan"])
    assert len(data["plan"]) == 3

    # 切到形态分区：两件折衣被规划进同一个折格
    r = client.post("/api/storage/suggestions", headers=h,
                    json={"order_id": order_id, "strategy": "FORM_PARTITION"})
    form_plan = r.json()["plan"]
    fold_slot_used = [p["slot_id"] for p in form_plan]
    fold_tags = [g for g in demo["ready_garments"] if g["form"] == STORE_FOLD]
    fold_plan = [p for p in form_plan
                 if p["garment_id"] in {garment_by_tag(x["tag"])[0] for x in fold_tags}]
    assert len(fold_plan) == 2 and fold_plan[0]["slot_id"] == fold_plan[1]["slot_id"]
    assert len(set(fold_slot_used)) == 2  # 共 2 个架位（1 挂位 + 1 折格）


# ---------- 4. 计划格不占容量，确认入位后才占 ----------

def test_planned_does_not_consume_until_confirmed(client):
    h = auth(client)
    demo = load_storage_demo(client, h)
    client.post("/api/storage/suggestions", headers=h,
                json={"order_id": demo["order_id"], "strategy": "MIX_FIRST"})
    zones = client.get("/api/storage/zones", headers=h).json()
    mix = next(z for z in zones if z["zone_type"] == "MIX")
    # 仍是计划：所有混合格实物占用为 0
    assert all(s["used"] == 0.0 for s in mix["slots"])
    # 逐件确认实际入位
    suggestions = client.get("/api/storage/suggestions?status=PLANNED", headers=h).json()
    assert len(suggestions) == 3
    for s in suggestions:
        r = client.post(f"/api/storage/suggestions/{s['id']}/confirm", headers=h)
        assert r.status_code == 200, r.text
    zones = client.get("/api/storage/zones", headers=h).json()
    mix = next(z for z in zones if z["zone_type"] == "MIX")
    used = [s for s in mix["slots"] if s["used"] == 1.0]
    assert len(used) == 3  # 3 个混合格各 1 件
    # 计划不能冒充已存入：建议确认后状态为 STORED，PLANNED 列表清空
    assert client.get("/api/storage/suggestions?status=PLANNED", headers=h).json() == []


# ---------- 5. 长衣净高门槛 ----------

def test_hang_height_gate(client):
    h = auth(client)
    load_storage_demo(client, h)
    coat_id, _ = garment_by_tag("ST-COAT-1")  # 需净高 140
    h01, h04 = slot_by_code("H-01"), slot_by_code("H-04")  # 120 / 150
    r = client.post(f"/api/storage/garments/{coat_id}/place", headers=h, json={"slot_id": h01})
    assert r.status_code == 409 and "净高" in r.json()["detail"]
    r = client.post(f"/api/storage/garments/{coat_id}/place", headers=h, json={"slot_id": h04})
    assert r.status_code == 200
    assert position_of(coat_id)["slot"] == "H-04"


# ---------- 6. 折衣按厚度密排，超厚拒绝 ----------

def test_fold_thickness_packing(client):
    h = auth(client)
    load_storage_demo(client, h)
    f1, _ = garment_by_tag("ST-FOLD-1")
    f2, _ = garment_by_tag("ST-FOLD-2")
    f3 = make_ready_garment("ST-FOLD-3", STORE_FOLD, thickness=0.8)
    f01 = slot_by_code("F-01")  # 厚度容量 2.0
    # 两件 0.8 同格（1.6 ≤ 2.0）
    assert client.post(f"/api/storage/garments/{f1}/place", headers=h,
                       json={"slot_id": f01}).status_code == 200
    assert client.post(f"/api/storage/garments/{f2}/place", headers=h,
                       json={"slot_id": f01}).status_code == 200
    db = SessionLocal()
    try:
        slot = db.query(StorageSlot).filter_by(code="F-01").one()
        assert svc.slot_usage(db, slot) == pytest.approx(1.6)
    finally:
        db.close()
    # 第三件 0.8 → 2.4 > 2.0，容量不足拒绝
    r = client.post(f"/api/storage/garments/{f3}/place", headers=h, json={"slot_id": f01})
    assert r.status_code == 409 and "厚度" in r.json()["detail"]


# ---------- 7. 换架两阶段：在途不双格，目的位接收才切换 ----------

def test_move_two_phase_never_two_slots(client):
    h = auth(client)
    load_storage_demo(client, h)
    gid, _ = garment_by_tag("ST-FOLD-1")
    f01, f02 = slot_by_code("F-01"), slot_by_code("F-02")
    client.post(f"/api/storage/garments/{gid}/place", headers=h, json={"slot_id": f01})
    r = client.post("/api/storage/moves", headers=h,
                    json={"garment_id": gid, "to_slot_id": f02})
    assert r.status_code == 200, r.text
    move_id = r.json()["id"]
    # 在途：原位保留，且全系统仍只有一条位置（不会出现在两格）
    assert position_of(gid) == {"type": POS_SLOT, "slot": "F-01", "holder": None}
    db = SessionLocal()
    try:
        assert db.query(GarmentPosition).filter_by(garment_id=gid).count() == 1
    finally:
        db.close()
    # 目的位实际接收后才切换
    r = client.post(f"/api/storage/moves/{move_id}/complete", headers=h)
    assert r.status_code == 200 and r.json()["slot_code"] == "F-02"
    assert position_of(gid)["slot"] == "F-02"
    db = SessionLocal()
    try:
        assert db.query(GarmentPosition).filter_by(garment_id=gid).count() == 1
    finally:
        db.close()


# ---------- 8. 两个店员抢同一待拣件，只一人取得操作权 ----------

def test_concurrent_pick_lock_only_one_wins(client):
    h = auth(client)
    load_storage_demo(client, h)
    gid, order_id = garment_by_tag("ST-COAT-1")
    client.post(f"/api/storage/garments/{gid}/place", headers=h,
                json={"slot_id": slot_by_code("H-04")})
    pickup = client.post("/api/pickups", headers=h,
                         json={"order_id": order_id, "garment_ids": [gid]}).json()
    results = []

    def worker(holder):
        db = SessionLocal()
        try:
            svc.acquire_pick_lock(db, gid, holder, pickup_id=pickup["id"])
            db.commit()
            results.append("ok")
        except Exception:
            db.rollback()
            results.append("locked")
        finally:
            db.close()

    t1, t2 = threading.Thread(target=worker, args=("店员甲",)), \
        threading.Thread(target=worker, args=("店员乙",))
    t1.start(); t2.start(); t1.join(); t2.join()
    assert results.count("ok") == 1 and results.count("locked") == 1
    db = SessionLocal()
    try:
        active = db.query(OperationLock).filter_by(garment_id=gid, active=True).count()
        assert active == 1
    finally:
        db.close()


def test_concurrent_pick_to_counter_one_wins_no_duplicate_position(client):
    """完整拣取路径并发：两件线程同时把同件拣到柜台，只一成一败，最终仅一条柜台位置。"""
    from fastapi import HTTPException as HE
    h = auth(client)
    load_storage_demo(client, h)
    gid, order_id = garment_by_tag("ST-FOLD-1")
    client.post(f"/api/storage/garments/{gid}/place", headers=h,
                json={"slot_id": slot_by_code("F-01")})
    pickup = client.post("/api/pickups", headers=h,
                         json={"order_id": order_id, "garment_ids": [gid]}).json()
    outcomes = []

    def worker(holder):
        db = SessionLocal()
        try:
            svc.pick_to_counter(db, gid, holder, pickup["id"])
            db.commit()
            outcomes.append("ok")
        except HE:
            db.rollback()
            outcomes.append("conflict")
        except Exception:
            db.rollback()
            outcomes.append("error")
        finally:
            db.close()

    t1, t2 = threading.Thread(target=worker, args=("店员甲",)), \
        threading.Thread(target=worker, args=("店员乙",))
    t1.start(); t2.start(); t1.join(); t2.join()
    assert sorted(outcomes) == ["conflict", "ok"], outcomes
    db = SessionLocal()
    try:
        positions = db.query(GarmentPosition).filter_by(garment_id=gid).all()
        assert len(positions) == 1 and positions[0].location_type == POS_COUNTER
        assert db.query(OperationLock).filter_by(garment_id=gid, active=True).count() == 0
    finally:
        db.close()


# ---------- 9. 架位损坏：停止入位，在架衣物仍可取出 ----------

def test_damaged_slot_blocks_place_allows_pick(client):
    h = auth(client)
    load_storage_demo(client, h)
    gid, order_id = garment_by_tag("ST-FOLD-1")
    f02 = slot_by_code("F-02")
    client.post(f"/api/storage/garments/{gid}/place", headers=h, json={"slot_id": f02})
    extra = make_ready_garment("ST-FOLD-9", STORE_FOLD, thickness=0.5)
    # 损坏后不能再入位
    assert client.post(f"/api/storage/slots/{f02}/damage", headers=h).status_code == 200
    r = client.post(f"/api/storage/garments/{extra}/place", headers=h, json={"slot_id": f02})
    assert r.status_code == 409 and "损坏" in r.json()["detail"]
    # 在架衣物仍可拣到柜台
    p = client.post("/api/pickups", headers=h,
                    json={"order_id": order_id, "garment_ids": [gid]}).json()
    r = client.post(f"/api/pickups/{p['id']}/pick", headers=h, json={"garment_id": gid})
    assert r.status_code == 200 and r.json()["result"] == "COUNTER"
    assert position_of(gid)["type"] == POS_COUNTER
    # 修复后恢复可用
    assert client.post(f"/api/storage/slots/{f02}/repair", headers=h).status_code == 200
    assert client.post(f"/api/storage/garments/{extra}/place", headers=h,
                       json={"slot_id": f02}).status_code == 200


# ---------- 10. 领取固定件集合 + 扫码失败无副作用 + 取消不远程回架 ----------

def test_pickup_fixed_set_scan_fail_cancel_keeps_counter(client):
    h = auth(client)
    demo = load_storage_demo(client, h)
    order_id = demo["order_id"]
    coat_id, _ = garment_by_tag("ST-COAT-1")
    fold1, _ = garment_by_tag("ST-FOLD-1")
    fold2, _ = garment_by_tag("ST-FOLD-2")
    # 三件先入位
    client.post(f"/api/storage/garments/{coat_id}/place", headers=h,
                json={"slot_id": slot_by_code("H-04")})
    f01 = slot_by_code("F-01")
    client.post(f"/api/storage/garments/{fold1}/place", headers=h, json={"slot_id": f01})
    client.post(f"/api/storage/garments/{fold2}/place", headers=h, json={"slot_id": f01})
    # 本次只领大衣：件集合固定为 1 件
    p = client.post("/api/pickups", headers=h,
                    json={"order_id": order_id, "garment_ids": [coat_id]}).json()
    assert p["fixed_count"] == 1
    # 拣集合外的折衣 → 拒绝
    r = client.post(f"/api/pickups/{p['id']}/pick", headers=h, json={"garment_id": fold1})
    assert r.status_code == 400 and "不在本次" in r.json()["detail"]
    # 扫码失败：不存在的标签 / 集合外标签，均无状态变化
    assert client.post(f"/api/pickups/{p['id']}/scan", headers=h,
                       json={"tag": "NO-SUCH-TAG"}).status_code == 404
    assert client.post(f"/api/pickups/{p['id']}/scan", headers=h,
                       json={"tag": "ST-FOLD-1"}).status_code == 400
    # 拣大衣到柜台 → 交付确认才释放
    assert client.post(f"/api/pickups/{p['id']}/pick", headers=h,
                       json={"garment_id": coat_id}).json()["result"] == "COUNTER"
    assert position_of(coat_id)["type"] == POS_COUNTER
    r = client.post(f"/api/pickups/{p['id']}/deliver", headers=h, json={"garment_id": coat_id})
    assert r.status_code == 200
    assert position_of(coat_id) is None  # 交付后位置与责任释放
    assert client.post(f"/api/pickups/{p['id']}/close", headers=h).status_code == 200

    # 第二个取衣单：两件折衣拣到柜台后顾客取消 → 衣物留柜台，不远程回架
    p2 = client.post("/api/pickups", headers=h,
                     json={"order_id": order_id, "garment_ids": [fold1, fold2]}).json()
    client.post(f"/api/pickups/{p2['id']}/pick-all", headers=h)
    assert position_of(fold1)["type"] == POS_COUNTER and position_of(fold2)["type"] == POS_COUNTER
    r = client.post(f"/api/pickups/{p2['id']}/cancel", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "CANCELLED"
    # 取消没有把已搬衣物恢复到原架
    assert position_of(fold1)["type"] == POS_COUNTER
    # 须店员凭实物归架
    r = client.post(f"/api/storage/garments/{fold1}/return-to-shelf", headers=h,
                    json={"slot_id": slot_by_code("F-02")})
    assert r.status_code == 200 and position_of(fold1)["slot"] == "F-02"


# ---------- 11. 缺件留下查找待办，不阻断其余件 ----------

def test_missing_garment_creates_todo(client):
    h = auth(client)
    demo = load_storage_demo(client, h)
    order_id = demo["order_id"]
    coat_id, _ = garment_by_tag("ST-COAT-1")
    fold1, _ = garment_by_tag("ST-FOLD-1")
    # 只给大衣入位，折衣不入位（实物缺失场景）
    client.post(f"/api/storage/garments/{coat_id}/place", headers=h,
                json={"slot_id": slot_by_code("H-04")})
    p = client.post("/api/pickups", headers=h,
                    json={"order_id": order_id, "garment_ids": [coat_id, fold1]}).json()
    r = client.post(f"/api/pickups/{p['id']}/pick-all", headers=h).json()
    assert "ST-COAT-1" in r["picked"] and "ST-FOLD-1" in r["missing"]
    todos = client.get("/api/storage/todos?status=OPEN", headers=h).json()
    todo = next(t for t in todos if t["tag"] == "ST-FOLD-1")
    assert todo["type"] == "MISSING"
    # 大衣仍正常到柜台，缺件不影响
    assert position_of(coat_id)["type"] == POS_COUNTER
    assert client.post(f"/api/storage/todos/{todo['id']}/resolve", headers=h).status_code == 200
    assert client.get("/api/storage/todos?status=OPEN", headers=h).json() == []


# ---------- 12. 同单未洗好件不参与上架、不挡架位 ----------

def test_not_ready_garment_never_blocks_slots(client):
    h = auth(client)
    demo = load_storage_demo(client, h)
    r = client.post("/api/storage/suggestions", headers=h,
                    json={"order_id": demo["order_id"], "strategy": "MIX_FIRST"})
    planned_tags = {
        next(t for t in ["ST-COAT-1", "ST-FOLD-1", "ST-FOLD-2", "ST-WET-1"]
             if garment_by_tag(t)[0] == p["garment_id"])
        for p in r.json()["plan"]
    }
    assert planned_tags == {"ST-COAT-1", "ST-FOLD-1", "ST-FOLD-2"}
    wet_id, _ = garment_by_tag("ST-WET-1")
    # 未质检件没有位置，也没有任何架位被它占用
    assert position_of(wet_id) is None
    zones = client.get("/api/storage/zones", headers=h).json()
    assert all(s["used"] == 0.0 for z in zones for s in z["slots"])


# ---------- 13. 容量不足时建议如实报缺，不硬塞 ----------
def _first_order_id():
    db = SessionLocal()
    try:
        return db.query(Order).first().id
    finally:
        db.close()


def test_suggestion_reports_shortage(client):
    h = auth(client)
    demo = load_storage_demo(client, h)
    # 重复载入演示 → 409（幂等保护）
    assert client.post("/api/demo/storage-scenario", headers=h).status_code == 409
    # 损坏全部混合格后，混合策略无格可放 → shortage 非空，且不产生冒充计划
    zones = client.get("/api/storage/zones", headers=h).json()
    mix = next(z for z in zones if z["zone_type"] == "MIX")
    for s in mix["slots"]:
        client.post(f"/api/storage/slots/{s['id']}/damage", headers=h)
    r = client.post("/api/storage/suggestions", headers=h,
                    json={"order_id": demo["order_id"], "strategy": "MIX_FIRST"})
    assert r.status_code == 200
    assert len(r.json()["comparison"]["MIX_FIRST"]["shortage_garment_ids"]) == 3
    assert r.json()["plan"] == []  # 无格可放，不产生冒充计划


# ---------- 14. scan-all 不得越过固定件集合 ----------

def test_scan_all_respects_fixed_set(client):
    h = auth(client)
    demo = load_storage_demo(client, h)
    order_id = demo["order_id"]
    coat_id, _ = garment_by_tag("ST-COAT-1")
    fold1, _ = garment_by_tag("ST-FOLD-1")
    f01 = slot_by_code("F-01")
    client.post(f"/api/storage/garments/{coat_id}/place", headers=h,
                json={"slot_id": slot_by_code("H-04")})
    client.post(f"/api/storage/garments/{fold1}/place", headers=h, json={"slot_id": f01})
    # 固定集合只含大衣
    p = client.post("/api/pickups", headers=h,
                    json={"order_id": order_id, "garment_ids": [coat_id]}).json()
    client.post(f"/api/pickups/{p['id']}/pick", headers=h, json={"garment_id": coat_id})
    client.post(f"/api/pickups/{p['id']}/deliver", headers=h, json={"garment_id": coat_id})
    # scan-all 不应把集合外的折衣也交付
    r = client.post(f"/api/pickups/{p['id']}/scan-all", headers=h)
    assert r.status_code == 400  # 固定集合内已无可交付件
    detail = client.get(f"/api/orders/{order_id}", headers=h).json()
    fold = next(g for g in detail["garments"] if g["tag"] == "ST-FOLD-1")
    assert fold["status"] == "READY_PICKUP"  # 集合外件未被交付，责任仍在门店
