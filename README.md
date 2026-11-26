# 高速养护占道作业协同平台（101 题交付）

面向高速养护调度员、现场员、班组、仓管与复核员的占道作业申请、现场布控、人员进退场、临崖护栏拆换临时防护借用与恢复通车确认平台。
**所有道路、桩号、入口、规则与控制设备均为虚构模拟资料，不连接任何真实交通设施。**

> 🆕 本迭代新增**临崖侧护栏拆换工单 + 临时防护借用 / 跨班组互锁**：虚构 20m 边界（4×5m），
> 以覆盖区间**并集**逐刻核验连续性，落地“1 模块循环 4 次 = 40 分钟”与“4 模块整段覆盖双班组 = 28 分钟”两套工法，
> 并把“临防未撤净 / 新件未验收”接入主任务通车许可阻断。详见第 5 节。

技术栈：Vue 3 + Vite、FastAPI + SQLAlchemy、PostgreSQL 18；交付 Dockerfile / docker-compose。

---

## 1. 一键启动（Docker Compose）

```bash
cd /workspace/101-feature-1
docker compose up --build
```

启动后：

| 入口 | 地址 |
| --- | --- |
| 平台前端（Nginx） | http://localhost:8080 |
| 后端 API | http://localhost:8000/api/health |
| Swagger / OpenAPI | http://localhost:8000/docs |
| PostgreSQL | 127.0.0.1:5433（库/用户/密码 `highway101` / `ccdev` / `ccdev`） |

后端首次启动自动建表并写入虚构演示数据；调度员登录后可在右上角“重置演示数据”。

> 说明：本交付环境容器内没有 docker CLI，因此 Compose 镜像构建未在开发容器中实际执行；
> 已用 `python -c "yaml.safe_load(open('docker-compose.yml'))"` 校验编排文件语法，
> 应用本身均通过本机预装运行时 + 本机 PostgreSQL 真实验证（见第 6 节）。

---

## 2. 本地开发启动（不使用 Docker）

容器内已预装 Python 3.12.10、Node 22.14.0、PostgreSQL 18.1，且 PG 已在 `127.0.0.1:5432` 运行（管理员账号 `ccdev/ccdev`）。

```bash
# 1) 准备数据库（只需一次；ccdev 为超级用户）
PGPASSWORD=ccdev /opt/postgresql-18/bin/psql -h 127.0.0.1 -U ccdev -d ccdev \
  -c "CREATE DATABASE highway101;"   # 已存在则忽略报错

# 2) 后端
cd /workspace/101-feature-1/backend
/opt/python-3.12/bin/python3 -m venv .venv
.venv/bin/pip install -r requirements.txt \
  -i https://pypi.tuna.tsinghua.edu.cn/simple
.venv/bin/python -m app.seed --reset          # 建表 + 种子（含施工中的 C 任务）
DATABASE_URL="postgresql+psycopg://ccdev:ccdev@127.0.0.1:5432/highway101" \
  .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000

# 3) 前端（另开一个终端）
cd /workspace/101-feature-1/frontend
/opt/node-22/bin/npm install --registry=https://registry.npmmirror.com
/opt/node-22/bin/npm run dev
# 打开 http://127.0.0.1:5180 （/api 自动代理到 127.0.0.1:8000）
```

如当前用户对 `~/.npm` 无写权限（本评测容器即如此），追加 `--cache /tmp/npm-cache101`。

---

## 3. 测试账号（密码均为 `test1234`）

| 角色 | 账号 | 姓名 | 职责 |
| --- | --- | --- | --- |
| 调度员 | `dispatcher` | 周敏 | 批准/驳回申请、选择控制组织方式、临时撤销、重新核发、重置演示 |
| 现场员 | `field` | 石磊 | 接单布控，逐项确认警示/隔离/入口告知，操作布控模拟器 |
| 班组长（一班） | `crew` | 王强 | A/B 班组签到、人员清点、设备撤离、撤场登记 |
| 班组长（三班） | `crew3` | 陈丽 | C（第三车道）班组；护栏整段覆盖时与一班并行换装、跨班组互锁的另一方 |
| 复核员 | `reviewer` | 郑衡 | 通车前核查并签发（必须是另一个人，不能是批准调度员） |
| 仓管员 | `keeper` | 孙验收 | 临防模块撤场退仓后的收验归位；收验后模块才可再次借用 |

