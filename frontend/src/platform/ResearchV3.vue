<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import ResearchModule from './ResearchModule.vue'
import { request } from './v3'
import ResearchV3Comparison from './ResearchV3Comparison.vue'
import ResearchV3SavedComparison from './ResearchV3SavedComparison.vue'
import { factorNames as factors, checkRun, checkSample, sameResult } from './researchV3Validation'
import type {
  Catalog,
  Sample,
  Run,
  Settings,
  Replay,
  Report,
  ReportSummary,
  Scenario,
  ReportEntry,
} from './researchV3Types'
import './researchV3.css'

const props = withDefaults(
  defineProps<{
    page: 'experiments' | 'reports'
    projectId: string
    reportId?: string | null
    canTeam?: boolean
    judgment?: { id: string; ticker: string; as_of: string } | null
    canResearch?: boolean
  }>(),
  { canTeam: false, canResearch: false },
)
const emit = defineEmits<{
  navigate: [page: 'experiments' | 'reports' | 'pricing']
  'selected-report': [id: string]
}>()
const classic = ref(false)
const scope = ref('private')
const catalog = ref<Catalog>()
const defaults = () => ({
  ticker: props.judgment?.ticker.toUpperCase() ?? '',
  price_field: 'settlePrice',
  start_date: '',
  cutoff: props.judgment?.as_of ?? '',
})
const query = ref(defaults())
const detached = ref(false)
const linked = computed(
  () =>
    !detached.value &&
    props.judgment?.ticker.toUpperCase() === query.value.ticker &&
    props.judgment.as_of === query.value.cutoff,
)
const payload = computed(() => ({
  ...query.value,
  ...(linked.value ? { judgment_id: props.judgment?.id } : {}),
}))
const settings = ref<Settings>({
  model_id: 'ridge',
  factors: ['level', 'change', 'gap'],
  window: 5,
  folds: 8,
  alpha: 1,
  neighbors: 8,
})
const sample = ref<Sample>()
const run = ref<Run>()
const previous = ref<Run>()
const scenario = ref<Scenario>()
const actionError = ref('')
const replay = ref<Replay>()
const report = ref<Report>()
const comparing = ref(false)
const reports = ref<ReportEntry[]>([])
const unavailable = computed(() => reports.value.filter((item) => item.status === 'invalid'))
const name = ref(''),
  conclusion = ref(''),
  busy = ref(''),
  error = ref('')
const verified = ref('')
const editing = computed(() => props.page === 'experiments' && props.canResearch)
const dates = computed(() => catalog.value?.dates[query.value.ticker] ?? [])
const field = (id: string) => (id === 'settlePrice' ? '结算价' : '收盘价')
const format = (v: number) =>
  v.toLocaleString('zh-CN', { minimumFractionDigits: 1, maximumFractionDigits: 2 })
const time = (value: string) =>
  new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })
const api = <T,>(path: string, body?: unknown) =>
  request<T>('/research/' + path + '?project_id=' + encodeURIComponent(props.projectId), body)
