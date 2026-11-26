"""临崖侧护栏拆换 + 临时防护借用领域服务（虚构 20m / 4×5m 边界）。

核心安全不变量
----------------
任何一次状态推进后，20m 边界的每一毫米都必须被以下三类“已确认”来源的并集覆盖：

1. old_state=accepted 的**已验收旧护栏**；
2. new_state=accepted 的**已验收新护栏（永久件）**；
3. TempPlacement.status=effective 的**已落实临防模块**
   （仅扫码上报位置 reported / 安装计划 planned 都不算覆盖，必须回执确认 effective）。

连续性用覆盖区间的**并集**核验（geometry.merge_intervals），
旧件 + 临防、临防 + 新件的重叠段只计一次，绝不把两块重叠安装的长度重复相加。

其余硬规则
----------
- 只有对应新件验收合格（且有永久件接收扫码）后，才允许撤除该处临防；
- 新件验收不合格 -> new_state=failed，不覆盖；物理缺口仍在，只能返工，
  绝不允许把已拆除的旧件改回 accepted 来释放模块；
- 循环法同时最多拆开 1 段（5m）；整段覆盖双班组最多同时拆开 2 段（10m）；
- 模块撤边界后先 return_pending，仓管收验后才 available 可再次借用；
- 被其他占道作业 active 借用单引用的模块不可被护栏班组申领/抢走；
- 同一模块的 granted 申领在行锁下唯一，两个班组申请同一模块第二个被 409 拒绝。
"""
from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (
    GuardrailOrder,
    GuardrailPiece,
    GuardrailScan,
    Permit,
    TempClaim,
    TempLoan,
    TempModule,
    TempPlacement,
    Team,
    User,
)
from .geometry import Interval, chainage_label, merge_intervals

# 两种换装工法的同时拆开上限
METHOD_MAX_OPEN = {"cycle": 1, "full_cover": 2}
METHOD_LABELS = {"cycle": "单模块循环挪用", "full_cover": "四模块整段覆盖·双班组并行"}

OLD_STATE_LABELS = {
    "accepted": "旧护栏已验收（覆盖中）",
    "removed": "旧件已扫码拆除（缺口）",
}
NEW_STATE_LABELS = {
    "none": "新件未安装",
    "received": "永久件已接收·待安装",
    "installed": "新件就位·待验收",
    "accepted": "新件验收合格（覆盖中）",
    "failed": "新件验收不合格（缺口仍在）",
}
PLACEMENT_STATUS_LABELS = {
    "planned": "计划中（不算覆盖）",
    "reported": "临防位置已扫码·回执在途（不算覆盖）",
    "effective": "安装回执确认·已落实（覆盖中）",
    "removed": "已扫码撤除",
    "receipt_rejected": "安装回执被拒（未落实）",
}
MODULE_STATUS_LABELS = {
    "available": "在库·经仓管收验可借",
    "held": "已借出/在场占用",
    "return_pending": "已撤现场·待仓管收验",
}

PERMIT_STATUS_LABELS = {
    "draft": "草稿", "submitted": "待批准", "approved": "已批准",
    "active": "施工中", "withdrawn": "班组已撤场·待通车确认",
    "opened": "已恢复通车", "rejected": "已驳回",
    "revoked": "许可临时撤销",
}

MODULE_SEED = [f"LM-{i:02d}" for i in range(1, 9)]  # 8 个 5m 模块库存


# ---------------------------------------------------------------- 错误


def rule_error(message: str, code: str = "guardrail_rule", status: int = 409, **extra):
    detail = {"message": message, "code": code, **extra}
    raise HTTPException(status_code=status, detail=detail)


def _scan_no_or_new(scan_no: str | None) -> str:
    return scan_no or f"GR-{uuid.uuid4().hex[:12].upper()}"


def find_duplicate_scan(db: Session, scan_no: str | None):
    if not scan_no:
        return None
    return db.scalar(select(GuardrailScan).where(GuardrailScan.scan_no == scan_no))


def add_scan(
    db: Session,
    *,
    scan_no: str,
    kind: str,
    result: str = "recorded",
    order_id: int | None = None,
    seg_index: int | None = None,
    module_id: int | None = None,
    actor: User | None = None,
    team_id: int | None = None,
    payload: str = "",
    note: str = "",
) -> GuardrailScan:
    scan = GuardrailScan(
        scan_no=scan_no, kind=kind, result=result, order_id=order_id,
        seg_index=seg_index, module_id=module_id,
        actor_id=actor.id if actor else None, team_id=team_id,
        payload=payload, note=note, disposition="applied",
    )
    db.add(scan)
    db.flush()
    return scan


# ---------------------------------------------------------------- 查询辅助


def get_order(db: Session, order_id: int) -> GuardrailOrder:
    o = db.get(GuardrailOrder, order_id)
    if not o:
        rule_error("护栏拆换工单不存在", code="order_not_found", status=404)
    return o


def get_piece(db: Session, order: GuardrailOrder, seg: int) -> GuardrailPiece:
    p = db.scalar(
        select(GuardrailPiece).where(
            GuardrailPiece.order_id == order.id, GuardrailPiece.seg_index == seg
        )
    )
    if not p:
        rule_error(f"第 {seg} 段不存在（本工单共 {order.segment_count} 段）",
                   code="segment_not_found", status=404)
    return p


def get_module_locked(db: Session, module_id: int) -> TempModule:
    """取模块并加行锁，串行化两个班组对同一模块的并发申领。"""
    m = db.scalar(select(TempModule).where(TempModule.id == module_id).with_for_update())
    if not m:
        rule_error("临防模块不存在", code="module_not_found", status=404)
    return m


def get_module_by_code(db: Session, code: str) -> TempModule | None:
    return db.scalar(select(TempModule).where(TempModule.code == code))


def active_loan(db: Session, module_id: int) -> TempLoan | None:
    return db.scalar(
        select(TempLoan).where(
            TempLoan.module_id == module_id, TempLoan.status == "active"
        )
    )


def active_placement_for_seg(
    db: Session, order_id: int, seg: int
) -> TempPlacement | None:
    return db.scalar(
        select(TempPlacement).where(
            TempPlacement.order_id == order_id,
            TempPlacement.seg_index == seg,
            TempPlacement.status.in_(["planned", "reported", "effective", "receipt_rejected"]),
        ).order_by(TempPlacement.id.desc())
    )


def effective_placement_for_seg(
    db: Session, order_id: int, seg: int
) -> TempPlacement | None:
    return db.scalar(
        select(TempPlacement).where(
            TempPlacement.order_id == order_id,
            TempPlacement.seg_index == seg,
            TempPlacement.status == "effective",
        )
    )


def resolve_team_id(user: User | None, team_id: int | None) -> int | None:
    if user is not None and user.role == "crew" and user.team_id:
        return user.team_id
    return team_id if team_id is not None else (user.team_id if user else None)


# ---------------------------------------------------------------- 连续性核验（核心）


def _seg_covered(s: int, e: int, merged: list[Interval]) -> bool:
    cur = s
    for iv in merged:
        if iv.end <= cur:
            continue
        if iv.start > cur:
            return False
        cur = max(cur, iv.end)
        if cur >= e:
            return True
    return cur >= e


