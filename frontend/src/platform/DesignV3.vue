<script setup lang="ts">
import { computed, ref, watch, onBeforeUnmount, reactive } from 'vue'
import {
  v3,
  post,
  keyOf,
  price,
  expired,
  quoteDeadline,
  time,
  requestId,
  type Basis,
  type Selection,
  type Workspace,
  type Quote,
  type Comparison,
  type CompareInput,
  type Proposal,
  type Report,
} from './v3'
import { adviceInput, adviceIssue, priorities, readDraft, startDraft, storeDraft, matchesQuote } from './designDraft'
import { activeBases, planGroup, useExpiry, validPrice } from './pilot'
import ScenarioV3 from './ScenarioV3.vue'
import ReportBasis from './ReportBasis.vue'
import PlanAdvice from './PlanAdvice.vue'
import './designV8.css'

const props = defineProps<{
  workspace: Workspace
  actions: string[]
  canResearch: boolean
  reports?: Report[]
  selectionId?: string
  region?: string
}>()
const emit = defineEmits<{
  saved: [p: Proposal]
  open: [p: Proposal]
  reset: []
  refresh: []
  follow: []
  'view-selection': [id: string]
}>()
const restored = readDraft(props.workspace)
const d = reactive(restored ?? startDraft(props.workspace))
if (props.selectionId && props.selectionId !== d.selectionId)
  Object.assign(d, startDraft(props.workspace, '', undefined, props.selectionId))
