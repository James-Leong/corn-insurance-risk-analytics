<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { amount, percent, timestamp } from './pricingV6'
import { comparisonApi, sensitivityRow, type Evaluation } from './pricingV6Pilot'
import PricingV6Raw from './PricingV6Raw.vue'
import PricingV6Research from './PricingV6Research.vue'
import {
  ownForecasts,
  linkedJudgments,
  mismatch,
  fieldName,
  type Forecast,
  type Judgment,
} from './pricingV6Research'
import { useExpiry } from './pilot'

const props = defineProps<{
  projectId: string
  employeeId?: string
  report: Evaluation
  canPublish: boolean
  canSell: boolean
  selectionId?: string | null
}>()
const emit = defineEmits<{ design: [selectionId: string] }>()
const controller = new AbortController()
onBeforeUnmount(() => controller.abort())
const api = comparisonApi(props.projectId, controller.signal)
const base = props.report
const rows = [...base.items].sort((a, b) => a.guarantee_price - b.guarantee_price)
const price = (id: string) => rows.find((r) => r.basis_id === id)?.guarantee_price
const unit = (n: number) => n.toFixed(4)
const signed = (n: number) => (n > 0 ? '+' : '') + unit(n)
const contrastId = ref(rows[Math.floor(rows.length / 2)].basis_id)
const contrastFee = ref(base.expense_rate === 0.3 ? 10 : 30)
const contrast = ref<Evaluation>()
const comparisons = computed(() => {
  if (!contrast.value) return []
  const { original, row } = sensitivityRow(base, contrast.value)
  return [
    { rate: base.expense_rate, row: original },
    { rate: contrast.value.expense_rate, row },
  ]
})
const compareError = ref('')
const publishError = ref('')
const busy = ref(false)
const candidates = ref<string[]>([])
const reason = ref('')
const scope = ref('')
const highlight = ref('')
const expiry = ref('')
const versions = ref([...base.versions].sort((a, b) => b.version - a.version))
const lastVersion = computed(() => versions.value[0]?.version ?? 0)
const available = ref<Record<string, string[]>>({})
const availableError = ref('')
const attention = ref(props.selectionId)
const message = (e: unknown) => (e instanceof Error ? e.message : '服务暂不可用，请稍后重试。')
const clock = useExpiry(() => versions.value.map((v) => v.expires_at))
const expired = (value: string) => Date.parse(value) <= clock.value
const incompatible = computed(() => contrast.value && !candidates.value.includes(contrastId.value))
const sourceId = ref('')
const useForAdvice = ref(false)
watch([sourceId, () => props.report.evaluation_id], () => {
  useForAdvice.value = false
}, { flush: 'sync' })
const forecasts = ref<Forecast[]>([])
const judgments = ref<Judgment[]>([])
const loadingSources = ref(false)
const sourceError = ref('')
const choices = computed(() =>
  forecasts.value.map((source) => ({
    source,
    issue: mismatch(source, base),
  })),
)
const selectedSource = computed(
  () => choices.value.find((c) => c.source.id === sourceId.value && !c.issue)?.source,
)
const invalidSource = computed(() => !!sourceId.value && !selectedSource.value)
const traces = computed(() => {
  const linked = new Map<string, Forecast>()
  for (const version of versions.value) {
    if (!version.research_report_id || version.research_reference_valid === false) continue
    const report = forecasts.value.find((r) => r.id === version.research_report_id)
    if (
      report &&
      report.version === version.research_report_version &&
      (report.judgment_id ?? null) === (version.judgment_id ?? null) &&
      !mismatch(report, base)
    )
      linked.set(version.selection_id, report)
  }
  return linked
})
async function loadSources() {
  if (!props.employeeId || loadingSources.value) return
  loadingSources.value = true
  sourceError.value = ''
  try {
    forecasts.value = await ownForecasts(props.projectId, props.employeeId, controller.signal)
    if (forecasts.value.some((r) => r.judgment_id && !mismatch(r, base))) {
      judgments.value = await linkedJudgments(props.projectId, props.employeeId, controller.signal)
    }
  } catch {
    sourceError.value = '暂无法读取完整研究来源，仍可不关联预测发布。'
  } finally {
    loadingSources.value = false
  }
}

watch(
  [contrastId, contrastFee],
  () => {
    contrast.value = undefined
    compareError.value = ''
  },
  { flush: 'sync' },
)