def coverage_snapshot(order: GuardrailOrder) -> dict:
    """根据工单当前内存/持久化状态计算覆盖并集与缺口（纯计算，不写库）。"""
    bS, bE = order.boundary_start_m, order.boundary_end_m
    raw: list[tuple[str, int | None, int, int]] = []

    for p in order.pieces:
        if p.old_state == "accepted":
            raw.append(("old", p.seg_index, p.start_m, p.end_m))
        if p.new_state == "accepted":
            raw.append(("new", p.seg_index, p.start_m, p.end_m))

    effective_placements = [pl for pl in order.placements if pl.status == "effective"]
    for pl in effective_placements:
        raw.append(("temp", pl.seg_index, pl.start_m, pl.end_m))

    intervals = [Interval(s, e) for _, _, s, e in raw]
    merged = merge_intervals(intervals)
    union_len = sum(iv.length for iv in merged)
    gross_len = sum(e - s for _, _, s, e in raw)

    gaps: list[list[int]] = []
    cur = bS
    for iv in merged:
        a, b = max(iv.start, bS), min(iv.end, bE)
        if a > cur:
            gaps.append([cur, a])
        cur = max(cur, b)
    if cur < bE:
        gaps.append([cur, bE])

    seg_cov = []
    open_segments = []
    for p in sorted(order.pieces, key=lambda x: x.seg_index):
        covered = _seg_covered(p.start_m, p.end_m, merged)
        seg_cov.append(bool(covered))
        if p.old_state == "removed" and p.new_state != "accepted":
            open_segments.append(p.seg_index)

    return {
        "continuous": not gaps and union_len == bE - bS,
        "boundary_start_m": bS,
        "boundary_end_m": bE,
        "boundary_length_m": bE - bS,
        "segment_m": order.segment_m,
        "union_intervals": [[iv.start, iv.end] for iv in merged],
        "covered_union_length_m": union_len,
        # 各来源长度简单相加（重叠会重复计），仅用于和并集对照
        "gross_source_length_m": gross_len,
        "overlap_double_count_m": max(0, gross_len - union_len),
        "gaps": gaps,
        "gap_length_m": sum(e - s for s, e in gaps),
        "covered_segments": seg_cov,
        "covered_segment_count": sum(1 for x in seg_cov if x),
        "open_segments": open_segments,
        "open_count": len(open_segments),
        "open_length_m": len(open_segments) * order.segment_m,
        "max_open_allowed": METHOD_MAX_OPEN.get(order.method, 1),
        "effective_temp_count": len(effective_placements),
    }


def assert_continuous(db: Session, order: GuardrailOrder) -> dict:
    """状态推进后的安全门禁：边界必须连续覆盖，否则 409 并回滚本次改动。"""
    db.flush()
    db.refresh(order, ["pieces", "placements"])
    snap = coverage_snapshot(order)
    if not snap["continuous"]:
        rule_error(
            "操作后防护边界出现未覆盖缺口，违反“拆旧装新之间始终保持确认边界”，已拒绝",
            code="coverage_gap",
            coverage=snap,
            gaps=snap["gaps"],
        )
    return snap


# ---------------------------------------------------------------- 借用 / 申领互锁


def _loan_blocker(db: Session, module: TempModule):
    """若模块被本工单之外 / 其他占道作业的 active 借用单引用，返回借用单，否则 None。"""
    loan = active_loan(db, module.id)
    return loan


def ensure_order_loan(
    db: Session, module: TempModule, order: GuardrailOrder, user: User | None,
    team_id: int | None,
) -> TempLoan:
    """把模块落实为本工单借用；校验库存状态与他作业引用。调用前应已锁模块行。"""
    loan = active_loan(db, module.id)
    if loan is not None:
        if loan.order_id == order.id:
            return loan
        if loan.order_id is None:
            rule_error(
                f"模块 {module.code} 正被其他占道作业 {loan.occupation_code or '（未填单号）'}"
                f"（{loan.purpose or '占道引用'}）引用，不能抢走",
                code="module_referenced_elsewhere",
                occupation_code=loan.occupation_code,
            )
        other = db.get(GuardrailOrder, loan.order_id)
        rule_error(
            f"模块 {module.code} 已被工单 {other.code if other else loan.order_id} 借用占用",
            code="module_held_by_other_order",
        )

    if module.status == "return_pending":
        rule_error(
            f"模块 {module.code} 已撤现场但尚未经仓管收验，不能再次借用",
            code="module_not_warehouse_received",
            module_status=module.status,
        )
    if module.status != "available":
        rule_error(f"模块 {module.code} 当前状态 {module.status}，不可借用",
                   code="module_unavailable")

    loan = TempLoan(
        module_id=module.id, order_id=order.id, team_id=team_id,
        borrower_name=user.display_name if user else "",
        status="active", created_by=user.id if user else None,
        purpose=f"{order.code} 临崖护栏拆换临防",
    )
    db.add(loan)
    module.status = "held"
    module.version += 1
    db.flush()
    return loan


def claim_module(
    db: Session, module_id: int, user: User | None,
    team_id: int | None = None, order_id: int | None = None,
    seg_index: int | None = None, scan_no: str | None = None,
) -> dict:
    """班组申请挪用某模块；行锁 + 唯一 granted 申领实现跨班组互锁。"""
    dup = find_duplicate_scan(db, scan_no)
    if dup is not None:
        return {"duplicate": True, "claim_id": None}

    team_id = resolve_team_id(user, team_id)
    module = get_module_locked(db, module_id)

    # 其他占道作业 / 其他工单的 active 引用不可抢
    loan = active_loan(db, module.id)
    if loan is not None:
        if loan.order_id is None:
            rule_error(
                f"模块 {module.code} 被其他占道作业 {loan.occupation_code} 引用，不能挪用",
                code="module_referenced_elsewhere",
                occupation_code=loan.occupation_code,
            )
        if order_id is None or loan.order_id != order_id:
            rule_error(f"模块 {module.code} 已被其他工单借用，不能挪用",
                       code="module_held_by_other_order")
    if module.status == "return_pending":
        rule_error(f"模块 {module.code} 待仓管收验，暂不能挪用",
                   code="module_not_warehouse_received")

    existing = db.scalar(
        select(TempClaim).where(
            TempClaim.module_id == module.id, TempClaim.status == "granted"
        )
    )
    if existing is not None:
        if team_id is not None and existing.team_id == team_id:
            return {"duplicate": False, "claim_id": existing.id, "idempotent": True}
        holder_team = db.get(Team, existing.team_id) if existing.team_id else None
        rule_error(
            f"模块 {module.code} 已被「{holder_team.name if holder_team else '另一班组'}」"
            f"锁定挪用（申请→第 {existing.seg_index} 段），跨班组互锁：不能重复分配",
            code="module_claimed_by_other_crew",
            holder_team_id=existing.team_id,
            holder_claim_id=existing.id,
        )

    claim = TempClaim(
        module_id=module.id, order_id=order_id, seg_index=seg_index,
        team_id=team_id, applicant_id=user.id if user else None, status="granted",
    )
    db.add(claim)
    db.flush()
    add_scan(
        db, scan_no=_scan_no_or_new(scan_no), kind="module_claim", result="granted",
        order_id=order_id, seg_index=seg_index, module_id=module.id,
        actor=user, team_id=team_id, note="班组申请挪用临防模块，获得互锁锁定",
    )
    db.commit()
    return {"duplicate": False, "claim_id": claim.id}


