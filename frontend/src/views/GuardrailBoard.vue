<template>
  <div v-if="o">
    <div class="alert blue">
      <b>安全边界（虚构 20m = 4 × 5m）：</b>
      拆旧与装新之间，每一时刻每一段都必须由
      <b>已验收旧护栏 / 已验收新护栏 / 已落实临防模块</b> 的<b>覆盖区间并集</b>连续覆盖；
      仅扫码上报位置、安装计划等<b>未确认回执不算覆盖</b>。连续性按区间并集核验，
      旧件与临防、临防与新件的重叠只计一次，不把两块重叠长度重复相加。
    </div>

    <!-- KPI -->
    <div class="grid cols-4" style="margin-bottom:16px">
      <div class="kpi">
        <div class="v" :style="{color: cov.continuous ? 'var(--green)' : 'var(--red)'}">
          {{ cov.covered_union_length_m }}<span class="small muted">/{{ cov.boundary_length_m }}m</span>
        </div>
        <div class="k">并集覆盖长度（重叠不重复计）</div>
      </div>
      <div class="kpi">
        <div class="v" :style="{color: cov.gap_length_m ? 'var(--red)' : 'var(--green)'}">
          {{ cov.gap_length_m }}m
        </div>
        <div class="k">未覆盖缺口长度 {{ cov.gaps.length ? JSON.stringify(cov.gaps) : '（无缺口）' }}</div>
      </div>
      <div class="kpi">
        <div class="v" :style="{color: cov.open_count > cov.max_open_allowed ? 'var(--red)' : 'var(--primary)'}">
          {{ cov.open_count }}<span class="small muted">/{{ cov.max_open_allowed }} 段</span>
        </div>
        <div class="k">当前拆开 {{ cov.open_length_m }}m · 本工法上限 {{ cov.max_open_allowed * 5 }}m</div>
      </div>
      <div class="kpi">
        <div class="v" style="color:var(--purple)">{{ cov.effective_temp_count }}</div>
        <div class="k">已落实临防模块 · 待闭合 {{ o.readiness.blockers.length }} 项</div>
      </div>
    </div>

    <!-- 场景一键构造 -->
    <div class="card">
      <div class="card-title">
        <div>
          <h3>🧪 四个验证场景 · 一键构造</h3>
          <div class="sub">也可在下方分段工作台逐扫码操作；所有门禁均为后端强制。</div>
        </div>
        <div class="row">
          <button class="btn sm" @click="reset('cycle')">重置·循环法</button>
          <button class="btn sm" @click="reset('full_cover')">重置·整段覆盖</button>
        </div>
      </div>
      <div class="scene-grid">
        <button class="scene" @click="scenarioLate">
          <b>③ 临防回执迟到</b><span>只扫码上报第1段位置、回执在途；此时拆旧会被拦截，再手动让回执到达。</span>
        </button>
        <button class="scene bad" @click="scenarioFailed">
          <b>① 第2块新件不合格</b><span>第2块旧件已拆、连接验收判不合格：核对连续覆盖、模块锁段、不能撤防/拆第3段。</span>
        </button>
        <button class="scene warn" @click="scenarioMissing(false)">
          <b>④ 撤场漏一段（护栏）</b><span>整段覆盖做到四段新件合格，只撤 1–3 段临防，漏第4段。</span>
        </button>
        <button class="scene ok" @click="runAll('cycle')">
          <b>▶ 循环法走完全程（逻辑40分钟）</b><span>单模块 LM-01 循环四次，逐段装防-更换-验收-撤防。</span>
        </button>
        <button class="scene ok" @click="runAll('full_cover')">
          <b>▶ 整段覆盖走完全程（逻辑28分钟）</b><span>LM-01..04 铺满，双班组并行换装，再逐段撤净。</span>
        </button>
        <button v-if="role==='dispatcher'" class="scene warn" @click="scenarioMissing(true)">
          <b>④+通车 一键阻断主任务 G</b><span>全局重置→批准/确认/签到/清场/撤场 YG-2026-005→漏撤第4段，并拉取通车核查。</span>
        </button>
      </div>
      <div v-if="sceneMsg" class="alert" :class="sceneMsg.ok ? 'green' : 'red'" style="margin-bottom:0">
        {{ sceneMsg.text }}
      </div>
    </div>

    <!-- 覆盖 + 分段工作台 -->
    <div class="card">
      <div class="card-title">
        <div>
          <h3>🛡 {{ o.code }} · 20m 临崖边界分段扫码工作台</h3>
          <div class="sub">{{ o.title }} · {{ o.boundary_start_label }}–{{ o.boundary_end_label }}</div>
        </div>
        <div class="row">
          <span class="tag" :class="o.method==='cycle' ? 'blue' : 'purple'">{{ o.method_label }}</span>
          <div class="seg-switch">
            <button class="btn sm" :class="{primary:o.method==='cycle'}" @click="setMethod('cycle')">循环法(1模块/拆5m)</button>
            <button class="btn sm" :class="{primary:o.method==='full_cover'}" @click="setMethod('full_cover')">整段覆盖(4模块/拆10m)</button>
          </div>
        </div>
      </div>

      <!-- 并集条 -->
      <div class="union-bar">
        <div v-for="(c,i) in cov.covered_segments" :key="i" class="union-seg"
             :class="c ? 'covered' : 'gap'">
          {{ i+1 }}# {{ c ? '并集已覆盖' : '缺口' }}
        </div>
      </div>

      <!-- 可继续施工范围 -->
      <div class="alert blue small scope-box">
        <b>可继续施工范围：</b>{{ o.construction_scope?.continuable_text }}
        <span class="pill-list" style="margin-left:6px">
          <span v-for="b in (o.construction_scope?.blocked_open_segments||[])" :key="b.seg_index"
                class="tag amber sm-tag">第{{ b.seg_index }}段暂不可拆：{{ b.reason }}</span>
        </span>
      </div>

      <div class="seg-grid">
        <div v-for="p in o.pieces" :key="p.id" class="seg-card" :class="segCardClass(p)">
          <div class="seg-head">
            <b>第 {{ p.seg_index }} 段 / 第{{ p.seg_index }}块</b>
            <span class="muted small">{{ p.start_label }}–{{ p.end_label }}</span>
          </div>

          <div class="src-row">
            <span class="src-tag" :class="p.old_state==='accepted' ? 'on old' : 'off'">旧护栏</span>
            <span class="small">{{ p.old_state==='accepted' ? '已验收·覆盖' : '已拆除·缺口' }}</span>
          </div>
          <div class="src-row">
            <span class="src-tag" :class="newTagClass(p.new_state)">新护栏</span>
            <span class="small">{{ p.new_state_label }}</span>
          </div>
          <div class="src-row">
            <span class="src-tag" :class="tempTagClass(p.active_placement?.status)">临防</span>
            <span class="small">
              <template v-if="p.active_placement">
                {{ p.active_placement.module_code }} · {{ p.active_placement.status_label }}
              </template>
              <template v-else>无在段模块</template>
            </span>
          </div>

          <!-- 操作区 -->
          <div class="actions">
            <!-- 选择模块并布放 -->
            <template v-if="!p.active_placement">
              <select class="input sm-input"
                      :value="codeFor(p.seg_index)"
                      @change="modPick[p.seg_index] = $event.target.value">
                <option v-for="m in g.modules" :key="m.id" :value="m.code" :disabled="!usable(m)">
                  {{ m.code }}（{{ m.status_label }}）
                </option>
              </select>
              <button class="btn sm primary" @click="installTemp(p.seg_index, false)">扫码装临防·即时回执</button>
              <button class="btn sm amber" @click="installTemp(p.seg_index, true)">上报位置但回执迟到</button>
            </template>

            <!-- 回执在途 / 被拒 -->
            <template v-else-if="['reported','receipt_rejected'].includes(p.active_placement.status)">
              <div class="alert amber small" style="margin:0 0 6px">
                临防位置已扫码，但安装回执尚未确认落实——此刻<b>不算覆盖</b>，拆旧会被拦截。
              </div>
              <button class="btn sm success" @click="receipt(p.active_placement.id,'confirmed')">模拟回执到达·确认落实</button>
              <button class="btn sm danger" @click="receipt(p.active_placement.id,'rejected')">回执被拒</button>
            </template>

            <template v-else-if="p.active_placement.status==='effective'">
              <!-- 旧件还在：可拆旧 -->
              <button v-if="p.old_state==='accepted'" class="btn sm danger" @click="removeOld(p.seg_index)">
                扫码拆除第{{ p.seg_index }}块旧件
              </button>

              <!-- 拆旧后的更换/验收链 -->
              <template v-if="p.old_state==='removed'">
                <button v-if="!p.permanent_received" class="btn sm" @click="receivePerm(p.seg_index)">
                  扫码·永久件接收
                </button>
                <button v-if="p.permanent_received && p.new_state==='received'"
                        class="btn sm primary" @click="installNew(p.seg_index)">
                  完成6分钟更换·新件就位
                </button>
                <template v-if="p.new_state==='installed'">
                  <button class="btn sm success" @click="accept(p.seg_index,'qualified')">连接验收·合格</button>
                  <button class="btn sm danger" @click="accept(p.seg_index,'unqualified')">验收·不合格</button>
                </template>
                <button v-if="p.new_state==='failed'" class="btn sm amber" @click="rework(p.seg_index)">
                  返工重装（旧件仍不恢复）
                </button>
                <span v-if="p.new_state==='failed'" class="tag red">缺口仍在·临防不得撤</span>
              </template>

              <!-- 新件合格：可撤临防 -->
              <button v-if="p.new_state==='accepted'" class="btn sm"
                      @click="removePlacement(p.active_placement.id)">
                新件已验收·扫码撤除临防
              </button>
            </template>
          </div>

          <div v-if="p.permanent_receipt_no" class="small muted" style="margin-top:6px">
            永久件接收单号 <code>{{ p.permanent_receipt_no }}</code>
          </div>
        </div>
      </div>
    </div>

    <!-- 工法对比 -->
    <div class="card">
      <div class="card-title">
        <div>
          <h3>⏱ 两种工法对比：模块占用 · 允许同时拆开范围 · 作业时刻</h3>
          <div class="sub">统一时间刻度（0–40 分钟）；安装 2 / 更换 6 / 撤除 2。</div>
        </div>
      </div>

      <div class="grid cols-2">
        <div v-for="sc in schemes" :key="sc.key" class="scheme" :class="sc.key">
          <h4>{{ sc.key==='cycle' ? '🅰 循环挪用（40 分钟）' : '🅱 整段覆盖·双班组（28 分钟）' }}</h4>
          <p class="small muted">{{ sc.note }}</p>
          <table class="cmp">
            <tbody>
              <tr><td>峰值模块占用</td><td><b>{{ sc.modules_peak }} 个 5m 模块</b></td></tr>
              <tr><td>模块占用量</td><td><b>{{ sc.module_occupancy_min }} 模块·分钟</b></td></tr>
              <tr><td>总耗时</td><td><b :style="{color:'var(--primary)'}">{{ sc.total_min }} 分钟</b></td></tr>
              <tr><td>允许同时拆开</td><td><b class="red">{{ sc.max_open_segments }} 段 / {{ sc.max_open_m }}m</b></td></tr>
              <tr><td>并行换装班组</td><td><b>{{ sc.parallel_crews }} 个 · {{ sc.can_parallel_replace ? '可并行' : '只能逐块串行' }}</b></td></tr>
            </tbody>
          </table>

          <!-- 时刻甘特 -->
          <div class="gantt">
            <div class="axis">
              <span v-for="t in ticks" :key="t" :style="{left:(t/40*100)+'%'}">{{ t }}′</span>
            </div>
            <div v-for="i in 4" :key="'r'+i" class="grow">
              <span class="glabel">第{{ i }}段</span>
              <div class="track">
                <div v-for="(s,idx) in sc.steps.filter(x=>x.seg===i)" :key="idx"
                     class="bar" :class="phaseClass(s.phase)"
                     :style="{left:(s.t0/40*100)+'%', width:(s.dur/40*100)+'%'}"
                     :title="`${s.label} ${s.t0}-${s.t1}分钟 · ${s.crew}`"></div>
              </div>
            </div>
            <div v-for="mb in sc.module_bars" :key="mb.module" class="grow occupancy">
              <span class="glabel">{{ mb.module }}</span>
              <div class="track">
                <div class="bar mod"
                     :style="{left:(mb.t0/40*100)+'%', width:((mb.t1-mb.t0)/40*100)+'%'}"
                     :title="`${mb.module} 占用 ${mb.t0}-${mb.t1}分钟`"></div>
              </div>
            </div>
          </div>
          <div class="legend">
            <span><i class="b install_temp"></i>装临防2′</span>
            <span><i class="b replace"></i>更换6′</span>
            <span><i class="b remove_temp"></i>撤临防2′</span>
            <span><i class="b mod"></i>模块占用区间</span>
          </div>
        </div>
      </div>
    </div>

    <!-- 库存位置 + 跨班组互锁 -->
    <div class="grid cols-2">
      <div class="card">
        <div class="card-title"><h3>📦 临防模块库存与物料位置</h3></div>
        <table class="tbl">
          <thead><tr><th>编号</th><th>状态</th><th>物料所在位置</th><th>操作</th></tr></thead>
          <tbody>
            <tr v-for="m in g.modules" :key="m.id">
              <td><b>{{ m.code }}</b><div class="small muted">{{ m.length_m }}m</div></td>
              <td><span class="tag" :class="moduleTag(m.status)">{{ m.status_label }}</span>
                <div v-if="m.granted_claim" class="small" style="color:var(--red)">
                  {{ m.granted_claim.team_name }} 锁定中
                </div>
              </td>
              <td class="small">
                {{ m.location }}
                <div v-if="m.active_loan?.purpose" class="muted">{{ m.active_loan.purpose }}</div>
              </td>
              <td class="row">
                <button v-if="m.status==='held' && m.active_loan?.order_id===o.id"
                        class="btn sm" @click="returnSite(m.id)">撤场退仓</button>
                <button v-if="m.status==='return_pending'" class="btn sm success"
                        @click="warehouseReceive(m.id)">仓管收验</button>
                <span v-if="m.status==='available'" class="small green-text">可借用</span>
              </td>
            </tr>
          </tbody>
        </table>
        <div class="alert blue small" style="margin-bottom:0">
          模块撤边界后进入“待收验”，须<b>仓管收验</b>才恢复可借；被其他占道作业
          <code>ZY-2026-014</code> 引用的 LM-07 不可抢走。
        </div>
      </div>

      <div class="card">
        <div class="card-title"><h3>🔒 跨班组挪用互锁核验</h3></div>
        <div class="field">
          <label>申请挪用的模块</label>
          <select class="input" v-model="claimCode">
            <option v-for="m in g.modules" :key="m.id" :value="m.code">
              {{ m.code }} — {{ m.location }}
            </option>
          </select>
        </div>
        <div class="row" style="margin-bottom:10px">
          <button class="btn primary" @click="claimAs(1,'王强·一班')">一班申请挪到第3段</button>
          <button class="btn amber" @click="claimAs(2,'陈丽·三班')">三班申请挪到第4段</button>
        </div>
        <div v-if="interlock" class="alert" :class="interlock.ok ? 'green' : 'red'">
          {{ interlock.text }}
        </div>
        <div class="small muted" style="margin:6px 0">
          当前登录：{{ roleLabel }}。用调度员登录可代两个班组（按 team_id）发起；
          用 crew / crew3 登录则固定为本班组。
        </div>
        <table class="tbl" v-if="g.granted_claims.length">
          <thead><tr><th>模块</th><th>持有班组</th><th>目标段</th><th></th></tr></thead>
          <tbody>
            <tr v-for="c in g.granted_claims" :key="c.id">
              <td><b>{{ c.module_code }}</b></td>
              <td>{{ c.team_name || ('班组#'+c.team_id) }}</td>
              <td>第{{ c.seg_index }}段</td>
              <td><button class="btn sm" @click="releaseClaim(c.id)">释放</button></td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 通车阻断 + 扫码流 -->
    <div class="grid cols-2">
      <div class="card">
        <div class="card-title">
          <h3>🚦 主任务通车许可阻断</h3>
          <div class="row">
            <button class="btn sm" @click="checkPrecheck">拉取通车核查 precheck</button>
            <router-link v-if="o.permit" class="btn sm" to="/review">去复核通车页</router-link>
          </div>
        </div>
        <div v-if="o.permit" class="small" style="margin-bottom:8px">
          挂接主任务：<router-link :to="`/permits/${o.permit.id}`"><b>{{ o.permit.code }}</b></router-link>
          <span class="tag" style="margin-left:6px">{{ o.permit.status_label }}</span>
        </div>
        <div v-if="!o.readiness.blockers.length" class="alert green">
          ✅ 四段永久件均验收合格、临防全部逐段确认撤回，护栏边界闭合，不阻断通车。
        </div>
        <div v-else class="alert red">
          <b>{{ o.readiness.message }}</b>
          <ul>
            <li v-for="(b,i) in o.readiness.blockers" :key="i">{{ b.message }}</li>
          </ul>
        </div>
        <div v-if="precheck" class="alert" :class="precheck.can_open ? 'green' : 'red'" style="margin-bottom:0">
          <b>复核 precheck：can_open={{ precheck.can_open }}</b>
          <div>{{ precheck.required_action }}</div>
        </div>
      </div>

      <div class="card">
        <div class="card-title"><h3>📱 扫码记录流（四类扫码 + 仓管/互锁）</h3></div>
        <div class="scan-list">
          <div v-for="s in g.scans.slice(0, 18)" :key="s.id" class="scan-item">
            <span class="tag blue sm-tag">{{ kindLabel(s.kind) }}</span>
            <span class="small">
              <b v-if="s.seg_index">第{{ s.seg_index }}段 </b>
              <b v-if="s.module_code">{{ s.module_code }} </b>
              <span :class="resultClass(s.result)">{{ resultLabel(s.result) }}</span>
              <span v-if="s.disposition==='duplicate'" class="tag amber sm-tag">duplicate</span>
            </span>
            <div class="small muted">{{ s.note }}</div>
            <div class="small muted">{{ s.actor_name || '系统' }} · {{ s.created_at }}</div>
          </div>
          <div v-if="!g.scans.length" class="muted small">暂无扫码记录。</div>
        </div>
      </div>
    </div>
  </div>

  <div v-else class="card">护栏工单数据加载中…（若持续为空，请确认后端 /api/board 已包含 guardrail）</div>
