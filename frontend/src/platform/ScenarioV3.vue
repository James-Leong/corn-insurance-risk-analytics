<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { post, price, v3, type CompareInput, type Product, type Comparison, type Proposal } from './v3'
import { matchesAdvice, type ScenarioInput } from './designDraft'
import { validPrice, compatibleRows } from './pilot'
import { trialIssue, trialPresets } from './farmerTrial'
import FarmerTrial from './FarmerTrial.vue'
import PlanComparison from './PlanComparison.vue'
import ProposalV3 from './ProposalV3.vue'

const props = defineProps<{
  proposal?: Proposal
  input?: CompareInput
  product?: Product
  tons?: number
  initial?: ScenarioInput
  archived?: boolean
  quoteChanged?: boolean
  locked?: boolean
}>()
const emit = defineEmits<{
  'change-scenario': [value: ScenarioInput]
  'quote-expired': [proposal: Proposal, result: Comparison]
  compared: [data?: Comparison]
  'comparison-error': [message: string]
}>()
const issue = computed(() => (props.proposal ? trialIssue(props.proposal) : ''))
const paper = ref<InstanceType<typeof ProposalV3>>()
const canPrint = computed(() => !issue.value && paper.value?.verification === 'ready')
defineExpose({ canPrint })
const original = computed(() => props.proposal?.comparison)
const product = computed(() => props.proposal?.product || props.product)
const presets = computed(() => props.proposal ? trialPresets(props.proposal.product) : [])
const tons = computed(() => props.proposal?.quote.insured_tons ?? props.tons ?? 0)
const scenario = ref<ScenarioInput>({
  average: props.initial?.average ?? original.value?.settlement_price ?? props.input?.settlement_price ?? 0,
  local: props.initial?.local ?? original.value?.local_price ?? props.input?.local_price ?? 0,
  historyMode: !!props.proposal && !!props.initial?.historyMode,
})
const result = ref<Comparison>()
const error = ref('')
watch(error, (message) => emit('comparison-error', message))
const retry = ref(0)
const selected = computed(() =>
  result.value?.rows.find(
    (r) => r.basis_id && r.basis_id === result.value?.selected_basis_id && r.insured_tons === tons.value,
  ),
)
const trigger = computed(() =>
  product.value ? product.value.guarantee_price - product.value.deductible_per_ton : 0,
)
const cap = computed(() => product.value?.payout_cap_per_ton ?? 0)
const threshold = computed(() => trigger.value - cap.value)
const margin = computed(() => Math.max(1, cap.value / 3))
const anchors = computed(() => [
  ...new Set(
    result.value?.rows.flatMap((r) =>
      r.guarantee_price && r.insured_tons === tons.value ? [r.guarantee_price] : [],
    ) ?? [],
  ),
])
const unchanged = computed(
  () =>
    !!original.value &&
    !scenario.value.historyMode &&
    original.value.local_price === scenario.value.local &&
    original.value.settlement_price === scenario.value.average,
)
function select(average: number) {
  scenario.value = { ...scenario.value, average, historyMode: false }
}
function restore() {
  const source = original.value
  if (source)
    scenario.value = { average: source.settlement_price, local: source.local_price, historyMode: false }
}
watch(scenario, (value) => emit('change-scenario', { ...value }), { deep: true, flush: 'sync' })
const query = computed(() => {
  const { average, local, historyMode } = scenario.value
  if (props.proposal) {
    const { proposal_id, version } = props.proposal
    return { proposal_id, version, local_price: local, ...(historyMode ? {} : { settlement_price: average }) }
  }
  return props.input
})
watch(
  [query, retry],
  ([body], _, cleanup) => {
    result.value = undefined
    error.value = ''
    emit('compared')
    if (issue.value) return
    if (unchanged.value) {
      result.value = original.value
      return
    }
    if (!validPrice(scenario.value.local)) {
      error.value = props.proposal
        ? '粮站价请填 0 到 50 元/斤，换算成每吨价格要能精确到分。'
        : '价格须在 0 至 100,000 元/吨之间，最多两位小数。'
      return
    }
    if (!scenario.value.historyMode && !validPrice(scenario.value.average)) {
      error.value = '合同均价请填 0 到 100,000 元/吨，最多两位小数。'
      return
    }
    if (!body) return
    let current = true
    const history = scenario.value.historyMode
    const timer = window.setTimeout(async () => {
      try {
        const p = props.proposal
        const data =
          history && p
            ? await v3<Comparison>(
                '/replay?' +
                  new URLSearchParams({
                    proposal_id: p.proposal_id,
                    version: String(p.version),
                    local_price: String(body.local_price),
                  }),
              )
            : await post<Comparison>('/compare', body)
        if (!current) return
        if (
          (p ? trialIssue(p, data, history) : !compatibleRows(data, product.value)) ||
          ('rows' in body && !matchesAdvice(body, data)) ||
          !Number.isFinite(data.settlement_price) ||
          data.local_price !== body.local_price ||
          (!history && data.settlement_price !== body.settlement_price)
        )
          throw new Error('情景返回与当前输入不一致，请重试。')
        result.value = data
        if (p && data.rows.some((r) => r.expired)) emit('quote-expired', p, data)
        emit('compared', data)
      } catch (e) {
        if (current) error.value = comparisonError(history, e)
      }
    }, 140)
    cleanup(() => {
      current = false
      clearTimeout(timer)
    })
  },
  { immediate: true },
)
function comparisonError(history: boolean, e: unknown) {
  if (!props.proposal) return (e as Error).message
  return history
    ? '暂时查不到完整的五天采价记录，请稍后重试或返回假设情景。'
    : '暂时无法试算，请重试或还原建议书试算。'
}
</script>
<template>
  <section v-if="issue" class="v-card" role="alert">{{ issue }}</section>
  <template v-else-if="proposal">
    <ProposalV3 ref="paper" :proposal="proposal" :archived="archived" :quote-changed="quoteChanged" show />
    <FarmerTrial
      :proposal="proposal"
      :archived="archived"
      :quote-changed="quoteChanged"
      :average="scenario.average"
      :local="scenario.local"
      :history-mode="scenario.historyMode"
      :result="result"
      :selected="selected"
      :error="error"
      :presets="presets"
      :unchanged="unchanged"
      @select="select"
      @local="scenario.local = $event"
      @history="scenario.historyMode = true"
      @restore="restore"
      @retry="retry++"
    />
  </template>
  <section v-else class="v-card plan-scenario" aria-label="保障比较">
    <div class="v-row">
      <h2>保障方案比较</h2>
      <small>以相同收购价和合同均价比较</small>
    </div>
    <fieldset :disabled="locked">
      <div class="v-fields">
        <label>
          假设合同五日均价（元/吨）
          <input
            aria-label="假设合同五日均价（元/吨）"
            v-model.number="scenario.average"
            type="number"
            min="0"
            max="100000"
            step="0.01"
          />
        </label>
        <label>
          当地收购价（元/吨）
          <input
            aria-label="当地收购价（元/吨）"
            v-model.number="scenario.local"
            type="number"
            min="0"
            max="100000"
            step="0.01"
          />
        </label>
      </div>
      <template v-if="product">
        <div class="price-scale">
          <input
            type="range"
            aria-label="拖动调整合同均价"
            :aria-valuetext="price(scenario.average) + ' 元/吨'"
            v-model.number="scenario.average"
            :min="Math.max(0, threshold - margin)"
            :max="trigger + margin"
            step="1"
          />
          <div>
            <button type="button" @click="scenario.average = threshold">≤ {{ price(threshold) }} 封顶</button>
            <button type="button" @click="scenario.average = trigger - cap / 4">部分赔</button>
            <button type="button" @click="scenario.average = trigger">≥ {{ price(trigger) }} 不赔</button>
          </div>
        </div>
      </template>
    </fieldset>
    <div v-if="error" class="v-warn" role="alert">
      {{ error }}
      <button type="button" class="v-link" @click="retry++">重试</button>
    </div>
    <small v-if="!error && !result" role="status">
      {{ query ? '正在计算…' : '请选择可比较的档位和保障量。' }}
    </small>
    <template v-if="result">
      <div v-if="selected && product" class="v-result" aria-live="polite">
        <div>
          <small>{{ price(product.guarantee_price) }} 档 · 保 {{ tons }} 吨</small>
          <strong>
            {{
              selected.payout === 0
                ? '未触发赔付'
                : selected.payout === cap * tons
                  ? '已达赔付上限'
                  : '触发赔付'
            }}
          </strong>
        </div>
        <div>
          <small>情景赔款（元）</small>
          <b>{{ price(selected.payout) }}</b>
        </div>
        <div>
          <small>保费（元）</small>
          <b>{{ price(selected.premium) }}</b>
        </div>
      </div>
      <p class="equation" v-if="selected && product">
        保障价 {{ price(product.guarantee_price) }} − 均价 {{ price(result.settlement_price) }} − 免赔
        {{ price(product.deductible_per_ton) }}，每吨最低 0 元、最高 {{ price(cap) }} 元。赔款
        {{ price(selected.payout / tons) }} × {{ tons }} = {{ price(selected.payout) }} 元。
      </p>
      <div class="quick-means" v-if="anchors.length > 1">
        <small>切换假设均价</small>
        <button
          type="button"
          v-for="n in anchors"
          :key="n"
          :disabled="locked"
          :aria-pressed="scenario.average === n"
          @click="scenario.average = n"
        >
          {{ price(n) }}
        </button>
      </div>
      <PlanComparison :data="result" :tons="tons" internal />
    </template>
  </section>
