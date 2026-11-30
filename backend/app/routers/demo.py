"""演示场景：题目样例 A/B 两批。
A 批（蓝程序）较早接收，B 批（浅色程序）随后；两批各运行 6 分钟，最迟 T+20 完成。
清机表：蓝→浅 5 分钟，浅→蓝 0 分钟；初始设备允许任一程序。
FCFS(AB)：A T+6 好、B T+17 好；调序少清机(BA)：B T+6 好、A T+12 好。"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..clock import sim_now
from ..db import get_db
from ..deps import require_roles
from ..events import log_event
from ..models import (
    Batch, BatchItem, Customer, G_APPROVED, G_BATCHED, G_READY_PICKUP, G_WASHED,
    Garment, Order, Program, STORE_FOLD, STORE_HANG, User,
)

router = APIRouter(prefix="/api/demo", tags=["demo"])

DEMO_TAGS = ["DEMO-A-001", "DEMO-B-001"]
STORAGE_DEMO_TAGS = ["ST-COAT-1", "ST-FOLD-1", "ST-FOLD-2", "ST-WET-1"]


@router.post("/ab-scenario")
def create_ab_scenario(
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("OPERATOR", "INTAKE")),
):
    if db.query(Garment).filter(Garment.tag.in_(DEMO_TAGS)).count():
        raise HTTPException(409, "演示场景已存在（DEMO-A-001 / DEMO-B-001）")
    now = sim_now(db)
    blue = db.query(Program).filter_by(code="BLUE").one()
    light = db.query(Program).filter_by(code="LIGHT").one()

    def mk_order(name, phone):
        customer = db.query(Customer).filter_by(phone=phone).first()
        if not customer:
            customer = Customer(name=name, phone=phone)
            db.add(customer)
            db.flush()
        order = Order(code=f"XD-DEMO-{phone[-2:]}", customer_id=customer.id, created_sim=now)
        db.add(order)
        db.flush()
        return customer, order

    def mk_garment(order, tag, desc, fabric, color, program, customer_name):
        g = Garment(
            tag=tag, order_id=order.id, description=desc, fabric=fabric, color=color,
            damage_notes="（演示）左袖口轻微磨损，收衣时已记录",
            stain_estimate="（演示）预估可淡化，不作保证",
            proposed_program_id=program.id, approved_program_id=program.id,
            approved_by=customer_name, approved_sim=now,
            status=G_BATCHED, created_sim=now,
        )
        db.add(g)
        db.flush()
        return g

    c1, o1 = mk_order("张三（演示）", "13800000001")
    c2, o2 = mk_order("李四（演示）", "13800000002")
    g1 = mk_garment(o1, DEMO_TAGS[0], "蓝色外套", "云绒（虚构）", "深蓝", blue, c1.name)
    g2 = mk_garment(o2, DEMO_TAGS[1], "浅色衬衫", "星麻（虚构）", "米白", light, c2.name)
    for o, c in ((o1, c1), (o2, c2)):
        o.intake_count = 1
        o.count_confirmed_by = c.name
        o.count_confirmed_sim = now
        o.status = "CONFIRMED"

    batch_a = Batch(code="BAT-A", program_id=blue.id, deadline_sim=now + 20,
                    note="演示批A（蓝程序，较早接收）", created_sim=now)
    batch_b = Batch(code="BAT-B", program_id=light.id, deadline_sim=now + 20,
                    note="演示批B（浅色程序）", created_sim=now)
    db.add_all([batch_a, batch_b])
    db.flush()
    db.add_all([BatchItem(batch_id=batch_a.id, garment_id=g1.id),
                BatchItem(batch_id=batch_b.id, garment_id=g2.id)])
    # A 较早接收：ready_seq 更小
    from ..models import B_READY
    batch_a.status = B_READY
    batch_a.ready_at_sim = now
    batch_a.ready_seq = 1
    batch_b.status = B_READY
    batch_b.ready_at_sim = now
    batch_b.ready_seq = 2
    log_event(db, user.name, "DEMO_AB", "载入演示场景：批A（蓝）与批B（浅）就绪，承诺 T+20 前完成")
    db.commit()
    return {
        "batches": [
            {"code": "BAT-A", "program": blue.name, "deadline_sim": batch_a.deadline_sim},
            {"code": "BAT-B", "program": light.name, "deadline_sim": batch_b.deadline_sim},
        ],
        "hint": "到“机台与排程”页分别用 FCFS 与 MIN_CLEANING 预览：AB → A T+6/B T+17；BA → B T+6/A T+12",
    }


@router.post("/storage-scenario")
def create_storage_scenario(
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("OPERATOR", "INTAKE", "CLERK", "QC")),
):
    """仓储演示：同单 1 件长大衣（悬挂，需净高 140）+ 2 件薄折衣（厚度各 0.8），
    均质检合格待上架；另有 1 件仍在洗护（WASHED 未质检），演示“不等齐、不挡架”。
    对比：混合区每件 1 格共 3 格、同 1 区；形态分区长衣 1 挂位 + 两薄衣同用 1 折格共 2 格、跨 2 区。"""
    if db.query(Garment).filter(Garment.tag.in_(STORAGE_DEMO_TAGS)).count():
        raise HTTPException(409, "仓储演示场景已存在（ST-COAT-1 / ST-FOLD-1 / ST-FOLD-2 / ST-WET-1）")
    now = sim_now(db)
    blue = db.query(Program).filter_by(code="BLUE").one()
    customer = db.query(Customer).filter_by(phone="13800000003").first()
    if not customer:
        customer = Customer(name="赵六（演示）", phone="13800000003")
        db.add(customer)
        db.flush()
    order = Order(code="XD-STORE-03", customer_id=customer.id, created_sim=now)
    order.intake_count = 4
    order.count_confirmed_by = customer.name
    order.count_confirmed_sim = now
    order.status = "CONFIRMED"
    db.add(order)
    db.flush()

    def mk(tag, desc, status, form, thickness=None, height=None):
        g = Garment(
            tag=tag, order_id=order.id, description=desc, fabric="云绒（虚构）",
            color="藏青", damage_notes="（演示）无", stain_estimate="（演示）预估可淡化，不作保证",
            proposed_program_id=blue.id, approved_program_id=blue.id,
            approved_by=customer.name, approved_sim=now, status=status, created_sim=now,
            storage_form=form, fold_thickness=thickness, required_height=height,
        )
        db.add(g)
        db.flush()
        return g

    coat = mk("ST-COAT-1", "长大衣", G_READY_PICKUP, STORE_HANG, height=140.0)
    fold1 = mk("ST-FOLD-1", "薄折衣一", G_READY_PICKUP, STORE_FOLD, thickness=0.8)
    fold2 = mk("ST-FOLD-2", "薄折衣二", G_READY_PICKUP, STORE_FOLD, thickness=0.8)
    wet = mk("ST-WET-1", "仍在洗护件", G_WASHED, None)  # 未质检、无存放形态，不参与上架
    log_event(db, user.name, "DEMO_STORAGE",
              "载入仓储演示：同单 1 长大衣+2 薄折衣已合格待上架，另有 1 件仍在洗护（不等齐不挡架）",
              order_id=order.id)
    db.commit()
    return {
        "order_id": order.id,
        "order_code": order.code,
        "ready_garments": [
            {"tag": coat.tag, "form": STORE_HANG, "required_height": 140.0},
            {"tag": fold1.tag, "form": STORE_FOLD, "fold_thickness": 0.8},
            {"tag": fold2.tag, "form": STORE_FOLD, "fold_thickness": 0.8},
        ],
        "not_ready": [{"tag": wet.tag, "status": G_WASHED}],
        "hint": "到“仓储架位”页分别用 MIX_FIRST 与 FORM_PARTITION 生成建议并对比 3格/1区 vs 2格/2区",
    }