</template>

<script setup>
import { computed, reactive, ref } from 'vue'
import api, { errText } from '../api.js'
import { boardStore, refreshBoard, session } from '../store.js'
import { toast } from '../toast.js'

const b = computed(() => boardStore.board)
const g = computed(() => b.value?.guardrail || null)
const o = computed(() => g.value?.orders?.[0] || null)
const cov = computed(() => o.value?.coverage || { covered_segments: [], gaps: [], blockers: 0 })
const schemes = computed(() => {
  const sc = g.value?.scheme_compare
  return sc ? [sc.cycle, sc.full_cover] : []
})
const ticks = [0, 10, 20, 30, 40]
const role = computed(() => session.user?.role || '')
const roleLabel = computed(() => session.user?.role_label || role.value)

const modPick = reactive({})
const claimCode = ref('LM-02')
const interlock = ref(null)
const sceneMsg = ref(null)
const precheck = ref(null)

function codeFor(seg) {
  if (modPick[seg]) return modPick[seg]
  return o.value.method === 'full_cover' ? `LM-0${seg}` : 'LM-01'
}
function usable(m) {
  if (!o.value) return false
  if (m.status === 'available') return true
  return m.status === 'held' && m.active_loan && m.active_loan.order_id === o.value.id
}

async function act(factory, okMsg) {
  try {
    const d = await factory()
    if (d && d.duplicate) toast('同一扫码号重复提交，已按幂等忽略（duplicate）', 'amber')
    else if (okMsg) toast(okMsg, 'success')
    await refreshBoard(false)
    return d
  } catch (e) {
    toast(errText(e), 'error', 7000)
    await refreshBoard(false)
    return null
  }
}

