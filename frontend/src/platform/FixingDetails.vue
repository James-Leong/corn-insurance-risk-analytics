<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { Comparison } from './v3'

const props = defineProps<{
  fixings: Comparison['fixings']
  ticker: string
  average: number
}>()

const opener = ref<HTMLButtonElement>()
const dialog = ref<HTMLDialogElement>()
const visible = ref(false)
const month = ref('')
const page = ref(1)
const pageSize = 5
const prices = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 6 })
const monthName = (date: string) => date.slice(0, 4) + '年' + Number(date.slice(5, 7)) + '月'
const dayName = (date: string) => monthName(date) + Number(date.slice(-2)) + '日'

async function open() {
  month.value = ''
  page.value = 1
  visible.value = true
  await nextTick()
  dialog.value?.showModal()
}

function close() {
  dialog.value?.close()
  visible.value = false
  opener.value?.focus({ preventScroll: true })
}

watch(props, () => {
  if (visible.value) close()
}, { deep: true })

// 只筛选表格。均价来自试算结果，走势图始终使用合同全部采价记录。
const days = computed(() => props.fixings ?? [])
const longPeriod = computed(() => days.value.length > pageSize)
const averageText = computed(() => {
  if (longPeriod.value && Math.round(props.average * 100) / 100 !== props.average)
    return '约 ' + props.average.toLocaleString('zh-CN', { maximumFractionDigits: 2 })
  return prices.format(props.average)
})
const months = computed(() => [...new Set(days.value.map(f => f.date.slice(0, 7)))])
const filtered = computed(() => days.value.filter(f => f.date.startsWith(month.value)))
const pages = computed(() => Math.ceil(filtered.value.length / pageSize))
const rows = computed(() => filtered.value.slice((page.value - 1) * pageSize, page.value * pageSize))

const chart = computed(() => {
  const data = days.value
  const first = data[0].date
  const last = data[data.length - 1].date
  const start = Date.parse(first)
  const span = Date.parse(last) - start
  const values = data.map(f => f.price)
  const high = Math.max(...values)
  const low = Math.min(...values)
  const points = data.map(({ date, price }) => ({
    x: span ? 100 * (Date.parse(date) - start) / span : 50,
    y: high === low ? 50 : 100 * (high - price) / (high - low),
  }))
  return { first, last, high, low, points, line: points.map(p => p.x + ',' + p.y).join(' ') }
})
</script>

<template>
  <button
    v-if="days.length"
    ref="opener"
    type="button"
    class="open"
    aria-haspopup="dialog"
    @click="open"
  >查看每日价格</button>
  <dialog
    v-if="visible && days.length"
    ref="dialog"
    aria-label="合同采价明细"
    @cancel.prevent="close"
  >
    <header>
      <h2>合同采价明细</h2>
      <button type="button" autofocus @click="close">关闭</button>
    </header>
    <div class="summary">
      <div>合同均价 <strong>{{ averageText }}</strong> 元/吨</div>
      玉米期货 {{ ticker }} · 共计入 {{ days.length }} 天
    </div>
    <figure aria-label="合同全部采价日的结算价走势（元/吨）">
      <div class="plot" :class="{ flat: chart.high === chart.low }">
        <div class="scale">
          <span>{{ prices.format(chart.high) }}</span>
          <span v-if="chart.low !== chart.high">{{ prices.format(chart.low) }}</span>
        </div>
        <svg aria-hidden="true">
          <svg viewBox="0 0 100 100" preserveAspectRatio="none">
            <polyline :points="chart.line" vector-effect="non-scaling-stroke" />
          </svg>
          <template v-if="!longPeriod">
            <circle v-for="(p, i) in chart.points" :key="i" :cx="p.x + '%'" :cy="p.y + '%'" r="4" />
          </template>
        </svg>
      </div>
      <figcaption>
        {{ dayName(chart.first) }}
        <template v-if="chart.first !== chart.last"> 至 {{ dayName(chart.last) }}</template>
      </figcaption>
    </figure>
    <div v-if="longPeriod" class="lookup">
      <label v-if="months.length > 1">
        查看月份
        <select v-model="month" @change="page = 1">
          <option value="">全部月份</option>
          <option v-for="m in months" :key="m" :value="m">{{ monthName(m) }}</option>
        </select>
      </label>
      仅查看明细，合同均价和赔款不变。
    </div>
    <table aria-label="每日价格">
      <thead>
        <tr><th scope="col">采价日期</th><th scope="col">结算价（元/吨）</th></tr>
      </thead>
      <tbody>
        <tr v-for="f in rows" :key="f.date">
          <td>{{ f.date }}</td><td>{{ prices.format(f.price) }}</td>
        </tr>
      </tbody>
    </table>
    <div v-if="pages > 1" class="pager">
      <button type="button" :disabled="page === 1" @click="page--">上一页</button>
      <span role="status">第 {{ page }} / {{ pages }} 页</span>
      <button type="button" :disabled="page === pages" @click="page++">下一页</button>
    </div>
  </dialog>