登录页可点击账号卡片快速填充。

---

## 4. 题目业务规则与本平台设计

### 4.1 虚构路段与资料

- 道路 `G99-XN 云岭高速`，云州→北岭东行单向，全长 6000m，每条单向道路 **3 条车道**。
- 7 个虚构入口：K0+800 青溪、**K1+820 石门坳（题眼）**、K2+100 长坡、K2+500 大桥匝道、K2+750 松林、K3+020 回龙、K4+050 竹箐。
- 四份种子申请：
  - **A = YG-2026-001**：一车道 K2+000–K2+400；
  - **B = YG-2026-002**：一车道 K2+600–K2+900；
  - **C = YG-2026-003**：三车道 K3+800–K4+200，种子数据已推进到“施工中”，首屏即可见第三车道同时被封闭；
  - **D = YG-2026-004**：三车道 K1+900–K2+200，与 A 同位置重叠，用于验证“同一位置最多封闭一条”的批准拦截。

### 4.2 控制组织方式：两种都实现，默认选择“精确分段 + 引用计数”

| 方式 | A 实际控制 | B 实际控制 | 联合长度 | 共享段 | K1+820 入口 |
| --- | --- | --- | --- | --- | --- |
| **精确分段（默认选用）** | 1850–2550 | 2450–3050 | **1200m**（1850–3050） | 2450–2550（100m） | 1850 > 1820，**不纳入** |
| **100m 单元向外取整** | 1800–2600（U18–U25） | 2400–3100（U24–U31） | **1300m**（1800–3100） | 2400–2600（200m） | 外包起点 1800 ≤ 1820，**必须告知确认** |

**为什么选精确分段作为主方式**：本题的核心矛盾是多份占道任务共用一段防护时的引用与解除责任。
按所有生效修订的端点把路段切成原子区段（A/B 得到 1850–2450、**2450–2550 共享**、2550–3050），
每个区段维护对“许可 + 控制修订”的有效引用（`control_zones` / `zone_refs`），可以精确回答：

- 实际封闭范围是哪些区段、各被谁引用；
- A 先撤而 B 未退时，共享段引用数仍为 2，不能随 A 解除，也不能生成 A 的恢复通车确认；
- 连通的共享关系构成“联合通车组”，必须组内全部撤场后由复核员一次签发联合确认。

同时平台完整支持**百米外包模式**（新建/批准时可切换，设备按 `U18` 等固定单元编号命名），
因为固定单元便于现场按既有编号操作，代价是向外取整会多封闭出入口——K1+820 入口在两种模式下的差异已在接口与 UI 中落地。

**“实际封闭入口一个不漏”**：入口告知清单按“组织后的实际控制区间”生成，而不是按最小理论边界。
因此百米外包模式下 K1+820 的 E02 一定会出现在告知与逐项确认清单中。

### 4.3 状态机与强制门禁

```
submitted ──调度员批准──▶ approved(R1，生成清单/设备/区段引用)
   │                        │  所有警示/隔离/入口告知确认生效
   └─驳回─▶ rejected         ▼
                          active（班组签到，人员/设备在册）
                             │ 全员清点退场 + 设备撤离
                             ▼
                          withdrawn ──联合组全部 withdrawn──▶ reviewer 签发 opening ──▶ opened（区段释放、解除指令下发）

approved/active/withdrawn ──临时撤销──▶ revoked（当前修订 cancelled，引用重算）
revoked ──重新核发──▶ approved（R+1，清单全部重新确认；旧 R 回执一律 stale）
```

硬规则（后端强制，不只是前端按钮）：