const url = (path) => `/api/guardrail${path}`

function setMethod(method) {
  return act(() => api.post(url(`/orders/${o.value.id}/method`), { method }).then((r) => r.data),
    method === 'cycle' ? '已切换循环法：最多同时拆开 1 段（5m）' : '已切换整段覆盖：最多同时拆开 2 段（10m）')
}
function reset(method) {
  precheck.value = null
  interlock.value = null
  return act(() => api.post(url(`/orders/${o.value.id}/reset`), { method }).then((r) => r.data),
    '护栏工单已重置为四段旧件已验收基线')
}
function installTemp(seg, late) {
  const module_code = codeFor(seg)
  return act(
    () => api.post(url(`/orders/${o.value.id}/temp/report`),
      { seg_index: seg, module_code, confirm: !late }).then((r) => r.data),
    late ? `${module_code} 位置已扫码上报，安装回执在途——现在拆旧会被拦截` : `${module_code} 已落实覆盖第${seg}段`)
}
function receipt(pid, result) {
  return act(() => api.post(url(`/placements/${pid}/receipt`), { result }).then((r) => r.data),
    result === 'confirmed' ? '迟到回执到达：临防已落实并计入并集覆盖' : '回执被拒：临防未落实、不覆盖')
}
function removeOld(seg) {
  return act(() => api.post(url(`/orders/${o.value.id}/pieces/${seg}/remove-old`), {}).then((r) => r.data),
    `第${seg}块旧件已扫码拆除，临防保持连续覆盖`)
}
function receivePerm(seg) {
  return act(() => api.post(url(`/orders/${o.value.id}/pieces/${seg}/receive-permanent`), {}).then((r) => r.data),
    `第${seg}块永久件接收已扫码`)
}
function installNew(seg) {
  return act(() => api.post(url(`/orders/${o.value.id}/pieces/${seg}/install-new`), {}).then((r) => r.data),
    '6 分钟更换作业完成，新件就位待验收')
}
function accept(seg, result) {
  return act(() => api.post(url(`/orders/${o.value.id}/pieces/${seg}/accept`), { result }).then((r) => r.data),
    result === 'qualified' ? `第${seg}块连接验收合格，永久件计入覆盖` : `第${seg}块验收不合格：缺口仍在，临防不得撤`)
}
function rework(seg) {
  return act(() => api.post(url(`/orders/${o.value.id}/pieces/${seg}/rework`), {}).then((r) => r.data),
    '已返工重装；旧件仍为拆除状态，缺口未被掩盖')
}
function removePlacement(pid) {
  return act(() => api.post(url(`/placements/${pid}/remove`), {}).then((r) => r.data),
    '对应新件已验收，临防扫码撤除，边界仍连续')
}
function returnSite(mid) {
  return act(() => api.post(url(`/modules/${mid}/return-site`), {}).then((r) => r.data),
    '模块已撤出现场，进入待仓管收验')
}
function warehouseReceive(mid) {
  return act(() => api.post(url(`/modules/${mid}/warehouse-receive`), {}).then((r) => r.data),
    '仓管收验完成，模块恢复在库可借')
}
function releaseClaim(cid) {
  return act(() => api.post(url(`/claims/${cid}/release`), {}).then((r) => r.data), '互锁锁定已释放')
}

