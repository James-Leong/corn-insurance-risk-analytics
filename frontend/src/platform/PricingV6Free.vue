<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import Icon from './Icon.vue'
import PricingV6Chart from './PricingV6Chart.vue'
import {
  amount,
  percent,
  timestamp,
  serialize,
  validate,
  inputs,
  payload,
  checkMarket,
  checkReport,
  checkSummary,
  pricingApi,
  premiumGap,
  type Catalog,
  type Input,
  type Fields,
  type Market,
  type Report,
  type Summary,
} from './pricingV6'
import './pricingV6.css'

const props = defineProps<{ projectId: string }>()
const mode = ref<'live' | 'history' | 'review'>('live')
const catalog = ref<Catalog>()
const preview = ref<Market>()
const fields = ref(serialize())
const report = ref<Report>()
const history = ref<Summary[]>([])
const busy = ref('')
const error = ref('')
const historyError = ref('')
const historyBusy = ref(false)
const changed = ref(false)
const edited = ref(false)
const notice = ref('')
const invalidCount = ref(0)
const market = computed(() => report.value?.market ?? preview.value)
const model = computed(() => report.value?.model ?? catalog.value?.model)
const unit = computed(
  () =>
    market.value?.unit ??
    catalog.value?.instruments.find((i) => i.instrument_id === fields.value.instrument_id)?.unit ??
    '',
)
const errors = computed(() => validate(fields.value))
type Draft = { fields: Fields; market: Market }
const live = computed(() => mode.value === 'live')
const plans = [
  { key: 'a', name: '全期均价', rule: '先求全部采价日的均价，再取保障价与均价之差的正值。' },
  {
    key: 'b',
    name: '逐日正差均值',
    rule: '每天只保留保障价高于当日价格的差额，再按全部采价日平均。',
  },
] as const
const units = (key: string) =>
  key === 'strike_price'
    ? '元/' + unit.value
    : key === 'quantity'
      ? unit.value
      : key === 'observation_days'
        ? '交易日'
        : '%'
