"""护栏拆换工单 + 临时防护借用 / 跨班组互锁 API。

所有硬规则都在 services.guardrail 内强制；路由只负责鉴权与入参。
"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import User
from ..security import require_roles
from ..services import guardrail as svc

router = APIRouter(prefix="/api/guardrail", tags=["guardrail"])

# 现场扫码/拆装/验收类操作：班组、现场员、复核、调度都可执行（调度便于演示）
FIELD_ROLES = ("crew", "field", "reviewer", "dispatcher")


# ---------------------------------------------------------------- 入参


class ResetIn(BaseModel):
    method: str | None = "cycle"


class MethodIn(BaseModel):
    method: str


class TempReportIn(BaseModel):
    seg_index: int
    module_id: int | None = None
    module_code: str | None = None
    team_id: int | None = None
    confirm: bool = False          # True=立即回执成功；False=回执迟到（稍后手动确认）
    scan_no: str | None = None


class ReceiptIn(BaseModel):
    result: str = "confirmed"      # confirmed / rejected（模拟回执被拒）
    scan_no: str | None = None


class ScanNoIn(BaseModel):
    scan_no: str | None = None


class AcceptIn(BaseModel):
    result: str = "qualified"      # qualified / unqualified
    note: str = ""
    scan_no: str | None = None


class ClaimIn(BaseModel):
    module_id: int | None = None
    seg_index: int | None = None
    order_id: int | None = None
    team_id: int | None = None
    scan_no: str | None = None


class ExternalHoldIn(BaseModel):
    occupation_code: str
    purpose: str = "其他占道作业引用该临防模块"


# ---------------------------------------------------------------- 聚合 / 方案


@router.get("")
def guardrail_board(db: Session = Depends(get_db)):
    # 与 GET /api/board 一致允许匿名只读，便于看板/SSR/探测；写操作仍强制角色
    return svc.guardrail_board(db)


@router.get("/scheme-compare")
def scheme_compare():
    return svc.scheme_compare()


# ---------------------------------------------------------------- 工单 / 重置 / 工法


@router.post("/orders/{order_id}/reset")
def reset_order(
    order_id: int,
    body: ResetIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("crew", "field", "dispatcher")),
):
    # 原地重置该演示工单（保持 order_id 稳定），并恢复库存/他作业引用基线
    order = svc.reset_workspace(db, order_id, method=body.method)
    return {"ok": True, "order_id": order.id, "code": order.code}


@router.post("/orders/{order_id}/method")
def set_method(
    order_id: int,
    body: MethodIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*FIELD_ROLES)),
):
    order = svc.get_order(db, order_id)
    if body.method not in svc.METHOD_MAX_OPEN:
        svc.rule_error("method 只能是 cycle / full_cover", code="bad_method")
    order.method = body.method
    db.commit()
    return {"ok": True, "method": order.method,
            "max_open": svc.METHOD_MAX_OPEN[order.method]}


# ---------------------------------------------------------------- 临防布放 / 回执


@router.post("/orders/{order_id}/temp/report")
def report_temp(
    order_id: int,
    body: TempReportIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*FIELD_ROLES)),
):
    return svc.report_temp_position(
        db, order_id, body.seg_index, user,
        module_id=body.module_id, module_code=body.module_code,
        team_id=body.team_id, confirm=body.confirm, scan_no=body.scan_no,
    )


@router.post("/placements/{placement_id}/receipt")
def placement_receipt(
    placement_id: int,
    body: ReceiptIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*FIELD_ROLES)),
):
    return svc.confirm_placement_receipt(
        db, placement_id, user, result=body.result, scan_no=body.scan_no
    )


@router.post("/placements/{placement_id}/remove")
def remove_placement(
    placement_id: int,
    body: ScanNoIn | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*FIELD_ROLES)),
):
    scan_no = body.scan_no if body else None
    return svc.remove_temp_placement(db, placement_id, user, scan_no=scan_no)


# ---------------------------------------------------------------- 拆旧 / 永久件 / 验收 / 返工


@router.post("/orders/{order_id}/pieces/{seg}/remove-old")
def remove_old(
    order_id: int,
    seg: int,
    body: ScanNoIn | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*FIELD_ROLES)),
):
    scan_no = body.scan_no if body else None
    return svc.remove_old_piece(db, order_id, seg, user, scan_no=scan_no)


@router.post("/orders/{order_id}/pieces/{seg}/receive-permanent")
def receive_permanent(
    order_id: int,
    seg: int,
    body: ScanNoIn | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*FIELD_ROLES)),
):
    scan_no = body.scan_no if body else None
    return svc.receive_permanent(db, order_id, seg, user, scan_no=scan_no)


@router.post("/orders/{order_id}/pieces/{seg}/install-new")
def install_new(
    order_id: int,
    seg: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*FIELD_ROLES)),
):
    return svc.install_new_piece(db, order_id, seg, user)


@router.post("/orders/{order_id}/pieces/{seg}/accept")
def accept(
    order_id: int,
    seg: int,
    body: AcceptIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*FIELD_ROLES)),
):
    return svc.accept_connection(
        db, order_id, seg, user, result=body.result, note=body.note, scan_no=body.scan_no
    )


@router.post("/orders/{order_id}/pieces/{seg}/rework")
def rework(
    order_id: int,
    seg: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*FIELD_ROLES)),
):
    return svc.rework_piece(db, order_id, seg, user)


# ---------------------------------------------------------------- 模块退仓 / 仓管收验 / 申领互锁


@router.post("/modules/{module_id}/return-site")
def return_site(
    module_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*FIELD_ROLES)),
):
    return svc.return_module_from_site(db, module_id, user)


@router.post("/modules/{module_id}/warehouse-receive")
def warehouse_receive(
    module_id: int,
    body: ScanNoIn | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("keeper", "dispatcher")),
):
    scan_no = body.scan_no if body else None
    return svc.warehouse_receive(db, module_id, user, scan_no=scan_no)


@router.post("/modules/{module_id}/claim")
def claim_by_path(
    module_id: int,
    body: ClaimIn | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("crew", "dispatcher", "field")),
):
    body = body or ClaimIn()
    return svc.claim_module(
        db, module_id, user, team_id=body.team_id,
        order_id=body.order_id, seg_index=body.seg_index, scan_no=body.scan_no,
    )


@router.post("/claims/{claim_id}/release")
def release_claim(
    claim_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("crew", "dispatcher", "field")),
):
    svc.release_claim(db, claim_id, user)
    return {"ok": True}


@router.post("/modules/{module_id}/external-hold")
def external_hold(
    module_id: int,
    body: ExternalHoldIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("dispatcher")),
):
    loan = svc.add_external_hold(
        db, module_id, body.occupation_code, body.purpose, user
    )
    return {"ok": True, "loan_id": loan.id}
