<script setup lang="ts">
import { computed, ref } from 'vue'
import { price, time, keyOf, quoteDeadline, type Proposal } from './v3'
import { feeLabel, useExpiry } from './pilot'
import { trialIssue } from './farmerTrial'
import Icon from './Icon.vue'
import PlanComparison from './PlanComparison.vue'
const props = defineProps<{
  proposal: Proposal
  show?: boolean
  archived?: boolean
  quoteChanged?: boolean
  quoteLabel?: string
  catalogLabel?: string
}>()
const termsOpen = ref(false)
const comparisonOpen = ref(false)
const product = computed(() => props.proposal.product)
const quote = computed(() => props.proposal.quote)
const snapshot = computed(() => props.proposal.comparison)
const issue = computed(() => trialIssue(props.proposal))
const row = computed(() =>
  issue.value ? undefined : snapshot.value.rows.find(
    (r) => r.basis_id === props.proposal.basis_id && r.insured_tons === quote.value.insured_tons,
  ),
)
const clock = useExpiry(() => [quoteDeadline(quote.value)])
const review = computed(() =>
  props.archived || props.quoteChanged || props.proposal.archived || !props.proposal.available,
)
const label = computed(() => {
  if (!row.value) return '原版待核实'
  const fee = feeLabel(row.value, clock.value, props.quoteChanged)
  return review.value ? (fee === '有效报价' ? '原报价' : fee) + ' · 仅供回看' : fee
})
const verification = computed(() => (issue.value ? 'failed' : 'ready'))
function verify() {
  return verification.value
}
defineExpose({ verification, verify })
</script>
<template>
  <section class="v-card v-paper" :class="{ review }">
    <div class="v-row print-only">
      <span class="v-tag">{{ label }}</span>
      <small>{{ keyOf(proposal) }}</small>
    </div>
    <h2 class="print-only">玉米价格险保障建议书</h2>
    <div v-if="!show" class="v-row on-screen">
      <h2>建议书摘要</h2>
      <span v-if="!issue" class="quote-label">{{ quoteLabel || label }}</span>
    </div>
    <p v-if="verification !== 'ready' || !row" role="alert" class="v-warn">
      {{ issue }}
    </p>
    <template v-else>
      <p class="context">
        <span class="print-only">{{ quote.region }}　</span>
        拟售期 {{ quote.sale_period }}　拟售 {{ price(quote.planned_tons) }} 吨
        <span v-if="catalogLabel" class="on-screen">{{ catalogLabel }}</span>
      </p>
      <div class="v-stats">
        <span>
          保障价（元/吨）
          <b>{{ price(product.guarantee_price) }}</b>
        </span>
        <span>
          保障量
          <b>{{ quote.insured_tons }} 吨</b>
        </span>
        <span>
          保费合计
          <b>{{ price(row.premium) }} 元</b>
        </span>
        <span>
          每吨保费（元）
          <b>{{ price(quote.premium_per_ton) }}</b>
        </span>
      </div>
      <!-- 屏幕折叠仅由屏幕样式控制，浏览器直接打印也包含全部原版条款和情景。 -->
      <button v-if="!show" class="fold on-screen" :aria-expanded="termsOpen" @click="termsOpen = !termsOpen">
        <Icon name="chevron" :size="16" />条款与采价日
        <small>{{ product.ticker }} · 五日结算均价</small>
      </button>
      <div class="terms" :class="{ closed: !termsOpen }">
        <h3>{{ product.ticker }} 玉米期货 · 五日结算价算术平均</h3>
        <p class="v-dates">
          <span v-for="(day, i) in product.fixing_dates" :key="day">
            {{ i === 0 || day.slice(0, 4) !== product.fixing_dates[0].slice(0, 4) ? day : day.slice(5) }}
          </span>
        </p>
        <p>
          每吨赔款按保障价减合同均价、再减免赔
          {{ price(product.deductible_per_ton) }} 元计算。差额不为正时不赔，每吨最高赔
          {{ price(product.payout_cap_per_ton) }} 元。当地收购价只影响售粮收入。
        </p>
      </div>
      <button
        v-if="!show" class="fold on-screen" :aria-expanded="comparisonOpen"
        @click="comparisonOpen = !comparisonOpen"
      >
        <Icon name="chevron" :size="16" />原方案情景比较
        <small>假设均价 {{ price(snapshot.settlement_price) }} 元/吨</small>
      </button>
      <div class="saved-comparison" :class="{ closed: !comparisonOpen }">
        <h3>原方案比较 · 假设情景</h3>
        <p>
          合同均价 {{ price(snapshot.settlement_price) }} 元/吨，当地收购价
          {{ price(snapshot.local_price) }} 元/吨。选中档赔款 {{ price(row.payout / quote.insured_tons) }} ×
          {{ quote.insured_tons }} = {{ price(row.payout) }} 元。
        </p>
        <PlanComparison
          :data="snapshot"
          :tons="quote.insured_tons"
          :quote-changed="quoteChanged"
          :review-only="review"
        />
      </div>
      <p class="metadata">
        条款 {{ quote.terms_version }} · 编制于 {{ time(proposal.created_at) }}（北京时间）
        <template v-if="quote.expires_at">· 原有效期至 {{ time(quote.expires_at) }}</template>
      </p>
      <p class="v-warn print-only">
        {{
          row.status === 'trial' ? '试算不构成正式报价。' : ''
        }}本建议书不代表投保确认或赔付承诺。实际保障以保司正式报价和合同条款为准。
      </p>
    </template>
  </section>
