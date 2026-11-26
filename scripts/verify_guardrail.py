#!/usr/bin/env python3
"""护栏拆换 + 临防借用 专项 HTTP 核验（仅标准库）。

用法：
  python scripts/verify_guardrail.py [BASE_URL]
默认 http://127.0.0.1:8000

核验题目四个验证点 + 关键算例/门禁：
  A. 40 分钟循环法(1 模块/同时拆 5m) vs 28 分钟整段覆盖(4 模块/同时拆 10m)；
  B. 覆盖区间用并集：旧件+临防重叠不重复计长度；
  C. 临防安装回执迟到 -> 未确认不算覆盖、拆旧被拒，回执到达放行；
  D. 第二块旧件已拆而新件不合格 -> 连续覆盖、模块锁第 2 段、不能撤防/继续第 3 段、
     旧件不回退、物料位置可查；
  E. 两个班组申请同一模块互锁；其他占道作业引用模块不可抢；
  F. 模块撤场后须仓管收验才可再借（含角色 403）；
  G. 撤场漏一段 -> 主任务 YG-2026-005 通车 precheck can_open=false 且阻断原因指向第 4 段，
     补齐后撤防 -> 可签发通车确认。

脚本开头会调用全局重置恢复基线，再把主任务 G 批准/确认/签到/清场/撤场。
"""
import json
import sys
import time
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  \033[32m✓\033[0m {name}")
    else:
        FAIL += 1
        print(f"  \033[31m✗ {name} {detail}\033[0m")


def req(method, path, token=None, body=None):
    url = BASE + path
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, method=method)
    r.add_header("Content-Type", "application/json")
    if token:
        r.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(r, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode())
        except Exception:
            return e.code, {}


def wait_health():
    for _ in range(40):
        try:
            with urllib.request.urlopen(BASE + "/api/health", timeout=3) as r:
                if r.status == 200:
                    return
        except Exception:
            time.sleep(0.5)
    print("服务未就绪：" + BASE)
    sys.exit(2)


def login(u):
    st, d = req("POST", "/api/auth/login", body={"username": u, "password": "test1234"})
    assert st == 200, (u, st, d)
    return d["token"]


def gboard(tok):
    st, d = req("GET", "/api/guardrail", tok)
    assert st == 200, (st, d)
    return d


def active_order(tok):
    g = gboard(tok)
    oid = g["active_order_id"]
    o = next(x for x in g["orders"] if x["id"] == oid)
    return g, oid, o


def mod_id(g, code):
    return next(m["id"] for m in g["modules"] if m["code"] == code)


def piece(o, seg):
    return next(p for p in o["pieces"] if p["seg_index"] == seg)


def reset_order(tok, oid, method="cycle"):
    st, d = req("POST", f"/api/guardrail/orders/{oid}/reset", tok, {"method": method})
    assert st == 200, (st, d)


def temp_report(tok, oid, seg, code, confirm=True, scan_no=None):
    return req("POST", f"/api/guardrail/orders/{oid}/temp/report", tok,
               {"seg_index": seg, "module_code": code, "confirm": confirm, "scan_no": scan_no})


def remove_old(tok, oid, seg, scan_no=None):
    return req("POST", f"/api/guardrail/orders/{oid}/pieces/{seg}/remove-old", tok,
               {"scan_no": scan_no})


def replace_ok(tok, oid, seg, code):
    assert temp_report(tok, oid, seg, code, True)[0] == 200
    assert remove_old(tok, oid, seg)[0] == 200
    assert req("POST", f"/api/guardrail/orders/{oid}/pieces/{seg}/receive-permanent", tok, {})[0] == 200
    assert req("POST", f"/api/guardrail/orders/{oid}/pieces/{seg}/install-new", tok)[0] == 200
    st, d = req("POST", f"/api/guardrail/orders/{oid}/pieces/{seg}/accept", tok,
                {"result": "qualified"})
    assert st == 200, d
    _, _, o = active_order(tok)
    pid = piece(o, seg)["active_placement"]["id"]
    st, d = req("POST", f"/api/guardrail/placements/{pid}/remove", tok, {})
    assert st == 200, d


def setup_g_permit(td, tf, tc):
    b = req("GET", "/api/board")[1]
    g = next(p for p in b["permits"] if p["code"] == "YG-2026-005")
    st, d = req("POST", f"/api/permits/{g['id']}/approve", td, {"strategy": "precise"})
    assert st == 200, (st, d)
    b = req("GET", "/api/board")[1]
    g = next(p for p in b["permits"] if p["code"] == "YG-2026-005")
    for it in g["items"]:
        st, d = req("POST", f"/api/items/{it['id']}/confirm", tf, {"note": "专项核验确认"})
        assert st == 200, (it["id"], st, d)
    st, d = req("POST", f"/api/crew/permits/{g['id']}/check-in", tc, {})
    assert st == 200, (st, d)
    b = req("GET", "/api/board")[1]
    g = next(p for p in b["permits"] if p["code"] == "YG-2026-005")
    sid = g["session"]["id"]
    req("POST", f"/api/crew/sessions/{sid}/check-out-all", tc, {})
    for e in g["session"]["equipment"]:
        req("POST", f"/api/crew/equipment/{e['id']}/remove", tc, {"removed": True})
    st, d = req("POST", f"/api/crew/permits/{g['id']}/withdraw", tc)
    assert st == 200, (st, d)
    return g["id"]


def main():
    wait_health()
    td = login("dispatcher")
    tf = login("field")
    tc = login("crew")
    tc3 = login("crew3")
    tr = login("reviewer")
    tk = login("keeper")

    print("== 0. 全局重置到基线 ==")
    st, _ = req("POST", "/api/admin/reset-demo", td)
    check("全局重置成功", st == 200, f"status={st}")
    time.sleep(0.4)

    print("== 1. 工法算例：40 分钟循环 vs 28 分钟整段覆盖 ==")
    sc = req("GET", "/api/guardrail/scheme-compare", td)[1]
    check("循环法=40 分钟 / 峰值 1 模块 / 同时拆 5m",
          sc["cycle"]["total_min"] == 40 and sc["cycle"]["modules_peak"] == 1
          and sc["cycle"]["max_open_m"] == 5)
    check("整段覆盖=28 分钟 / 峰值 4 模块 / 同时拆 10m",
          sc["full_cover"]["total_min"] == 28 and sc["full_cover"]["modules_peak"] == 4
          and sc["full_cover"]["max_open_m"] == 10)
    check("整段覆盖时刻 安装0-8 / 换装8-20 / 撤除20-28",
          max(s["t1"] for s in sc["full_cover"]["steps"] if s["phase"] == "install_temp") == 8
          and min(s["t0"] for s in sc["full_cover"]["steps"] if s["phase"] == "replace") == 8
          and max(s["t1"] for s in sc["full_cover"]["steps"] if s["phase"] == "replace") == 20
          and max(s["t1"] for s in sc["full_cover"]["steps"] if s["phase"] == "remove_temp") == 28)

    g, oid, o = active_order(tc)
    check("种子工单为 20m / 4 段 ×5m",
          o["boundary_length_m"] if "boundary_length_m" in o else
          (o["boundary_end_m"] - o["boundary_start_m"]) == 20
          and o["segment_count"] == 4)
    check("初始四段均由已验收旧件连续覆盖（并集 20m、无缺口）",
          o["coverage"]["continuous"] and o["coverage"]["covered_union_length_m"] == 20
          and o["coverage"]["gaps"] == [])

    print("== 2. 并集核验：旧件+临防重叠不重复计长度 ==")
    reset_order(td, oid, "cycle")
    check("第1段加装临防成功", temp_report(tc, oid, 1, "LM-01", True)[0] == 200)
    _, _, o = active_order(tc)
    cov = o["coverage"]
    check("重叠时并集仍=20m（不重复相加）", cov["covered_union_length_m"] == 20)
    check("毛长度=25m、识别出 5m 重叠重复量",
          cov["gross_source_length_m"] == 25 and cov["overlap_double_count_m"] == 5)

    print("== 3. 临防安装回执迟到 ==")
    reset_order(td, oid, "cycle")
    st, d = temp_report(tc, oid, 1, "LM-01", False)
    pid = d.get("placement_id")
    check("扫码上报临防位置（回执未到）", st == 200 and bool(pid))
    _, _, o = active_order(tc)
    check("reported 临防不计入有效覆盖来源", o["coverage"]["effective_temp_count"] == 0)
    st, d = remove_old(tc, oid, 1, "VERIFY-LATE-1")
    check("回执未确认就拆旧被 409(temp_receipt_pending)",
          st == 409 and d.get("detail", {}).get("code") == "temp_receipt_pending")
    st, d = req("POST", f"/api/guardrail/placements/{pid}/receipt", tc, {"result": "confirmed"})
    check("迟到回执到达后临防 effective", st == 200 and d.get("status") == "effective")
    st, d = remove_old(tc, oid, 1, "VERIFY-LATE-1")
    check("同扫码号首次合法调用应用", st == 200 and not d.get("duplicate"))
    st, d = remove_old(tc, oid, 1, "VERIFY-LATE-1")
    check("同一拆旧扫码重传判 duplicate 且状态不变",
          st == 200 and d.get("duplicate") is True)
    _, _, o = active_order(tc)
    check("拆旧后边界仍连续", piece(o, 1)["old_state"] == "removed"
          and o["coverage"]["continuous"] is True)

    print("== 4. 第二块旧件已拆、新件不合格 ==")
    reset_order(td, oid, "cycle")
    replace_ok(tc, oid, 1, "LM-01")
    temp_report(tc, oid, 2, "LM-01", True)
    check("第2块旧件拆除", remove_old(tc, oid, 2)[0] == 200)
    req("POST", f"/api/guardrail/orders/{oid}/pieces/2/receive-permanent", tc, {})
    req("POST", f"/api/guardrail/orders/{oid}/pieces/2/install-new", tc)
    st, d = req("POST", f"/api/guardrail/orders/{oid}/pieces/2/accept", tc,
                {"result": "unqualified", "note": "专项：验收不合格"})
    check("第2块连接验收不合格 -> failed", st == 200 and d.get("new_state") == "failed")
    _, _, o = active_order(tc)
    cov = o["coverage"]
    check("缺口仍在但临防兜底：并集连续 20m、无 gaps",
          cov["continuous"] and cov["covered_union_length_m"] == 20 and cov["gaps"] == [])
    check("可继续施工范围仅剩第2段（open_segments=[2]）", cov["open_segments"] == [2])
    cs = o.get("construction_scope", {})
    check("施工范围：必须先闭合第2段、暂无可新拆旧段",
          cs.get("must_finish_segments") == [2] and cs.get("can_remove_old_segments") == []
          and any(b.get("seg_index") == 3 for b in cs.get("blocked_open_segments", [])))
    p2 = piece(o, 2)
    check("旧件保持 removed，未被改回完好", p2["old_state"] == "removed")
    st, d = req("POST", f"/api/guardrail/placements/{p2['active_placement']['id']}/remove", tc, {})
    check("新件不合格时撤该处临防被 409",
          st == 409 and d.get("detail", {}).get("code") == "new_piece_failed_keep_temp")
    st, d = temp_report(tc, oid, 3, "LM-01", True)
    check("同一模块不能挪去第3段（module_busy_at_segment）",
          st == 409 and d.get("detail", {}).get("code") == "module_busy_at_segment")
    st, d = remove_old(tc, oid, 3)
    check("第3段无落实临防，拆旧被 temp_required 拦截",
          st == 409 and d.get("detail", {}).get("code") == "temp_required")
    g = gboard(tc)
    lm01 = next(m for m in g["modules"] if m["code"] == "LM-01")
    check("物料位置=HL-2026-01 第2段边界",
          lm01.get("location_kind") == "boundary" and lm01.get("seg_index") == 2)
    check("返工后重新验收合格",
          req("POST", f"/api/guardrail/orders/{oid}/pieces/2/rework", tc)[0] == 200
          and req("POST", f"/api/guardrail/orders/{oid}/pieces/2/accept", tc,
                  {"result": "qualified"})[0] == 200)
    _, _, o = active_order(tc)
    st, _ = req("POST", f"/api/guardrail/placements/{piece(o,2)['active_placement']['id']}/remove", tc, {})
    check("返工合格后允许撤防，边界仍连续", st == 200 and active_order(tc)[2]["coverage"]["continuous"])

    print("== 5. 两个班组申请挪同一模块（跨班组互锁） ==")
    reset_order(td, oid, "cycle")
    g = gboard(tc)
    lm02 = mod_id(g, "LM-02")
    st, d = req("POST", f"/api/guardrail/modules/{lm02}/claim", tc,
                {"order_id": oid, "seg_index": 3})
    check("一班先申领 LM-02 获得锁定", st == 200 and bool(d.get("claim_id")))
    claim_id = d.get("claim_id")
    st, d = req("POST", f"/api/guardrail/modules/{lm02}/claim", tc3,
                {"order_id": oid, "seg_index": 4})
    det = d.get("detail", {})
    check("三班申请同一 LM-02 被 409 互锁并指明持有班组",
          st == 409 and det.get("code") == "module_claimed_by_other_crew"
          and det.get("holder_team_id") == 1)
    check("一班释放锁定", req("POST", f"/api/guardrail/claims/{claim_id}/release", tc, {})[0] == 200)
    check("释放后三班可申领", req("POST", f"/api/guardrail/modules/{lm02}/claim", tc3,
                                {"order_id": oid, "seg_index": 4})[0] == 200)
    g = gboard(td)
    lm07 = mod_id(g, "LM-07")
    st, d = req("POST", f"/api/guardrail/modules/{lm07}/claim", tc, {"order_id": oid})
    check("他作业 ZY-2026-014 引用的 LM-07 不可申领",
          st == 409 and d.get("detail", {}).get("code") == "module_referenced_elsewhere")
    st, d = temp_report(tc, oid, 1, "LM-07", True)
    check("LM-07 也不能被布放抢走",
          st == 409 and d.get("detail", {}).get("code") == "module_referenced_elsewhere")

    print("== 6. 临防撤场后须仓管收验才可再借 ==")
    reset_order(td, oid, "cycle")
    for seg in range(1, 5):
        replace_ok(tc, oid, seg, "LM-01")
    g = gboard(tc)
    lm01 = mod_id(g, "LM-01")
    st, d = req("POST", f"/api/guardrail/modules/{lm01}/return-site", tc)
    check("班组撤场退回 -> return_pending", st == 200 and d.get("status") == "return_pending")
    st, d = req("POST", f"/api/guardrail/modules/{lm01}/claim", tc, {"order_id": oid})
    check("仓管收验前再借被拒(module_not_warehouse_received)",
          st == 409 and d.get("detail", {}).get("code") == "module_not_warehouse_received")
    st, _ = req("POST", f"/api/guardrail/modules/{lm01}/warehouse-receive", tc, {})
    check("班组长不能仓管收验(403)", st == 403)
    st, d = req("POST", f"/api/guardrail/modules/{lm01}/warehouse-receive", tk, {})
    check("仓管员收验 -> available", st == 200 and d.get("status") == "available")
    check("收验后可再次申领借用",
          req("POST", f"/api/guardrail/modules/{lm01}/claim", tc, {"order_id": oid})[0] == 200)

    print("== 7. 撤场漏一段 -> 主任务通车许可阻断 ==")
    reset_order(td, oid, "full_cover")
    permit_id = setup_g_permit(td, tf, tc)
    check("主任务 YG-2026-005 已批准/确认/签到/清场/撤场", bool(permit_id))
    for seg in range(1, 5):
        code = f"LM-0{seg}"
        assert temp_report(tc, oid, seg, code, True)[0] == 200
        assert remove_old(tc, oid, seg)[0] == 200
        req("POST", f"/api/guardrail/orders/{oid}/pieces/{seg}/receive-permanent", tc, {})
        req("POST", f"/api/guardrail/orders/{oid}/pieces/{seg}/install-new", tc)
        st, d = req("POST", f"/api/guardrail/orders/{oid}/pieces/{seg}/accept", tc,
                    {"result": "qualified"})
        assert st == 200, d
    _, _, o = active_order(tc)
    for seg in (1, 2, 3):  # 故意漏第 4 段不撤
        pid4rm = piece(o, seg)["active_placement"]["id"]
        assert req("POST", f"/api/guardrail/placements/{pid4rm}/remove", tc, {})[0] == 200
    _, _, o = active_order(tc)
    blocked = [b for b in o["readiness"]["blockers"] if b["code"] == "temp_not_removed"]
    check("工单完工核查指出第4段临防未撤（漏一段）",
          len(blocked) == 1 and blocked[0]["seg_index"] == 4)

    pre = req("GET", f"/api/review/permits/{permit_id}/precheck", tr)[1]
    gg = next(x for x in pre["group"] if x["code"] == "YG-2026-005")
    check("主任务 precheck can_open=false", pre.get("can_open") is False)
    check("阻断原因含护栏 temp_not_removed@seg4",
          gg["guardrail"]["can_open_guardrail"] is False
          and any(b.get("code") == "temp_not_removed" and b.get("seg_index") == 4
                  for b in gg["guardrail"]["blockers"]))
    check("required_action 明确提示第 4 段", "第 4 段" in gg.get("required_action", ""))
    st, _ = req("POST", f"/api/review/permits/{permit_id}/opening", tr, {"note": "尝试签发"})
    check("护栏未闭合时通车签发被 409", st == 409)

    _, _, o = active_order(tc)
    p4 = piece(o, 4)["active_placement"]["id"]
    st, _ = req("POST", f"/api/guardrail/placements/{p4}/remove", tc, {})
    check("补上第4段撤防成功", st == 200)
    pre = req("GET", f"/api/review/permits/{permit_id}/precheck", tr)[1]
    check("四段撤净后 precheck can_open=true", pre.get("can_open") is True)
    st, d = req("POST", f"/api/review/permits/{permit_id}/opening", tr,
                {"note": "专项：护栏闭合，同意通车"})
    check("复核员成功签发主任务通车确认", st == 200 and bool(d.get("opening_code")))

    print(f"\n结果：{PASS} 通过，{FAIL} 失败")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
