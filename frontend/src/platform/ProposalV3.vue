<script setup lang="ts">
import { computed } from 'vue'
import { price, time, keyOf, type Proposal } from './v3'
import { feeLabel, useExpiry, snapshotIssue } from './pilot'
import PlanComparison from './PlanComparison.vue'
const props = defineProps<{ proposal: Proposal; show?: boolean; archived?: boolean }>()
const product = computed(() => props.proposal.product)
const quote = computed(() => props.proposal.quote)
const snapshot = computed(() => props.proposal.comparison)
const row = computed(() =>
  snapshot.value?.rows?.find(
    (r) => r.basis_id === props.proposal.basis_id && r.insured_tons === quote.value.insured_tons,
  ),
)
const clock = useExpiry(() => [quote.value.expires_at])
const issue = computed(() => snapshotIssue(props.proposal))
const verification = computed(() => (issue.value ? 'failed' : 'ready'))
function verify() {
  return verification.value
}
defineExpose({ verification, verify })
</script>
<template>
  <section class="v-card v-paper">
    <div class="v-row">
      <span class="v-tag">
        {{ row ? feeLabel(row, clock) : '原版待核实'
        }}{{ archived || !proposal.available ? ' · 仅供回看' : '' }}
      </span>
      <small>{{ keyOf(proposal) }}</small>
    </div>
    <h2>玉米价格险保障建议书</h2>
    <p v-if="verification !== 'ready' || !row" role="alert" class="v-warn">
      {{ issue }}
    </p>
    <template v-else>
      <p>{{ quote.region }}　拟售期 {{ quote.sale_period }}　拟售 {{ price(quote.planned_tons) }} 吨</p>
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
      <div class="saved-comparison" :class="{ printOnly: show }">
        <h3>原方案比较 · 假设情景</h3>
        <p>
          合同均价 {{ price(snapshot.settlement_price) }} 元/吨，当地收购价
          {{ price(snapshot.local_price) }} 元/吨。选中档赔款 {{ price(row.payout / quote.insured_tons) }} ×
          {{ quote.insured_tons }} = {{ price(row.payout) }} 元。
        </p>
        <PlanComparison :data="snapshot" :tons="quote.insured_tons" />
      </div>
      <p class="metadata">
        条款 {{ quote.terms_version }} · 编制于 {{ time(proposal.created_at) }}（北京时间）
        <template v-if="quote.expires_at">· 原有效期至 {{ time(quote.expires_at) }}</template>
      </p>
      <p class="v-warn">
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
  .printOnly {
    display: none;
  }
}
@media print {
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