1. 作业区间与生效中申请重叠 → 批准/重新核发返回 409（同一位置最多封闭一条车道；防护区间允许重叠以产生共享控制）。
2. 签到开工必须当前许可有效 **且** 当前修订全部必需控制项 `confirmed`，否则 409 并列出缺失项。
3. 撤场必须在场人员为 0、在场设备为 0，否则 409 并列出具体人员姓名/设备。
4. 联合通车核查：通过共享有效引用求连通组；组内任一许可未 `withdrawn` 或仍有人/设备/缺确认 → `can_open=false`，
   **不创建 `OpeningConfirmation` 记录**；复核员不能是组内任一许可的批准人。
5. 所有指令/回执携带 `permit_id + revision_no`；回执按 `receipt_no` 唯一做幂等（重复 → `duplicate`，状态不变），
   修订不是当前有效修订 → `stale`（只留痕，绝不应用、绝不重开旧许可）。

### 4.4 可延迟、拒绝、重传的布控模拟器

“📡 布控模拟器”页与每个布控条目内联控件支持：

- 每台虚构设备设置 `自动成功 / 自动拒绝 / 人工触发` 与 0–30s 延迟（后端守护线程到时用独立会话回回执）；
- 对每条指令“立即/延迟回成功、回拒绝”；
- 对任一回执或指令“重传同一回执” → 验证幂等 `duplicate`；
- “注入迟到/旧修订回执”：任选许可与修订号（如撤销重核后的 R1、幽灵 R99），可延迟 3s，验证 `stale`。

---

## 5. 护栏拆换工单 + 临时防护借用（本迭代新增）

页面：左侧导航 **“🛡 护栏拆换·临防借用”**（hash 路由 `#/guardrail`）。
种子新增：主任务许可 **G = YG-2026-005**（K5+200–K5+220 临崖侧护栏拆换，第三车道，20m）、
工单 **HL-2026-01**、8 个 5m 临防模块 **LM-01…LM-08**，其中 **LM-07** 初始即被“其他占道作业
ZY-2026-014（K0+900 边坡排查）”引用；新增账号 **仓管员 `keeper`**。

### 5.1 覆盖连续性：只认“已确认”，按区间并集核验

20m 边界切成 4 个连续 5m 段（K5+200/205/210/215/220）。任一刻每段必须落在以下三类
**已确认覆盖来源**的并集内：

| 来源 | 计入覆盖的状态 | 不计入的状态 |
| --- | --- | --- |
| 旧护栏 | `old_state=accepted` 已验收旧件 | `removed` 已扫码拆除 |
| 新护栏（永久件） | `new_state=accepted`（须永久件接收扫码 + 连接验收合格） | `received/installed/failed/none`，尤其**验收不合格 `failed` 不覆盖** |
| 临防模块 | 布放回执 `placement.status=effective`（安装/位置回执已确认落实） | `planned` 计划、`reported` 仅扫码上报位置但**回执迟到/在途**、`receipt_rejected` |

后端 `services/guardrail.py::coverage_snapshot` 取三类来源区间，复用 `geometry.merge_intervals`
求**并集**与补集缺口：`covered_union_length_m` 是并集长度，重叠段只计一次；同时给出
`gross_source_length_m`（简单相加，会重复）与 `overlap_double_count_m`，页面 KPI 直接对照
“旧件 + 临防”重叠时 **毛长 25m / 并集仍 20m / 重叠重复量 5m**。

**每次状态推进后都跑连续性门禁**：任何会让并集出现缺口的操作，后端回滚并返回
`409 {code:"coverage_gap", coverage, gaps}`。因此不是“完工四块后复盘有没有缺”，而是
**任何已提交的中间态都不可能出现裸缺口**；四类扫码流保留完整操作时序。

### 5.2 四类扫码与强制顺序

`guardrail_scans` 以唯一 `scan_no` 保证重传幂等（重复 → `duplicate`，状态不变）：

1. **旧件拆除 `old_removal`**：前置该段已有 `effective` 临防。回执未到（仅 `reported`）时拆旧 →
   `409 temp_receipt_pending`；连临防都没装 → `409 temp_required`。