async function contrastCosts(id?: string) {
  if (busy.value) return
  busy.value = true
  contrast.value = undefined
  compareError.value = ''
  try {
    const rate = Math.round(contrastFee.value * 100) / 10000
    if (!id && rate === base.expense_rate) throw new Error('请填写与原报告不同的费用占比。')
    const other = id
      ? await api.detail(id)
      : await api.compare({
          basis_ids: [contrastId.value],
          quantity: base.quantity,
          expense_rate: rate,
          risk_free_rate: base.risk_free_rate,
        })
    const { row } = sensitivityRow(base, other)
    if (
      id
        ? other.evaluation_id !== id
        : row.basis_id !== contrastId.value || rate !== other.expense_rate
    )
      throw new Error('费用对照与请求不符，请重新核对。')
    contrastId.value = row.basis_id
    contrastFee.value = Number((other.expense_rate * 100).toFixed(2))
    contrast.value = other
  } catch (e) {
    compareError.value = message(e)
  } finally {
    busy.value = false
  }
}

async function refreshAvailable() {
  available.value = {}
  availableError.value = ''
  if (!props.canSell || !versions.value.length) return
  try {
    available.value = Object.fromEntries(
      (await api.available()).items.map((v) => [v.selection_id, v.basis_ids]),
    )
  } catch (e) {
    availableError.value = message(e)
  }
}
onMounted(() => {
  void refreshAvailable()
  if (props.canPublish || versions.value.some((v) => v.research_report_id)) void loadSources()
  const linked = versions.value.find((v) => v.selection_id === attention.value)?.sensitivity_id
  if (linked) void contrastCosts(linked)
})