async function claimAs(teamId, label) {
  interlock.value = null
  const m = g.value.modules.find((x) => x.code === claimCode.value)
  try {
    const { data } = await api.post(url(`/modules/${m.id}/claim`),
      { order_id: o.value.id, seg_index: teamId === 1 ? 3 : 4, team_id: teamId })
    interlock.value = { ok: true, text: `✅ ${label} 申请挪用 ${m.code} 成功，获得互锁锁定 #${data.claim_id}` }
  } catch (e) {
    interlock.value = { ok: false, text: `⛔ ${label} 申请 ${m.code} 被拦截：${errText(e)}` }
  } finally {
    await refreshBoard(false)
  }
}

async function checkPrecheck() {
  if (!o.value?.permit) return
  try {
    const { data } = await api.get(`/api/review/permits/${o.value.permit.id}/precheck`)
    const gg = (data.group || []).find((x) => x.code === o.value.permit.code)
    precheck.value = gg || data
    toast(`precheck can_open=${data.can_open}`, data.can_open ? 'success' : 'error')
  } catch (e) {
    toast(errText(e), 'error', 7000)
  }
}

// ---- 场景编排（静默顺序调用） ----
async function post(path, body = {}) {
  const { data } = await api.post(path, body)
  return data
}
async function freshOrder() {
  const { data } = await api.get('/api/guardrail')
  return data.orders.find((x) => x.id === data.active_order_id)
}
function placementIdOf(ord, seg) {
  return ord.pieces.find((p) => p.seg_index === seg).active_placement?.id
}
async function buildQualified(seg, code, removeTemp = true) {
  const oid = o.value.id
  await post(url(`/orders/${oid}/temp/report`), { seg_index: seg, module_code: code, confirm: true })
  await post(url(`/orders/${oid}/pieces/${seg}/remove-old`), {})
  await post(url(`/orders/${oid}/pieces/${seg}/receive-permanent`), {})
  await post(url(`/orders/${oid}/pieces/${seg}/install-new`), {})
  await post(url(`/orders/${oid}/pieces/${seg}/accept`), { result: 'qualified' })
  if (removeTemp) {
    const ord = await freshOrder()
    const pid = placementIdOf(ord, seg)
    if (pid) await post(url(`/placements/${pid}/remove`), {})
  }
}