const message = (e: unknown) => (e instanceof Error ? e.message : '请求未完成，请稍后重试。')
let active: AbortController | undefined
let listing: AbortController | undefined
function cancel() {
  active?.abort()
  busy.value = ''
  error.value = ''
}
async function perform(
  label: string,
  task: (api: ReturnType<typeof pricingApi>, signal: AbortSignal) => Promise<void>,
) {
  cancel()
  const controller = new AbortController()
  active = controller
  busy.value = label
  try {
    await task(pricingApi(props.projectId, controller.signal), controller.signal)
  } catch (e) {
    if (!controller.signal.aborted) {
      error.value = message(e)
    }
  } finally {
    if (active === controller) busy.value = ''
  }
}
async function list() {
  listing?.abort()
  const controller = new AbortController()
  listing = controller
  historyBusy.value = true
  historyError.value = ''
  history.value = []
  invalidCount.value = 0
  try {
    const { items, invalid_count } = await pricingApi(props.projectId, controller.signal).reports()
    if (controller.signal.aborted) return
    for (const item of items) checkSummary(item, props.projectId)
    history.value = items
    invalidCount.value = invalid_count ?? 0
  } catch (e) {
    if (!controller.signal.aborted) historyError.value = message(e)
  } finally {
    if (listing === controller) historyBusy.value = false
  }
}
function reloadMarket() {
  const source = preview.value
  return refresh(source ? { market: source, fields: { ...fields.value } } : undefined)
}
function refresh(from?: Draft) {
  notice.value = ''
  mode.value = 'live'
  report.value = undefined
  preview.value = undefined
  catalog.value = undefined
  fields.value = from?.fields ?? serialize()
  edited.value = !!from
  changed.value = false
  void list()
  return perform('连接定价服务', async (api, signal) => {
    const instruments = await api.catalog()
    if (signal.aborted) return
    if (!instruments.instruments.length) throw new Error('定价服务未返回可用标的。')
    catalog.value = instruments
    const selected = from?.fields.instrument_id ?? instruments.instruments[0].instrument_id
    if (!instruments.instruments.some((i) => i.instrument_id === selected)) {
      fields.value.instrument_id = ''
      throw new Error('原标的当前不可用，请重新选择。')
    }
    await pickMarket(selected, from)
  })
}
function updateCatalog(snapshot: Market) {
  if (!catalog.value) return
  catalog.value.instruments = catalog.value.instruments.map((i) =>
    i.instrument_id === snapshot.instrument_id ? snapshot : i,
  )
}
function changeNote(old: Market, latest: Market) {
  if (
    old.symbol !== latest.symbol ||
    old.unit !== latest.unit ||
    old.as_of !== latest.as_of ||
    old.initial_price !== latest.initial_price ||
    old.volatility !== latest.volatility ||
    old.source_label !== latest.source_label
  )
    return (
      '行情已更新。原快照 ' +
      old.symbol +
      ' · ' +
      old.as_of +
      ' · ' +
      amount(old.initial_price) +
      ' 元/' +
      old.unit +
      ' · ' +
      percent(old.volatility) +
      '，当前快照 ' +
      latest.symbol +
      ' · ' +
      latest.as_of +
      ' · ' +
      amount(latest.initial_price) +
      ' 元/' +
      latest.unit +
      ' · ' +
      percent(latest.volatility) +
      '。'
    )
  return ''
}
function pickMarket(id: string, from?: Draft) {
  const oldUnit = unit.value
  const published = catalog.value?.instruments.find((item) => item.instrument_id === id)
  notice.value = ''
  fields.value.instrument_id = id
  if (!from) fields.value.strike_price = ''
  edited.value = !!from
  changed.value = false
  preview.value = undefined
  report.value = undefined
  return perform('读取行情', async (api, signal) => {
    const snapshot = await api.market(id)
    if (signal.aborted) return
    checkMarket(snapshot, id)
    preview.value = snapshot
    updateCatalog(snapshot)
    if (!from) {
      fields.value.strike_price = snapshot.initial_price.toFixed(2)
      if (oldUnit && oldUnit !== snapshot.unit) fields.value.quantity = '100'
      if (published && (published.symbol !== snapshot.symbol || published.unit !== snapshot.unit)) {
        notice.value =
          '行情与目录已变更。' +
          published.symbol +
          '（' +
          published.unit +
          '） → ' +
          snapshot.symbol +
          '（' +
          snapshot.unit +
          '），请核对试算条件。'
      }
    } else {
      notice.value = changeNote(from.market, snapshot)
      if (from.market.unit !== snapshot.unit) {
        fields.value.quantity = ''
        fields.value.strike_price = snapshot.initial_price.toFixed(2)
        notice.value += '数量单位已变更，请核对保障价格并重新填写投保数量。'
      }
    }
  })
}
function edit(key: Exclude<keyof Input, 'instrument_id'>, event: Event) {
  notice.value = ''
  if (busy.value === '定价计算中') {
    cancel()
    notice.value = '试算条件已变更。此前提交的请求若已完成，可在历史记录中复查。'
  }
  if (report.value) changed.value = true
  report.value = undefined
  error.value = ''
  fields.value[key] = (event.target as HTMLInputElement).value
  edited.value = true
}
function calculate() {
  edited.value = true
  if (!live.value || busy.value || !preview.value || Object.keys(errors.value).length) return
  const input = payload(fields.value)
  const prior = preview.value
  notice.value = ''
  report.value = undefined
  changed.value = false
  return perform('定价计算中', async (api, signal) => {
    const response = await api.quote(input)
    if (signal.aborted) return
    checkReport(response, props.projectId, input)
    notice.value = changeNote(prior, response.market)
    preview.value = response.market
    updateCatalog(response.market)
    if (catalog.value) catalog.value.model = response.model
    void list()
    if (prior.unit !== response.market.unit) {
      fields.value.quantity = ''
      fields.value.strike_price = response.market.initial_price.toFixed(2)
      notice.value += '数量单位已变更，已保存的试算仅供复查。请核对保障价并重新填写数量。'
      return
    }
    if (notice.value) notice.value += '本次结果按提交时的行情计算，保障价格沿用输入值。'
    report.value = response
  })
}
function openHistory() {
  cancel()
  mode.value = 'history'
  report.value = undefined
  void list()
}
function review(item: Summary) {
  mode.value = 'history'
  report.value = undefined
  return perform('读取历史报告', async (api, signal) => {
    const response = await api.detail(item.report_id)
    if (signal.aborted) return
    if (response.report_id !== item.report_id) throw new Error('报告编号不一致，请刷新列表。')
    checkReport(response, props.projectId, item.input)
    report.value = response
    mode.value = 'review'
  })
}
watch(
  () => props.projectId,
  () => refresh(),
  { immediate: true },
)
onBeforeUnmount(() => {
  cancel()
  listing?.abort()
})
</script>