2. **临防位置 `temp_position`**：现场扫码上报位置先到 `reported`，**安装回执确认**后才 `effective`。
   可用“上报位置但回执迟到”按钮构造迟到，再用“模拟回执到达”补确认。
3. **永久件接收 `permanent_receipt`**：新永久护栏到场/接收扫码，是判定新件合格的必要凭证。
4. **连接验收 `connection_acceptance`**：`qualified/unqualified`。合格且有永久件接收才 `accepted`；
   不合格置 `failed`，**原缺口仍由临防兜底**，只能 `rework` 返工，**系统没有也不允许把旧件改回
   `accepted` 的接口**。

另有 `temp_remove / warehouse_receive / module_claim / rework` 等扫码/留痕。

**撤临防硬门禁**：`POST /api/guardrail/placements/{id}/remove` 仅当该段 `new_state=accepted` 放行；
新件 `failed` 时返回 `409 new_piece_failed_keep_temp`，缺永久件/未验收返回 `new_piece_not_accepted`。

### 5.3 两套工法：模块占用 / 同时拆开范围 / 作业时刻（页面甘特对比）

标准时刻：安装临防 2′、更换（拆旧+装新+验收）6′、撤除临防 2′。

| 工法 | 模块峰值 | 模块占用量 | 总耗时 | 允许同时拆开 | 并行 |
| --- | --- | --- | --- | --- | --- |
| **循环挪用 `cycle`** | **1**（LM-01 循环 4 次） | 40 模块·分钟 | **40′** = 4×(2+6+2) | **1 段 / 5m** | 单班组串行 |
| **整段覆盖 `full_cover`** | **4**（LM-01…04） | 88 模块·分钟 | **28′** = 8 + 12 + 8 | **2 段 / 10m** | 王强、陈丽两班组各 2 块并行 |

循环法时刻：每段 `装防 [10k,10k+2] → 更换 [+2,+8] → 撤防 [+8,+10]`，0–40 分钟。
整段覆盖：顺序安装 `0–8`（4×2）；换装 `8–20`（一班 1→2 段、三班 3→4 段，各 12′ 墙钟并行）；
顺序撤防 `20–28`（4×2）。页面用统一 0–40′ 刻度甘特画出每段作业条与每个模块的占用区间。

互锁实现：

- **工法上限**：拆旧后若 `open_segments` 超过 `METHOD_MAX_OPEN`（cycle=1 / full_cover=2）→
  `409 method_open_limit`，事务回滚，第 3 段旧件仍在。
- **模块唯一在位**：同一模块有未撤的 `planned/reported/effective/...` 布放时，不能布到另一段 →
  `409 module_busy_at_segment`。这正是“第 2 块不合格时，LM-01 被锁死在第 2 段、无法挪去第 3 段”。
- 工单聚合额外给出 `construction_scope`：`open_segments / must_finish_segments /
  can_remove_old_segments / blocked_open_segments / continuable_text`，明确**当前可继续施工范围**。

### 5.4 临时防护借用、仓管收验与跨班组申领互锁

模块位置由“有效借用单 + 最新布放”实时推导，页面“物料所在位置”列与 API `location/location_kind`
可回答：中心仓库可借 / 待收验区 / `HL-2026-01 第 n 段边界` / 现场待挪用 /
`其他占道作业 ZY-2026-014 现场占用`。

- 模块从段上撤除后仍由本工单借用（`held`，可循环挪用）；班组“撤场退仓”→ `return_pending`；
  **仓管员 `keeper`（或调度）收验** → `available` 并关闭借用单，此后才可再次借用。
  未收验就申领 → `409 module_not_warehouse_received`；班组长收验 → `403`。
- **跨班组互锁** `POST /api/guardrail/modules/{id}/claim`：对 `temp_modules` 行 `SELECT … FOR UPDATE`，
  同一模块只允许存在一条 `granted` 申领。一班先领 → 成功；三班再领同一模块 →
  `409 module_claimed_by_other_crew`（带 `holder_team_id`）；一班释放后三班可领。
  调度员可在页面“跨班组挪用互锁核验”面板用 `team_id=1/2` 代两个班组发起；`crew/crew3` 登录则固定本班组。