async function scenarioLate() {
  sceneMsg.value = null
  try {
    await post(url(`/orders/${o.value.id}/reset`), { method: 'cycle' })
    await post(url(`/orders/${o.value.id}/temp/report`),
      { seg_index: 1, module_code: 'LM-01', confirm: false })
    await refreshBoard(false)
    sceneMsg.value = { ok: true, text: '已构造：LM-01 第1段位置已扫码、安装回执在途。可点“模拟回执到达”，或先拆旧观察拦截。' }
  } catch (e) {
    sceneMsg.value = { ok: false, text: errText(e) }
  }
}

async function scenarioFailed() {
  sceneMsg.value = null
  try {
    await post(url(`/orders/${o.value.id}/reset`), { method: 'cycle' })
    await buildQualified(1, 'LM-01', true)
    const oid = o.value.id
    await post(url(`/orders/${oid}/temp/report`), { seg_index: 2, module_code: 'LM-01', confirm: true })
    await post(url(`/orders/${oid}/pieces/2/remove-old`), {})
    await post(url(`/orders/${oid}/pieces/2/receive-permanent`), {})
    await post(url(`/orders/${oid}/pieces/2/install-new`), {})
    await post(url(`/orders/${oid}/pieces/2/accept`), { result: 'unqualified', note: '场景：扭矩不合格' })
    await refreshBoard(false)
    sceneMsg.value = { ok: false, text: '已构造：第2块旧件已拆、新件不合格。请看 KPI 仍连续20m、模块锁定第2段，尝试撤防/装第3段均被后端拒绝。' }
  } catch (e) {
    sceneMsg.value = { ok: false, text: errText(e) }
  }
}