<template>
  <div class="pv6" data-testid="pricing-v6">
    <header class="pv-row pv-toolbar">
      <div class="pv-inline">
        <h2>
          Black-76
          <span>·</span>
          蒙特卡洛定价
        </h2>
        <span class="pv-tag" v-if="mode === 'review'">历史快照 · 只读</span>
      </div>
      <div class="pv-inline">
        <button v-if="live" @click="reloadMarket" :disabled="!!busy">
          <Icon name="refresh" :size="15" />
          刷新行情
        </button>
        <button v-if="mode !== 'history'" @click="openHistory">
          <Icon name="clock" :size="16" />
          {{ live ? '历史记录' : '返回历史记录' }}
        </button>
        <button v-if="!live" @click="refresh()">返回试算</button>
      </div>
    </header>
    <p v-if="mode !== 'history'" class="pv-disclaimer">
      自由试算分别计算全期均价和逐日正差均值，未计入合同每吨赔付上限。核对合同成本请使用档位对比。
    </p>
    <div v-if="error" class="pv-alert" role="alert">
      {{ error }}
      <button v-if="live" @click="reloadMarket">重新连接</button>
    </div>
    <p v-if="live && notice" class="pv-alert" role="status">{{ notice }}</p>
    <div :class="{ 'pv-layout': mode !== 'history' }">
      <template v-if="mode !== 'history'">
        <aside class="pv-stack">
          <section class="pv-card pv-market" v-if="market">
            <div class="pv-row">
              <h3>{{ market.name }} · {{ market.symbol }}</h3>
              <span>{{ report ? '估值日' : '行情预览' }} {{ market.as_of }}</span>
            </div>
            <div class="pv-inline pv-numbers">
              <div>
                起始价（元/{{ unit }}）
                <b>{{ amount(market.initial_price) }}</b>
              </div>
              <div>
                年化波动率
                <b>{{ percent(market.volatility) }}</b>
              </div>
            </div>
            <p>{{ market.source_label }}</p>
          </section>
          <form v-if="live" class="pv-card" @submit.prevent="calculate" novalidate>
            <div class="pv-row">
              <h3>试算条件</h3>
              <button type="button" class="pv-link" @click="refresh()" :disabled="!!busy">
                重置
              </button>
            </div>
            <div class="pv-fields">
              <label>
                标的
                <select
                  aria-label="标的"
                  name="instrument_id"
                  :value="fields.instrument_id"
                  :disabled="!catalog"
                  @change="pickMarket(($event.target as HTMLSelectElement).value)"
                >
                  <option value="" disabled>选择标的</option>
                  <option
                    v-for="instrument in catalog?.instruments"
                    :key="instrument.instrument_id"
                    :value="instrument.instrument_id"
                  >
                    {{ instrument.name }} · {{ instrument.symbol }}
                  </option>
                </select>
              </label>
              <label v-for="field in inputs" :key="field.key">
                {{ field.label }}
                <span class="pv-input">
                  <input
                    type="number"
                    required
                    :name="field.key"
                    :aria-label="field.label"
                    :disabled="!preview"
                    :value="fields[field.key]"
                    :min="field.min"
                    :max="field.max"
                    :step="field.key === 'observation_days' ? 1 : 0.01"
                    :aria-invalid="edited && !!errors[field.key]"
                    @input="edit(field.key, $event)"
                  />
                  <small>{{ units(field.key) }}</small>
                </span>
              </label>
            </div>
            <p role="alert" class="pv-issue" v-if="edited && Object.keys(errors).length">
              {{ Object.values(errors)[0] }}
            </p>
            <small>费用占总保费的比例为 0–30%。年利率采用连续复利，可填 −10% 至 100%。</small>
            <button
              type="submit"
              class="pv-primary"
              :disabled="!!busy || !preview || !!Object.keys(errors).length"
            >
              <Icon name="research" :size="17" />
              {{ busy || '开始试算' }}
            </button>
            <small>提交时重新取价，成功后自动保存定价报告。</small>
          </form>
          <section class="pv-card" v-else-if="report">
            <div class="pv-row">
              <h3>原始条件</h3>
              <button
                class="pv-link"
                @click="refresh({ market: report.market, fields: serialize(report.input) })"
              >
                载入参数
              </button>
            </div>
            <dl>
              <div v-for="field in inputs" :key="field.key">
                <dt>{{ field.label }}</dt>
                <dd>{{ serialize(report.input)[field.key] }} {{ units(field.key) }}</dd>
              </div>
            </dl>
            <small>载入后按当前行情重新预览，原报告不变。</small>
          </section>
          <section v-if="model" class="pv-card">
            <div class="pv-row">
              <h3>模型参数</h3>
              <small>只读</small>
            </div>
            <dl>
              <div>
                <dt>模拟路径</dt>
                <dd>{{ model.paths.toLocaleString('zh-CN') }} 条</dd>
              </div>
              <div>
                <dt>年交易日</dt>
                <dd>{{ model.trading_days }} 日</dd>
              </div>
              <div>
                <dt>随机种子</dt>
                <dd>{{ model.seed }}</dd>
              </div>
              <div v-if="report">
                <dt>模型版本</dt>
                <dd>{{ report.model_version }}</dd>
              </div>
            </dl>
          </section>
        </aside>
        <div class="pv-stack">
          <span v-if="busy" role="status">{{ busy }}…</span>
          <template v-if="report">
            <section class="pv-card pv-output" data-testid="pricing-result">
              <div class="pv-row">
                <h3>整单定价结果</h3>
                <span>
                  保险金额
                  <b>{{ amount(report.result.sum_insured) }} 元</b>
                </span>
              </div>
              <div class="pv-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>计赔规则</th>
                      <th>总保费（元）</th>
                      <th>费率</th>
                      <th>赔付概率</th>
                      <th>纯保费（元）</th>
                      <th>赔款均值（元）</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="plan in plans" :key="plan.key" :data-plan="plan.key">
                      <th>
                        <i>{{ plan.key.toUpperCase() }}</i>
                        {{ plan.name }}
                      </th>
                      <td data-label="总保费（元）" class="pv-num">
                        {{ amount(report.result[plan.key].premium) }}
                      </td>
                      <td data-label="费率">
                        {{ percent(report.result[plan.key].premium_rate, 4) }}
                      </td>
                      <td data-label="赔付概率">
                        {{ percent(report.result[plan.key].payout_probability, 3) }}
                      </td>
                      <td data-label="纯保费（元）">
                        {{ amount(report.result[plan.key].pure_premium) }}
                      </td>
                      <td data-label="赔款均值（元）">
                        {{ amount(report.result[plan.key].mean_payout) }}
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
              <div class="pv-row pv-gap">
                <strong>保费差额（B − A）　{{ premiumGap(report) }} 元</strong>
                <span>
                  期限 {{ report.result.term_years.toFixed(6) }} 年 · 贴现系数
                  {{ report.result.discount_factor.toFixed(8) }}
                </span>
              </div>
              <small>
                赔付概率为风险中性路径触发比例，不代表实际出险频率。纯保费为贴现赔款均值，总保费已计入费用。
              </small>
            </section>
            <PricingV6Chart :key="report.report_id" :report="report" />
            <div class="pv-row">
              <small>{{ live ? '已保存' : '历史报告' }} · 报告编号 {{ report.report_id }}</small>
              <small> 计算时间 {{ timestamp(report.calculated_at) }}（北京） </small>
            </div>
          </template>
          <section class="pv-card pv-rules">
            <div class="pv-row">
              <h3>赔付规则</h3>
              <small>同一批路径 · 末次采价日统一赔付</small>
            </div>
            <div class="pv-methods">
              <div v-for="plan in plans" :key="plan.key">
                <b>
                  <i>{{ plan.key.toUpperCase() }}</i>
                  {{ plan.name }}
                </b>
                <p>{{ plan.rule }}</p>
              </div>
            </div>
            <p v-if="!report && live" class="pv-note">
              {{
                changed ? '条件已变更，请重新试算。' : '估值日仅提供起始价，下一交易日起连续采价。'
              }}
              保费按整单计算，费率以保障价格乘投保数量为基数。
            </p>
          </section>
        </div>
      </template>
      <section v-if="mode === 'history' || (live && !report)" class="pv-card pv-history">
        <div class="pv-row">
          <h3>
            {{ live ? '最近试算' : '定价历史' }}
            <small>{{ live ? '' : '最近 100 份 · 按保存时间倒序' }}</small>
          </h3>
          <button v-if="live" class="pv-link" @click="openHistory">更多记录 →</button>
          <button v-else :disabled="historyBusy || !!busy" @click="list">
            <Icon name="refresh" :size="15" />
            刷新记录
          </button>
        </div>
        <p v-if="busy && !live" role="status">{{ busy }}…</p>
        <p v-if="invalidCount" role="status" class="pv-issue">
          {{ invalidCount }} 份定价记录未通过校验，已隐藏。
        </p>
        <p v-if="historyBusy" role="status">读取定价历史…</p>
        <p v-else-if="historyError" class="pv-issue" role="alert">{{ historyError }}</p>
        <p v-else-if="!history.length">当前项目暂无定价记录。</p>
        <div v-else class="pv-scroll">
          <table>
            <thead>
              <tr>
                <th>计算时间（北京）</th>
                <th>标的</th>
                <th>估值日</th>
                <th>保障价</th>
                <th>投保数量</th>
                <th>采价天数</th>
                <th>A 总保费（元）</th>
                <th>B 总保费（元）</th>
                <th>报告</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in live ? history.slice(0, 4) : history" :key="item.report_id">
                <td>
                  {{ timestamp(item.calculated_at) }}
                  <small v-if="!live" class="pv-id">
                    编号末八位 {{ item.report_id.slice(-8) }}
                  </small>
                </td>
                <td>{{ item.market.symbol }}</td>
                <td>{{ item.market.as_of }}</td>
                <td>{{ amount(item.input.strike_price) }} 元/{{ item.market.unit }}</td>
                <td>{{ item.input.quantity }} {{ item.market.unit }}</td>
                <td>{{ item.input.observation_days }} 日</td>
                <td>{{ amount(item.result.a.premium) }}</td>
                <td>{{ amount(item.result.b.premium) }}</td>
                <td><button class="pv-link" @click="review(item)">查看详情</button></td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </div>
  </div>
</template>