let sequence = 0
onBeforeUnmount(() => {
  ++sequence
})
async function load<T>(action: string, task: () => Promise<T>, apply: (value: T) => void) {
  const ticket = ++sequence
  busy.value = action
  actionError.value = ''
  error.value = ''
  try {
    const value = await task()
    if (ticket === sequence) apply(value)
  } catch (e) {
    if (ticket === sequence) {
      const message = e instanceof Error ? e.message : '请求失败，请重试'
      if (run.value) actionError.value = message
      else error.value = message
    }
  } finally {
    if (ticket === sequence) busy.value = ''
  }
}
function clearResult() {
  comparing.value = false
  ++sequence
  busy.value = ''
  error.value = ''
  verified.value = ''
  run.value = undefined
  replay.value = undefined
  scenario.value = undefined
  actionError.value = ''
  report.value = undefined
  name.value = ''
  conclusion.value = ''
  scope.value = 'private'
}
function preview() {
  sample.value = undefined
  previous.value = undefined
  clearResult()
  if (!editing.value || !catalog.value) return
  if (!dates.value.includes(query.value.start_date)) {
    query.value.start_date = dates.value[0]
    return
  }
  if (!dates.value.includes(query.value.cutoff)) {
    query.value.cutoff = dates.value[dates.value.length - 1]
    return
  }
  return load(
    '读取行情',
    () => api<Sample>('preview', payload.value),
    (v) => {
      checkSample(v)
      sample.value = v
    },
  )
}
function restoreJudgment() {
  detached.value = false
  query.value = defaults()
}
function detachJudgment() {
  detached.value = true
  if (!catalog.value) {
    query.value = { ...defaults(), ticker: '', cutoff: '' }
    init()
  } else preview()
}
function freeze() {
  clearResult()
  return load(
    '冻结样本',
    () => api<Sample>('datasets', payload.value),
    (v) => {
      checkSample(v)
      if (!v.id || v.content_hash !== sample.value?.content_hash) {
        sample.value = undefined
        throw new Error('预览与冻结数据不一致，请重新加载并核对行情。')
      }
      sample.value = v
    },
  )
}
function calculate() {
  const frozen = sample.value
  if (!frozen?.id || busy.value || !editing.value || !settings.value.factors.length) return
  const { model_id, window, folds, factors, alpha, neighbors } = settings.value
  const body = {
    dataset_id: frozen.id,
    settings: {
      model_id,
      window,
      folds,
      factors,
      ...(model_id === 'ridge' ? { alpha } : { neighbors }),
    },
  }
  if (run.value) previous.value = run.value
  clearResult()
  return load(
    '滚动验证',
    () => api<Run>('runs', body),
    (v) => {
      checkRun(v, frozen)
      run.value = v
      name.value = query.value.ticker + ' · ' + v.model_name + ' · ' + query.value.cutoff
      conclusion.value =
        '同窗验证中，模型平均绝对误差' +
        format(v.metrics.model.mae) +
        ' 元/吨，前五日基线为' +
        format(v.metrics.baseline.mae) +
        ' 元/吨。仅供内部研究，预测误差需待实值齐全后验证。'
    },
  )
}
function simulate() {
  const id = report.value?.run_id || run.value!.id
  scenario.value = undefined
  return load(
    '按预测均价试算',
    () => api<Scenario>('runs/' + encodeURIComponent(id) + '/scenario'),
    (v) => {
      if (
        v.run_id !== id ||
        v.prediction !== run.value?.prediction ||
        v.unit !== 'CNY/tonne' ||
        v.target_dates?.join() !== sample.value?.target_dates.join() ||
        !v.items?.length ||
        v.items.some(
          (row) =>
            !row.basis_id ||
            !row.product_version ||
            ![row.guarantee_price, row.insured_tons, row.payout].every(Number.isFinite) ||
            row.guarantee_price <= 0 ||
            row.insured_tons <= 0 ||
            row.payout < 0,
        )
      )
        throw new Error('试算条件或观察日与预测版本不一致。')
      scenario.value = v
    },
  )
}
function reveal() {
  return load(
    '登记同期验证',
    () =>
      api<Replay>('runs/' + encodeURIComponent(report.value?.run_id || run.value!.id) + '/replay', {}),
    (v) => {
      checkReplay(v, sample.value!)
      replay.value = v
    },
  )
}
function checkReplay(v: Replay, source: Sample) {
  if (
    v?.fixings?.length !== 5 ||
    !Number.isFinite(v.actual) ||
    v.fixings.some(
      (bar, i) => bar.date !== source.target_dates[i] || !Number.isFinite(bar.value) || bar.value <= 0,
    ) ||
    Math.abs(v.fixings.reduce((total, bar) => total + bar.value, 0) / 5 - v.actual) > 1e-7
  ) {
    throw new Error('五日采价或均价核验失败，无法展示同期结果。')
  }
}
function save() {
  const body = {
    share_scope: props.canTeam ? scope.value : 'private',
    run_id: run.value?.id,
    name: name.value,
    conclusion: conclusion.value,
  }
  return load(
    '保存报告',
    async () => {
      const saved = await api<ReportSummary>('reports', body)
      if (!saved.id || saved.run_id !== body.run_id) throw new Error('报告号与实验不一致。')
      return api<Report>('reports/' + encodeURIComponent(saved.id))
    },
    (v) => {
      if (v.project_id !== props.projectId || v.run_id !== run.value?.id || !sameResult(v, run.value!))
        throw new Error('返回报告与预测版本不一致，请重新核对。')
      checkSample(v.dataset)
      checkRun(v, v.dataset)
      report.value = v
    },
  )
}
function checkReport() {
  const saved = report.value
  if (!saved || !props.canResearch) return
  verified.value = ''
  return load(
    '复算核验',
    () => api<Run>('runs', { dataset_id: saved.dataset_id, settings: saved.settings }),
    (v) => {
      checkRun(v, saved.dataset)
      if (sameResult(v, saved)) verified.value = '预测、基线及逐窗结果均一致 · ' + v.id
      else error.value = '复算结果不一致，请核对模型版本和样本'
    },
  )
}
function compare(a: number, b: number) {
  return a === b ? '模型与基线持平' : a < b ? '模型误差较小' : '基线误差较小'
}
const selectedReport = ref('')
function openReport(id: string) {
  selectedReport.value = id
  emit('selected-report', id)
  clearResult()
  sample.value = undefined
  return load(
    '读取报告',
    () => api<Report>('reports/' + encodeURIComponent(id)),
    (v) => {
      if (v.id !== id || v.project_id !== props.projectId || v.status !== 'succeeded')
        throw new Error('报告与当前项目或请求不一致，请重新加载。')
      checkSample(v.dataset)
      checkRun(v, v.dataset)
      if (v.actual != null || v.fixings != null) {
        const historical = { actual: v.actual!, fixings: v.fixings! }
        checkReplay(historical, v.dataset)
        replay.value = historical
      }
      sample.value = v.dataset
      run.value = v
      report.value = v
    },
  )
}
let reuse: Report | undefined
function reuseSample(saved: Report) {
  reuse = saved
  emit('navigate', 'experiments')
}
function init() {
  catalog.value = undefined
  sample.value = undefined
  previous.value = undefined
  reports.value = []
  clearResult()
  if (!props.canResearch || classic.value) return
  if (editing.value) {
    return load(
      '读取数据目录',
      () => api<Catalog>('catalog'),
      (v) => {
        const available = Object.keys(v.dates ?? {}).filter((k) => v.dates[k]?.length >= 10)
        if (!available.length) throw new Error('暂无足够的历史行情。')
        const original = reuse
        reuse = undefined
        if (original && original.project_id === props.projectId && original.kind === 'forecast') {
          const { ticker, start_date, cutoff, price_field } = original.dataset
          if (!v.dates[ticker]?.includes(cutoff) || !v.dates[ticker].includes(start_date))
            throw new Error('原样本区间已移出当前行情日历，可返回报告核验原版本。')
          query.value = { ticker, start_date, cutoff, price_field }
          settings.value = {
            alpha: 1,
            neighbors: 8,
            ...original.settings,
            factors: [...original.settings.factors],
          }
          catalog.value = v
          sample.value = original.dataset
          previous.value = original
          return
        }
        if (
          !detached.value &&
          props.judgment &&
          (!available.includes(props.judgment.ticker.toUpperCase()) ||
            !v.dates[props.judgment.ticker.toUpperCase()].includes(props.judgment.as_of))
        )
          throw new Error('业务判断的合约或截至日无对应行情，无法带入。')
        if (!available.includes(query.value.ticker)) {
          const preferred = v.default_ticker?.toUpperCase()
          query.value.ticker = preferred && available.includes(preferred) ? preferred : available[0]
        }
        if (
          !query.value.cutoff &&
          query.value.ticker === v.default_ticker?.toUpperCase() &&
          v.default_cutoff &&
          v.dates[query.value.ticker].includes(v.default_cutoff)
        )
          query.value.cutoff = v.default_cutoff
        catalog.value = { ...v, dates: Object.fromEntries(available.map((t) => [t, v.dates[t]])) }
        preview()
      },
    )
  }
  return load(
    '读取报告',
    () => api<{ items: typeof reports.value }>('reports'),
    (v) => {
      reports.value = v.items
      const id =
        savedId ||
        selectedReport.value ||
        props.reportId ||
        v.items.find((item) => item.status !== 'invalid')?.id
      savedId = ''
      selectedReport.value = id ?? ''
      if (id && !v.items.some((item) => item.id === id)) {
        error.value = '当前项目找不到指定报告，请手动选择可用报告。'
        return
      }
      const conflict = unavailable.value.find((item) => item.id === id)
      if (conflict) {
        error.value = '指定报告未通过校验 · ' + conflict.scope
        return
      }
      if (id) openReport(id)
    },
  )
}
let savedId = ''
function viewSavedReport(id: string) {
  savedId = id
  emit('navigate', 'reports')
}
watch(
  () => [props.projectId, props.judgment?.id] as const,
  () => {
    catalog.value = undefined
    detached.value = false
    query.value = defaults()
    classic.value = false
  },
)
watch(
  () =>
    [
      props.projectId,
      props.page,
      props.canResearch,
      props.reportId,
      classic.value,
      props.judgment?.id,
      props.canTeam,
    ] as const,
  ([project, page, access, id], previous) => {
    if (
      previous &&
      project === previous[0] &&
      page === previous[1] &&
      access === previous[2] &&
      classic.value === previous[4] &&
      props.judgment?.id === previous[5] &&
      props.canTeam === previous[6] &&
      (page === 'experiments' || id === selectedReport.value)
    )
      return
    if (previous && (project !== previous[0] || !access)) {
      savedId = ''
      reuse = undefined
    }
    selectedReport.value = ''
    init()
  },
  { immediate: true },
)
watch(
  settings,
  () => {
    if (!editing.value || !sample.value?.id) return
    if (run.value) previous.value = run.value
    clearResult()
  },
  { deep: true, flush: 'sync' },
)
watch(query, preview, { deep: true, flush: 'sync' })
const chart = computed(() => {
  const bars = sample.value?.history ?? []
  const values = bars.map((b) => b.value)
  const lo = Math.min(...values),
    hi = Math.max(...values)
  const line = values
    .map((v, i) => [(i * 640) / (values.length - 1), 88 - ((v - lo) * 80) / (hi - lo || 1)].join(','))
    .join(' ')
  return { line, lo, hi }
})
</script>

