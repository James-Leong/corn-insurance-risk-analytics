<script setup lang="ts">
import { computed, ref, watch, onBeforeUnmount } from 'vue'
import { request } from './v3'
import type { ClassicDataset, ClassicFactor, ClassicRun, ClassicReport } from './researchV3Types'
import { factorExpression, sameClassicSample } from './researchV3Classic'

type Item = { id: string; name: string }
type Catalog = {
  series: (Item & { field: string; kind: string; start_date?: string; end_date?: string })[]
  operators: Item[]
  models: Item[]
}
const props = defineProps<{
  page: 'experiments' | 'reports'
  projectId: string
  canTeam: boolean
  initialQuery: { ticker: string; price_field: string; start_date: string; cutoff: string }
}>()
const emit = defineEmits<{ navigate: [page: 'experiments' | 'reports'] }>()
let pending: ClassicRun | undefined
const editing = computed(() => props.page === 'experiments')
const catalog = ref<Catalog>()
const datasets = ref<ClassicDataset[]>([])
const factors = ref<ClassicFactor[]>([])
const runs = ref<ClassicRun[]>([])
const reports = ref<ClassicReport[]>([])
const reportId = ref('')
const runId = ref('')
const datasetId = ref('')
const factorIds = ref<string[]>([])
const seriesId = ref('')
const start = ref(''),
  end = ref(''),
  cutoff = ref('')
const mode = ref('platform_available')
const operator = ref('lag'),
  input = ref('value'),
  period = ref(5)
const model = ref('naive_last'),
  target = ref('price')
const windowSize = ref(5),
  alpha = ref(1)
const strike = ref<number>(),
  quantity = ref<number>()
const train = ref(''),
  validation = ref(''),
  test = ref('')
const scope = ref('private'),
  conclusion = ref(''),
  reportName = ref('')
const busy = ref(false),
  error = ref(''),
  notice = ref('')
const series = computed(
  () =>
    catalog.value?.series.filter(
      (s) => s.kind === 'market' && ['settlePrice', 'closePrice'].includes(s.field),
    ) ?? [],
)
const selected = computed(() => series.value.find((s) => s.id === seriesId.value))
const dataset = computed(() => datasets.value.find((d) => d.id === datasetId.value))
const report = computed(() => reports.value.find((r) => r.id === reportId.value))
const run = computed(() =>
  editing.value ? runs.value.find((r) => r.id === runId.value) : report.value?.run_snapshot,
)
const source = computed(() => (editing.value ? dataset.value : run.value?.dataset_snapshot))
const peers = computed(() => {
  const current = run.value
  const records = editing.value ? runs.value : reports.value.map((r) => r.run_snapshot)
  return current ? records.filter((r) => sameClassicSample(current, r)) : []
})
const expression = computed(() => {
  try {
    return factorExpression(operator.value, input.value, period.value)
  } catch {
    return ''
  }
})
const splitLabels = { train: '训练', validation: '验证', test: '测试' }
const fmt = (v: number) => v.toLocaleString('zh-CN', { maximumFractionDigits: 4 })
const modelName = (id: string) => catalog.value?.models.find((m) => m.id === id)?.name ?? id
const api = <T,>(path: string, body?: unknown) =>
  request<T>('/research/classic/' + path + '?project_id=' + encodeURIComponent(props.projectId), body)