async function scenarioMissing(withPermit) {
  sceneMsg.value = null
  try {
    if (withPermit) {
      await api.post('/api/admin/reset-demo')
      await new Promise((r) => setTimeout(r, 600))
      await refreshBoard(false)
      const bd = boardStore.board
      const G = bd.permits.find((p) => p.code === 'YG-2026-005')
      await api.post(`/api/permits/${G.id}/approve`, { strategy: 'precise' })
      const b2 = (await api.get('/api/board')).data
      const g2 = b2.permits.find((p) => p.code === 'YG-2026-005')
      for (const it of g2.items) {
        await api.post(`/api/items/${it.id}/confirm`, { note: '一键场景确认' })
      }
      await api.post(`/api/crew/permits/${G.id}/check-in`, {})
      const b3 = (await api.get('/api/board')).data
      const g3 = b3.permits.find((p) => p.code === 'YG-2026-005')
      await api.post(`/api/crew/sessions/${g3.session.id}/check-out-all`, {})
      for (const e of g3.session.equipment) {
        await api.post(`/api/crew/equipment/${e.id}/remove`, { removed: true })
      }
      await api.post(`/api/crew/permits/${G.id}/withdraw`, {})
    }

    const gr = (await api.get('/api/guardrail')).data
    const oid = gr.active_order_id
    await post(url(`/orders/${oid}/reset`), { method: 'full_cover' })
    // 四段全部验收合格；只撤 1..3，故意漏第 4
    for (let seg = 1; seg <= 4; seg++) {
      await buildQualifiedOn(oid, seg, `LM-0${seg}`, seg <= 3)
    }
    await refreshBoard(false)
    if (withPermit) await checkPrecheck()
    sceneMsg.value = { ok: false, text: '已构造“撤场漏第4段”：通车核查 can_open=false，阻断原因指向第4段临防未撤。在下方通车卡片可看到 precheck。' }
  } catch (e) {
    sceneMsg.value = { ok: false, text: errText(e) }
  }
}