<template>
  <div v-if="canResearch" class="rv3" :aria-busy="!!busy">
    <div class="rv-factors">
      <button
        class="gg-btn"
        :class="{ 'gg-btn-primary': !classic }"
        :aria-pressed="!classic"
        @click="classic = false"
      >
        五日均价{{ editing ? '预测' : '报告' }}
      </button>
      <button
        class="gg-btn"
        :class="{ 'gg-btn-primary': classic }"
        :aria-pressed="classic"
        @click="classic = true"
      >
        单日价格与赔付{{ editing ? '实验' : '报告' }}
      </button>
      <span>内部研究 · 不修改保单采价或正式报价</span>
    </div>
    <ResearchModule
      v-if="classic"
      :key="projectId"
      :page="page"
      :initial-query="query"
      :project-id="projectId"
      :can-team="canTeam"
      @navigate="emit('navigate', $event)"
    />
    <template v-else>
      <div v-if="error" role="alert" class="rv-alert">
        {{ error }}
        <button class="gg-btn" @click="init">重新加载</button>
        <button v-if="editing && linked" class="gg-btn" @click="detachJudgment">取消关联判断</button>
      </div>
      <span v-if="busy" role="status">{{ busy }}中…</span>
      <section v-if="editing && catalog" class="gg-card">
        <div class="rv-row">
          <h2>01　选取历史行情</h2>
          <span>平台首次可得 · 日频 · 元/吨</span>
        </div>
        <div class="rv-grid">
          <label>
            具体合约
            <select aria-label="具体合约" v-model="query.ticker">
              <option v-for="(_, id) in catalog.dates" :key="id">{{ id }}</option>
            </select>
          </label>
          <label>
            价格字段
            <select aria-label="价格字段" v-model="query.price_field">
              <option value="settlePrice">结算价</option>
              <option value="closePrice">收盘价</option>
            </select>
          </label>
          <label>
            样本起始日
            <select aria-label="样本起始日" v-model="query.start_date">
              <option v-for="date in dates" :key="date">{{ date }}</option>
            </select>
          </label>
          <label>
            截至日 · 北京时间 18:00
            <select aria-label="截至日" v-model="query.cutoff">
              <option v-for="date in dates" :key="date">{{ date }}</option>
            </select>
          </label>
          <button
            class="gg-btn gg-btn-primary"
            :disabled="!!busy || !sample || !!sample.id"
            @click="freeze"
          >
            {{ sample?.id ? '样本已冻结' : '冻结样本' }}
          </button>
        </div>
        <span v-if="previous && !run && previous.settings.folds === settings.folds"
          >沿用样本 {{ sample?.id }}，运行后将与上次同窗结果比较。</span
        >
        <span v-if="judgment && !sample?.id">{{
          linked ? '已带入判断 ' + judgment.id : '当前不关联业务判断'
        }}</span>
        <button
          v-if="judgment && !linked"
          class="rv-link"
          @click="restoreJudgment"
        >
          恢复判断口径
        </button>
      </section>
      <section v-if="!editing" class="gg-card">
        <div class="rv-row">
          <label v-if="reports.length" class="rv-choice">
            项目测算报告 · {{ reports.length }} 份
            <select
              :value="reports.some((item) => item.id === selectedReport) ? selectedReport : ''"
              @change="openReport(($event.target as HTMLSelectElement).value)"
            >
              <option disabled value="">请选择测算报告</option>
              <option v-for="r in reports" :key="r.id" :value="r.id" :disabled="r.status === 'invalid'">
                {{ r.name }} · {{ r.id }} ·
                {{ r.status === 'invalid' ? '校验失败' : r.share_scope === 'team' ? '团队' : '私有' }}
              </option>
            </select>
          </label>
          <p v-else-if="!busy && !error">当前项目暂无报告</p>
          <button v-if="canResearch" class="gg-btn" @click="emit('navigate', 'experiments')">
            新建测算
          </button>
        </div>
        <details v-if="unavailable.length" class="rv-alert" open>
          <summary>{{ unavailable.length }} 份报告未通过校验，暂不可复算或对比</summary>
          <p v-for="entry in unavailable" :key="entry.id">{{ entry.id }} · {{ entry.scope }}</p>
        </details>
      </section>
      <ResearchV3SavedComparison
        v-if="comparing && report && !editing"
        :key="report.id"
        :current="report"
        :entries="reports"
        :project-id="projectId"
        @close="comparing = false"
      />
      <section v-else-if="report" class="gg-card rv-saved">
        <div class="rv-row">
          <div>
            <h2>{{ editing ? '报告已保存 · ' : '' }}{{ report.name }}</h2>
            <span>{{ report.id }}　{{ time(report.created_at) }}（北京）</span>
          </div>
          <span>{{ report.share_scope === 'team' ? '团队共享' : '私有' }}</span>
          <button v-if="editing" class="gg-btn" @click="viewSavedReport(report.id)">查看报告</button>
        </div>
        <p>{{ report.conclusion }}</p>
        <strong>{{ report.scope }}</strong>
        <div
          v-if="canResearch && report.kind === 'forecast' && report.share_scope === 'private' && report.price_field === 'settlePrice'"
          class="rv-row"
        >
          <span>在档位对比中关联同口径预测，发布候选档位。授权后，业务人员可参考情景赔款并复核报价。</span>
          <button class="gg-btn" :disabled="!!busy" @click="emit('navigate', 'pricing')">前往档位对比</button>
        </div>
        <div v-if="!editing" class="rv-row">
          <div class="rv-report-actions">
            <button class="gg-btn rv-compare-open" :disabled="!!busy" @click="comparing = true">
              对比另一份报告
            </button>
            <button
              v-if="report.kind === 'forecast'"
              class="gg-btn"
              :disabled="!!busy"
              @click="checkReport"
            >
              按冻结样本复算
            </button>
            <button
              v-if="report.kind === 'forecast'"
              class="gg-btn"
              :disabled="!!busy"
              @click="reuseSample(report)"
            >
              复用样本调整因子
            </button>
          </div>
          <span role="status">{{ verified }}</span>
        </div>
      </section>
      <section v-if="sample && !comparing" class="gg-card">
        <div class="rv-row">
          <h2>
            {{ sample.ticker }} {{ field(sample.price_field) }} · {{ sample.history.length }} 个交易日
          </h2>
          <span>{{ sample.id || '预览中' }}　截至 {{ time(sample.as_of) }}（北京）</span>
        </div>
        <div class="rv-sample">
          <div>
            <div class="rv-row">
              <span>{{ sample.history[0].date }}</span>
              <span>低 {{ format(chart.lo) }}　高 {{ format(chart.hi) }}</span>
              <span>{{ sample.cutoff }}</span>
            </div>
            <svg
              viewBox="0 0 640 100"
              preserveAspectRatio="none"
              role="img"
              aria-label="截至日及以前的历史行情"
            >
              <polygon :points="'0,100 ' + chart.line + ' 640,100'" fill="#ddf1e9" />
              <polyline
                :points="chart.line"
                stroke="#116956"
                fill="none"
                vector-effect="non-scaling-stroke"
                stroke-width="1.8"
              />
            </svg>
          </div>
          <div>
            <div class="rv-row">
              <b>前五日基线样本</b>
              <span>元/吨</span>
            </div>
            <div class="rv-five">
              <div v-for="bar in sample.history.slice(-5)" :key="bar.date">
                <span>{{ bar.date.slice(5) }}</span>
                <b>{{ bar.value }}</b>
              </div>
            </div>
            <p>目标均价　{{ sample.target_dates[0] }} 至 {{ sample.target_dates[4] }}</p>
          </div>
        </div>
        <details>
          <summary>查看全部行情及数据版本 · {{ sample.content_hash.slice(0, 12) }}</summary>

          <p>数据版本　{{ sample.data_version }}</p>
          <p>样本摘要　{{ sample.content_hash }}</p>
          <div v-if="sample.kind === 'forecast'" class="rv-scroll">
            <table>
              <thead>
                <tr>
                  <th>交易日</th>
                  <th>元/吨</th>
                  <th>来源发布（北京）</th>
                  <th>首次可得（北京）</th>
                  <th>来源版本</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="bar in sample.history" :key="bar.date">
                  <td>{{ bar.date }}</td>
                  <td>{{ bar.value }}</td>
                  <td>{{ time(bar.source_published_at!) }}</td>
                  <td>{{ time(bar.first_seen_at!) }}</td>
                  <td :title="bar.source_version">{{ bar.source_version?.slice(0, 12) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <div v-else class="rv-history">
            <div v-for="bar in sample.history" :key="bar.date">
              {{ bar.date }}　
              <b>{{ bar.value }}</b>
            </div>
          </div>
        </details>
        <span v-if="sample.judgment_id && (sample.id || !editing)"
          >判断编号　{{ sample.judgment_id }}</span
        >
        <span v-if="sample.kind === 'forecast'">{{ sample.warning }}</span>
        <span v-else>历史回放按交易日 18 时可得的假设计算，原始发布时间未经核实。</span>
      </section>
      <section v-if="editing && catalog" class="gg-card">
        <div class="rv-row">
          <h2>02　配置因子与模型</h2>
          <span>五日均价预测 · 滚动验证</span>
        </div>
        <div class="rv-factors">
          <label v-for="(label, key) in catalog.factors" :key="key">
            <input type="checkbox" :value="key" v-model="settings.factors" />
            {{ label }}
          </label>
        </div>
        <details>
          <summary>因子定义与单位</summary>
          <p>
            均以元/吨计。涨跌额为当日价减 N 个交易日前价格，均线偏离为当日价减含当日的最近 N
            日均价。标准差取最近 N 个交易日逐日价格变动的总体标准差。
          </p>
          <p>
            岭回归用正则强度控制系数收缩。近邻法在标准化因子空间中，取欧氏距离最近的 K
            组样本，对其均价变化额等权平均。
          </p>
        </details>
        <form class="rv-grid" @submit.prevent="calculate">
          <label>
            算法
            <select aria-label="算法" v-model="settings.model_id">
              <option v-for="(label, id) in catalog.models" :value="id" :key="id">{{ label }}</option>
            </select>
          </label>
          <label>
            回看天数 · 2–30
            <input type="number" min="2" max="30" required v-model.number="settings.window" />
          </label>
          <label v-if="settings.model_id === 'ridge'">
            正则强度 · 0.001–1000
            <input
              type="number"
              min="0.001"
              max="1000"
              step="any"
              required
              v-model.number="settings.alpha"
            />
          </label>
          <label v-else>
            近邻数 · 1–20
            <input type="number" min="1" max="20" required v-model.number="settings.neighbors" />
          </label>
          <label>
            验证窗口数 · 3–16
            <input type="number" min="3" max="16" required v-model.number="settings.folds" />
          </label>
          <button
            class="gg-btn gg-btn-primary"
            :disabled="!!busy || !sample?.id || !settings.factors.length"
          >
            运行测算
          </button>
        </form>
        <span>
          {{
            !sample?.id ? '请先冻结样本。' : !settings.factors.length ? '请至少选择一个因子。' : ''
          }}以截至日价格为起点，预测随后五个交易日算术均价的变化额。每轮仅用当时已完整采价的训练样本做标准化与拟合。
        </span>
      </section>
      <section v-if="run && sample && !comparing" class="gg-card">
        <div class="rv-row">
          <h2>
            {{ editing ? '03　' : '' }}{{ sample.ticker }} 五日均价 · {{ run.model_name }} 版本
            {{ run.model_version.replace(/^local-/, '') }}
          </h2>
          <span>
            目标区间 · {{ sample.target_dates[0] }} 至 {{ sample.target_dates[4] }} ·
            {{ field(sample.price_field) }}（元/吨）
          </span>
        </div>
        <div class="rv-results">
          <div>
            <span>模型预测</span>
            <strong>{{ format(run.prediction) }}</strong>
          </div>
          <div>
            <span>前五日均价基线</span>
            <strong>{{ format(run.baseline) }}</strong>
          </div>
          <div v-if="replay">
            <span>历史实际均价</span>
            <strong>{{ format(replay.actual) }}</strong>
          </div>
          <div v-else>
            <button class="gg-btn" :disabled="!!busy" @click="reveal">登记同期验证</button>
          </div>
        </div>
        <div v-if="replay" class="rv-five">
          <div v-for="bar in replay.fixings" :key="bar.date">
            <span>{{ bar.date }}</span>
            <b>{{ bar.value }}</b>
          </div>
        </div>
        <p v-if="replay">
          {{ replay.id ? '验证记录 ' + replay.id : '历史回放' }} ·
          {{
            compare(Math.abs(run.prediction - replay.actual), Math.abs(run.baseline - replay.actual))
          }}。模型绝对误差 {{ format(Math.abs(run.prediction - replay.actual)) }}，基线
          {{ format(Math.abs(run.baseline - replay.actual)) }} 元/吨。
        </p>
        <div v-if="run.kind === 'forecast'" class="rv-row">
          <button class="gg-btn" :disabled="!!busy" @click="simulate">按预测均价试算</button>
          <span>按同合约、同价格字段及同观察期的可售档位计算情景赔款，仅供研究。</span>
        </div>
        <p v-if="actionError" class="rv-alert" role="alert">{{ actionError }}</p>
        <div v-if="scenario" class="rv-scroll">
          <table>
            <caption>
              预测均价
              {{
                format(scenario.prediction)
              }}
              元/吨 ·
              {{
                scenario.run_id
              }}
            </caption>
            <thead>
              <tr>
                <th>档位版本</th>
                <th>保障价（元/吨）</th>
                <th>保障量（吨）</th>
                <th>情景赔款（元）</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in scenario.items" :key="r.basis_id + ':' + r.insured_tons">
                <td>{{ r.product_version }}</td>
                <td>{{ format(r.guarantee_price) }}</td>
                <td>{{ r.insured_tons }}</td>
                <td>{{ format(r.payout) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <ResearchV3Comparison :run="run" :previous="previous" />
        <details>
          <summary>复算依据与逐窗明细 · {{ report?.run_id || run.id }}</summary>
          <p>
            计算于 {{ time(report?.computed_at || run.created_at) }}（北京） · 回看
            {{ run.settings.window }} 日 ·
            {{
              run.settings.model_id === 'ridge'
                ? '正则强度 ' + run.settings.alpha
                : '近邻数 ' + run.settings.neighbors
            }}
          </p>
          <p>
            最终训练 {{ run.training_count }} 组，最后特征日 {{ run.last_training_origin }}，标签截至
            {{ run.training_end }}
          </p>
          <p>
            截至日因子　
            <span v-for="(value, key) in run.factor_values" :key="key">
              {{ factors[key] }} {{ format(value) }}　
            </span>
          </p>
          <div class="rv-scroll">
            <table>
              <thead>
                <tr>
                  <th>训练截至</th>
                  <th>验证采价</th>
                  <th>模型</th>
                  <th>基线</th>
                  <th>实际</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in run.validation" :key="row.end">
                  <td>{{ row.training_end }}</td>
                  <td>{{ row.start }} 至 {{ row.end }}</td>
                  <td>{{ format(row.prediction) }}</td>
                  <td>{{ format(row.baseline) }}</td>
                  <td>{{ format(row.actual) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </details>
      </section>
      <form v-if="editing && run && !report" class="gg-card" @submit.prevent="save">
        <h2>04　保存五日预测报告</h2>
        <span>报告保存预测版本 {{ run.id }}。五日实值齐全后单独登记验证，保留原预测。</span>
        <label v-if="canTeam"
          >可见范围<select v-model="scope">
            <option value="private">私有</option>
            <option value="team">团队共享</option>
          </select></label
        >
        <label>
          报告名称
          <input required maxlength="80" v-model.trim="name" />
        </label>
        <label>
          结论与限制 · 请勿录入客户信息
          <textarea required maxlength="500" rows="2" v-model.trim="conclusion"></textarea>
        </label>
        <button class="gg-btn gg-btn-primary" :disabled="!!busy || !name || !conclusion">
          保存报告
        </button>
      </form>
    </template>
  </div>
</template>