- **其他占道作业引用不可抢**：LM-07 有 `order_id=NULL` 的 active 借用单（ZY-2026-014），
  任何 `claim / temp/report` 都返回 `409 module_referenced_elsewhere`。

### 5.5 与主任务通车许可联动

`workflow.opening_precheck` 对联合组内每份许可调用 `permit_guardrail_block`。挂接了护栏工单的
**YG-2026-005** 若存在“新件未验收 / 临防未撤（漏段）/ 回执未落实 / 覆盖缺口”，则
`can_open=false`，组内条目带 `guardrail.blockers` 与中文 `required_action`，
`issue_opening` 因同一 precheck 门禁返回 **409**，不生成通车确认。护栏闭合后即可由复核员正常签发。
既有 A/B/C/D/E/F 许可不挂护栏工单，行为与原 50 项核验完全不变。

### 5.6 题目四个验证点的手工路径（页面均有“一键构造”按钮）

进入 **护栏拆换·临防借用** 页，顶部“🧪 四个验证场景·一键构造”：

1. **第二块旧件已拆、新件不合格**：点“① 第2块新件不合格”。
   预期：KPI 并集覆盖仍 **20m / 无缺口**；拆开段 **[2]**；“可继续施工范围”提示只能先闭合第 2 段、
   第 3 段在 `blocked_open_segments`；LM-01 位置=HL-2026-01 第 2 段；点第 2 段“撤除临防”弹红色
   `new_piece_failed_keep_temp`；第 3 段选 LM-01 装防弹 `module_busy_at_segment`、直接拆旧弹
   `temp_required`。可继续点“返工重装 → 验收合格 → 撤除临防”恢复。
2. **两个班组申请挪同一模块**：在“🔒 跨班组挪用互锁核验”选 LM-02，分别点
   “一班申请 / 三班申请”。预期第一条绿色成功、第二条红色 `module_claimed_by_other_crew`；
   释放后另一班组可领。LM-07 的申领/布放始终被“其他占道作业引用”拦截。
3. **临防安装回执迟到**：点“③ 临防回执迟到”。第 1 段临防为“位置已扫码·回执在途”，
   `effective_temp_count=0`；此时点“扫码拆除旧件”得到 `temp_receipt_pending`；
   点“模拟回执到达·确认落实”后再拆旧成功；同一拆旧 `scan_no` 重传显示 `duplicate`。
4. **撤场漏一段**：点“④ 撤场漏一段（护栏）”构造四段新件合格、只撤 1–3 段；
   “🚦 主任务通车许可阻断”卡片列出 `第 4 段 … 尚未撤除（撤场漏段）`。
   调度员可另点“④+通车 一键阻断主任务 G”（会全局重置并把 YG-2026-005 批准/确认/签到/清场/撤场，
   再漏撤第 4 段并拉 precheck），看到 `can_open=false`、`required_action` 含“第 4 段”、
   复核签发 409；回到第 4 段撤防后 precheck `can_open=true` 并可签发通车确认。

护栏相关 HTTP 端点统一前缀 `/api/guardrail`（聚合 `GET /api/guardrail`，也已内嵌进 `GET /api/board`
的 `guardrail` 键），OpenAPI/Swagger (`/docs`) 可见全部入参。

---

## 6. 页面与操作走查

