<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import Icon from './Icon.vue'
import FixingDetails from './FixingDetails.vue'
import { useExpiry, validPrice } from './pilot'
import { fixingPeriod, pricePerJin, pricePerTon, settlementPrice } from './farmerTrial'
import { expired, price, quoteDeadline, time, type Comparison, type ComparisonRow, type Proposal } from './v3'

const props = defineProps<{
  proposal: Proposal
  archived?: boolean
  quoteChanged?: boolean
  average: number
  local: number
  historyMode: boolean
  result?: Comparison
  selected?: ComparisonRow
  error: string
  presets: number[]
  unchanged: boolean
}>()
const emit = defineEmits<{
  select: [average: number]
  local: [price: number]
  history: []
  restore: []
  retry: []
}>()

const quote = computed(() => props.proposal.quote)
const product = computed(() => props.proposal.product)
const tons = computed(() => quote.value.insured_tons)
const trigger = computed(() =>
  Math.round((product.value.guarantee_price - product.value.deductible_per_ton) * 100) / 100,
)
const clock = useExpiry(() => [quoteDeadline(quote.value)])
const status = computed(() => {
  const q = quote.value
  const flags = []
  if (expired(q, clock.value) || props.selected?.expired || props.selected?.status === 'expired')
    flags.push('原报价已过期')
  if (props.quoteChanged) flags.push('保费有变')
  if (q.status === 'trial') flags.push('仅试算')
  if (!flags.length && props.historyMode) flags.push('合同采价记录')
  if (!flags.length && (props.archived || !props.proposal.available)) flags.push('历史方案')
  if (!flags.length && (q.status !== 'quoted' || !q.official_quote_id || !Number.isFinite(q.premium) ||
    !q.expires_at || !Number.isFinite(Date.parse(q.expires_at))))
    flags.push('保费待确认')
  if (flags.length) return {
    title: flags.join('，') + (props.quoteChanged ? '。' : '，'),
    detail: (props.quoteChanged ? '按原保费试算，' : '') + '不能按此金额办理',
  }
  return { title: '报价有效至 ' + time(q.expires_at).replace(/:\d\d$/, '') + '（北京时间）' }
})
const payout = computed(() => props.selected?.payout)
const net = computed(() => props.selected?.net)
const uninsured = computed(() => props.result?.rows.find((r) => r.status === 'uninsured'))
const fixingPrice = (value?: number) =>
  value == null ? '—' : value.toLocaleString('zh-CN', { maximumFractionDigits: 6 })
// 保留输入中的小数点和末尾的零，还原建议书时再同步外部价格。
const jin = ref(pricePerJin(props.local))
function editLocal(event: Event) {
  jin.value = (event.target as HTMLInputElement).value
  emit('local', pricePerTon(jin.value))
}
watch(() => props.local, (local) => {
  if (!Object.is(pricePerTon(jin.value), local)) jin.value = pricePerJin(local)
})
const customPrice = computed({
  get: () => Number.isFinite(props.average) ? props.average : '',
  set: (value: number | string) => emit('select', typeof value === 'number' ? value : NaN),
})
</script>