def release_claim(db: Session, claim_id: int, user: User | None) -> None:
    c = db.get(TempClaim, claim_id)
    if not c:
        rule_error("申领记录不存在", code="claim_not_found", status=404)
    if c.status == "granted":
        c.status = "released"
        c.released_at = datetime.now()
        db.commit()


def add_external_hold(
    db: Session, module_id: int, occupation_code: str, purpose: str, user: User
) -> TempLoan:
    """把模块登记为被其他占道作业引用（验证“不能抢走”）。"""
    module = get_module_locked(db, module_id)
    if active_loan(db, module.id) is not None:
        rule_error(f"模块 {module.code} 已有有效占用/借用单", code="module_already_held")
    loan = TempLoan(
        module_id=module.id, order_id=None, team_id=None,
        borrower_name="其他占道作业", occupation_code=occupation_code,
        purpose=purpose, status="active", created_by=user.id,
    )
    db.add(loan)
    module.status = "held"
    db.commit()
    db.refresh(loan)
    return loan


# ---------------------------------------------------------------- 临防布放 / 回执


def report_temp_position(
    db: Session, order_id: int, seg: int, user: User | None,
    module_id: int | None = None, module_code: str | None = None,
    team_id: int | None = None, confirm: bool = False,
    scan_no: str | None = None,
) -> dict:
    """扫码上报“临防位置”。默认只到 reported（回执在途，不算覆盖）。

    confirm=True 时同一事务直接把安装回执置为 effective（常规即时扫码路径）。
    """
    dup = find_duplicate_scan(db, scan_no)
    if dup is not None:
        return {"duplicate": True, "placement_id": None}

    order = get_order(db, order_id)
    piece = get_piece(db, order, seg)
    team_id = resolve_team_id(user, team_id)

    if module_id is None and module_code:
        m = get_module_by_code(db, module_code)
        if not m:
            rule_error(f"临防模块 {module_code} 不存在", code="module_not_found", status=404)
        module_id = m.id
    if module_id is None:
        rule_error("必须指定临防模块", code="module_required")

    module = get_module_locked(db, module_id)

    # 跨班组申领互锁：若模块已被另一班组 granted 申领锁定，禁止该班组直接布放
    claim = db.scalar(
        select(TempClaim).where(
            TempClaim.module_id == module.id, TempClaim.status == "granted"
        )
    )
    if claim is not None and team_id is not None and claim.team_id not in (None, team_id):
        ht = db.get(Team, claim.team_id) if claim.team_id else None
        rule_error(
            f"模块 {module.code} 已被另一班组（{ht.name if ht else claim.team_id}）申请锁定",
            code="module_claimed_by_other_crew",
        )

    loan = ensure_order_loan(db, module, order, user, team_id)

    # 模块级唯一在位互锁：同一个物理模块不能同时/未撤地出现在两个区段。
    # 循环法正是靠“撤旧段临防 -> 挪到新段”顺序复用；失败段未撤时，模块被锁死在该段。
    busy = db.scalar(
        select(TempPlacement).where(
            TempPlacement.module_id == module.id,
            TempPlacement.status.in_(
                ["planned", "reported", "effective", "receipt_rejected"]
            ),
        ).order_by(TempPlacement.id.desc())
    )
    if busy is not None:
        st_label = PLACEMENT_STATUS_LABELS.get(busy.status, busy.status)
        if busy.seg_index == seg:
            rule_error(f"第 {seg} 段已有{st_label}的该模块，请勿重复布放",
                       code="segment_temp_exists", placement_id=busy.id)
        rule_error(
            f"模块 {module.code} 尚未从第 {busy.seg_index} 段撤除（{st_label}），"
            f"不能同时挪到第 {seg} 段；须先在第 {busy.seg_index} 段完成新件验收并撤防",
            code="module_busy_at_segment",
            busy_seg_index=busy.seg_index, target_seg_index=seg,
            placement_id=busy.id,
        )

    ap = active_placement_for_seg(db, order.id, seg)
    if ap is not None and ap.status in ("reported", "effective"):
        rule_error(f"第 {seg} 段已有在途/已落实的临防模块，请先撤除或等待回执",
                   code="segment_temp_exists", placement_id=ap.id)

    now = datetime.now()
    placement = TempPlacement(
        order_id=order.id, module_id=module.id, loan_id=loan.id, seg_index=seg,
        start_m=piece.start_m, end_m=piece.end_m, team_id=team_id,
        status="reported", reported_by=user.id if user else None, reported_at=now,
    )
    db.add(placement)
    db.flush()
    add_scan(
        db, scan_no=_scan_no_or_new(scan_no), kind="temp_position",
        order_id=order.id, seg_index=seg, module_id=module.id, actor=user, team_id=team_id,
        payload=f"TEMP-POS {module.code} SEG-{seg}", result="reported",
        note=f"扫码上报临防位置 {chainage_label(piece.start_m)}–{chainage_label(piece.end_m)}，等待安装回执",
    )
    db.commit()
    db.refresh(placement)

    if confirm:
        confirm_placement_receipt(db, placement.id, user, "confirmed")
        db.refresh(placement)

    return {"duplicate": False, "placement_id": placement.id, "status": placement.status}


def confirm_placement_receipt(
    db: Session, placement_id: int, user: User | None, result: str = "confirmed",
    scan_no: str | None = None,
) -> dict:
    """临防安装/位置回执到达。confirmed -> effective 才计入覆盖；可模拟迟到回执。"""
    dup = find_duplicate_scan(db, scan_no)
    if dup is not None:
        return {"duplicate": True, "placement_id": placement_id}

    pl = db.get(TempPlacement, placement_id)
    if not pl:
        rule_error("布放记录不存在", code="placement_not_found", status=404)

    if pl.status == "effective":
        return {"duplicate": False, "placement_id": pl.id, "idempotent": True,
                "status": "effective"}

    module = db.get(TempModule, pl.module_id)
    if result == "rejected":
        pl.status = "receipt_rejected"
        add_scan(
            db, scan_no=_scan_no_or_new(scan_no), kind="temp_position", result="rejected",
            order_id=pl.order_id, seg_index=pl.seg_index, module_id=pl.module_id,
            actor=user, team_id=pl.team_id, note="临防安装回执被拒，未落实、不覆盖",
        )
        db.commit()
        return {"duplicate": False, "placement_id": pl.id, "status": pl.status}

    pl.status = "effective"
    pl.effective_by = user.id if user else None
    pl.effective_at = datetime.now()
    add_scan(
        db, scan_no=_scan_no_or_new(scan_no), kind="temp_position", result="confirmed",
        order_id=pl.order_id, seg_index=pl.seg_index, module_id=pl.module_id,
        actor=user, team_id=pl.team_id,
        note=f"临防安装回执确认，{module.code if module else ''} 已落实并计入覆盖并集",
    )
    order = get_order(db, pl.order_id)
    snap = assert_continuous(db, order)
    db.commit()
    return {"duplicate": False, "placement_id": pl.id, "status": "effective",
            "coverage": snap}