| 页面 | 内容 |
| --- | --- |
| 登录 | 五类测试账号一键填充 |
| 路段总览 | SVG 路段图：三车道、作业区、每份许可控制范围与理论边界、原子引用区段（紫色共享 ×N 引用）、入口标记及告知确认进度；1200/1300m 策略说明；KPI |
| 占道申请与审批 | 列表/状态筛选/新建（表单内实时预览防护与落入入口）；详情页批准选策略、驳回、临时撤销、重新核发 |
| 申请详情 | ①布控逐项确认 ②班组进退场 ③通车核查 ④修订时间线与本许可回执流 |
| 现场布控确认 | 跨许可的待确认清单、内联模拟器操作 |
| 班组进退场 | 签到、单人/一键清点退场、设备撤离、撤场门禁提示 |
| 🛡 护栏拆换·临防借用 | 20m 四段覆盖并集条/缺口、可继续施工范围、分段四类扫码工作台、循环40′vs整段28′甘特对比、模块库存与物料位置、跨班组申领互锁、四场景一键构造、扫码流、主任务通车阻断卡片 |
| 复核通车 | 联合组核查表、共享段、阻塞的具体人员/动作（含护栏第 5.5 节阻断原因）、签发联合确认、历史确认表 |
| 布控模拟器 | 设备配置、指令队列、回执流、旧回执注入 |

**题目五个验证点的手工路径**（建议按 `scripts/verify_api.py` 的顺序）：

1. **第三车道同时被另一任务封闭**：首屏 C 即在第三车道施工，路段图 K3+650–K4+350 为生效独占区段；
   批准 D 会被 409 拦截。
2. **许可临时撤销**：对任一 approved 许可“临时撤销”→ 班组签到被拒；模拟器注入 R1 解除回执显示 `stale`；
   调度员“重新核发”为 R2，旧 R1 回执仍 `stale`，新清单须全部重认。
3. **A 先撤 B 未退**：A 班组先“一键清点全部退场”（可先不点设备撤离观察设备阻塞）→ 撤场成功；
   复核页对 A 核查显示 `can_open=false`、B 仍施工、共享段 K2+450–K2+550 与所需动作；
   此时不能签发，路段图共享段仍为紫色 `×2引用`。
4. **入口确认未到**：批准 A 后，故意不确认“大桥匝道入口 E04”，班组签到会被 409 拒绝并列出该入口告知项；
   确认后即可开工。切换/新建百米外包任务可看到 K1+820 石门坳入口必须确认。
5. **旧解除回执晚到**：通车后在模拟器对 remove 指令回回执、再“重传”得到 `duplicate`；
   注入 R1/R99 旧解除回执得到 `stale`，A 始终保持“已恢复通车”，不会被重开。

---

## 7. 已实际执行的验证与结论

以下命令均在本迭代容器内真实执行（PostgreSQL 18.1 @127.0.0.1:5432，库 `highway101` / `highway101_test`）。

### 7.1 后端自动化测试：15 passed（原 7 无回归 + 新增护栏 8）

```bash
cd /workspace/101-feature-1/backend
/opt/python-3.12/bin/python3 -m venv .venv
.venv/bin/pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
DATABASE_URL="postgresql+psycopg://ccdev:ccdev@127.0.0.1:5432/highway101_test" \
  .venv/bin/python -m pytest tests/ -q
```

最近一次实际结果：**15 passed**。其中：

- 原 `test_geometry.py` / `test_scenarios.py` 共 7 项保持全绿，证明新增护栏模型与通车 precheck 改动**无回归**；
- 新增 `tests/test_guardrail.py` 共 8 项：40/28 算例数值、重叠区间并集不重复（毛 25 / 并集 20 / 重叠 5）、
  回执迟到拦截、第 2 块新件不合格时连续覆盖 + 模块锁第 2 段 + 旧件不回退、两班组申领互锁 + 他作业 LM-07 引用、
  仓管收验门禁与班组长 403、整段覆盖同时拆第 3 段被 `method_open_limit` 回滚、
  漏撤第 4 段阻断主任务通车直到复核签发成功。

### 7.2 对真实运行服务的 HTTP 核验：原 50 项 + 护栏专项 48 项

```bash
cd /workspace/101-feature-1/backend
DATABASE_URL="postgresql+psycopg://ccdev:ccdev@127.0.0.1:5432/highway101" \
  .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 &
/opt/python-3.12/bin/python3 /workspace/101-feature-1/scripts/verify_api.py http://127.0.0.1:8000
/opt/python-3.12/bin/python3 /workspace/101-feature-1/scripts/verify_guardrail.py http://127.0.0.1:8000
```