// scenarioMissing 内 oid 可能来自重置后的稳定 id（原地重置保持不变），这里显式传 oid
async function buildQualifiedOn(oid, seg, code, removeTemp) {
  await post(url(`/orders/${oid}/temp/report`), { seg_index: seg, module_code: code, confirm: true })
  await post(url(`/orders/${oid}/pieces/${seg}/remove-old`), {})
  await post(url(`/orders/${oid}/pieces/${seg}/receive-permanent`), {})
  await post(url(`/orders/${oid}/pieces/${seg}/install-new`), {})
  await post(url(`/orders/${oid}/pieces/${seg}/accept`), { result: 'qualified' })
  if (removeTemp) {
    const gr = (await api.get('/api/guardrail')).data
    const ord = gr.orders.find((x) => x.id === oid)
    const pid = ord.pieces.find((p) => p.seg_index === seg).active_placement?.id
    if (pid) await post(url(`/placements/${pid}/remove`), {})
  }
}

async function runAll(method) {
  sceneMsg.value = null
  try {
    await post(url(`/orders/${o.value.id}/reset`), { method })
    if (method === 'cycle') {
      for (let seg = 1; seg <= 4; seg++) await buildQualified(seg, 'LM-01', true)
    } else {
      for (let seg = 1; seg <= 4; seg++) await buildQualified(seg, `LM-0${seg}`, true)
    }
    await refreshBoard(false)
    sceneMsg.value = { ok: true, text: method === 'cycle'
      ? '循环法全程完成（逻辑 4×10=40 分钟）：仅占用 LM-01 一个模块，始终最多拆开 1 段。'
      : '整段覆盖全程完成（逻辑 8+12+8=28 分钟）：峰值占用 4 个模块，双班组最多同时拆开 2 段。' }
  } catch (e) {
    sceneMsg.value = { ok: false, text: errText(e) }
  }
}

// ---- 展示辅助 ----
function segCardClass(p) {
  if (p.new_state === 'failed') return 'bad'
  if (p.new_state === 'accepted') return 'done'
  if (p.old_state === 'removed') return 'open'
  return ''
}
function newTagClass(s) {
  return { accepted: 'on ok', failed: 'on bad', installed: 'on warn', received: 'on warn', none: 'off' }[s] || 'off'
}
function tempTagClass(s) {
  if (s === 'effective') return 'on temp'
  if (s === 'reported' || s === 'receipt_rejected') return 'on warn'
  return 'off'
}
function moduleTag(s) {
  return { available: 'green', held: 'blue', return_pending: 'amber' }[s] || ''
}
function phaseClass(p) {
  return { install_temp: 'install_temp', replace: 'replace', remove_temp: 'remove_temp' }[p] || ''
}
const KIND = {
  old_removal: '旧件拆除', connection_acceptance: '连接验收', temp_position: '临防位置/回执',
  permanent_receipt: '永久件接收', temp_remove: '临防撤除', warehouse_receive: '仓管收验',
  module_claim: '挪用互锁', rework: '不合格返工',
}
function kindLabel(k) { return KIND[k] || k }
function resultLabel(r) {
  return { qualified: '合格', unqualified: '不合格', confirmed: '确认', rejected: '拒绝',
    reported: '已上报', granted: '批准锁定', recorded: '记录' }[r] || r
}
function resultClass(r) {
  if (r === 'qualified' || r === 'confirmed') return 'green-text'
  if (r === 'unqualified' || r === 'rejected') return 'red-text'
  return 'muted'
}
</script>