# ---------------------------------------------------------------- 拆旧 / 永久件 / 验收


def remove_old_piece(
    db: Session, order_id: int, seg: int, user: User | None,
    scan_no: str | None = None,
) -> dict:
    """扫码记录旧件拆除。前置：该段必须已有 effective 临防（拆旧瞬间边界仍连续）。"""
    dup = find_duplicate_scan(db, scan_no)
    if dup is not None:
        return {"duplicate": True}

    order = get_order(db, order_id)
    piece = get_piece(db, order, seg)

    if piece.old_state == "removed":
        rule_error(f"第 {seg} 块旧件已是拆除状态，不能重复拆除", code="old_already_removed")

    eff = effective_placement_for_seg(db, order.id, seg)
    if eff is None:
        ap = active_placement_for_seg(db, order.id, seg)
        if ap is not None and ap.status == "reported":
            code = "temp_receipt_pending"
            msg = (f"第 {seg} 段临防仅扫码上报位置、安装回执尚未确认（迟到中），"
                   "未确认的安装计划/位置不算覆盖，不能拆旧；请等回执确认落实后再拆")
        else:
            code = "temp_required"
            msg = f"第 {seg} 段尚无已落实（回执确认）的 5m 临防模块，拆旧会造成缺口，禁止拆除"
        rule_error(msg, code=code)

    piece.old_state = "removed"
    piece.old_removed_by = user.id if user else None
    piece.old_removed_at = datetime.now()
    eff_module = db.get(TempModule, eff.module_id)
    add_scan(
        db, scan_no=_scan_no_or_new(scan_no), kind="old_removal", result="recorded",
        order_id=order.id, seg_index=seg, module_id=eff.module_id, actor=user,
        team_id=eff.team_id, payload=f"OLD-RAIL-SEG-{seg}",
        note=f"第 {seg} 块旧护栏扫码拆除；由已落实临防模块 "
             f"{eff_module.code if eff_module else ''} 兜底覆盖",
    )

    # 工法同时拆开上限互锁
    db.flush()
    snap_pre = coverage_snapshot(order)
    cap = METHOD_MAX_OPEN.get(order.method, 1)
    if snap_pre["open_count"] > cap:
        rule_error(
            f"{METHOD_LABELS[order.method]}最多允许同时拆开 {cap} 段（{cap * order.segment_m}m），"
            f"当前已拆开 {snap_pre['open_count']} 段；须先完成并验收前一块、挪用临防后再拆下一块",
            code="method_open_limit", max_open=cap, open_segments=snap_pre["open_segments"],
        )

    snap = assert_continuous(db, order)
    db.commit()
    return {"duplicate": False, "coverage": snap, "open_segments": snap["open_segments"]}


def receive_permanent(
    db: Session, order_id: int, seg: int, user: User | None,
    scan_no: str | None = None,
) -> dict:
    """永久件接收扫码。合格新件验收并最终放行临防撤除的必要凭证之一。"""
    dup = find_duplicate_scan(db, scan_no)
    if dup is not None:
        return {"duplicate": True}
    order = get_order(db, order_id)
    piece = get_piece(db, order, seg)
    sno = _scan_no_or_new(scan_no)
    piece.permanent_received = True
    piece.permanent_receipt_no = sno
    piece.permanent_received_by = user.id if user else None
    piece.permanent_received_at = datetime.now()
    if piece.new_state == "none":
        piece.new_state = "received"
    add_scan(
        db, scan_no=sno, kind="permanent_receipt", result="recorded",
        order_id=order.id, seg_index=seg, actor=user,
        payload=f"PERM-RAIL-SEG-{seg}", note="永久护栏件到场/接收扫码",
    )
    db.commit()
    return {"duplicate": False, "permanent_receipt_no": sno}


def install_new_piece(
    db: Session, order_id: int, seg: int, user: User | None
) -> dict:
    """完成 6 分钟“更换”作业：新件机械就位，进入待连接验收状态。不产生四类扫码。"""
    order = get_order(db, order_id)
    piece = get_piece(db, order, seg)
    if piece.old_state != "removed":
        rule_error(f"第 {seg} 段旧件尚未拆除，无法安装新件", code="old_not_removed")
    if piece.new_state == "accepted":
        rule_error(f"第 {seg} 块新件已验收合格，无需重复安装", code="already_accepted")
    piece.new_state = "installed"
    piece.connection_result = "none"
    db.commit()
    return {"ok": True, "new_state": piece.new_state}


def accept_connection(
    db: Session, order_id: int, seg: int, user: User | None,
    result: str = "qualified", note: str = "", scan_no: str | None = None,
) -> dict:
    """连接验收扫码。

    - unqualified：新件 failed 不覆盖，原缺口仍由临防兜底；旧件状态绝不回退；
    - qualified：还必须已有“永久件接收”扫码，new_state 才 accepted 并计入覆盖。
    """
    dup = find_duplicate_scan(db, scan_no)
    if dup is not None:
        return {"duplicate": True}

    order = get_order(db, order_id)
    piece = get_piece(db, order, seg)
    if piece.new_state not in ("installed", "failed"):
        rule_error(f"第 {seg} 段新件尚未安装就位，不能连接验收（当前 {piece.new_state}）",
                   code="new_not_installed")

    sno = _scan_no_or_new(scan_no)
    team_id = user.team_id if user else None

    if result == "unqualified":
        piece.new_state = "failed"
        piece.connection_result = "unqualified"
        piece.accept_note = note or "连接验收不合格"
        add_scan(
            db, scan_no=sno, kind="connection_acceptance", result="unqualified",
            order_id=order.id, seg_index=seg, actor=user, team_id=team_id,
            payload=f"CONN-SEG-{seg}", note=note or "螺栓扭矩/搭接不合格，验收不通过",
        )
        # 失败后新件不覆盖；必须仍有临防维持连续，否则这里会报 coverage_gap
        snap = assert_continuous(db, order)
        db.commit()
        return {"duplicate": False, "new_state": "failed", "coverage": snap}

    # 合格：必须先有永久件接收扫码
    if not piece.permanent_received:
        rule_error(
            f"第 {seg} 段缺少“永久件接收”扫码记录，不能判定新件验收合格，"
            "也不能据此撤临防",
            code="permanent_receipt_required",
        )

    piece.connection_result = "qualified"
    piece.new_state = "accepted"
    piece.accepted_by = user.id if user else None
    piece.accepted_at = datetime.now()
    piece.accept_note = note or "连接验收合格，永久件接收齐全"
    add_scan(
        db, scan_no=sno, kind="connection_acceptance", result="qualified",
        order_id=order.id, seg_index=seg, actor=user, team_id=team_id,
        payload=f"CONN-SEG-{seg}", note=piece.accept_note,
    )
    snap = assert_continuous(db, order)
    db.commit()
    return {"duplicate": False, "new_state": "accepted", "coverage": snap}


