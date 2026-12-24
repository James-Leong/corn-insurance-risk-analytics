<script setup lang="ts">
import { computed } from 'vue'
import { price, quoteDeadline, time, type Comparison, type ComparisonRow } from './v3'
import { feeLabel, limitText, rowKey, useExpiry } from './pilot'
const props = defineProps<{
  data: Comparison
  tons: number
  internal?: boolean
  quoteChanged?: boolean
  reviewOnly?: boolean
}>()
const differentLimits = computed(() =>
  new Set(props.data.rows.filter((r) => r.basis_id).map((r) => limitText(r.product))).size > 1,
)
const now = useExpiry(() => props.data.rows.map(quoteDeadline))
const baseline = computed(() =>
  props.data.rows.find((r) => r.basis_id === props.data.selected_basis_id && r.insured_tons === props.tons),
)
const differences = computed(() =>
  baseline.value
    ? props.data.rows.filter(
        (r) => r.basis_id && r.insured_tons === props.tons && r.basis_id !== baseline.value?.basis_id,
      )
    : [],
)
function signed(n: number | null) {
  return n == null ? '—' : (n > 0 ? '+' : '') + price(n)
}
function expiry(row: ComparisonRow) {
  return row.expires_at ? time(row.expires_at) : ''
}
function label(row: ComparisonRow) {
  const text = feeLabel(row, now.value, props.quoteChanged && row === baseline.value)
  return props.reviewOnly && text === '有效报价' ? '原报价 · 仅供回看' : text
}
</script>
<template>
  <div class="plan-summary">
    <div class="plan-scroll" tabindex="0" role="region" aria-label="各档保障与保费比较">
      <table data-testid="plan-comparison">
        <thead>
          <tr>
            <th>保障价（元/吨）</th>
            <th>量（吨）</th>
            <th>保费</th>
            <th>计费状态</th>
            <th>赔款</th>
            <th>赔款减保费</th>
            <th>全量按当地价试算</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="r in data.rows"
            :key="rowKey(r)"
            :data-basis="r.basis_id || ''"
            :data-tons="r.insured_tons"
            :class="{ preferred: r === baseline }"
          >
            <td>
              {{ r.basis_id ? price(r.guarantee_price) : '不投保' }}
              <strong class="mark" v-if="r === baseline" aria-label="选中">✓</strong>
              <small v-if="differentLimits && r.basis_id">{{ limitText(r.product) }}</small>
            </td>
            <td>{{ r.insured_tons }}</td>
            <td>
              {{ price(r.premium) }}
              <small v-if="r.trial_premium != null && r.trial_premium !== r.premium">
                试算 {{ price(r.trial_premium) }}
              </small>
            </td>
            <td class="state">
              <span :class="{ firm: label(r) === '有效报价' }">
                {{ r.basis_id ? label(r) : '—' }}
              </span>
              <small v-if="expiry(r)" class="until" :title="expiry(r)">至 {{ expiry(r) }}</small>
            </td>
            <td>{{ price(r.payout) }}</td>
            <td>{{ price(r.net) }}</td>
            <td>{{ price(r.total) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-if="baseline && differences.length" class="deltas" data-testid="plan-deltas">
      <strong>与 {{ price(baseline.guarantee_price) }} 档同保 {{ tons }} 吨相比</strong>
      <span v-for="r in differences" :key="rowKey(r)">
        {{ price(r.guarantee_price) }} 档　保费差 {{ signed(r.premium_difference) }}　赔款差
        {{ signed(r.payout_difference) }} 元
      </span>
      <small v-if="differences.some((r) => r.premium_difference == null)">
        未同时取得同类计费结果的档位，不计算保费差。
      </small>
    </div>
    <small class="legend">
      金额单位为元。全量试算 = 当地收购价 × {{ price(data.planned_tons) }} 吨 + 赔款 −
      保费，未计锁价合同及生产成本。仅试算采用目录单价，“—”表示无可比数据。
    </small>
    <details v-if="internal" class="records">
      <summary>各档计费来源及有效期（北京时间）</summary>
      <p v-for="r in data.rows.filter((r) => r.basis_id)" :key="rowKey(r)">
        {{ price(r.guarantee_price) }} 档 · {{ r.insured_tons }} 吨 · {{ label(r) }}　
        {{
          r.official_quote_id
            ? '保司报价 ' + r.official_quote_id
            : r.source_id
              ? '来源 ' + r.source_id
              : '尚无计费来源'
        }}
        <template v-if="r.quote_id">· 计费记录 {{ r.quote_id }}</template>
        <template v-if="r.issued_at">· {{ time(r.issued_at) }}</template>
        <template v-if="r.expires_at">至 {{ time(r.expires_at) }}</template>
      </p>
    </details>
  </div>
</template>
<style scoped>
.plan-summary {
  min-width: 0;
  display: grid;
  gap: 9px;
  color: #233952;
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}
.plan-scroll {
  overflow: auto;
  min-width: 0;
}
table {
  width: 100%;
  border-collapse: collapse;
  font-size: inherit;
  white-space: nowrap;
}
th,
td {
  padding: 6px 5px;
  text-align: right;
  line-height: 1.42;
  border-bottom: 1px solid #dce4ee;
}
th {
  background: #f3f6fa;
  color: #495d74;
  font-weight: 550;
  font-size: 12px;
}
td:first-child,
th:first-child {
  text-align: left;
}
td small {
  display: block;
  font-size: 11px;
  font-weight: 400;
}
.state {
  text-align: right;
  line-height: 1.3;
  color: #685322;
}
.state small {
  white-space: normal;
  margin-left: auto;
}
.firm {
  color: #0a7058;
}
.preferred {
  background: var(--v-soft, #edf4ff);
  color: var(--v-primary, #2456a6);
  font-weight: 650;
}
.deltas {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  column-gap: 18px;
  row-gap: 4px;
  background: var(--v-soft, #edf4ff);
  padding: 9px 11px;
  border-radius: 6px;
}
.legend,
.deltas small,
.records {
  font-size: 12px;
  color: #52657b;
  line-height: 1.5;
}
.records {
  overflow-wrap: anywhere;
}
.records summary {
  cursor: pointer;
  color: var(--v-primary, #2456a6);
}
.records p {
  margin: 4px 0;
}
.mark {
  padding-left: 4px;
}
@media screen and (min-width: 931px) and (max-height: 850px) {
  th,
  td {
    padding: 4px 5px;
  }
  .plan-summary {
    gap: 6px;
  }
  .deltas {
    padding: 6px 8px;
    column-gap: 12px;
  }
}
@media print {
  .plan-summary {
    font-size: 9pt;
    gap: 4px;
  }
  .plan-scroll {
    overflow: visible;
  }
  table {
    white-space: normal;
  }
  th,
  td {
    font-size: 9pt;
    padding: 3px;
    break-inside: avoid;
  }
  .records {
    display: none !important;
  }
  .legend,
  .deltas,
  .deltas small,
  td small {
    font-size: 8pt;
  }
  .deltas {
    padding: 4px;
  }
}
</style>