</template>

<style scoped>
button.open[aria-haspopup] {
  min-height: 44px;
  color: #174a96;
  border: 0;
  background: transparent;
  font-size: 16px;
  padding: 0;
  font-weight: 650;
  white-space: nowrap;
}
button.open:hover {
  text-decoration: underline;
}
dialog {
  --pad: clamp(12px, 4vw, 24px);
  --height: clamp(52px, 10dvh, 100px);
  width: min(540px, 96vw);
  max-width: none;
  max-height: 96dvh;
  margin: auto;
  padding: 0 var(--pad) var(--pad);
  border: 0;
  border-radius: 16px;
  color: #1c365b;
  background: white;
  font-size: clamp(16px, 4vw, 18px);
  line-height: 1.4;
  text-align: left;
  overscroll-behavior: contain;
}
dialog::backdrop {
  background: #0e203566;
}
header, .pager, .lookup label {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
header {
  position: sticky;
  top: 0;
  padding: 8px 0;
  background: white;
  z-index: 1;
}
header h2 {
  font-size: 1.3em;
}
dialog button, dialog select {
  border: 1px solid #b6c9df;
  background: white;
  color: #174a96;
  border-radius: 8px;
  padding: 5px 12px;
  min-height: 44px;
  font-size: 16px;
  font-weight: 600;
}
.summary {
  padding: 10px 14px;
  border-radius: 10px;
  background: #edf4ff;
}
.summary strong {
  color: #174a96;
  font-size: 1.55em;
}
figure, .lookup {
  color: #425c74;
  margin: 14px 0;
  font-size: clamp(14px, 3.8vw, 16px);
}
.plot {
  display: grid;
  grid-template-columns: auto 1fr;
  align-items: center;
  gap: 12px;
  padding-right: 6px;
}
.scale {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  height: calc(var(--height) + 1.4em);
  text-align: right;
}
.flat .scale {
  justify-content: center;
}
.plot > svg {
  width: 100%;
  height: var(--height);
  border-block: 1px dashed #cbd8e6;
  box-sizing: content-box;
  fill: #245cad;
}
.plot svg {
  overflow: visible;
}
polyline {
  fill: none;
  stroke: #245cad;
  stroke-width: 2.5;
  stroke-linejoin: round;
}
figcaption {
  text-align: center;
}
.lookup label {
  margin-bottom: 4px;
  font-size: 16px;
}
table {
  width: 100%;
  border-collapse: collapse;
}
th, td {
  padding: clamp(5px, 1dvh, 9px) 8px;
  text-align: left;
  border-bottom: 1px solid #e0e8f1;
}
th {
  background: #f3f6fa;
  font-size: .94em;
}
th:last-child, td:last-child {
  text-align: right;
}
td:last-child {
  font-weight: 650;
}
.pager {
  margin-top: 12px;
  font-size: 16px;
}
@media (max-height: 660px) {
  dialog { --height: 44px; }
  header, th, td { padding-block: 4px; }
  .summary { padding: 6px 8px; }
  figure, .lookup { margin-block: 7px; }
  .pager { margin-top: 6px; }
}
@media print {
  dialog, dialog::backdrop, button.open {
    display: none !important;
  }
}
</style>
