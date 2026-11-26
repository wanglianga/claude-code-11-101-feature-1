"""护栏拆换 + 临防借用的端到端规则核验（真实 PostgreSQL 测试库）。

覆盖题目要求的四个验证点：
1. 第二块旧件已拆而新件不合格 -> 连续覆盖仍靠临防、模块锁死第 2 段、不能拆防/继续第 3 段；
2. 两个班组申请挪同一模块 -> 第二个被跨班组互锁 409；他作业引用模块不可抢；
3. 临防安装回执迟到 -> reported 不算覆盖、拆旧被拒，回执到达后放行；
4. 撤场漏一段 -> 通车 precheck can_open=false 且给出护栏阻断，补齐后可签发。
另含：并集不重复计长度、40/28 时序算例、仓管收验后才可再借、循环/整段同时拆开上限。
"""
import pytest


# ---------------------------------------------------------------- 辅助


def gb(client, h):
    r = client.get("/api/guardrail", headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def oid_of(g):
    return g["active_order_id"]


def module_id(g, code):
    return next(m["id"] for m in g["modules"] if m["code"] == code)


def order_now(client, h):
    g = gb(client, h)
    return next(o for o in g["orders"] if o["id"] == g["active_order_id"])


def piece(o, seg):
    return next(p for p in o["pieces"] if p["seg_index"] == seg)


def temp_report(client, h, oid, seg, code, confirm=True, scan_no=None):
    r = client.post(
        f"/api/guardrail/orders/{oid}/temp/report",
        headers=h,
        json={"seg_index": seg, "module_code": code, "confirm": confirm, "scan_no": scan_no},
    )
    return r


def remove_old(client, h, oid, seg, scan_no=None):
    return client.post(
        f"/api/guardrail/orders/{oid}/pieces/{seg}/remove-old",
        headers=h, json={"scan_no": scan_no},
    )


def replace_segment_qualified(client, h, oid, seg, code):
    """循环法/整段法通用：装防 -> 拆旧 -> 永久件 -> 装新 -> 合格验收 -> 撤防。"""
    assert temp_report(client, h, oid, seg, code, True).status_code == 200
    assert remove_old(client, h, oid, seg).status_code == 200
    assert client.post(
        f"/api/guardrail/orders/{oid}/pieces/{seg}/receive-permanent", headers=h, json={}
    ).status_code == 200
    assert client.post(
        f"/api/guardrail/orders/{oid}/pieces/{seg}/install-new", headers=h
    ).status_code == 200
    r = client.post(
        f"/api/guardrail/orders/{oid}/pieces/{seg}/accept",
        headers=h, json={"result": "qualified"},
    )
    assert r.status_code == 200, r.text
    o = order_now(client, h)
    pid = piece(o, seg)["active_placement"]["id"]
    r = client.post(f"/api/guardrail/placements/{pid}/remove", headers=h, json={})
    assert r.status_code == 200, r.text


def approve_checkin_withdraw_g(client, h_disp, h_field, h_crew):
    b = client.get("/api/board").json()
    g = next(p for p in b["permits"] if p["code"] == "YG-2026-005")
    r = client.post(f"/api/permits/{g['id']}/approve", headers=h_disp,
                    json={"strategy": "precise"})
    assert r.status_code == 200, r.text

    b = client.get("/api/board").json()
    g = next(p for p in b["permits"] if p["code"] == "YG-2026-005")
    for it in g["items"]:
        rr = client.post(f"/api/items/{it['id']}/confirm", headers=h_field,
                        json={"note": "逐项确认"})
        assert rr.status_code == 200, rr.text

    r = client.post(f"/api/crew/permits/{g['id']}/check-in", headers=h_crew, json={})
    assert r.status_code == 200, r.text

    b = client.get("/api/board").json()
    g = next(p for p in b["permits"] if p["code"] == "YG-2026-005")
    sid = g["session"]["id"]
    assert client.post(f"/api/crew/sessions/{sid}/check-out-all",
                       headers=h_crew, json={}).status_code == 200
    for e in g["session"]["equipment"]:
        rr = client.post(f"/api/crew/equipment/{e['id']}/remove",
                         headers=h_crew, json={"removed": True})
        assert rr.status_code == 200, rr.text
    r = client.post(f"/api/crew/permits/{g['id']}/withdraw", headers=h_crew, json={})
    assert r.status_code == 200, r.text
    return g["id"]


# ---------------------------------------------------------------- 算例 / 并集


def test_scheme_compare_exact_40_and_28(client, auth):
    h = auth("dispatcher")
    d = client.get("/api/guardrail/scheme-compare", headers=h).json()
    assert d["cycle"]["total_min"] == 40
    assert d["cycle"]["modules_peak"] == 1
    assert d["cycle"]["max_open_m"] == 5
    assert d["cycle"]["max_open_segments"] == 1
    assert d["full_cover"]["total_min"] == 28
    assert d["full_cover"]["modules_peak"] == 4
    assert d["full_cover"]["max_open_m"] == 10
    assert d["full_cover"]["max_open_segments"] == 2
    # 8 + 12 + 8 的时刻结构
    fs = d["full_cover"]["steps"]
    assert min(s["t0"] for s in fs if s["phase"] == "install_temp") == 0
    assert max(s["t1"] for s in fs if s["phase"] == "install_temp") == 8
    assert min(s["t0"] for s in fs if s["phase"] == "replace") == 8
    assert max(s["t1"] for s in fs if s["phase"] == "replace") == 20
    assert max(s["t1"] for s in fs if s["phase"] == "remove_temp") == 28


def test_initial_continuity_and_overlap_not_double_counted(client, auth):
    h = auth("crew")
    g = gb(client, h)
    o = g["orders"][0]
    cov = o["coverage"]
    # 初始四段都由已验收旧件覆盖
    assert cov["continuous"] is True
    assert cov["covered_union_length_m"] == 20
    assert cov["gaps"] == []
    assert cov["covered_segments"] == [True, True, True, True]

    # 在第 1 段加装临防（旧件尚未拆）-> 旧件+临防重叠：毛长 25，但并集仍是 20
    oid = o["id"]
    r = temp_report(client, h, oid, 1, "LM-01", confirm=True)
    assert r.status_code == 200
    cov = order_now(client, h)["coverage"]
    assert cov["continuous"] is True
    assert cov["covered_union_length_m"] == 20          # 并集不重复
    assert cov["gross_source_length_m"] == 25           # 简单相加会重复 5m
    assert cov["overlap_double_count_m"] == 5


# ---------------------------------------------------------------- 场景 3：回执迟到


def test_late_temp_receipt_blocks_old_removal(client, auth):
    h = auth("crew")
    oid = gb(client, h)["active_order_id"]

    # 只扫码上报位置，不带回执 -> reported，不算覆盖来源（但旧件仍覆盖，边界连续）
    r = temp_report(client, h, oid, 1, "LM-01", confirm=False)
    assert r.status_code == 200
    pid = r.json()["placement_id"]
    o = order_now(client, h)
    assert piece(o, 1)["active_placement"]["status"] == "reported"
    assert o["coverage"]["effective_temp_count"] == 0

    # 回执未到就拆旧 -> 409 temp_receipt_pending
    r = remove_old(client, h, oid, 1, scan_no="SCAN-REMOVE-LATE-1")
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "temp_receipt_pending"

    # 迟到的安装回执到达 -> effective
    r = client.post(f"/api/guardrail/placements/{pid}/receipt",
                    headers=h, json={"result": "confirmed"})
    assert r.status_code == 200 and r.json()["status"] == "effective"

    # 现在拆旧放行：同号第一次真正应用（duplicate=False），再重传同号 -> duplicate
    r = remove_old(client, h, oid, 1, scan_no="SCAN-REMOVE-LATE-1")
    assert r.status_code == 200 and not r.json().get("duplicate")
    r2 = remove_old(client, h, oid, 1, scan_no="SCAN-REMOVE-LATE-1")
    assert r2.status_code == 200 and r2.json().get("duplicate") is True
    o = order_now(client, h)
    assert piece(o, 1)["old_state"] == "removed"
    assert o["coverage"]["continuous"] is True


# ---------------------------------------------------------------- 场景 1：第二块新件不合格


def test_second_piece_failed_keeps_gap_covered_and_locks_module(client, auth):
    h = auth("crew")
    oid = gb(client, h)["active_order_id"]

    replace_segment_qualified(client, h, oid, 1, "LM-01")

    # 第 2 块：装防、拆旧
    assert temp_report(client, h, oid, 2, "LM-01", True).status_code == 200
    assert remove_old(client, h, oid, 2).status_code == 200
    assert client.post(f"/api/guardrail/orders/{oid}/pieces/2/receive-permanent",
                       headers=h, json={}).status_code == 200
    assert client.post(f"/api/guardrail/orders/{oid}/pieces/2/install-new",
                       headers=h).status_code == 200
    # 连接验收不合格
    r = client.post(f"/api/guardrail/orders/{oid}/pieces/2/accept",
                    headers=h, json={"result": "unqualified", "note": "扭矩不达标"})
    assert r.status_code == 200 and r.json()["new_state"] == "failed"

    o = order_now(client, h)
    cov = o["coverage"]
    # 缺口仍在（新件不覆盖、旧件已拆），仅靠第 2 段已落实临防 -> 并集仍连续 20m
    assert cov["continuous"] is True
    assert cov["covered_union_length_m"] == 20
    assert cov["gaps"] == []
    assert cov["open_segments"] == [2]

    p2 = piece(o, 2)
    assert p2["old_state"] == "removed"          # 旧件没有被改回完好
    assert p2["new_state"] == "failed"
    placement_id = p2["active_placement"]["id"]

    # 新件不合格 -> 禁止撤该处临防
    r = client.post(f"/api/guardrail/placements/{placement_id}/remove",
                   headers=h, json={})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "new_piece_failed_keep_temp"

    # 同一模块不能挪去第 3 段（模块被锁死在第 2 段）
    r = temp_report(client, h, oid, 3, "LM-01", True)
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "module_busy_at_segment"

    # 第 3 段无已落实临防 -> 也不能拆旧
    r = remove_old(client, h, oid, 3)
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "temp_required"

    # 物料位置明确在 HL-2026-01 第 2 段
    g = gb(client, h)
    lm01 = next(m for m in g["modules"] if m["code"] == "LM-01")
    assert lm01["location_kind"] == "boundary" and lm01["seg_index"] == 2

    # 不存在“把旧件恢复 accepted”的接口/状态：返工后旧件仍 removed
    assert client.post(f"/api/guardrail/orders/{oid}/pieces/2/rework",
                       headers=h).status_code == 200
    assert client.post(f"/api/guardrail/orders/{oid}/pieces/2/accept",
                       headers=h, json={"result": "qualified"}).status_code == 200
    r = client.post(f"/api/guardrail/placements/{placement_id}/remove",
                    headers=h, json={})
    assert r.status_code == 200
    o = order_now(client, h)
    assert piece(o, 2)["old_state"] == "removed"
    assert o["coverage"]["continuous"] is True


# ---------------------------------------------------------------- 场景 2：两班组申领同一模块 + 他作业引用


def test_two_crews_claim_same_module_interlock_and_external_hold(client, auth):
    h1 = auth("crew")       # 王强·一班 team1
    h3 = auth("crew3")      # 陈丽·三班 team2
    hd = auth("dispatcher")
    g = gb(client, h1)
    oid = oid_of(g)
    mid = module_id(g, "LM-02")

    # 一班先申请挪用 -> granted
    r = client.post(f"/api/guardrail/modules/{mid}/claim",
                    headers=h1, json={"order_id": oid, "seg_index": 3})
    assert r.status_code == 200, r.text
    claim_id = r.json()["claim_id"]

    # 三班申请同一模块 -> 409 跨班组互锁，给出持有班组
    r = client.post(f"/api/guardrail/modules/{mid}/claim",
                    headers=h3, json={"order_id": oid, "seg_index": 4})
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["code"] == "module_claimed_by_other_crew"
    assert detail["holder_team_id"] == 1

    # 一班释放后，三班可申领
    assert client.post(f"/api/guardrail/claims/{claim_id}/release",
                       headers=h1).status_code == 200
    r = client.post(f"/api/guardrail/modules/{mid}/claim",
                    headers=h3, json={"order_id": oid, "seg_index": 4})
    assert r.status_code == 200

    # LM-07 被其他占道作业 ZY-2026-014 引用 -> 任何申领/布放都不能抢走
    lm07 = module_id(gb(client, hd), "LM-07")
    r = client.post(f"/api/guardrail/modules/{lm07}/claim",
                    headers=h1, json={"order_id": oid})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "module_referenced_elsewhere"
    r = temp_report(client, h1, oid, 1, "LM-07", True)
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "module_referenced_elsewhere"


# ---------------------------------------------------------------- 仓管收验后才可再借


def test_module_needs_warehouse_receive_before_reborrow(client, auth):
    h = auth("crew")
    hk = auth.login("keeper")
    oid = gb(client, h)["active_order_id"]
    mid = module_id(gb(client, h), "LM-01")

    for seg in range(1, 5):
        replace_segment_qualified(client, h, oid, seg, "LM-01")

    # 四段完成、模块撤边界后仍是 held（借用单未关），班组退回待收验
    r = client.post(f"/api/guardrail/modules/{mid}/return-site", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "return_pending"

    # 未收验前再借/申领被拒
    r = client.post(f"/api/guardrail/modules/{mid}/claim",
                    headers=h, json={"order_id": oid})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "module_not_warehouse_received"

    # 班组长无权仓管收验
    assert client.post(f"/api/guardrail/modules/{mid}/warehouse-receive",
                       headers=h, json={}).status_code == 403

    # 仓管收验 -> available，此后可再借
    r = client.post(f"/api/guardrail/modules/{mid}/warehouse-receive",
                    headers=hk, json={})
    assert r.status_code == 200 and r.json()["status"] == "available"
    r = client.post(f"/api/guardrail/modules/{mid}/claim",
                    headers=h, json={"order_id": oid})
    assert r.status_code == 200


# ---------------------------------------------------------------- 工法同时拆开上限


def test_full_cover_max_two_open_segments(client, auth):
    h = auth("crew")
    oid = gb(client, h)["active_order_id"]
    assert client.post(f"/api/guardrail/orders/{oid}/method",
                       headers=h, json={"method": "full_cover"}).status_code == 200
    for seg, code in [(1, "LM-01"), (2, "LM-02")]:
        assert temp_report(client, h, oid, seg, code, True).status_code == 200
        assert remove_old(client, h, oid, seg).status_code == 200
    # 第 3 段先布好防，但先不拆旧
    assert temp_report(client, h, oid, 3, "LM-03", True).status_code == 200

    # 前两段可同时拆开（上限 2）
    o = order_now(client, h)
    assert set(o["coverage"]["open_segments"]) == {1, 2}
    # 第三段拆旧 -> 超过双班组上限 2，被 method_open_limit 拦截（事务回滚，第 3 块旧件仍在）
    r = remove_old(client, h, oid, 3)
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "method_open_limit"
    o = order_now(client, h)
    assert piece(o, 3)["old_state"] == "accepted"


# ---------------------------------------------------------------- 场景 4：撤场漏一段阻断主任务通车


def test_missing_one_temp_removal_blocks_main_permit_opening(client, auth):
    hd = auth("dispatcher")
    hf = auth("field")
    hc = auth("crew")
    hr = auth("reviewer")

    permit_id = approve_checkin_withdraw_g(client, hd, hf, hc)

    oid = gb(client, hc)["active_order_id"]
    assert client.post(f"/api/guardrail/orders/{oid}/method",
                       headers=hc, json={"method": "full_cover"}).status_code == 200

    # 四段全部做到新件验收合格，但临防先都保留
    for seg in range(1, 5):
        code = f"LM-0{seg}"
        assert temp_report(client, hc, oid, seg, code, True).status_code == 200
        assert remove_old(client, hc, oid, seg).status_code == 200
        assert client.post(f"/api/guardrail/orders/{oid}/pieces/{seg}/receive-permanent",
                           headers=hc, json={}).status_code == 200
        assert client.post(f"/api/guardrail/orders/{oid}/pieces/{seg}/install-new",
                           headers=hc).status_code == 200
        r = client.post(f"/api/guardrail/orders/{oid}/pieces/{seg}/accept",
                        headers=hc, json={"result": "qualified"})
        assert r.status_code == 200, r.text

    # 顺序撤防只撤 1..3，故意漏第 4 段
    o = order_now(client, hc)
    for seg in (1, 2, 3):
        pid = piece(o, seg)["active_placement"]["id"]
        assert client.post(f"/api/guardrail/placements/{pid}/remove",
                           headers=hc, json={}).status_code == 200

    o = order_now(client, hc)
    codes = [b["code"] for b in o["readiness"]["blockers"]]
    assert "temp_not_removed" in codes
    missed = [b for b in o["readiness"]["blockers"] if b["code"] == "temp_not_removed"]
    assert missed[0]["seg_index"] == 4

    # 主任务通车核查被护栏阻断，can_open=false，签发 409
    pre = client.get(f"/api/review/permits/{permit_id}/precheck", headers=hr).json()
    assert pre["can_open"] is False
    g_group = next(x for x in pre["group"] if x["code"] == "YG-2026-005")
    assert g_group["guardrail"]["can_open_guardrail"] is False
    assert any(b.get("code") == "temp_not_removed"
               for b in g_group["guardrail"]["blockers"])
    assert "第 4 段" in g_group["required_action"]
    assert client.post(f"/api/review/permits/{permit_id}/opening",
                       headers=hr, json={}).status_code == 409

    # 补上漏掉的第 4 段撤防 -> 护栏闭合，主任务可通车
    o = order_now(client, hc)
    p4 = piece(o, 4)["active_placement"]["id"]
    assert client.post(f"/api/guardrail/placements/{p4}/remove",
                       headers=hc, json={}).status_code == 200
    pre = client.get(f"/api/review/permits/{permit_id}/precheck", headers=hr).json()
    assert pre["can_open"] is True, pre
    r = client.post(f"/api/review/permits/{permit_id}/opening",
                    headers=hr, json={"note": "临防四段撤净，同意通车"})
    assert r.status_code == 200, r.text