<style scoped>
.scene-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; }
@media (max-width: 1100px) { .scene-grid { grid-template-columns: repeat(2,1fr); } }
.scene {
  text-align: left; border: 1px solid var(--line); background: #f8fafc; border-radius: 10px;
  padding: 10px 12px; cursor: pointer; display: flex; flex-direction: column; gap: 4px;
}
.scene:hover { border-color: var(--primary); background: #eff6ff; }
.scene b { font-size: 13px; }
.scene span { font-size: 12px; color: var(--muted); }
.scene.bad { border-color: #fecaca; } .scene.bad:hover { background: #fef2f2; border-color: var(--red); }
.scene.warn { border-color: #fde68a; } .scene.warn:hover { background: #fffbeb; border-color: #d97706; }
.scene.ok { border-color: #bbf7d0; } .scene.ok:hover { background: #f0fdf4; border-color: var(--green); }

.union-bar { display: grid; grid-template-columns: repeat(4,1fr); gap: 6px; margin: 6px 0 14px; }
.union-seg { border-radius: 8px; padding: 8px; text-align: center; font-size: 12.5px; font-weight: 700; }
.union-seg.covered { background: var(--green-weak); color: var(--green); border: 1px solid #bbf7d0; }
.union-seg.gap { background: var(--red-weak); color: var(--red); border: 1px solid #fecaca; }

.seg-grid { display: grid; grid-template-columns: repeat(4,1fr); gap: 12px; }
@media (max-width: 1200px) { .seg-grid { grid-template-columns: repeat(2,1fr); } }
.seg-card { border: 1px solid var(--line); border-radius: 12px; padding: 12px; background: #fff; display: flex; flex-direction: column; gap: 8px; }
.seg-card.open { border-color: #93c5fd; box-shadow: 0 0 0 2px #dbeafe inset; }
.seg-card.bad { border-color: #fca5a5; background: #fef2f2; }
.seg-card.done { border-color: #86efac; background: #f0fdf4; }
.seg-head { display: flex; justify-content: space-between; align-items: baseline; gap: 6px; }
.src-row { display: flex; align-items: center; gap: 8px; }
.src-tag { font-size: 11.5px; font-weight: 700; border-radius: 6px; padding: 2px 8px; background: #e2e8f0; color: #64748b; min-width: 52px; text-align: center; }
.src-tag.on.old { background: #dbeafe; color: #1d4ed8; }
.src-tag.on.ok { background: #dcfce7; color: #15803d; }
.src-tag.on.bad { background: #fee2e2; color: #b91c1c; }
.src-tag.on.warn { background: #fef3c7; color: #b45309; }
.src-tag.on.temp { background: #f3e8ff; color: #7e22ce; }
.src-tag.off { background: #f1f5f9; color: #94a3b8; }
.actions { display: flex; flex-direction: column; gap: 6px; margin-top: auto; }
.sm-input { padding: 5px 8px; font-size: 12.5px; }

.scheme { border: 1px solid var(--line); border-radius: 12px; padding: 14px; }
.scheme.cycle { border-top: 3px solid var(--primary); }
.scheme.full_cover { border-top: 3px solid var(--purple); }
.cmp { width: 100%; font-size: 12.5px; margin: 8px 0; }
.cmp td { padding: 3px 4px; border-bottom: 1px dashed #eef2f7; }
.cmp td:first-child { color: var(--muted); width: 46%; }
.red { color: var(--red); }
.green-text { color: var(--green); font-weight: 600; }
.red-text { color: var(--red); font-weight: 600; }

.gantt { margin-top: 10px; }
.axis { position: relative; height: 16px; margin-left: 52px; font-size: 10.5px; color: var(--muted); }
.axis span { position: absolute; transform: translateX(-50%); }
.grow { display: flex; align-items: center; gap: 6px; margin: 3px 0; }
.glabel { width: 46px; flex: none; font-size: 11px; color: var(--muted); text-align: right; }
.track { position: relative; flex: 1; height: 16px; background: #f1f5f9; border-radius: 4px; }
.bar { position: absolute; top: 1px; height: 14px; border-radius: 4px; min-width: 3px; }
.bar.install_temp { background: #7e22ce; }
.bar.replace { background: #2563eb; }
.bar.remove_temp { background: #0891b2; }
.bar.mod { background: repeating-linear-gradient(45deg,#f59e0b,#f59e0b 5px,#d97706 5px,#d97706 10px); height: 10px; top:3px; }
.grow.occupancy .track { height: 16px; }
.legend { display: flex; gap: 14px; flex-wrap: wrap; margin-top: 10px; font-size: 11.5px; color: var(--muted); }
.legend .b { display: inline-block; width: 12px; height: 10px; border-radius: 3px; margin-right: 4px; }
.legend .b.install_temp { background:#7e22ce; } .legend .b.replace{background:#2563eb;}
.legend .b.remove_temp{background:#0891b2;} .legend .b.mod{background:#d97706;}

.scan-list { max-height: 420px; overflow: auto; display: flex; flex-direction: column; gap: 8px; }
.scan-item { border: 1px solid var(--line); border-radius: 8px; padding: 7px 9px; background: #fbfdff; }
.sm-tag { padding: 1px 7px; font-size: 11px; margin-right: 4px; }
.seg-switch { display: inline-flex; gap: 6px; }
</style>