def rework_piece(
    db: Session, order_id: int, seg: int, user: User | None
) -> dict:
    """验收不合格后的返工：重新安装/报验。旧件保持 removed，绝不恢复旧件完好。"""
    order = get_order(db, order_id)
    piece = get_piece(db, order, seg)
    if piece.new_state != "failed":
        rule_error("只有验收不合格（failed）的构件需要返工", code="not_failed")
    piece.new_state = "installed"
    piece.connection_result = "none"
    piece.rework_count += 1
    add_scan(
        db, scan_no=_scan_no_or_new(None), kind="rework", result="recorded",
        order_id=order.id, seg_index=seg, actor=user,
        note=f"第 {seg} 段不合格新件返工重装（第 {piece.rework_count} 次）；旧件仍为拆除状态，缺口仍在",
    )
    db.commit()
    return {"ok": True, "new_state": "installed", "rework_count": piece.rework_count}


# ---------------------------------------------------------------- 撤除临防 / 退仓 / 收验


def remove_temp_placement(
    db: Session, placement_id: int, user: User | None, scan_no: str | None = None
) -> dict:
    """撤除某段临防。硬门禁：对应段新件必须 accepted（验收合格 + 永久件接收）。"""
    dup = find_duplicate_scan(db, scan_no)
    if dup is not None:
        return {"duplicate": True, "placement_id": placement_id}

    pl = db.get(TempPlacement, placement_id)
    if not pl:
        rule_error("布放记录不存在", code="placement_not_found", status=404)
    if pl.status == "removed":
        return {"duplicate": False, "placement_id": pl.id, "idempotent": True}
    if pl.status != "effective":
        rule_error("仅已落实（effective）的临防需要/可以撤除",
                   code="placement_not_effective", status=409)

    order = get_order(db, pl.order_id)
    piece = get_piece(db, order, pl.seg_index)

    if piece.new_state != "accepted":
        if piece.new_state == "failed":
            msg = (f"第 {pl.seg_index} 段新件连接验收不合格，原缺口仍由临防兜底；"
                   "禁止撤除该临防，也不能把已拆旧件改回完好来释放模块。请返工至验收合格")
            code = "new_piece_failed_keep_temp"
        else:
            missing = []
            if not piece.permanent_received:
                missing.append("缺永久件接收扫码")
            if piece.connection_result != "qualified":
                missing.append("连接验收未合格")
            msg = (f"第 {pl.seg_index} 段对应新件尚未验收合格（{'、'.join(missing) or '验收未完成'}），"
                   "只有对应新件验收后才允许撤掉该处临防")
            code = "new_piece_not_accepted"
        rule_error(msg, code=code, seg_index=pl.seg_index, new_state=piece.new_state)

    sno = _scan_no_or_new(scan_no)
    now = datetime.now()
    pl.status = "removed"
    pl.removed_by = user.id if user else None
    pl.removed_at = now
    pl.remove_scan_no = sno
    add_scan(
        db, scan_no=sno, kind="temp_remove", result="recorded",
        order_id=order.id, seg_index=pl.seg_index, module_id=pl.module_id,
        actor=user, team_id=pl.team_id, payload=f"TEMP-REMOVE-SEG-{pl.seg_index}",
        note="对应新件已验收合格，扫码撤除该处临防；模块仍在本工单借用中，可循环挪用或退仓",
    )
    snap = assert_continuous(db, order)
    db.commit()
    return {"duplicate": False, "placement_id": pl.id, "coverage": snap}


def return_module_from_site(
    db: Session, module_id: int, user: User | None
) -> dict:
    """班组把模块撤出现场、退回待收验区：held -> return_pending。

    边界上仍有 reported/effective 布放（含漏撤一段）时不能退。
    """
    module = get_module_locked(db, module_id)
    still = db.scalar(
        select(TempPlacement).where(
            TempPlacement.module_id == module.id,
            TempPlacement.status.in_(["planned", "reported", "effective", "receipt_rejected"]),
        )
    )
    if still is not None:
        rule_error(
            f"模块 {module.code} 仍在第 {still.seg_index} 段边界上（状态 {still.status}），"
            "须先扫码撤除才能退仓",
            code="module_still_placed", seg_index=still.seg_index,
        )
    loan = active_loan(db, module.id)
    if loan is None:
        rule_error(f"模块 {module.code} 没有有效借用单，无需退仓", code="no_active_loan")
    module.status = "return_pending"
    db.commit()
    return {"ok": True, "status": module.status}


def warehouse_receive(
    db: Session, module_id: int, user: User, scan_no: str | None = None
) -> dict:
    """仓管收验：return_pending -> available，关闭借用单；此后才可再次借用。"""
    dup = find_duplicate_scan(db, scan_no)
    if dup is not None:
        return {"duplicate": True, "module_id": module_id}

    module = get_module_locked(db, module_id)
    if module.status == "available":
        return {"duplicate": False, "idempotent": True, "status": "available"}
    if module.status != "return_pending":
        rule_error(
            f"模块 {module.code} 尚未撤出现场到待收验状态（当前 {module.status}），"
            "仓管无法收验；须先由班组撤场退回",
            code="module_not_return_pending",
        )

    loan = active_loan(db, module.id)
    now = datetime.now()
    if loan is not None:
        loan.status = "closed"
        loan.closed_at = now
        loan.received_by = user.id
    module.status = "available"
    module.version += 1
    add_scan(
        db, scan_no=_scan_no_or_new(scan_no), kind="warehouse_receive", result="confirmed",
        module_id=module.id, order_id=loan.order_id if loan else None, actor=user,
        note="仓管收验合格、登记归位；模块恢复在库可借",
    )
    db.commit()
    return {"duplicate": False, "status": "available"}


# ---------------------------------------------------------------- 完工 / 通车阻断


def guardrail_readiness(db: Session, order: GuardrailOrder) -> dict:
    """护栏工单是否具备撤场/通车条件，以及具体阻断项（含“漏一段”）。"""
    blockers: list[dict] = []
    unaccepted = []
    for p in sorted(order.pieces, key=lambda x: x.seg_index):
        if p.new_state != "accepted":
            unaccepted.append(p.seg_index)
            if p.new_state == "failed":
                blockers.append({
                    "code": "piece_failed", "seg_index": p.seg_index,
                    "message": f"第 {p.seg_index} 块新件验收不合格，缺口仍在，须返工至验收合格",
                })
            else:
                blockers.append({
                    "code": "piece_not_accepted", "seg_index": p.seg_index,
                    "message": f"第 {p.seg_index} 块永久护栏尚未验收合格（{NEW_STATE_LABELS[p.new_state]}）",
                })

    unremoved = []
    pending_receipt = []
    for pl in order.placements:
        if pl.status == "effective":
            unremoved.append(pl)
            m = db.get(TempModule, pl.module_id)
            blockers.append({
                "code": "temp_not_removed", "seg_index": pl.seg_index,
                "placement_id": pl.id, "module_code": m.code if m else str(pl.module_id),
                "message": f"第 {pl.seg_index} 段临防模块 {m.code if m else ''} 尚未撤除（撤场漏段）",
            })
        elif pl.status in ("reported", "planned", "receipt_rejected"):
            pending_receipt.append(pl)
            blockers.append({
                "code": "temp_not_effective", "seg_index": pl.seg_index,
                "placement_id": pl.id,
                "message": f"第 {pl.seg_index} 段有未落实的临防布放（{PLACEMENT_STATUS_LABELS[pl.status]}）",
            })

    snap = coverage_snapshot(order)
    if not snap["continuous"]:
        blockers.append({
            "code": "coverage_gap",
            "message": f"防护边界不连续，缺口 {snap['gaps']}",
            "gaps": snap["gaps"],
        })

    can_close = not blockers
    return {
        "order_id": order.id,
        "code": order.code,
        "can_close": can_close,
        "continuous": snap["continuous"],
        "unaccepted_segments": unaccepted,
        "unremoved_placements": [
            {"placement_id": pl.id, "seg_index": pl.seg_index, "module_id": pl.module_id}
            for pl in unremoved
        ],
        "pending_receipt_placements": [
            {"placement_id": pl.id, "seg_index": pl.seg_index, "status": pl.status}
            for pl in pending_receipt
        ],
        "blockers": blockers,
        "message": (
            "四段永久护栏均验收合格、临防全部逐段确认撤回，护栏工单具备完工条件"
            if can_close else f"护栏拆换尚未闭合：{len(blockers)} 项阻断"
        ),
    }