</template>
<style scoped>
.plan-scenario {
  min-width: 0;
  gap: 12px;
  padding: 18px;
}
.plan-scenario fieldset {
  gap: 10px;
}
.price-scale input[type='range'] {
  width: 100%;
  height: 9px;
  display: block;
  padding: 0;
  margin: 6px 0 8px;
  border: 0;
  border-radius: 8px;
  cursor: pointer;
  accent-color: var(--v-primary, #2456a6);
  background: linear-gradient(to right, #be8124 20%, #1a8974 20%, #1a8974 80%, #bdcad9 80%);
  appearance: none;
}
.price-scale div,
.quick-means,
.v-result {
  display: flex;
  align-items: center;
  gap: 8px;
}
.price-scale div {
  justify-content: space-between;
}
.price-scale button,
.quick-means button {
  background: none;
  border: 0;
  color: var(--v-primary, #2456a6);
  cursor: pointer;
  font-size: 13px;
  padding: 2px 4px;
}
.quick-means {
  flex-wrap: wrap;
}
.quick-means button {
  border: 1px solid #ccdbed;
  border-radius: 5px;
  padding: 4px 10px;
}
.quick-means button[aria-pressed='true'] {
  background: var(--v-soft, #edf4ff);
  border-color: var(--v-primary, #2456a6);
}
.v-result {
  background: #193c68;
  color: white;
  padding: 13px 16px;
  justify-content: space-between;
  border-radius: 8px;
  flex-wrap: wrap;
}
.v-result div {
  display: grid;
  gap: 4px;
}
.v-result small {
  color: #d0e2ff;
}
.v-result b {
  font-size: 22px;
}
.v-result strong {
  font-size: 16px;
  color: #fff;
}
.equation {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: #425975;
}
@media (max-width: 650px) {
  .plan-scenario {
    padding: 12px;
  }
  .price-scale button {
    font-size: 12px;
  }
  .v-result {
    padding: 10px;
  }
  .v-result b {
    font-size: 18px;
  }
}
@media screen and (min-width: 931px) and (max-height: 850px) {
  .plan-scenario {
    gap: 7px;
    padding: 12px 15px;
  }
  .plan-scenario fieldset {
    gap: 7px;
  }
  .plan-scenario .v-result {
    padding: 8px 14px;
  }
  .plan-scenario .v-result > div {
    gap: 1px;
  }
  .quick-means button {
    padding: 2px 10px;
  }
  .plan-scenario .v-row small {
    font-size: 12px;
  }
}
@media print {
  .plan-scenario {
    display: none !important;
  }
}
</style>