async function publish() {
  if (
    busy.value ||
    !props.canPublish ||
    !candidates.value.length ||
    incompatible.value ||
    invalidSource.value
  )
    return
  publishError.value = ''
  const end = new Date(expiry.value + '+08:00')
  if (!(end.getTime() > Date.now())) {
    publishError.value = '有效期必须晚于当前北京时间。'
    return
  }
  busy.value = true
  try {
    const item = await api.publish(base.evaluation_id, {
      expected_version: lastVersion.value,
      basis_ids: candidates.value,
      sensitivity_id: contrast.value?.evaluation_id ?? null,
      ...(sourceId.value ? { research_report_id: sourceId.value } : {}),
      ...(selectedSource.value && useForAdvice.value ? { use_for_advice: true } : {}),
      reason: reason.value,
      highlight: highlight.value,
      scope: scope.value,
      expires_at: end.toISOString(),
    })
    versions.value.unshift(item)
    attention.value = item.selection_id
    sourceId.value = ''
    candidates.value = []
    reason.value = highlight.value = scope.value = expiry.value = ''
    await refreshAvailable()
  } catch (e) {
    publishError.value = message(e)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section class="pe-box">
    <header class="pe-row">
      <h2>
        档位成本 <small>元/吨 · {{ base.quantity }} 吨</small>
      </h2>
      <span class="pe-caption"
        >{{ base.market.symbol }}　{{ base.market.as_of }} 结算价
        {{ amount(base.market.initial_price) }} 元/吨　费用 {{ percent(base.expense_rate) }}　年利率
        {{ percent(base.risk_free_rate) }}</span
      >
    </header>
    <div class="pe-scroll">
      <table data-testid="pricing-costs">
        <thead>
          <tr>
            <th>保障价</th>
            <th>封顶后纯保费</th>
            <th>含费参考</th>
            <th>目录单价</th>
            <th>单价减参考</th>
            <th>整单参考（元）</th>
            <th>目录保费（元）</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in rows" :key="r.basis_id">
            <th>{{ r.guarantee_price }}</th>
            <td>{{ unit(r.pure_per_ton) }}</td>
            <td>{{ unit(r.reference_per_ton) }}</td>
            <td>{{ amount(r.premium_per_ton) }}</td>
            <td>{{ signed(r.difference_per_ton) }}</td>
            <td>{{ amount(r.reference_premium) }}</td>
            <td>{{ amount(r.premium_per_ton * base.quantity) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <p>差额仅供核对费用与责任口径，不代表利润，也不改变可售范围、报价或赔款。</p>
    <template v-if="base.increments.length">
      <h3>提高保障价的成本 <small>高档减低档，按原始精度计算</small></h3>
      <div class="pe-scroll">
        <table data-testid="pricing-increments">
          <thead>
            <tr>
              <th>档位变化</th>
              <th>保障价增量<br />元/吨</th>
              <th>参考增量<br />元/吨</th>
              <th>目录增量<br />元/吨</th>
              <th>整单参考增量<br />元</th>
              <th>整单目录增量<br />元</th>
              <th>整单增量之差<br />参考减目录 · 元</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="d in base.increments" :key="d.from_basis_id + '/' + d.to_basis_id">
              <th>{{ price(d.from_basis_id) }} → {{ price(d.to_basis_id) }}</th>
              <td>{{ amount(d.guarantee_price) }}</td>
              <td>{{ amount(d.reference_per_ton) }}</td>
              <td>{{ amount(d.premium_per_ton) }}</td>
              <td>{{ amount(d.reference_premium) }}</td>
              <td>{{ amount(d.catalog_premium) }}</td>
              <td>
                <strong>{{ amount(d.excess) }}</strong>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
    <details class="pe-details">
      <summary>行情、假设与报告来源</summary>
      <p>测算编号 {{ base.evaluation_id }} · {{ timestamp(base.created_at) }}（北京）</p>
      <p>
        产品 {{ rows[0].product_version }} · 条款 {{ rows[0].terms_version }} · 采价日
        {{ base.fixing_dates.join('、') }}
      </p>
      <p>
        {{ base.market.source_label }} · 来源版本 {{ base.source_version }} · 平台可得
        {{ timestamp(base.available_at) }} · 估值截止 {{ timestamp(base.cutoff_at) }}（北京）
      </p>
      <p>
        假设年化波动率 {{ percent(base.market.volatility) }} · 模型 {{ base.model_version }} ·
        {{ base.model.paths }} 条路径 · 每年 {{ base.model.trading_days }} 个交易日 · 随机种子
        {{ base.model.seed }}
      </p>
    </details>
    <PricingV6Raw :report="base" :project-id="projectId" />
  </section>

  <section class="pe-box">
    <header class="pe-row">
      <h3>费用假设对照</h3>
      <small>固定保障量、行情、利率和模型，仅调整一档费用</small>
    </header>
    <form @submit.prevent="contrastCosts()">
      <fieldset class="pe-inputs" :disabled="busy">
        <label
          >对照档位<select v-model="contrastId">
            <option v-for="r in rows" :key="r.basis_id" :value="r.basis_id">
              {{ r.guarantee_price }}
            </option>
          </select></label
        >
        <label
          >对照费用占比（%）<input
            v-model.number="contrastFee"
            type="number"
            required
            min="0"
            max="30"
            step="0.01"
        /></label>
        <button class="pe-btn">计算费用对照</button>
        <button v-if="contrast" class="pe-btn" type="button" @click="contrast = undefined">
          移除对照
        </button>
      </fieldset>
    </form>
    <p v-if="compareError" class="pe-warning" role="alert">{{ compareError }}</p>
    <template v-if="contrast">
      <div class="pe-scroll">
        <table data-testid="pricing-sensitivity">
          <thead>
            <tr>
              <th>费用占比</th>
              <th>纯保费（元/吨）</th>
              <th>含费参考（元/吨）</th>
              <th>单价减参考（元/吨）</th>
              <th>目录保费（元）</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="c in comparisons" :key="c.rate">
              <th>{{ percent(c.rate) }}</th>
              <td>{{ unit(c.row.pure_per_ton) }}</td>
              <td>{{ unit(c.row.reference_per_ton) }}</td>
              <td>{{ signed(c.row.difference_per_ton) }}</td>
              <td>{{ amount(c.row.premium_per_ton * base.quantity) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p>
        对照记录
        <span :title="contrast.evaluation_id"
          >（编号末八位 {{ contrast.evaluation_id.slice(-8) }}）</span
        >
        · {{ timestamp(contrast.created_at) }}（北京）
      </p>
      <PricingV6Raw :key="contrast.evaluation_id" :report="contrast" :project-id="projectId" />
    </template>
  </section>
  <form v-if="canPublish" class="pe-box" @submit.prevent="publish">
    <h3>发布候选档位 <small>选择供客户经理讲解的组合</small></h3>
    <fieldset class="pe-stack" :disabled="busy">
      <div class="pe-inline">
        <label v-for="r in rows" :key="r.basis_id" class="pe-choice">
          <input
            v-model="candidates"
            type="checkbox"
            :value="r.basis_id"
            :aria-label="'候选档位 ' + r.guarantee_price"
          />
          {{ r.guarantee_price }} 元/吨
        </label>
      </div>
      <label
        >研究来源（可选）
        <select aria-label="研究来源（可选）" v-model="sourceId" :disabled="loadingSources">
          <option value="">不关联研究报告</option>
          <option
            v-for="{ source, issue } in choices"
            :key="source.id"
            :value="source.id"
            :disabled="!!issue"
          >
            {{ source.name }} · {{ fieldName(source.price_field) }} · 编号末八位
            {{ source.id.slice(-8) }} {{ source.judgment_id ? ' · 含业务判断' : ''
            }}{{ issue ? ' · ' + issue : '' }}
          </option>
        </select>
      </label>
      <small>仅可关联本人同口径的五日结算价预测。发布的候选档位可带入方案设计。业务人员按客户预算与偏好选档。</small>
      <p v-if="sourceError" class="pe-warning">
        {{ sourceError }}
        <button type="button" class="pe-btn" @click="loadSources">重新读取</button>
      </p>
      <PricingV6Research
        v-if="selectedSource"
        :source="selectedSource"
        :judgments="judgments"
        :pending="loadingSources"
      />
      <template v-if="selectedSource">
        <label class="pe-choice">
          <input type="checkbox" v-model="useForAdvice" />
          授权本项目业务人员使用五日预测和前五日均价测算方案，并查看回价复核提示
        </label>
        <small>
          勾选后，本项目业务人员可查看五日预测 {{ amount(selectedSource.prediction) }} 元/吨、
          前五日均价 {{ amount(selectedSource.baseline) }} 元/吨及相应情景赔款。未勾选时，预测关联仅供研究追溯。
        </small>
      </template>
      <div class="pe-fields">
        <label
          >选档理由<textarea
            v-model.trim="reason"
            maxlength="500"
            required
            placeholder="仅内部可见，可记录费用疑点和核实依据"
          ></textarea>
        </label>
        <label
          >讲解重点<textarea
            v-model.trim="highlight"
            maxlength="500"
            required
            placeholder="供客户经理使用，请勿填写内部成本和差额"
          ></textarea>
        </label>
        <label
          >适用条件<input
            v-model.trim="scope"
            maxlength="500"
            required
            placeholder="地区、拟售期、产品及条款范围"
        /></label>
        <label>有效期至（北京时间）<input v-model="expiry" required type="datetime-local" /></label>
      </div>
      <p v-if="candidates.length && incompatible" class="pe-warning">
        对照档位不在候选组合中。请移除对照或核对选档。
      </p>
      <p v-if="publishError" class="pe-warning" role="alert">{{ publishError }}</p>
      <div class="pe-row">
        <p>研究原文与定价成本仅供研究人员查看。</p>
        <button
          class="pe-btn primary"
          :disabled="
            !candidates.length || incompatible || invalidSource || !reason || !scope || !highlight
          "
        >
          发布报告
        </button>
      </div>
    </fieldset>
  </form>
  <p v-if="busy" role="status">正在处理，请稍候…</p>
  <section v-if="versions.length" class="pe-box">
    <header class="pe-row">
      <h3>已发布版本</h3>
      <button v-if="canSell" class="pe-btn" :disabled="busy" @click="refreshAvailable">
        核对可售档位
      </button>
    </header>
    <p v-if="availableError" role="alert" class="pe-warning">{{ availableError }}</p>
    <article
      v-for="v in versions"
      :key="v.selection_id"
      class="pe-trace"
      :class="{ current: v.selection_id === attention }"
    >
      <header class="pe-row">
        <strong>第 {{ v.version }} 版 · {{ v.basis_ids.map(price).join(' / ') }} 元/吨</strong>
        <small :title="v.selection_id"
          >发布编号末八位 {{ v.selection_id.slice(-8) }} ·
          {{ expired(v.expires_at) ? '已到期' : '有效至' }}
          {{ timestamp(v.expires_at) }}（北京）</small
        >
      </header>
      <p>适用条件　{{ v.scope }}</p>
      <p v-if="v.research_report_id">{{ v.use_for_advice ? '已授权本项目业务人员使用情景价格和回价复核提示' : '关联预测仅供研究追溯' }}</p>
      <p>选档理由　{{ v.reason }}</p>
      <p>讲解重点　{{ v.highlight }}</p>
      <details v-if="v.research_report_id" class="pe-details">
        <summary>复查研究来源 · 第 {{ v.research_report_version }} 版</summary>
        <PricingV6Research
          v-if="traces.has(v.selection_id)"
          :source="traces.get(v.selection_id)!"
          :judgments="judgments"
          :pending="loadingSources"
        />
        <p v-else-if="loadingSources">正在核对研究来源…</p>
        <p v-else class="pe-warning">
          暂无法核验原版研究报告 {{ v.research_report_id }}，请核对报告与判断记录。
        </p>
      </details>
      <div class="pe-inline">
        <button
          v-if="v.sensitivity_id"
          class="pe-btn"
          :disabled="busy"
          @click="contrastCosts(v.sensitivity_id)"
        >
          复查费用对照
        </button>
        <template v-if="canSell && !expired(v.expires_at) && !availableError">
          <template v-if="available[v.selection_id]?.length">
            <small>当前可带入 {{ available[v.selection_id].map(price).join(' / ') }} 元/吨</small>
            <small>{{ v.use_for_advice && available[v.selection_id].length >= 2
              ? '已授权预测，可查看情景赔款与回价复核提示'
              : '可按客户需求询价选档' }}</small>
            <button class="pe-btn primary" :disabled="busy" @click="emit('design', v.selection_id)">
              带入方案设计
            </button>
          </template>
          <small v-else>当前无可引用档位</small>
        </template>
      </div>
    </article>
  </section>
</template>