def permit_guardrail_block(db: Session, permit_id: int) -> dict | None:
    """供主任务通车核查调用：返回该许可关联护栏工单的阻断情况。"""
    orders = db.scalars(
        select(GuardrailOrder).where(GuardrailOrder.permit_id == permit_id)
    ).all()
    if not orders:
        return None
    checks = []
    all_ok = True
    for o in orders:
        r = guardrail_readiness(db, o)
        checks.append(r)
        all_ok = all_ok and r["can_close"]
    blockers = [b for r in checks for b in r["blockers"]]
    return {
        "can_open_guardrail": all_ok,
        "orders": [{"id": r["order_id"], "code": r["code"], "can_close": r["can_close"]}
                   for r in checks],
        "blockers": blockers,
        "message": (
            "护栏拆换边界已闭合，不阻断通车"
            if all_ok else
            "临崖护栏拆换未完成/临防未撤净，主任务暂不能取得恢复通车许可："
            + "；".join(b["message"] for b in blockers)
        ),
    }


# ---------------------------------------------------------------- 工法时序对比（40 vs 28）


def scheme_compare() -> dict:
    """两种工法的虚构标准作业时刻（安装2/更换6/撤除2 分钟）与占用/拆开范围对比。"""
    # ---- 循环法：1 个模块循环 4 次，每次 安装2 + 更换6 + 撤除2 = 10，共 40
    cycle_steps = []
    t = 0
    for seg in range(1, 5):
        cycle_steps += [
            {"t0": t, "t1": t + 2, "dur": 2, "phase": "install_temp", "seg": seg,
             "crew": "王强班组", "module": "LM-01", "label": f"第{seg}次·安装临防"},
            {"t0": t + 2, "t1": t + 8, "dur": 6, "phase": "replace", "seg": seg,
             "crew": "王强班组", "module": "LM-01", "label": f"第{seg}块拆旧+装新+验收"},
            {"t0": t + 8, "t1": t + 10, "dur": 2, "phase": "remove_temp", "seg": seg,
             "crew": "王强班组", "module": "LM-01", "label": f"第{seg}次·撤除临防并挪下一段"},
        ]
        t += 10

    # ---- 整段覆盖：4 模块顺序安装 8；两班组各换两块 12；顺序撤除 8，共 28
    full_steps = []
    for j in range(1, 5):  # 顺序安装 4×2=8
        full_steps.append(
            {"t0": (j - 1) * 2, "t1": j * 2, "dur": 2, "phase": "install_temp", "seg": j,
             "crew": "布控组", "module": f"LM-0{j}", "label": f"安装第{j}段临防"}
        )
    # 两班组并行：一班 1→2 段，三班 3→4 段；每块 6，各两块共 12（墙钟 8→20）
    assign = [(1, "王强班组", "LM-01"), (2, "王强班组", "LM-02"),
              (3, "陈丽班组", "LM-03"), (4, "陈丽班组", "LM-04")]
    for k, (seg, crew, mod) in enumerate(assign):
        wave = k % 2  # 同班组第二块排在 14–20
        t0 = 8 + wave * 6
        full_steps.append(
            {"t0": t0, "t1": t0 + 6, "dur": 6, "phase": "replace", "seg": seg,
             "crew": crew, "module": mod, "label": f"第{seg}块拆旧+装新+验收"}
        )
    for j in range(1, 5):  # 顺序撤除 4×2=8，20→28
        full_steps.append(
            {"t0": 20 + (j - 1) * 2, "t1": 20 + j * 2, "dur": 2,
             "phase": "remove_temp", "seg": j, "crew": "布控组",
             "module": f"LM-0{j}", "label": f"验收后撤除第{j}段临防"}
        )

    def module_bars_cycle():
        return [{"module": "LM-01", "t0": 0, "t1": 40, "segments": [1, 2, 3, 4]}]

    def module_bars_full():
        # 模块 j 从其安装开始占用，到第 j 段顺序撤除结束
        return [
            {"module": f"LM-0{j}", "t0": (j - 1) * 2, "t1": 20 + j * 2, "segments": [j]}
            for j in range(1, 5)
        ]

    return {
        "boundary_length_m": 20,
        "segment_length_m": 5,
        "durations": {"install_temp_min": 2, "replace_min": 6, "remove_temp_min": 2},
        "cycle": {
            "key": "cycle",
            "name": METHOD_LABELS["cycle"],
            "modules_peak": 1,
            "modules_used": ["LM-01"],
            "module_occupancy_min": 40,
            "total_min": 40,
            "max_open_segments": 1,
            "max_open_m": 5,
            "parallel_crews": 1,
            "can_parallel_replace": False,
            "steps": cycle_steps,
            "module_bars": module_bars_cycle(),
            "note": "一个 5m 模块随单块更换循环四次：少占库存，但同一时刻只能拆开受保护的一块（5m）。",
        },
        "full_cover": {
            "key": "full_cover",
            "name": METHOD_LABELS["full_cover"],
            "modules_peak": 4,
            "modules_used": ["LM-01", "LM-02", "LM-03", "LM-04"],
            "module_occupancy_min": sum(b["t1"] - b["t0"] for b in module_bars_full()),
            "total_min": 28,
            "max_open_segments": 2,
            "max_open_m": 10,
            "parallel_crews": 2,
            "can_parallel_replace": True,
            "steps": sorted(full_steps, key=lambda s: (s["t0"], s["seg"])),
            "module_bars": module_bars_full(),
            "note": "四模块先顺序装 8 分钟铺满 20m，两班组各换两块并行 12 分钟，再顺序撤 8 分钟；"
                    "占用 4 个模块，最多同时拆开 2 段（10m）。",
        },
    }


# ---------------------------------------------------------------- 序列化聚合