</template>
<style scoped>
.v-paper {
  min-width: 0;
  gap: 12px;
}
.v-paper :is(h3, p) {
  margin: 0;
  line-height: 1.55;
}
.v-paper h3 {
  font-size: 15px;
}
.terms,
.saved-comparison {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 8px;
  font-size: 14px;
}
.metadata {
  overflow-wrap: anywhere;
  font-size: 12px;
  color: #52657b;
}
.v-dates {
  gap: 4px 10px;
  font-size: 13px;
}
@media screen {
  .print-only,
  .closed {
    display: none !important;
  }
  .v-paper {
    gap: 11px;
    padding: 18px 20px;
  }
  .quote-label {
    font-size: 13px;
    color: #14634e;
  }
  .review .quote-label {
    color: var(--muted);
  }
  .v-paper .v-stats {
    grid-template-columns: repeat(4, minmax(0, 1fr));
    padding: 14px 0;
    background: #f4f7fc;
    border-radius: 7px;
    gap: 0;
  }
  .v-paper .v-stats span {
    padding: 0;
    background: none;
    border-radius: 0;
    font-size: 12px;
  }
  .v-stats > span + span {
    border-left: 1px solid #dbe3ee;
  }
  .v-paper .v-stats b {
    font-size: 18px;
  }
  .context {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    font-size: 13px;
  }
  .fold,
  .terms,
  .saved-comparison {
    order: 1;
  }
  .fold {
    background: transparent;
    border: 0;
    border-top: 1px solid var(--line);
    padding: 12px 0 2px;
    color: var(--ink);
    font-weight: 550;
    display: flex;
    align-items: center;
    gap: 5px;
  }
  .fold:hover,
  .fold svg {
    color: var(--primary);
  }
  .fold[aria-expanded='true'] svg {
    transform: rotate(90deg);
  }
  .fold small {
    margin-left: auto;
    font-weight: 400;
  }
}
@media screen and (max-width: 525px) {
  .v-paper {
    padding: 14px;
  }
  .v-paper .v-stats {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    row-gap: 14px;
  }
  .v-stats > span:nth-child(3) {
    border: 0;
  }
  .fold {
    flex-wrap: wrap;
  }
}
@media print {
  .on-screen {
    display: none !important;
  }
  .review .v-tag {
    background: #f4f7fc;
    color: #31435b;
  }
  .v-paper {
    display: block !important;
    width: 100%;
    background: white;
    break-inside: auto;
    padding: 0;
    color: #172639;
    border: 0;
    box-shadow: none;
  }
  .v-paper > * {
    margin-bottom: 9px !important;
  }
  .v-paper :is(h3, p) {
    font-size: 10pt;
  }
  .v-paper .v-stats {
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 6px;
  }
  .v-paper .v-stats span {
    padding: 6px;
    font-size: 9pt;
  }
  .v-paper .v-stats b {
    font-size: 13pt;
  }
  .saved-comparison {
    display: block;
  }
  .saved-comparison > * {
    margin-block: 5px !important;
  }
}
</style>