<template>
  <article class="trial" data-testid="farmer-trial" aria-label="玉米价格险试算">
    <header class="hero">
      <h2>
        <span>计划卖 {{ price(quote.planned_tons) }} 吨<span class="crop">玉米</span>，投保 {{ price(tons) }} 吨</span>
        <span>保费 {{ price(quote.premium) }} 元</span>
      </h2>
      <div role="status" class="status">
        <Icon name="grain" :size="20" />
        <span>{{ status.title }}<span v-if="status.detail">{{ status.detail }}</span></span>
      </div>
      <svg class="farm" viewBox="0 0 190 120" fill="none" aria-hidden="true">
        <circle cx="135" cy="68" r="24" fill="currentColor" />
        <path d="M0 120Q68 55 190 93V120Z" fill="var(--navy)" />
        <g stroke="#e4efff" opacity=".64" stroke-width="1.5" stroke-linejoin="round">
          <path d="M-4 122Q66 55 193 93 M37 122Q85 79 194 100 M85 123Q120 94 195 107 M138 120Q164 111 194 114" />
          <path d="M43 84V66L65 52L86 66V79M35 69L65 49L94 68M59 78V67H70V77" />
        </g>
      </svg>
    </header>

    <div class="body">
      <div class="result" aria-live="polite" aria-atomic="true">
        <div v-if="error" class="warning" role="alert">
          {{ error }}
          <button v-if="validPrice(local) && (historyMode || validPrice(average))" type="button" @click="emit('retry')">重试</button>
        </div>
        <div v-else-if="!result">正在计算…</div>
        <div v-else-if="payout == null || net == null || selected?.total == null || uninsured?.total == null" class="warning">
          试算金额待核实
        </div>
        <template v-else>
          <div class="totals">
            <div>
              不买 · 卖粮收入
              <strong><b data-testid="farmer-uninsured">{{ price(uninsured.total) }}</b> 元</strong>
            </div>
            <div>
              <span>买后<span class="sep"> · </span>加赔款减保费</span>
              <strong><b data-testid="farmer-insured">{{ price(selected.total) }}</b> 元</strong>
            </div>
            <div class="difference" :class="{ gain: net > 0, loss: net < 0 }">
              试算 · 买了比不买
              <strong data-testid="farmer-net">
                {{ net === 0 ? '一样' : (net > 0 ? '多 ' : '少 ') + price(Math.abs(net)) + ' 元' }}
              </strong>
            </div>
          </div>
          <div class="amounts">
            <span>合同均价低于 <b>{{ price(trigger) }} 元/吨</b> 才赔</span>
            <span>
              <template v-if="payout === 0 && settlementPrice(result.settlement_price) >= trigger">未跌破，不赔</template>
              <template v-else>每吨赔 {{ fixingPrice(payout / tons) }} 元</template>
              <template v-if="payout / tons === product.payout_cap_per_ton">（已达上限）</template>
              <strong>共赔 <b data-testid="farmer-payout">{{ price(payout) }}</b> 元</strong>
            </span>
          </div>
        </template>
      </div>

      <div class="heading">
        <h3>{{ historyMode ? '合同采价记录' : '换个价算一算' }}</h3>
        <button type="button" @click="historyMode ? emit('select', average) : emit('history')">
          <Icon :name="historyMode ? 'arrow' : 'calendar'" :class="{ back: historyMode }" :size="19" />
          {{ historyMode ? '返回假设情景' : '查看合同采价记录' }}
        </button>
      </div>
      <div class="controls">
        <div>
          <label>
            假设粮站收购价
            <span>
              <input
                :value="jin"
                @input="editLocal"
                data-testid="farmer-local"
                aria-label="假设粮站收购价（元/斤）"
                :aria-invalid="!validPrice(local)"
                inputmode="decimal"
                type="text"
              />
              <em>元/斤</em>
            </span>
          </label>
          <p class="hint">收购价影响卖粮收入，不影响赔款。</p>
        </div>
        <div v-if="historyMode" class="records" data-testid="farmer-records">
          <div class="mean">合同均价 <b>{{ fixingPrice(result?.settlement_price) }} 元/吨</b></div>
          <small v-if="result && settlementPrice(result.settlement_price) !== result.settlement_price">
            四舍五入后按 {{ price(result.settlement_price) }} 元/吨计赔
          </small>
          <div v-if="result?.fixings?.length" class="period">
            <span>{{ fixingPeriod(result.fixings.map(f => f.date)) }}</span>
            <FixingDetails :fixings="result.fixings" :ticker="product.ticker" :average="result.settlement_price" />
          </div>
        </div>
        <div v-else>
          <label>
            假设合同均价
            <span>
              <input
                v-model.number="customPrice"
                aria-label="假设合同五日均价（元/吨）"
                :aria-invalid="!validPrice(average)"
                inputmode="decimal"
                type="number"
                min="0"
                max="100000"
                step="0.01"
              />
              <em>元/吨</em>
            </span>
          </label>
          <fieldset aria-label="选一个假设合同均价（元/吨）">
            <span>预设</span>
            <button
              v-for="n in presets"
              :key="n"
              type="button"
              data-testid="farmer-preset"
              :data-price="n"
              :aria-label="price(n) + ' 元/吨'"
              :aria-pressed="average === n"
              @click="emit('select', n)"
            >
              <Icon v-if="average === n" name="check" :size="18" />
              {{ price(n) }}
            </button>
          </fieldset>
        </div>
      </div>

      <footer>
        <button type="button" :disabled="unchanged" @click="emit('restore')">
          <Icon name="refresh" :size="18" /> 还原建议书试算
        </button>
        <details>
          <summary>赔款计算规则</summary>
          <div class="terms">
            <p>
              <b>合同均价</b>
              <template v-if="!historyMode">{{ fixingPeriod(product.fixing_dates) }}，</template>
              取玉米期货 {{ product.ticker }} 在合同采价日的结算价算平均。
            </p>
            <p>
              <b>赔款</b> 保障价每吨 {{ price(product.guarantee_price) }} 元，减去免赔额
              {{ price(product.deductible_per_ton) }} 元。均价低于 {{ price(trigger) }} 元的部分按差额赔。
              每吨最多赔 {{ price(product.payout_cap_per_ton) }} 元，合计最多赔 {{ price(product.payout_cap_per_ton * tons) }} 元。
            </p>
            <p>
              <b>保费</b> 投保 {{ price(tons) }} 吨，合 {{ price(tons / 5) }} 万斤，每吨 {{ price(quote.premium_per_ton) }} 元。
              保费由保险公司确认，赔款按合同算。
            </p>
            <p>
              <b>收入</b> 计划出售的玉米全按假设收购价<template v-if="result"> {{ price(result.local_price) }} 元/吨</template>算，不计锁价合同和种植成本。
            </p>
          </div>
        </details>
      </footer>
    </div>
  </article>