def _location_text(db: Session, m: TempModule) -> dict:
    loan = active_loan(db, m.id)
    if m.status == "available":
        return {"location": "中心仓库·在库货架", "location_kind": "warehouse"}
    if m.status == "return_pending":
        return {"location": "项目部退仓待收验区（待仓管收验）", "location_kind": "receiving"}
    # held
    if loan is None:
        return {"location": "已借出（位置待登记）", "location_kind": "unknown"}
    if loan.order_id is None:
        return {"location": f"其他占道作业 {loan.occupation_code} 现场占用",
                "location_kind": "other_occupation", "occupation_code": loan.occupation_code}
    order = db.get(GuardrailOrder, loan.order_id)
    pl = db.scalar(
        select(TempPlacement).where(
            TempPlacement.module_id == m.id,
            TempPlacement.status.in_(["planned", "reported", "effective", "receipt_rejected"]),
        ).order_by(TempPlacement.id.desc())
    )
    ocode = order.code if order else f"工单#{loan.order_id}"
    if pl is not None:
        state = {
            "effective": "边界已落实",
            "reported": "位置已扫码·回执在途",
            "receipt_rejected": "安装回执被拒",
            "planned": "已计划布放",
        }.get(pl.status, pl.status)
        return {"location": f"{ocode} 第{pl.seg_index}段临崖边界（{state}）",
                "location_kind": "boundary", "order_code": ocode, "seg_index": pl.seg_index}
    return {"location": f"{ocode} 现场（已撤段、待循环挪用或退仓）",
            "location_kind": "site_free", "order_code": ocode}


def construction_scope(db: Session, order: GuardrailOrder, snap: dict | None = None) -> dict:
    """显式回答“现在还能继续施工到哪些段”：当前拆开段、须先闭合段、可新拆旧段。"""
    snap = snap or coverage_snapshot(order)
    cap = METHOD_MAX_OPEN.get(order.method, 1)
    open_segments = list(snap["open_segments"])

    can_remove_old: list[int] = []
    cannot_open: list[dict] = []
    for p in sorted(order.pieces, key=lambda x: x.seg_index):
        if p.old_state != "accepted":
            continue
        eff = effective_placement_for_seg(db, order.id, p.seg_index)
        ap = active_placement_for_seg(db, order.id, p.seg_index)
        if eff is None:
            if ap is not None and ap.status == "reported":
                reason = "临防位置已扫码但安装回执未确认，落实后才能拆旧"
                code = "temp_receipt_pending"
            else:
                reason = "须先安装并落实 5m 临防模块"
                code = "temp_required"
            cannot_open.append({"seg_index": p.seg_index, "code": code, "reason": reason})
        elif len(open_segments) >= cap:
            cannot_open.append({
                "seg_index": p.seg_index, "code": "method_open_limit",
                "reason": f"本工法最多同时拆开 {cap} 段，须先验收并闭合已拆开的 {open_segments} 段",
            })
        else:
            can_remove_old.append(p.seg_index)

    remaining = [p.seg_index for p in sorted(order.pieces, key=lambda x: x.seg_index)
                 if p.new_state != "accepted"]

    if open_segments:
        seg_txt = "、".join(f"第{s}段" for s in open_segments)
        text = (f"当前 {seg_txt}处于拆开未永久闭合状态，只能先在这些段内完成/返工并验收新件、"
                f"撤防释放模块；未闭合前不得擅自扩大拆开范围。")
    elif can_remove_old:
        text = f"边界完整，可在 {['第%s段' % s for s in can_remove_old]} 按“先装防确认、再拆旧”打开作业面。"
    else:
        text = "暂无可新拆开的区段，请按提示先落实临防或切换工法。"

    return {
        "open_segments": open_segments,
        "open_count": len(open_segments),
        "max_open_segments": cap,
        "can_open_another": len(open_segments) < cap,
        "can_remove_old_segments": can_remove_old,
        "must_finish_segments": open_segments,
        "remaining_segments": remaining,
        "blocked_open_segments": cannot_open,
        "continuable_text": text,
    }


def guardrail_board(db: Session) -> dict:
    orders = db.scalars(select(GuardrailOrder).order_by(GuardrailOrder.id)).all()
    modules = db.scalars(select(TempModule).order_by(TempModule.code)).all()
    teams = {t.id: t for t in db.scalars(select(Team)).all()}
    users = {u.id: u for u in db.scalars(select(User)).all()}

    module_out = []
    for m in modules:
        loc = _location_text(db, m)
        loan = active_loan(db, m.id)
        granted_claim = db.scalar(
            select(TempClaim).where(
                TempClaim.module_id == m.id, TempClaim.status == "granted"
            )
        )
        module_out.append({
            "id": m.id, "code": m.code, "name": m.name, "length_m": m.length_m,
            "status": m.status, "status_label": MODULE_STATUS_LABELS[m.status],
            "version": m.version, **loc,
            "active_loan": (
                {"id": loan.id, "order_id": loan.order_id,
                 "occupation_code": loan.occupation_code, "purpose": loan.purpose,
                 "team_id": loan.team_id,
                 "team_name": teams[loan.team_id].name if loan.team_id in teams else None}
                if loan else None
            ),
            "granted_claim": (
                {"id": granted_claim.id, "team_id": granted_claim.team_id,
                 "team_name": teams[granted_claim.team_id].name
                 if granted_claim.team_id in teams else None,
                 "seg_index": granted_claim.seg_index}
                if granted_claim else None
            ),
        })

    order_out = []
    for o in orders:
        snap = coverage_snapshot(o)
        readiness = guardrail_readiness(db, o)
        permit = db.get(Permit, o.permit_id) if o.permit_id else None

        pieces_out = []
        for p in sorted(o.pieces, key=lambda x: x.seg_index):
            ap = active_placement_for_seg(db, o.id, p.seg_index)
            pieces_out.append({
                "id": p.id, "seg_index": p.seg_index,
                "start_m": p.start_m, "end_m": p.end_m,
                "start_label": chainage_label(p.start_m),
                "end_label": chainage_label(p.end_m),
                "old_state": p.old_state,
                "old_state_label": OLD_STATE_LABELS[p.old_state],
                "old_removed_at": p.old_removed_at.isoformat(timespec="seconds")
                if p.old_removed_at else None,
                "new_state": p.new_state,
                "new_state_label": NEW_STATE_LABELS[p.new_state],
                "permanent_received": p.permanent_received,
                "permanent_receipt_no": p.permanent_receipt_no,
                "connection_result": p.connection_result,
                "rework_count": p.rework_count,
                "accept_note": p.accept_note,
                "accepted_by_name": users[p.accepted_by].display_name
                if p.accepted_by in users else None,
                "active_placement": (
                    {"id": ap.id, "module_id": ap.module_id,
                     "module_code": db.get(TempModule, ap.module_id).code,
                     "status": ap.status,
                     "status_label": PLACEMENT_STATUS_LABELS[ap.status],
                     "team_name": teams[ap.team_id].name if ap.team_id in teams else None}
                    if ap else None
                ),
            })

        placements_out = []
        for pl in sorted(o.placements, key=lambda x: x.id, reverse=True):
            m = db.get(TempModule, pl.module_id)
            placements_out.append({
                "id": pl.id, "seg_index": pl.seg_index, "module_id": pl.module_id,
                "module_code": m.code if m else str(pl.module_id),
                "status": pl.status, "status_label": PLACEMENT_STATUS_LABELS[pl.status],
                "start_m": pl.start_m, "end_m": pl.end_m,
                "team_name": teams[pl.team_id].name if pl.team_id in teams else None,
                "reported_at": pl.reported_at.isoformat(timespec="seconds") if pl.reported_at else None,
                "effective_at": pl.effective_at.isoformat(timespec="seconds") if pl.effective_at else None,
                "removed_at": pl.removed_at.isoformat(timespec="seconds") if pl.removed_at else None,
            })

        order_out.append({
            "id": o.id, "code": o.code, "title": o.title, "method": o.method,
            "method_label": METHOD_LABELS[o.method], "status": o.status,
            "side": o.side,
            "boundary_start_m": o.boundary_start_m, "boundary_end_m": o.boundary_end_m,
            "boundary_start_label": chainage_label(o.boundary_start_m),
            "boundary_end_label": chainage_label(o.boundary_end_m),
            "segment_m": o.segment_m, "segment_count": o.segment_count,
            "coverage": snap, "readiness": readiness,
            "construction_scope": construction_scope(db, o, snap),
            "pieces": pieces_out, "placements": placements_out[:30],
            "permit": (
                {"id": permit.id, "code": permit.code, "status": permit.status,
                 "status_label": PERMIT_STATUS_LABELS.get(permit.status, permit.status)}
                if permit else None
            ),
        })

    scans = db.scalars(
        select(GuardrailScan).order_by(GuardrailScan.id.desc()).limit(80)
    ).all()
    scan_out = []
    for s in scans:
        m = db.get(TempModule, s.module_id) if s.module_id else None
        scan_out.append({
            "id": s.id, "scan_no": s.scan_no, "kind": s.kind, "result": s.result,
            "order_id": s.order_id, "seg_index": s.seg_index,
            "module_code": m.code if m else None,
            "actor_name": users[s.actor_id].display_name if s.actor_id in users else None,
            "team_name": teams[s.team_id].name if s.team_id in teams else None,
            "note": s.note, "disposition": s.disposition,
            "created_at": s.created_at.isoformat(timespec="seconds") if s.created_at else None,
        })

    claims = db.scalars(
        select(TempClaim).where(TempClaim.status == "granted").order_by(TempClaim.id.desc())
    ).all()
    claim_out = [
        {"id": c.id, "module_id": c.module_id,
         "module_code": (db.get(TempModule, c.module_id).code
                         if db.get(TempModule, c.module_id) else None),
         "team_id": c.team_id,
         "team_name": teams[c.team_id].name if c.team_id in teams else None,
         "seg_index": c.seg_index, "order_id": c.order_id}
        for c in claims
    ]

    return {
        "orders": order_out,
        "active_order_id": order_out[0]["id"] if order_out else None,
        "modules": module_out,
        "granted_claims": claim_out,
        "scans": scan_out,
        "scheme_compare": scheme_compare(),
        "labels": {
            "old_state": OLD_STATE_LABELS, "new_state": NEW_STATE_LABELS,
            "placement_status": PLACEMENT_STATUS_LABELS,
            "module_status": MODULE_STATUS_LABELS, "method": METHOD_LABELS,
        },
    }