const list = async <T,>(path: string) => (await api<{ items: T[] }>(path)).items
let sequence = 0
onBeforeUnmount(() => ++sequence)
async function load<T>(task: () => Promise<T>, apply: (data: T) => void) {
  const ticket = ++sequence
  busy.value = true
  error.value = notice.value = ''
  try {
    const result = await task()
    if (ticket === sequence) apply(result)
  } catch (e) {
    if (ticket === sequence) error.value = e instanceof Error ? e.message : '请求失败'
  } finally {
    if (ticket === sequence) busy.value = false
  }
}
function init() {
  scope.value = 'private'
  reports.value = []
  runs.value = []
  datasets.value = []
  factors.value = []
  factorIds.value = []
  load(
    () =>
      Promise.all([
        api<Catalog>('catalog'),
        editing.value ? list<ClassicDataset>('datasets') : [],
        editing.value ? list<ClassicFactor>('factors') : [],
        editing.value ? list<ClassicRun>('runs') : [],
        editing.value ? [] : list<ClassicReport>('reports'),
      ] as const),
    ([c, d, f, r, p]) => {
      catalog.value = c
      const preferred =
        'market.' + props.initialQuery.ticker.toLowerCase() + '.' + props.initialQuery.price_field
      seriesId.value =
        selected.value?.id ??
        series.value.find((s) => s.id === preferred)?.id ??
        series.value[0]?.id ??
        ''
      datasets.value = d
      factors.value = f
      runs.value = r
      reports.value = p
      datasetId.value = d[0]?.id ?? ''
      runId.value = r[0]?.id ?? ''
      reportId.value = report.value?.id ?? p[0]?.id ?? ''
      if (editing.value && pending) {
        const saved = pending
        pending = undefined
        if (
          d.some((item) => item.id === saved.dataset_snapshot.id) &&
          saved.factor_snapshots.every((snap) => f.some((item) => item.id === snap.id))
        ) {
          reuse(saved)
          runId.value = ''
        } else error.value = '原数据集或因子不可用，无法复用该报告。'
      }
    },
  )
}
watch(() => [props.page, props.canTeam], init, { immediate: true })
watch(seriesId, () => {
  const sameContract = seriesId.value.split('.')[1]?.toUpperCase() === props.initialQuery.ticker
  start.value = selected.value?.start_date ?? (sameContract ? props.initialQuery.start_date : '')
  end.value = selected.value?.end_date ?? (sameContract ? props.initialQuery.cutoff : '')
  cutoff.value = end.value ? end.value + 'T18:00' : ''
})
watch(
  dataset,
  (d) => {
    const rows = d?.observations ?? []
    train.value = rows[Math.floor(rows.length * 0.6)]?.date ?? ''
    validation.value = rows[Math.floor(rows.length * 0.8)]?.date ?? ''
    test.value = rows.at(-1)?.date ?? ''
  },
  { flush: 'sync' },
)
watch(run, (r) => {
  scope.value = 'private'
  reportName.value = r?.name ?? ''
  conclusion.value = ''
})
function freeze() {
  const name = selected.value?.name + ' · ' + end.value
  load(
    () =>
      api<ClassicDataset>('datasets', {
        name,
        series_id: seriesId.value,
        start_date: start.value,
        end_date: end.value,
        as_of: cutoff.value + '+08:00',
        availability_mode: mode.value,
      }),
    (d) => {
      datasets.value.unshift(d)
      datasetId.value = d.id
      notice.value = '数据集已冻结 · ' + d.id
    },
  )
}
function saveFactor() {
  const label = catalog.value?.operators.find((o) => o.id === operator.value)?.name
  const name =
    (input.value === 'value' ? '价格' : '日变动') + ' · ' + label + ' · ' + period.value + ' 日'
  const simple = operator.value !== 'ratio' && input.value === 'value'
  load(
    () =>
      api<ClassicFactor>('factors', {
        name,
        lag: period.value,
        window: period.value,
        ...(simple
          ? { operator: operator.value, input_field: 'value' }
          : { operator: 'expression', expression: expression.value }),
      }),
    (f) => {
      factors.value.unshift(f)
      if (factorIds.value.length < 6) factorIds.value.push(f.id)
      notice.value = '已保存 ' + f.name + ' · ' + f.id
    },
  )
}
function calculate() {
  const name =
    dataset.value?.series.name +
    ' · ' +
    modelName(model.value) +
    (target.value === 'price' ? ' · 价格' : ' · 赔付')
  const parameters =
    model.value === 'factor_ridge'
      ? { alpha: alpha.value }
      : model.value === 'moving_average'
        ? { window: windowSize.value }
        : {}
  runId.value = ''
  load(
    () =>
      api<ClassicRun>('runs', {
        name,
        dataset_id: datasetId.value,
        model_id: model.value,
        parameters,
        target: target.value,
        factor_ids: model.value === 'factor_ridge' ? factorIds.value : [],
        train_end: train.value,
        validation_end: validation.value,
        test_end: test.value,
        ...(target.value === 'payout'
          ? { policy_terms: { strike: strike.value, quantity: quantity.value } }
          : {}),
      }),
    (r) => {
      runs.value.unshift(r)
      runId.value = r.id
      notice.value = r.message
    },
  )
}
function saveReport() {
  load(
    () =>
      api<ClassicReport>('reports', {
        run_id: runId.value,
        name: reportName.value,
        conclusion: conclusion.value,
        share_scope: props.canTeam ? scope.value : 'private',
      }),
    (p) => {
      reportId.value = p.id
      emit('navigate', 'reports')
    },
  )
}
function useReport(r: ClassicRun) {
  pending = r
  emit('navigate', 'experiments')
}
function reuse(r: ClassicRun) {
  datasetId.value = r.dataset_snapshot.id
  model.value = r.model_id
  factorIds.value = r.factor_snapshots.map((f) => f.id)
  target.value = r.target
  strike.value = r.policy_terms?.strike
  quantity.value = r.policy_terms?.quantity
  alpha.value = r.parameters.alpha ?? 1
  windowSize.value = r.parameters.window ?? 5
  if (r.splits) {
    train.value = r.splits.train_end
    validation.value = r.splits.validation_end
    test.value = r.splits.test_end
  }
  notice.value = '已带入原实验参数，可修改后重新运行。'
}
</script>