两个脚本开头都会先调用重置接口恢复基线。最近一次实际运行结果：

```
verify_api.py        结果：50 通过，0 失败
verify_guardrail.py  结果：48 通过，0 失败
```

`verify_guardrail.py`（纯标准库）逐项核验：40/28 时刻/模块/拆开范围、并集不重复、回执迟到、
第 2 块不合格全链路与 `construction_scope`、两班组互锁与 LM-07 他作业引用、仓管收验角色门禁、
漏撤第 4 段使 YG-2026-005 precheck `can_open=false` / 签发 409 / 补齐后签发成功。

### 7.3 原 50 项核验覆盖内容

几何数值、C 第三车道并行、D 冲突 409、模拟器拒绝/重做/延迟确认、入口缺失 409、
共享段引用数 2 与 1200m、撤销/重核/stale、人员 6 人与设备 5 台阻塞明细、A 先撤阻塞通车、
联合通车与区段释放、C 不受影响、duplicate 幂等、幽灵修订 stale、K1+820/E02 外包入清单。

### 7.4 前端验证（本迭代实际执行）

- `npm run build`（Vite 生产构建）**实际成功**，全部 SFC 编译通过，含新增 `GuardrailBoard` chunk；
- `node scripts/ui-ssr-smoke.mjs` 用 Vite SSR + 真实 `/api/board` 数据渲染全部 **9 个视图**与路段图，
  新增 **GuardrailBoard SSR 渲染成功（约 24k chars）**，整体实际输出 **SSR_SMOKE_OK**
  （含原 SVG 共享段/入口/引用断言）；
- `npm run dev` 实际启动于 `http://127.0.0.1:5180/`，根页面 200、`/api/health` 代理正常、
  `/src/views/GuardrailBoard.vue` 经 Vite 转译返回 200；
- 本容器未安装 Chromium/Playwright，故**本迭代未重跑像素级点击**；交互正确性由
  “生产构建 + 真实数据 SSR 渲染 + 48 项接口级场景核验 + 8 项 pytest”共同保证。
- 基线 0-1 交付时曾用 Playwright + headless Chromium 做过真实点击走查（详见 git 初始交付记录），
  覆盖批准 A→逐项确认→签到门禁→清点撤场→联合通车全链、0 个 JS 运行时错误；该走查针对原有页面，
  护栏页的点击编排与 `scripts/verify_guardrail.py` 的接口顺序一一对应。

---

## 8. 目录结构

```
/workspace/101-feature-1
├── docker-compose.yml          # db + backend + frontend(nginx) 一键启动
├── .env.example
├── scripts/verify_api.py       # 原 50 项 HTTP 场景核验（纯标准库）
├── scripts/verify_guardrail.py # 护栏专项 48 项 HTTP 核验（纯标准库）
├── backend/
│   ├── Dockerfile  requirements.txt
│   ├── app/
│   │   ├── main.py  config.py  db.py  models.py  security.py
│   │   ├── serializers.py  seed.py
│   │   ├── routers/            # auth/permits/field/crew/review/simulator/board/guardrail
│   │   └── services/           # geometry(区间并集纯函数) / zones(引用对账) /
│   │                           # receipts(幂等+判旧) / planning / workflow /
│   │                           # guardrail(覆盖并集+扫码状态机+借用/互锁+40/28时序)
│   └── tests/                  # pytest 15 项（含 test_guardrail.py 8 项）
└── frontend/
    ├── Dockerfile  nginx.conf  vite.config.js
    ├── scripts/ui-ssr-smoke.mjs + ssr-entry.js
    └── src/
        ├── App.vue AppLayout.vue router.js store.js api.js toast.js
        ├── components/RoadDiagram.vue ChecklistPanel.vue CrewPanel.vue OpeningPanel.vue
        └── views/              # Login/Dashboard/Permits/PermitDetail/Field/Crew/
                                # GuardrailBoard(新增)/Review/Simulator
```
