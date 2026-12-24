<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'
import PricingV6Chart from './PricingV6Chart.vue'
import { amount, checkReport, pricingApi, timestamp, type Report } from './pricingV6'
import type { Cost, Evaluation } from './pricingV6Pilot'

const props = defineProps<{ report: Evaluation; projectId: string }>()
const busy = ref(false)
const error = ref('')
const detail = ref<Report>()
const controller = new AbortController()
onBeforeUnmount(() => controller.abort())
async function inspect(r: Cost, lower: boolean) {
  const e = props.report
  const id = lower ? r.lower_report_id : r.report_id
  detail.value = undefined
  error.value = ''
  busy.value = true
  try {
    const data = await pricingApi(props.projectId, controller.signal).detail(id)
    checkReport(data, props.projectId, {
      instrument_id: e.market.instrument_id,
      strike_price: lower ? r.lower_strike : r.guarantee_price,
      quantity: e.quantity,
      observation_days: e.fixing_dates.length,
      expense_rate: e.expense_rate,
      risk_free_rate: e.risk_free_rate,
    })
    if (
      data.report_id !== id ||
      data.model_version !== e.model_version ||
      data.market.symbol !== e.market.symbol ||
      data.market.as_of !== e.market.as_of ||
      data.market.initial_price !== e.market.initial_price ||
      data.market.volatility !== e.market.volatility ||
      data.result.a.premium !== (lower ? r.lower_premium : r.upper_premium) ||
      data.result.a.pure_premium !== (lower ? r.lower_pure_premium : r.upper_pure_premium)
    )
      throw new Error('原始报告与测算快照不一致，请核对报告。')
    detail.value = data
  } catch (e) {
    error.value = e instanceof Error ? e.message : '无法读取原始报告。'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <details class="pe-details">
    <summary>原始报告与计算明细</summary>
    <div class="pe-stack">
      <p>
        每档按全期均价责任，分别按保障价和扣除每吨上限后的价格测算。两份 A
        规则整单金额相减，再除以保障量。含费参考按纯保费除以（1 − 费用占比）计算。
      </p>
      <div class="pe-scroll">
        <table>
          <thead>
            <tr>
              <th>保障档</th>
              <th>计算价格（元/吨）</th>
              <th>整单纯保费（元）</th>
              <th>整单含费（元）</th>
              <th>原始报告</th>
            </tr>
          </thead>
          <tbody v-for="r in report.items" :key="r.basis_id">
            <tr v-for="lower in [false, true]" :key="String(lower)">
              <th>{{ r.guarantee_price }}</th>
              <td>{{ lower ? r.lower_strike : r.guarantee_price }}</td>
              <td>{{ amount(lower ? r.lower_pure_premium : r.upper_pure_premium) }}</td>
              <td>{{ amount(lower ? r.lower_premium : r.upper_premium) }}</td>
              <td>
                <button
                  class="pe-btn"
                  :disabled="busy"
                  :title="lower ? r.lower_report_id : r.report_id"
                  @click="inspect(r, lower)"
                >
                  查看报告 · {{ (lower ? r.lower_report_id : r.report_id).slice(-8) }}
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="busy" role="status">正在核对原始报告…</p>
      <p v-if="error" role="alert" class="pe-warning">{{ error }}</p>
      <div v-if="detail" :key="detail.report_id" class="pv6">
        <header class="pe-row">
          <strong
            >{{ detail.market.symbol }} · {{ detail.input.strike_price }} 元/吨 ·
            {{ timestamp(detail.calculated_at) }}</strong
          >
          <button @click="detail = undefined">收起报告</button>
        </header>
        <p>
          报告编号 {{ detail.report_id }}　{{ detail.market.source_label }}　模型版本
          {{ detail.model_version }}
        </p>
        <PricingV6Chart :report="detail" />
      </div>
    </div>
  </details>
</template>