<template>
  <p v-if="busy" role="status">正在读取或保存研究版本…</p>
  <p v-if="error" class="rv-alert" role="alert">
    {{ error }} <button class="gg-btn" @click="init">刷新版本</button>
  </p>
  <p v-if="notice" role="status">{{ notice }}</p>
  <fieldset v-if="catalog" class="rv-classic" :disabled="busy">
    <section v-if="editing" class="gg-card">
      <div class="rv-row">
        <h2>01　冻结日行情</h2>
        <span>按北京时间截取指定时点已可得的版本</span>
      </div>
      <form class="rv-grid" @submit.prevent="freeze">
        <label
          >行情序列<select v-model="seriesId" required>
            <option v-for="s in series" :key="s.id" :value="s.id">{{ s.name }}</option>
          </select></label
        >
        <label>起始日<input type="date" v-model="start" :max="end" required /></label>
        <label>结束日<input type="date" v-model="end" :min="start" required /></label>
        <label
          >可得口径<select v-model="mode">
            <option value="platform_available">平台首次可得</option>
            <option value="source_published">来源发布</option>
          </select></label
        >
        <label>截止时点<input v-model="cutoff" type="datetime-local" required /></label>
        <button class="gg-btn gg-btn-primary">冻结数据集</button>
      </form>
      <label
        >冻结版本<select v-model="datasetId">
          <option v-if="!datasets.length" value="">请先冻结日行情</option>
          <option v-for="d in datasets" :key="d.id" :value="d.id">
            {{ d.name }} · {{ d.row_count }} 条 · {{ d.id }}
          </option>
        </select></label
      >
    </section>
    <section v-else class="gg-card rv-saved">
      <div class="rv-row">
        <label v-if="reports.length" class="rv-choice"
          >单日报告<select v-model="reportId">
            <option v-for="p in reports" :key="p.id" :value="p.id">
              {{ p.name }} · {{ p.share_scope === 'team' ? '团队共享' : '私有' }} · {{ p.id }}
            </option>
          </select></label
        >
        <span v-else-if="!busy">暂无单日报告</span>
        <button class="gg-btn" @click="emit('navigate', 'experiments')">新建单日实验</button>
      </div>
      <template v-if="report"
        ><h2>{{ report.name }}</h2>
        <span>报告编号 {{ report.id }} · 结论与限制</span>
        <p>{{ report.conclusion }}</p></template
      >
    </section>
    <section v-if="source" class="gg-card">
      <div class="rv-row">
        <b>{{ source.series.name }} · {{ source.row_count }} 条</b>
        <span
          >{{ source.query.availability_mode === 'source_published' ? '来源发布' : '平台首次可得' }} ·
          {{ source.query.as_of }}</span
        >
      </div>
      <p v-for="warning in source.warnings" :key="warning">{{ warning }}</p>
      <details>
        <summary>核对逐日来源与可得时点 · {{ source.id }}</summary>
        <p>版本摘要　{{ source.content_hash }}</p>
        <div class="rv-scroll">
          <table>
            <thead>
              <tr>
                <th>日期</th>
                <th>元/吨</th>
                <th>来源发布</th>
                <th>首次可得</th>
                <th>来源版本</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="o in source.observations" :key="o.date">
                <td>{{ o.date }}</td>
                <td>{{ o.value ?? '缺失' }}</td>
                <td>{{ o.source_published_at }}</td>
                <td>{{ o.first_seen_at }}</td>
                <td>{{ o.release_id || o.source_version }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </details>
    </section>
    <template v-if="editing">
      <section class="gg-card">
        <div class="rv-row">
          <h2>02　受控因子</h2>
          <span>仅用于因子岭回归 · 按上一观察日可见数据计算</span>
        </div>
        <form class="rv-grid" @submit.prevent="saveFactor">
          <label
            >输入<select v-model="input">
              <option value="value">所选价格</option>
              <option value="change">价格日变动</option>
            </select></label
          >
          <label
            >算子<select v-model="operator">
              <option v-for="o in catalog.operators" :key="o.id" :value="o.id">{{ o.name }}</option>
            </select></label
          >
          <label
            >窗口或滞后天数<input v-model.number="period" type="number" min="1" max="120" required
          /></label>
          <button class="gg-btn" :disabled="!expression">保存因子版本</button>
        </form>
        <span
          >计算式　{{
            expression || '窗口应为 1 至 120 的整数'
          }}。比例以滞后值为分母。分母为零或窗口不足时记为缺失，不计入拟合。</span
        >
        <div class="rv-factors" v-if="factors.length">
          <label v-for="f in factors" :key="f.id">
            <input
              type="checkbox"
              v-model="factorIds"
              :value="f.id"
              :disabled="factorIds.length >= 6 && !factorIds.includes(f.id)"
            />{{ f.name }} · {{ f.expression }} · {{ f.id }}
          </label>
        </div>
      </section>
      <section class="gg-card">
        <div class="rv-row">
          <h2>03　单日预测与时间切分</h2>
          <span>训练、验证、测试依次至少 8、3、3 个有效样本</span>
        </div>
        <form class="rv-grid" @submit.prevent="calculate">
          <label
            >注册模型<select v-model="model">
              <option v-for="m in catalog.models" :key="m.id" :value="m.id">{{ m.name }}</option>
            </select></label
          >
          <label v-if="model === 'factor_ridge'"
            >正则强度<input
              v-model.number="alpha"
              type="number"
              min="0.001"
              max="1000"
              step="any"
              required
          /></label>
          <label v-if="model === 'moving_average'"
            >均值窗口<input v-model.number="windowSize" type="number" min="2" max="60" required
          /></label>
          <label
            >研究目标<select v-model="target">
              <option value="price">单日价格</option>
              <option value="payout">单日赔付风险</option>
            </select></label
          >
          <template v-if="target === 'payout'">
            <label
              >保障价（元/吨）<input
                v-model.number="strike"
                type="number"
                min="0.01"
                step="any"
                required
            /></label>
            <label
              >数量（吨）<input
                v-model.number="quantity"
                type="number"
                min="0.01"
                max="100000000"
                step="any"
                required
            /></label>
          </template>
          <label>训练截止<input v-model="train" type="date" required /></label>
          <label>验证截止<input v-model="validation" type="date" required /></label>
          <label>测试截止<input v-model="test" type="date" required /></label>
          <button
            class="gg-btn gg-btn-primary"
            :disabled="!dataset || (model === 'factor_ridge' && !factorIds.length)"
          >
            运行单日实验
          </button>
        </form>
        <span v-if="model === 'factor_ridge'"
          >已选 {{ factorIds.length }} 个因子，需选 1 至 6 个版本。</span
        >
        <label v-if="runs.length"
          >历史实验<select v-model="runId">
            <option disabled value="">请选择实验</option>
            <option v-for="r in runs" :key="r.id" :value="r.id">{{ r.name }} · {{ r.id }}</option>
          </select></label
        >
      </section>
    </template>
    <section class="gg-card" v-if="run">
      <div class="rv-row">
        <h2>{{ run.name }} · {{ run.unit }}</h2>
        <button class="gg-btn" v-if="editing" @click="reuse(run)">复用实验参数</button
        ><button v-else class="gg-btn" @click="useReport(run)">复用报告参数</button>
      </div>
      <span
        >{{ run.id }} · 数据集 {{ run.dataset_snapshot.id }} · {{ modelName(run.model_id) }} · 模型版本
        {{ run.model_version.replace(/^registered-research-/, '') }}
        <template v-if="run.parameters.alpha"> · 正则强度 {{ run.parameters.alpha }}</template>
        <template v-if="run.parameters.window"> · 均值窗口 {{ run.parameters.window }}</template>
      </span>
      <p v-for="f in run.factor_snapshots" :key="f.id">{{ f.expression }} · {{ f.id }}</p>
      <p v-if="run.target === 'payout'">
        实值、预测和基线各取保障价 {{ run.policy_terms?.strike }} 元/吨与对应价格之差的正值 ×
        {{ run.policy_terms?.quantity }} 吨。仅研究单日赔付风险。
      </p>
      <p v-if="run.splits">
        训练至 {{ run.splits.train_end }}（{{ run.splits.counts.train }}）　验证至
        {{ run.splits.validation_end }}（{{ run.splits.counts.validation }}）　测试至
        {{ run.splits.test_end }}（{{ run.splits.counts.test }}）
      </p>
      <p v-if="run.status !== 'succeeded'" class="rv-alert">{{ run.message }}</p>
      <p v-if="run.validation.notice" class="rv-alert">
        {{ run.validation.notice }} 重叠 {{ run.validation.previously_exposed_count }} 日。
      </p>
      <div v-if="run.metrics.model && run.metrics.baseline" class="rv-results">
        <div>
          <span>测试集模型 MAE</span><strong>{{ fmt(run.metrics.model.mae) }}</strong>
        </div>
        <div>
          <span>上一值基线 MAE</span><strong>{{ fmt(run.metrics.baseline.mae) }}</strong>
        </div>
        <div>
          <span>模型 RMSE</span><strong>{{ fmt(run.metrics.model.rmse) }}</strong>
        </div>
      </div>
      <div class="rv-scroll" v-if="peers.length">
        <table>
          <thead>
            <tr>
              <th>同样本、同切分实验</th>
              <th>模型 MAE</th>
              <th>模型 RMSE</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in peers" :key="r.id">
              <td>{{ r.name }} · {{ r.id }}</td>
              <td>{{ fmt(r.metrics.model!.mae) }}</td>
              <td>{{ fmt(r.metrics.model!.rmse) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <details v-if="run.predictions.length">
        <summary>逐日预测明细与限制</summary>
        <p v-for="w in run.warnings" :key="w">{{ w }}</p>
        <div class="rv-scroll">
          <table>
            <thead>
              <tr>
                <th>观察日</th>
                <th>输入截至</th>
                <th>区间</th>
                <th>实值</th>
                <th>预测</th>
                <th>基线</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="p in run.predictions" :key="p.date">
                <td>{{ p.date }}</td>
                <td>{{ p.feature_cutoff }}</td>
                <td>{{ splitLabels[p.split] }}</td>
                <td>{{ fmt(p.actual) }}</td>
                <td>{{ fmt(p.predicted) }}</td>
                <td>{{ fmt(p.baseline) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </details>
    </section>
    <form v-if="editing && run?.status === 'succeeded'" class="gg-card" @submit.prevent="saveReport">
      <h2>04　保存单日报告</h2>
      <label>报告名称<input v-model.trim="reportName" maxlength="120" required /></label>
      <label v-if="canTeam"
        >可见范围<select v-model="scope">
          <option value="private">私有</option>
          <option value="team">团队共享</option>
        </select></label
      >
      <label>结论与限制<textarea v-model.trim="conclusion" rows="2" maxlength="5000" required /></label>
      <button class="gg-btn gg-btn-primary" :disabled="!reportName || !conclusion">保存单日报告</button>
    </form>
  </fieldset>
</template>