# ---------------------------------------------------------------- 基线种子 / 重置


def ensure_modules(db: Session) -> None:
    existing = {m.code for m in db.scalars(select(TempModule)).all()}
    for code in MODULE_SEED:
        if code not in existing:
            db.add(TempModule(
                code=code, name=f"5m 装配式临边防护模块 {code}", length_m=5,
                status="available", note="虚构模拟临防库存",
            ))
    db.flush()


def seed_guardrail(db: Session) -> None:
    """首次种子：模块库存 + 一张 20m 四段工单（关联主任务 G）+ 一笔他作业引用。"""
    ensure_modules(db)
    exists = db.scalar(select(GuardrailOrder).limit(1))
    if exists is not None:
        return

    from ..models import Permit, Road

    road = db.scalar(select(Road).limit(1))
    permit_g = db.scalar(select(Permit).where(Permit.code == "YG-2026-005"))
    bS, bE = 5200, 5220
    order = GuardrailOrder(
        code="HL-2026-01",
        title="K5+200–K5+220 临崖侧护栏拆换（20m·4×5m 虚构边界）",
        permit_id=permit_g.id if permit_g else None,
        road_id=road.id, side="cliff",
        boundary_start_m=bS, boundary_end_m=bE, segment_m=5, segment_count=4,
        method="cycle", status="in_progress",
    )
    db.add(order)
    db.flush()
    for i in range(4):
        s = bS + i * 5
        db.add(GuardrailPiece(
            order_id=order.id, seg_index=i + 1, start_m=s, end_m=s + 5,
            old_state="accepted", new_state="none",
        ))

    # 一个模块被“其他占道作业”引用，用于验证不能抢走
    lm07 = get_module_by_code(db, "LM-07")
    if lm07 is not None and active_loan(db, lm07.id) is None:
        dispatcher = db.scalar(select(User).where(User.username == "dispatcher"))
        db.add(TempLoan(
            module_id=lm07.id, order_id=None, team_id=None,
            borrower_name="边坡排查占道班", occupation_code="ZY-2026-014",
            purpose="K0+900 上边坡危石排查占道，借用临防 1 组且仍在引用",
            status="active", created_by=dispatcher.id if dispatcher else None,
        ))
        lm07.status = "held"

    db.commit()


def reset_workspace(db: Session, order_id: int, method: str | None = "cycle") -> GuardrailOrder:
    """只重置护栏子系统（不动许可/全局数据），原地恢复该工单四段旧件已验收的干净起点。

    保持工单主键稳定，避免前端/脚本持有的 order_id 在重置后失效。
    """
    order = get_order(db, order_id)

    # 清空全部护栏操作痕迹（演示工单唯一；含他作业借用单后再重建基线引用）
    for model in (GuardrailScan, TempClaim, TempPlacement, TempLoan, GuardrailPiece):
        db.execute(model.__table__.delete())
    db.flush()

    for m in db.scalars(select(TempModule)).all():
        m.status = "available"
        m.version = 0

    order.code = "HL-2026-01"
    order.title = "K5+200–K5+220 临崖侧护栏拆换（20m·4×5m 虚构边界）"
    order.side = "cliff"
    order.boundary_start_m = 5200
    order.boundary_end_m = 5220
    order.segment_m = 5
    order.segment_count = 4
    order.method = method if method in METHOD_MAX_OPEN else "cycle"
    order.status = "in_progress"

    from ..models import Permit

    permit_g = db.scalar(select(Permit).where(Permit.code == "YG-2026-005"))
    order.permit_id = permit_g.id if permit_g else order.permit_id

    bS = order.boundary_start_m
    for i in range(4):
        s = bS + i * 5
        db.add(GuardrailPiece(
            order_id=order.id, seg_index=i + 1, start_m=s, end_m=s + 5,
            old_state="accepted", new_state="none",
        ))

    ensure_modules(db)
    lm07 = get_module_by_code(db, "LM-07")
    if lm07 is not None:
        dispatcher = db.scalar(select(User).where(User.username == "dispatcher"))
        db.add(TempLoan(
            module_id=lm07.id, order_id=None,
            borrower_name="边坡排查占道班", occupation_code="ZY-2026-014",
            purpose="K0+900 上边坡危石排查占道，借用临防 1 组且仍在引用",
            status="active", created_by=dispatcher.id if dispatcher else None,
        ))
        lm07.status = "held"

    db.commit()
    db.refresh(order)
    return order
