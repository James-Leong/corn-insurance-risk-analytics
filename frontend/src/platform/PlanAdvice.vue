<script setup lang="ts">
import { computed } from 'vue'
import { price, type Advice, type AdviceRow, type ComparisonRow } from './v3'
import { limitText } from './pilot'
import { priorities } from './designDraft'

const props = defineProps<{
  advice: Advice
  comparisonRows: ComparisonRow[]
  average: number
  local: number
  chosen: string
  authorized: boolean
  archived?: boolean
}>()
const emit = defineEmits<{ choose: [id: string] }>()
const needs = computed(() => props.advice.request)
const limits = computed(() => new Map(props.advice.rows.map((offer) => {
  const row = props.comparisonRows.find((r) => r.basis_id === offer.basis_id &&
    r.insured_tons === needs.value.insured_tons && r.quote_id === offer.quote_id)
  return [offer.basis_id, limitText(row?.product)]
})))
const differentLimits = computed(() => new Set(limits.value.values()).size > 1)
const showForecast = computed(() => props.authorized && props.advice.forecast != null && props.advice.baseline != null)
function role(row: AdviceRow) {
  if (props.advice.status === 'ready' && needs.value.preference !== 'compare' && row.meets_targets && !row.tied) {
    if (props.advice.recommended_basis_id === row.basis_id) return 'recommended'
    if (props.advice.alternative_basis_id === row.basis_id) return 'alternative'
  }
  return 'other'
}
function tier(id: string) {
  return props.advice.rows.find((r) => r.basis_id === id)!.guarantee_price
}
function signed(value: number) {
  return (value > 0 ? '+' : '') + price(value)
}
const explanation = computed(() => {
  const { rows, message } = props.advice
  const first = rows.find((r) => role(r) === 'recommended')
  const second = rows.find((r) => role(r) === 'alternative')
  if (!first || !second) return message
  const eligible = needs.value.budget == null ? '' : '两档均在预算内，'
  const extra = first.premium - second.premium
  const fee = extra === 0 ? '总保费相同' : (extra > 0 ? '多付 ' : '少付 ') + price(Math.abs(extra)) + ' 元'
  const coverage = needs.value.preference === 'protection'
    ? '保障价高 ' + price(first.guarantee_price - second.guarantee_price) + ' 元/吨，'
    : ''
  return eligible + price(first.guarantee_price) + ' 档比 ' + price(second.guarantee_price) + ' 档' + coverage + fee + '。'
})
</script>
<template>
  <div class="advice">
    <p v-if="archived">
      {{ priorities[needs.preference] }} · 保障 {{ price(needs.insured_tons) }} 吨 · 保费预算
      {{ needs.budget == null ? '未设' : price(needs.budget) + ' 元' }}
      <span v-if="needs.area_mu != null"> · 种植面积 {{ price(needs.area_mu) }} 亩</span>
      <span v-if="needs.expected_yield_tons != null"> · 预计产量 {{ price(needs.expected_yield_tons) }} 吨</span>
      <span v-if="needs.locked_tons != null"> · 已锁价 {{ price(needs.locked_tons) }} 吨</span>
      <span v-if="needs.cost_per_ton != null"> · 生产成本 {{ price(needs.cost_per_ton) }} 元/吨</span>
    </p>
    <p v-if="advice.unlocked_tons != null" data-testid="needs-summary">
      未锁价 {{ price(advice.unlocked_tons) }} 吨
      <strong v-if="advice.excess_tons" class="attention"> · 保障量超出 {{ price(advice.excess_tons) }} 吨</strong>
      <span v-if="advice.cost_gap != null">
        · 当地价 {{ price(local) }} 元/吨，未锁价部分成本缺口 {{ price(advice.cost_gap) }} 元（未计保险）
      </span>
    </p>
    <p v-else-if="needs.cost_per_ton != null">填写已锁价量后可核对成本缺口，未锁价填 0。</p>
    <p class="explanation" :class="{ warning: advice.status === 'unmet' }" role="status">
      <strong v-if="advice.status === 'ready'">
        {{ priorities[needs.preference] }} ·
      </strong>
      {{ explanation }}
    </p>
    <p v-if="differentLimits" class="attention">
      <strong>各档免赔或赔付上限有差异。</strong>
      {{ needs.preference === 'economy' ? '保费优先仅比较价格，请核对保障责任。' : '请逐档核对保障责任。' }}
    </p>
    <div v-if="advice.rows.length" class="advice-list">
      <article
        v-for="r in advice.rows"
        :key="r.basis_id"
        data-testid="advice-row"
        :data-role="role(r)"
        :data-basis="r.basis_id"
        :class="{ picked: r.basis_id === chosen }"
      >
        <div class="v-row">
          <strong>{{ role(r) === 'recommended' ? '推荐方案' : role(r) === 'alternative' ? '备选方案' : '比较方案' }}</strong>
          <span v-if="r.basis_id === chosen" class="badge">✓ {{ archived ? '最终选择' : '已选用' }}</span>
          <span v-if="r.budget_over" class="attention">超预算 {{ price(r.budget_over) }} 元</span>
          <span v-else-if="r.tied">并列</span>
          <span v-else-if="needs.budget != null">预算内</span>
        </div>
        <div class="v-row">
          <div><b>{{ price(r.guarantee_price) }}</b> 元/吨</div>
          <button
            v-if="!archived"
            type="button"
            class="v-btn"
            :aria-pressed="chosen === r.basis_id"
            :disabled="chosen === r.basis_id"
            @click="emit('choose', r.basis_id)"
          >{{ role(r) === 'recommended' ? '选用推荐' : role(r) === 'alternative' ? '选用备选' : '选用此档' }}</button>
        </div>
        <div v-if="differentLimits" class="attention">{{ limits.get(r.basis_id) }}</div>
        <dl>
          <div><dt>总保费</dt><dd>{{ price(r.premium) }}</dd></div>
          <div><dt>情景赔款</dt><dd>{{ price(r.payout) }}</dd></div>
          <div><dt>赔款减保费</dt><dd>{{ price(r.net) }}</dd></div>
        </dl>
        <div v-if="authorized && r.below_reference" class="attention">回价低于模型含费参考，请复核费用与条款</div>
      </article>
    </div>
    <p v-if="advice.rows.length">
      按假设合同均价 {{ price(average) }} 元/吨，金额为元。情景测算不保证实际赔款。
    </p>
    <p v-for="u in advice.upgrades" :key="u.from_basis_id">
      <strong>{{ price(tier(u.from_basis_id)) }} → {{ price(tier(u.to_basis_id)) }} 档</strong>
      · 保障价 {{ signed(tier(u.to_basis_id) - tier(u.from_basis_id)) }} 元/吨
      · 总保费 {{ signed(u.premium_difference) }} 元 · 情景赔款 {{ signed(u.payout_difference) }} 元
    </p>
    <details v-if="advice.rows.length" class="advice-detail">
      <summary>{{ advice.upgrades.length ? '升档临界价、' : '' }}{{ showForecast ? '情景对照与' : '' }}比较依据</summary>
      <p v-for="u in advice.upgrades" :key="u.from_basis_id">
        {{ price(tier(u.from_basis_id)) }} → {{ price(tier(u.to_basis_id)) }} 档，当前情景赔款减保费变化
        {{ signed(u.net_difference) }} 元。
        <template v-if="u.lower_price != null && u.upper_price != null">
          仅当 {{ price(u.lower_price) }} &lt; 合同五日均价 &lt; {{ price(u.upper_price) }} 元/吨时，
          新增赔款才超过额外保费。
        </template>
        <template v-else>本组未给出临界区间，请结合条款逐档比较。</template>
      </p>
      <template v-if="showForecast">
        <div class="scenarios">
          <table>
            <caption>报告 V{{ advice.selection_version }} · 各情景赔款（元），价格单位为元/吨</caption>
            <thead>
              <tr>
                <th>保障价</th>
                <th>假设合同均价<br />{{ price(average) }}</th>
                <th>五日预测<br />{{ price(advice.forecast) }}</th>
                <th>前五日均价<br />{{ price(advice.baseline) }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in advice.rows" :key="r.basis_id">
                <td>{{ price(r.guarantee_price) }}</td>
                <td>{{ price(r.payout) }}</td>
                <td>{{ price(r.forecast_payout) }}</td>
                <td>{{ price(r.baseline_payout) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p>预测与前五日均价按分取整后计赔。模型原测算 {{ price(advice.model_tons) }} 吨，按每吨复核回价。预测和复核提示不参与排序。</p>
      </template>
      <p>{{ advice.rule }}</p>
    </details>
  </div>
</template>
<style scoped>
.advice {
  container-type: inline-size;
  font-size: 13px;
  line-height: 1.55;
}
.advice p {
  margin: 0;
}
.advice > :is(div, details, p) + :is(div, details, p),
.advice details p {
  margin-top: 7px;
}
.advice-list {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
article {
  padding: 10px 13px;
  border: 1px solid var(--line);
  border-radius: 8px;
  color: #53677f;
  font-size: 12px;
}
article[data-role="recommended"] {
  border-color: #b7d0f2;
  background: #f1f6ff;
}
article.picked {
  border-color: var(--primary);
  box-shadow: inset 0 0 0 1px var(--primary);
}
article strong {
  font-size: 14px;
  color: var(--ink);
}
article[data-role="recommended"] strong,
.badge, summary {
  color: var(--primary);
}
article b {
  font-size: 22px;
  color: var(--ink);
}
.advice .v-btn {
  min-height: 29px;
  padding: 4px 10px;
  border-radius: 6px;
  color: var(--primary);
  font-size: 13px;
}
dl {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 4px 10px;
  padding: 7px 0;
  margin: 4px 0;
  border-top: 1px solid var(--line);
}
dd {
  font-size: 16px;
  margin: 0;
  font-weight: 650;
  color: var(--ink);
}
.advice .explanation {
  padding: 8px 11px;
  border-radius: 6px;
  background: #eef4fb;
  color: #294c77;
}
.advice .warning {
  background: #fff6e4;
}
.attention,
.advice .warning {
  color: #885012;
}
summary {
  cursor: pointer;
}
.scenarios {
  overflow: auto;
  margin-top: 8px;
}
table {
  width: 100%;
  text-align: right;
  border-collapse: collapse;
  font-variant-numeric: tabular-nums;
}
caption {
  text-align: left;
  margin-bottom: 5px;
}
th, td {
  padding: 5px 8px;
  border-bottom: 1px solid var(--line);
  white-space: nowrap;
}
th {
  background: #f3f6fa;
  font-weight: 550;
}
@container (max-width: 510px) {
  .advice-list {
    grid-template-columns: 1fr;
  }
  article {
    padding: 8px 10px;
  }
}
@media print {
  .advice {
    display: none !important;
  }
}
</style>