</template>

<style scoped>
.trial {
  --navy: #1c365b;
  --blue: #174a96;
  --line: #d6e0ec;
  --gutter: clamp(14px, 4cqi, 36px);
  --space: clamp(18px, 3cqi, 28px);
  container-type: inline-size;
  min-width: 0;
  background: white;
  color: #172f4c;
  border: 1px solid var(--line);
  border-radius: 17px;
  overflow: hidden;
  font-size: 20px;
  line-height: 1.45;
  font-weight: 500;
}
.hero {
  position: relative;
  isolation: isolate;
  padding: 22px var(--gutter);
  background: var(--navy);
  color: #ffcb6c;
  overflow: hidden;
}
.farm {
  position: absolute;
  z-index: -1;
  width: min(23%, 235px);
  bottom: 0;
  right: 0;
}
.hero h2, .status, .heading, .amounts, .period, .controls label, .mean {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px 12px;
}
.hero h2, .status {
  max-width: 78%;
  justify-content: flex-start;
}
.hero h2 {
  color: white;
  font-size: clamp(22px, 3.1cqi, 30px);
  line-height: 1.35;
  column-gap: 1.2em;
}
.status {
  margin-top: 8px;
  flex-wrap: nowrap;
  gap: 5px;
  font-size: 17px;
  font-weight: 650;
}
.status span span {
  display: inline-block;
}
.body {
  padding-inline: var(--gutter);
}
.result {
  display: grid;
  align-content: center;
  min-height: 228px;
  padding-block: var(--space);
  border-bottom: 1px solid var(--line);
}
.totals {
  display: grid;
  grid-template-columns: 1fr 1fr 1.15fr;
  gap: 10px;
}
.totals > div {
  display: grid;
  align-content: center;
  gap: 4px;
  padding: 14px 4px;
  font-size: 18px;
  text-align: center;
  font-weight: 600;
  border-radius: 14px;
}
.totals strong {
  font-size: clamp(23px, 3.1cqi, 32px);
  line-height: 1.3;
}
.difference {
  background: #edf4ff;
  color: var(--blue);
}
.difference strong {
  font-size: clamp(28px, 4cqi, 40px);
}
.gain {
  color: #06674f;
  background: #e2f6ec;
}
.loss, .warning {
  color: #93411e;
  background: #fff1e4;
}
.warning {
  padding: 12px;
  border-radius: 8px;
}
.amounts {
  margin-top: var(--space);
}
.amounts strong {
  display: inline-block;
  margin-left: .65em;
  font-size: 1.12em;
}
.amounts b {
  color: var(--blue);
}
.heading {
  margin-block: 18px;
}
.heading h3 {
  font-size: clamp(20px, 3cqi, 25px);
}
.back {
  transform: rotate(180deg);
}
.trial button, .controls input {
  border: 1px solid var(--line);
  color: var(--blue);
  background: white;
  border-radius: 9px;
  min-height: 44px;
  padding: 6px 12px;
  font-size: 17px;
  font-weight: 600;
}
.trial button:hover:not(:disabled) {
  border-color: var(--blue);
  background: #f3f7fd;
}
.controls {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--space) clamp(20px, 5cqi, 60px);
}
.controls label, .mean {
  font-weight: 600;
}
.controls label span {
  position: relative;
  min-width: 0;
  flex: 1;
  color: #425c74;
  font-size: 17px;
}
.controls input {
  width: 100%;
  color: var(--navy);
  font-size: 22px;
  padding-right: 3em;
  border-color: #9baec3;
}
.controls input[aria-invalid=true] {
  border-color: #93411e;
}
.controls em {
  position: absolute;
  right: 10px;
  top: 50%;
  transform: translateY(-50%);
  font-style: normal;
  pointer-events: none;
}
.mean {
  min-height: 46px;
  justify-content: flex-start;
}
.mean b {
  color: var(--blue);
  font-size: 24px;
}
.body .hint, .period {
  margin-top: 10px;
  font-size: 17px;
  line-height: 1.5;
  color: #425c74;
}
.hint {
  padding-top: 9px;
}
.trial fieldset {
  display: grid;
  grid-template-columns: auto repeat(3, minmax(0, 1fr));
  align-items: center;
  color: #425c74;
  font-size: 17px;
  gap: 8px;
  min-inline-size: 0;
  margin: 10px 0 0;
  border: none;
  padding: 0;
}
.trial fieldset button {
  padding-inline: 0;
  font-size: 18px;
}
.trial button[aria-pressed='true'] {
  border-color: var(--blue);
  background: #eaf3fe;
  box-shadow: inset 0 0 0 1px var(--blue);
}
footer {
  position: relative;
  margin-top: var(--space);
  border-top: 1px solid var(--line);
  padding-block: 10px;
  font-size: 17px;
}
footer > button {
  position: absolute;
  right: 0;
}
.trial footer button {
  padding-inline: 0;
  border: none;
  background: none;
}
.trial summary {
  width: fit-content;
  cursor: pointer;
  color: var(--blue);
  font-weight: 650;
  padding: 10px 0;
  min-height: 44px;
}
.terms {
  display: grid;
  gap: 10px;
  padding: 14px 0;
}
.terms b {
  margin-right: .5em;
  color: var(--navy);
}
@container (max-width: 900px) {
  .hero h2, .status {
    max-width: 100%;
  }
  .farm {
    display: none;
  }
  .controls label {
    flex-direction: column;
    align-items: stretch;
  }
  .records {
    align-self: center;
  }
}
@container (max-width: 700px) {
  .hero {
    padding-block: 16px;
  }
  .hero h2 {
    flex-direction: column;
    align-items: start;
  }
  .status, .totals > div, .body .hint, .period, .trial button, footer {
    font-size: 16px;
  }
  .body {
    font-size: 18px;
  }
  .result {
    min-height: 260px;
  }
  .totals {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 12px 4px;
  }
  .totals > div {
    padding: 0;
  }
  .totals .difference {
    grid-column: 1 / -1;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: center;
    gap: 4px 14px;
    padding: 10px;
  }
  .amounts {
    justify-content: center;
  }
  .heading {
    margin-block: 12px;
  }
  .controls {
    grid-template-columns: 1fr;
  }
  .controls label {
    flex-direction: row;
    align-items: center;
    gap: 8px;
  }
  .controls input {
    font-size: 19px;
    padding-inline: 8px 2.9em;
  }
  .body .hint {
    margin-top: 6px;
    padding: 0;
  }
  .period {
    margin-top: 0;
  }
  .mean {
    min-height: 36px;
  }
}
@container (max-width: 400px) {
  .status svg, .heading svg {
    display: none;
  }
  .heading button {
    padding-inline: 6px;
  }
  .heading {
    gap: 4px;
  }
}
@container (max-width: 346px) {
  .trial fieldset svg, .crop {
    display: none;
  }
  .totals .difference {
    gap: 4px 8px;
    padding-inline: 2px;
  }
}
@container (max-width: 330px) {
  .hero h2 {
    font-size: 20px;
  }
  .controls label {
    flex-direction: column;
    align-items: stretch;
  }
  .sep, footer svg {
    display: none;
  }
}
@media print {
  .trial {
    display: none !important;
  }
}
</style>