const base = computed(() => props.workspace.proposals.find((p) => keyOf(p) === d.source))
const saved = computed(() =>
  props.workspace.proposals.find(
    (p) => p.quote.quote_id && p.quote.quote_id === d.quotes[d.chosen]?.quote_id,
  ),
)
const conflict = computed(() => {
  if (!restored || d.projectId !== props.workspace.project_id) return '原草稿无法恢复，请核对项目和原版本。'
  if (!d.source) return ''
  const p = base.value
  if (!p) return '无法读取原建议书，请核对经办人及授权。'
  if (
    p.handoff_id ||
    props.workspace.proposals.some((a) => p.proposal_id === a.proposal_id && a.version > p.version)
  )
    return '原建议书已交接或已有新版本，请返回跟进核对。'
  return ''
})
const canSell = computed(() => props.actions.includes('sales'))
const catalog = computed(() =>
  activeBases(props.workspace).sort((a, b) => a.guarantee_price - b.guarantee_price),
)
const groups = computed(() => [...new Map(catalog.value.map((b) => [planGroup(b), b])).values()])
const series = computed(() => catalog.value.filter((b) => planGroup(b) === d.group))
const regions = computed(() => [...new Set(series.value.flatMap((b) => b.product.regions))])
const periods = computed(() => [
  ...new Set(
    series.value.filter((b) => b.product.regions.includes(d.region)).flatMap((b) => b.product.sale_periods),
  ),
])
const offers = computed(() =>
  series.value.filter(
    (b) => b.product.regions.includes(d.region) && b.product.sale_periods.includes(d.period),
  ),
)
const selections = ref<Selection[]>([])
const pendingReport = ref(d.selectionId)
const fetching = ref(false)
const reportError = ref('')
const comparisonError = ref('')
const notice = ref('')
const error = ref('')
const busy = ref('')
const preview = ref<Comparison>()
const clock = useExpiry(() => [
  ...selections.value.map((s) => s.expires_at),
  ...Object.values(d.quotes).map(quoteDeadline),
])
const activeSelections = computed(() =>
  selections.value.filter(
    (s) =>
      Date.parse(s.expires_at) > clock.value &&
      s.basis_ids.some((id) => catalog.value.some((b) => b.basis_id === id)),
  ),
)
const selection = computed(() => activeSelections.value.find((s) => s.selection_id === d.selectionId))
const candidates = computed(() =>
  offers.value.filter((b) => !d.selectionId || selection.value?.basis_ids.includes(b.basis_id)),
)
const included = computed(() => candidates.value.filter((b) => d.compareIds.includes(b.basis_id)))
const targets = computed(() => included.value.filter((b) => b.product.tons_options.includes(d.tons)))
const chosen = computed(() => targets.value.find((b) => b.basis_id === d.chosen))
const options = computed(() =>
  [...new Set(included.value.flatMap((b) => b.product.tons_options))]
    .filter((n) => n <= d.planned_tons)
    .sort((a, b) => a - b),
)
const quote = computed(() => {
  const q = chosen.value && feeFor(chosen.value)
  if (!q || expired(q, clock.value)) return q
  // 重新打开草稿后，金额与状态须经服务端按原计费号重新核验。
  const match = preview.value?.rows.find(
    (r) => r.basis_id === q.basis_id && r.insured_tons === q.insured_tons,
  )
  return match && match.quote_id === q.quote_id && match.premium === q.premium && match.status === q.status
    ? q
    : undefined
})
const hasFee = computed(
  () => !!quote.value?.quote_id && quote.value.premium != null && !expired(quote.value, clock.value),
)
const priced = computed(() => hasFee.value && quote.value?.status === 'quoted')
const hasTrial = computed(() => hasFee.value && quote.value?.status === 'trial')
const goals = computed(() => adviceInput(d))
const businessSummary = computed(() => [
  d.areaMu !== '' && price(d.areaMu) + ' 亩',
  d.expectedYield !== '' && '预计产量 ' + price(d.expectedYield) + ' 吨',
  d.lockedTons !== '' && '已锁价 ' + price(d.lockedTons) + ' 吨',
  d.costPerTon !== '' && '成本 ' + price(d.costPerTon) + ' 元/吨',
].filter(Boolean).join(' · '))
const expiredFees = computed(() =>
  targets.value.filter((b) => {
    const q = feeFor(b)
    return q && expired(q, clock.value)
  }),
)
const validation = computed(() => {
  if (!canSell.value) return '当前员工没有询价授权。'
  if (d.selectionId && (!selection.value || !d.linked))
    return fetching.value ? '正在核对报告与目录…' : '原报告已失效或与目录不匹配。请取消引用，按目录继续。'
  if (pendingReport.value !== d.selectionId) return '请点击“带入报告”确认更换候选档位，或恢复原选择。'
  if (!series.value.length || !offers.value.length) return '原产品或地区已不可用，请核对可售目录。'
  if (!included.value.length) return '请选择至少一个可比较档位。'
  if (!Number.isInteger(d.planned_tons) || d.planned_tons < 1 || d.planned_tons > 1000000)
    return '预计售粮量须为 1 至 1,000,000 的整数吨。'
  if (!options.value.length) return '预计售粮量低于当前可保数量。'
  if (!options.value.includes(d.tons)) return '请重新选择保障量，不得超过预计售粮量。'
  if (d.chosen && !chosen.value) return '原选档已不可用，请重新选择保障档位。'
  if (!validPrice(d.scenario.average) || !validPrice(d.scenario.local)) return '请核对两项情景价格。'
  return ''
})
function recordId(b: Basis) {
  const q = feeFor(b)
  return q && !expired(q, clock.value) ? q.quote_id : null
}
function feeFor(b: Basis) {
  const q = d.quotes[b.basis_id]
  return q && matchesQuote(d, b, q) ? q : undefined
}
function feeLabel(b: Basis) {
  const row = preview.value?.rows.find((r) => r.basis_id === b.basis_id && r.insured_tons === d.tons)
  if (row?.status === 'quoted') return '保司报价 ' + price(row.premium) + ' 元'
  return b.premium_per_ton == null ? '待询价' : '目录 ' + price(b.premium_per_ton) + ' 元/吨'
}
const input = computed<CompareInput | undefined>(() => {
  if (validation.value || !goals.value) return
  const rows = included.value.flatMap((b) =>
    b.product.tons_options
      .filter((n) => n <= d.planned_tons)
      .map((n) => ({
        basis_id: b.basis_id,
        insured_tons: n,
        quote_id: n === d.tons ? recordId(b) : null,
      })),
  )
  if (!rows.length) return
  return {
    advice_request: goals.value,
    region: d.region,
    sale_period: d.period,
    planned_tons: d.planned_tons,
    settlement_price: d.scenario.average,
    local_price: d.scenario.local,
    selected_basis_id: d.chosen || null,
    selection_id: d.selectionId || null,
    rows,
  }
})
const canInquire = computed(() => !!input.value && !busy.value)
const ready = computed(
  () => !!preview.value && !!input.value && !!chosen.value && !validation.value && !busy.value,
)
let closed = false
let reportRequest = 0
onBeforeUnmount(() => {
  closed = true
})
watch(
  d,
  () => {
    if (!conflict.value && !saved.value && !closed) storeDraft(d)
  },
  { deep: true, immediate: true, flush: 'sync' },
)
watch(input, () => (preview.value = undefined), { flush: 'sync' })
function clearFees() {
  d.quotes = {}
  d.requests = {}
  error.value = ''
  notice.value = ''
}
function changeScope(level: 'group' | 'region' | 'period') {
  if (level === 'group') d.region = regions.value[0] ?? ''
  if (level !== 'period') d.period = periods.value[0] ?? ''
  d.compareIds = candidates.value.map((b) => b.basis_id)
  d.chosen = ''
  clearFees()
}
if (props.region && regions.value.includes(props.region) && props.region !== d.region && !base.value) {
  d.region = props.region
  changeScope('region')
}
function volumeChanged() {
  clearFees()
  if (!options.value.includes(d.tons) && options.value.length) {
    d.tons = Math.max(...options.value)
    notice.value = '保障量已调整为 ' + d.tons + ' 吨，请核对并重新询价。'
  }
  if (!chosen.value) d.chosen = ''
}
function changeIncluded() {
  if (options.value.length && !options.value.includes(d.tons)) volumeChanged()
  else {
    if (!chosen.value) d.chosen = ''
    error.value = notice.value = ''
  }
}
function choose(id: string) {
  if (!busy.value && targets.value.some((b) => b.basis_id === id)) d.chosen = id
}
function applySelection() {
  const s = activeSelections.value.find((x) => x.selection_id === pendingReport.value)
  if (!s) return
  const matching = catalog.value.filter((b) => s.basis_ids.includes(b.basis_id))
  if (!matching.length) return
  d.selectionId = s.selection_id
  d.linked = true
  if (!candidates.value.length) {
    d.group = planGroup(matching[0])
    d.region = matching[0].product.regions.includes(d.region) ? d.region : matching[0].product.regions[0]
    if (!matching[0].product.sale_periods.includes(d.period)) d.period = matching[0].product.sale_periods[0]
    changeScope('period')
  }
  d.compareIds = candidates.value.map((b) => b.basis_id)
  changeIncluded()
}
function dropSelection() {
  d.selectionId = pendingReport.value = ''
  d.linked = false
  d.compareIds = offers.value.map((b) => b.basis_id)
  if (!chosen.value) d.chosen = ''
  error.value = ''
  notice.value = '已取消报告引用，可按当前目录比较。'
}
async function loadSelections() {
  if (!canSell.value) return
  const seq = ++reportRequest
  fetching.value = true
  reportError.value = ''
  try {
    const data = await v3<{ items: Selection[] }>('/pricing/selections')
    if (closed || seq !== reportRequest) return
    selections.value = data.items
    if (d.selectionId && !d.linked) applySelection()
    if (d.selectionId && !selection.value) pendingReport.value = d.selectionId
  } catch {
    if (!closed && seq === reportRequest) {
      selections.value = []
      reportError.value = '候选报告暂不可用，可按目录办理。'
    }
  } finally {
    if (!closed && seq === reportRequest) fetching.value = false
  }
}
watch(
  () => props.workspace,
  () => void loadSelections(),
  { immediate: true },
)
// 请求号随草稿留存。网络中断时，同一内容沿用原号；条件改变后重新分配。
function ticket(key: string) {
  return d.requests[key] ?? (d.requests[key] = requestId())
}
async function inquire(b: Basis, trial = false) {
  const path = trial ? '/quotes/trial' : '/quotes'
  const key = path + ':' + b.basis_id
  const q = await post<Quote>(path, {
    basis_id: b.basis_id,
    region: d.region,
    sale_period: d.period,
    planned_tons: d.planned_tons,
    insured_tons: d.tons,
    request_id: ticket(key),
  })
  if (closed) return
  if (!matchesQuote(d, b, q)) throw new Error('回价与选定条件不一致，请刷新目录。')
  d.quotes[b.basis_id] = q
  delete d.requests[key]
}
async function quoteAll() {
  if (!canInquire.value) return
  const rows = targets.value
  busy.value = '正在逐档询价…'
  error.value = notice.value = ''
  for (const b of rows) delete d.quotes[b.basis_id]
  try {
    const responses = await Promise.allSettled(rows.map((b) => inquire(b)))
    if (closed) return
    const failed = responses.find((r) => r.status === 'rejected')
    const count = rows.filter((b) => {
      const q = feeFor(b)
      return q?.status === 'quoted' && !expired(q)
    }).length
    if (count < rows.length) notice.value = '部分档位未取得有效回价，请核对各档计费状态。'
    if (failed?.status === 'rejected') error.value = failed.reason.message
  } finally {
    busy.value = ''
  }
}
async function save(trial = false) {
  const b = chosen.value
  if (!ready.value || !b || !input.value) return
  busy.value = '正在保存…'
  error.value = ''
  try {
    if (trial && !hasTrial.value) await inquire(b, true)
    if (closed) return
    const q = trial ? feeFor(b) : quote.value
    const comparison = input.value
    if (!q?.quote_id || !comparison || q.premium == null || expired(q) ||
        q.status !== (trial ? 'trial' : 'quoted'))
      throw new Error('选中行没有可用计费记录，请重新询价。')
    const selected = {
      basis_id: b.basis_id,
      product_version: b.product_version,
      terms_version: b.terms_version,
      guarantee_price: b.guarantee_price,
      region: d.region,
      sale_period: d.period,
      planned_tons: d.planned_tons,
      insured_tons: d.tons,
    }
    const payload = {
      quote_id: q.quote_id,
      selected,
      comparison,
      selection_id: d.selectionId || null,
      reason: d.reason.trim(),
      ...(base.value ? { proposal_id: base.value.proposal_id, expected_version: base.value.version } : {}),
    }
    const p = await post<Proposal>('/proposals', {
      ...payload,
      request_id: ticket('save:' + JSON.stringify(payload)),
    })
    if (!closed) emit('saved', p)
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = ''
  }
}
function selectionLabel(s: Selection) {
  const tiers = catalog.value
    .filter((b) => s.basis_ids.includes(b.basis_id))
    .map((b) => b.guarantee_price)
    .join(' / ')
  return (s.has_forecast ? '预测已授权 · ' : '候选档位 · ') + tiers + ' · V' + s.version + ' · ' + s.highlight
}
</script>
<template>
  <section v-if="saved" class="v-card">
    <h2>这份计费记录已生成建议书</h2>
    <button class="v-btn" @click="emit('open', saved)">查看已保存版本</button>
  </section>
  <section v-else-if="conflict || !catalog.length" class="v-card">
    <h2>{{ conflict ? '原草稿无法继续' : '当前没有可售产品' }}</h2>
    <p v-if="conflict" role="alert">{{ conflict }}</p>
    <p v-else-if="workspace.bases.length" role="alert">
      目录采价字段或日期不支持五日结算均价，暂不能比较或询价。
    </p>
    <div class="v-actions">
      <button class="v-btn" @click="emit('refresh')">刷新目录</button>
      <button class="v-btn" @click="emit('follow')">返回跟进</button>
      <button v-if="conflict" class="v-btn" @click="emit('reset')">放弃草稿，另建方案</button>
    </div>
  </section>
  <div v-else class="v-design plan-design">
    <section class="v-card plan-controls">
      <div class="v-row">
        <h2>{{ base ? '调整方案' : '保障需求' }}</h2>
        <button type="button" class="v-link" :disabled="!!busy" @click="emit('reset')">另建方案</button>
      </div>
      <small v-if="base">基于 {{ keyOf(base) }} 重新询价，原版保留。</small>
      <p v-if="catalog.length !== workspace.bases.length" class="v-warn" role="alert">
        部分档位缺少完整的五日结算价条款，已暂停比较和询价。
      </p>
      <fieldset :disabled="!!busy">
        <div class="v-fields region-fields">
          <label>
            地区
            <select v-model="d.region" aria-label="地区" @change="changeScope('region')">
              <option v-for="r in regions" :key="r">{{ r }}</option>
            </select>
          </label>
          <label>
            拟售期
            <select v-model="d.period" aria-label="拟售期" @change="changeScope('period')">
              <option v-for="r in periods" :key="r">{{ r }}</option>
            </select>
          </label>
        </div>
        <label>
          可售产品
          <select v-model="d.group" aria-label="可售产品" @change="changeScope('group')">
            <option v-for="b in groups" :value="planGroup(b)" :key="planGroup(b)">
              {{ b.product.name }} · {{ b.product.ticker }} · {{ b.terms_version }}
            </option>
          </select>
        </label>
        <div class="select-report">
          <label>
            候选档位报告
            <select
              v-model="pendingReport"
              aria-label="候选档位报告"
              @change="pendingReport || dropSelection()"
            >
              <option value="">保司目录 · 不引用报告</option>
              <option v-if="d.selectionId && !selection" :value="d.selectionId" disabled>
                {{ fetching ? '核对引用中…' : '原报告不适用' }}
              </option>
              <option v-for="s in activeSelections" :key="s.selection_id" :value="s.selection_id">
                {{ selectionLabel(s) }}
              </option>
            </select>
          </label>
          <button
            v-if="d.selectionId && pendingReport === d.selectionId"
            class="v-link"
            type="button"
            @click="dropSelection"
          >
            取消引用
          </button>
          <button
            v-else
            type="button"
            class="v-btn"
            :disabled="!pendingReport || fetching"
            @click="applySelection"
          >
            带入报告
          </button>
        </div>

        <ReportBasis
          v-if="selection"
          :selection="selection"
          :can-research="canResearch"
          @view-selection="(id) => emit('view-selection', id)"
        />
        <small v-if="reportError">
          {{ reportError }}
          <button type="button" class="v-link" @click="loadSelections">重试</button>
        </small>
        <div class="plan-picks" role="group" aria-label="参与比较的保障档位">
          <small>参与比较（元/吨）</small>
          <div>
            <label v-for="b in candidates" :key="b.basis_id">
              <input
                type="checkbox"
                :aria-label="'比较 ' + b.guarantee_price + ' 档'"
                v-model="d.compareIds"
                :value="b.basis_id"
                @change="changeIncluded"
              />
              {{ price(b.guarantee_price) }}
            </label>
          </div>
        </div>
        <div class="v-fields">
          <label>
            预计售粮量（吨）
            <input
              type="number"
              aria-label="预计售粮量（吨）"
              min="1"
              max="1000000"
              step="1"
              v-model.number="d.planned_tons"
              @input="volumeChanged"
            />
          </label>
          <label>
            保障量（吨）
            <select v-model.number="d.tons" aria-label="保障量（吨）" @change="volumeChanged">
              <option v-for="n in options" :value="n" :key="n">{{ n }} 吨</option>
            </select>
          </label>
        </div>
        <small v-if="targets.length < included.length">仅对支持当前保障量的 {{ targets.length }} 档询价。</small>
        <button
          class="v-btn"
          :class="{ primary: !priced }"
          type="button"
          :disabled="!canInquire"
          @click="quoteAll"
        >逐档询价</button>
        <label>
          业务选择 · 保障档位
          <select v-model="d.chosen" aria-label="保障档位">
            <option value="">可先询价，再选建议书目标档</option>
            <option v-for="b in targets" :value="b.basis_id" :key="b.basis_id">
              {{ price(b.guarantee_price) }} 元/吨 · {{ feeLabel(b) }}
            </option>
          </select>
        </label>
        <details class="plan-reason">
          <summary>选档理由 · {{ d.reason ? '已填写' : '选填，仅内部可见' }}</summary>
          <label>
            选档理由
            <textarea v-model="d.reason" maxlength="500" aria-label="选档理由" rows="2"
              placeholder="可记录采用或调整建议的考虑"></textarea>
          </label>
        </details>
        <p class="v-warn" role="alert" v-if="validation">{{ validation }}</p>
        <p class="v-warn" role="alert" v-if="error">{{ error }}</p>
        <small v-if="busy || notice" role="status">{{ busy || notice }}</small>
        <p v-if="priced && quote?.trial_premium != null && quote.premium !== quote.trial_premium" class="fee-result">
          <strong>保司报价 · {{ price(quote.premium) }} 元</strong>
          <span>原试算 {{ price(quote.trial_premium) }} 元</span>
        </p>
        <div class="v-actions">
          <button v-if="priced" class="v-btn primary" type="button" :disabled="!ready" @click="save()">
            {{ base ? '保存新版本' : '生成建议书' }}
          </button>
          <button
            v-else
            class="v-btn"
            type="button"
            :disabled="!ready || (!hasTrial && chosen?.premium_per_ton == null)"
            @click="save(true)"
          >
            保存试算
          </button>
        </div>
      </fieldset>
    </section>
    <div class="v-stack">
      <section
        class="v-card advice-panel"
        aria-label="客户需求与选档"
        data-testid="plan-advice"
        :data-status="preview?.advice?.status || 'pending'"
      >
        <div class="v-row">
          <h2>客户需求与选档</h2>
          <small>比较同保 {{ price(d.tons) }} 吨的有效回价 · 手动选档</small>
        </div>
        <fieldset :disabled="!!busy">
          <div class="advice-fields">
            <label>
              保费预算（元）
              <input type="number" aria-label="保费预算（元）" min="0" max="100000000000" step="0.01"
                placeholder="选填 · 整单总保费" v-model.number="d.budget" />
            </label>
            <div role="radiogroup" aria-label="客户偏好" class="preferences">
              客户偏好
              <div>
                <label v-for="(label, value) in priorities" :key="value">
                  <input type="radio" name="preference" v-model="d.preference" :value="value" />
                  {{ label }}
                </label>
              </div>
            </div>
          </div>
          <details class="business-needs">
            <summary>经营信息 · {{ businessSummary || '选填，仅内部可见' }}</summary>
            <div class="v-fields">
              <label>
                种植面积（亩）
                <input type="number" aria-label="种植面积（亩）" min="0.01" max="100000000" step="0.01"
                  placeholder="种植玉米的面积" v-model.number="d.areaMu" />
              </label>
              <label>
                预计产量（吨）
                <input type="number" aria-label="预计产量（吨）" :min="d.planned_tons" max="100000000" step="0.01"
                  placeholder="预计总产量" v-model.number="d.expectedYield" />
              </label>
              <label>
                已锁价量（吨）
                <input type="number" aria-label="已锁价量（吨）" min="0" :max="d.planned_tons" step="0.01"
                  placeholder="未锁价填 0" v-model.number="d.lockedTons" />
              </label>
              <label>
                生产成本（元/吨）
                <input type="number" aria-label="生产成本（元/吨）" min="0" max="100000" step="0.01"
                  placeholder="每吨成本" v-model.number="d.costPerTon" />
              </label>
            </div>
          </details>
        </fieldset>
        <p class="v-warn" role="alert" v-if="!goals">{{ adviceIssue(d) }}</p>
        <p class="v-warn" role="status" v-if="expiredFees.length">
          {{ expiredFees.map((b) => price(b.guarantee_price)).join('、') }} 档报价已过期，请重新逐档询价。
        </p>
        <p v-if="comparisonError" class="v-warn" role="alert">比较失败，请核对下方提示并重试。</p>
        <PlanAdvice
          v-else-if="preview?.advice && !busy"
          :advice="preview.advice"
          :comparison-rows="preview.rows"
          :average="d.scenario.average"
          :local="d.scenario.local"
          :chosen="d.chosen"
          :authorized="!!selection?.has_forecast"
          @choose="choose"
        />
        <small v-else role="status">
          {{ busy || validation || (!goals ? '请核对客户需求。' : preview
            ? '暂未取得推荐依据，仍可自主选档。' : '正在核对比较条件与报价…') }}
        </small>
      </section>
      <div class="plan-terms" v-if="series.length">
        <b>{{ series[0].product.ticker }} · 合同五日结算均价</b>
        <span>
          {{
            series[0].product.fixing_dates
              .map((day, i, dates) =>
                i === 0 || day.slice(0, 4) !== dates[0].slice(0, 4) ? day : day.slice(5),
              )
              .join('、')
          }}
        </span>
        <span v-if="chosen">
          免赔 {{ price(chosen.product.deductible_per_ton) }} · 封顶
          {{ price(chosen.product.payout_cap_per_ton) }} 元/吨
        </span>
      </div>
      <ScenarioV3
        :input="input"
        :product="chosen?.product"
        :tons="d.tons"
        :initial="d.scenario"
        :locked="!!busy"
        @change-scenario="(value) => (d.scenario = value)"
        @compared="(value) => (preview = value)"
        @comparison-error="(value) => (comparisonError = value)"
      />
    </div>
  </div>
</template>
