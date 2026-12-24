<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { amount, type Report } from './pricingV6'
import Icon from './Icon.vue'

const props = defineProps<{ report: Report }>()
const band = computed(() => props.report.result.band)
const paths = computed(() => props.report.result.examples)
const mode = ref<'band' | 'path'>('band')
const index = ref(0)
const path = computed(() => paths.value[index.value])
const last = computed(() => props.report.input.observation_days)
const day = ref(last.value)
const point = computed(() => band.value[day.value])
const chart = ref<SVGSVGElement>()
const width = ref(720)
let observer: ResizeObserver | undefined
onMounted(() => {
  observer = new ResizeObserver(([entry]) => (width.value = Math.max(250, entry.contentRect.width)))
  observer.observe(chart.value!)
})
onBeforeUnmount(() => observer?.disconnect())
const bounds = computed(() => {
  const values =
    mode.value === 'band' ? band.value.flatMap((p) => [p.low, p.high]) : path.value.prices
  const low = Math.min(...values),
    high = Math.max(...values)
  const pad = Math.max((high - low) * 0.12, Math.max(0.01, high * 0.001))
  return { low: Math.max(0, low - pad), high: high + pad }
})
const left = computed(() => Math.max(56, amount(bounds.value.high).length * 7 + 16))
const x = (n: number) => left.value + ((width.value - left.value - 18) * n) / last.value
const y = (v: number) =>
  12 + ((bounds.value.high - v) / (bounds.value.high - bounds.value.low)) * 146
const line = (values: number[]) => values.map((v, i) => x(i) + ',' + y(v)).join(' ')
const median = computed(() => line(band.value.map((p) => p.median)))
const envelope = computed(
  () =>
    line(band.value.map((p) => p.high)) +
    ' ' +
    [...band.value]
      .reverse()
      .map((p) => x(p.day) + ',' + y(p.low))
      .join(' '),
)
const labels = computed(() => {
  const slots = Math.max(1, Math.floor((width.value - left.value - 18) / 50))
  const step =
    [1, 2, 3, 5, 10, 15, 20, 30, 45, 60, 90, 126, 252].find((n) => n * slots >= last.value) ??
    last.value
  const days = [0]
  for (let i = step; i < last.value && x(last.value) - x(i) >= 42; i += step) days.push(i)
  return [...days, last.value]
})
const levels = computed(() =>
  Array.from(
    { length: 5 },
    (_, i) => bounds.value.low + ((bounds.value.high - bounds.value.low) * i) / 4,
  ),
)
const price = computed(() =>
  mode.value === 'band' ? point.value.median : path.value.prices[day.value],
)
const strike = computed(() => props.report.input.strike_price)
function inspect(event: PointerEvent) {
  const local = event.clientX - chart.value!.getBoundingClientRect().left
  day.value = Math.max(
    0,
    Math.min(
      last.value,
      Math.round(((local - left.value) / (x(last.value) - left.value)) * last.value),
    ),
  )
}
</script>
<template>
  <section class="pv-card pv-chart">
    <div class="pv-row">
      <h3>
        价格分布
        <small>元/{{ report.market.unit }}</small>
      </h3>
      <div class="pv-switch">
        <button :aria-pressed="mode === 'band'" @click="mode = 'band'">价格区间</button>
        <button :aria-pressed="mode === 'path'" @click="mode = 'path'">模拟路径</button>
      </div>
    </div>
    <div class="pv-row pv-marks">
      <div v-if="mode === 'band'" class="pv-legend">
        <span class="range">P5 – P95</span>
        <span>中位数</span>
      </div>
      <div v-else class="pv-row pv-path">
        <button aria-label="上一条路径" :disabled="index === 0" @click="index--">
          <Icon name="chevron" :size="15" />
        </button>
        <b>路径 {{ index + 1 }} / {{ paths.length }}</b>
        <button aria-label="下一条路径" :disabled="index === paths.length - 1" @click="index++">
          <Icon name="chevron" :size="15" />
        </button>
      </div>
      <small class="pv-strike">
        保障价 {{ amount(strike)
        }}{{ strike < bounds.low || strike > bounds.high ? '（图外）' : '' }}
      </small>
    </div>
    <svg
      ref="chart"
      :viewBox="'0 0 ' + width + ' 188'"
      role="slider"
      aria-label="查看交易日价格"
      aria-valuemin="0"
      :aria-valuemax="last"
      :aria-valuenow="day"
      :aria-valuetext="'第 ' + day + ' 日 ' + amount(price)"
      tabindex="0"
      @pointermove="inspect"
      @pointerdown="inspect"
      @keydown.left.prevent="day = Math.max(0, day - 1)"
      @keydown.right.prevent="day = Math.min(last, day + 1)"
      @keydown.home.prevent="day = 0"
      @keydown.end.prevent="day = last"
    >
      <g v-for="level in levels" :key="level">
        <line :x1="left" :x2="x(last)" :y1="y(level)" :y2="y(level)" stroke="#e5ebe9" />
        <text :x="left - 9" :y="y(level) + 4" text-anchor="end">{{ amount(level) }}</text>
      </g>
      <text v-for="i in labels" :key="i" :x="x(i)" y="181" text-anchor="middle">
        {{ i === 0 ? '估值日' : 'T+' + i }}
      </text>
      <polygon v-if="mode === 'band'" :points="envelope" fill="#c3e9df" opacity=".8" />
      <line
        v-if="strike >= bounds.low && strike <= bounds.high"
        :x1="left"
        :x2="x(last)"
        :y1="y(strike)"
        :y2="y(strike)"
        stroke="#b0751a"
        stroke-dasharray="6 4"
        stroke-width="1.6"
      />
      <polyline
        :points="mode === 'band' ? median : line(path.prices)"
        fill="none"
        stroke="#087863"
        stroke-width="2.4"
        stroke-linejoin="round"
      />
      <line :x1="x(day)" :x2="x(day)" y1="8" y2="158" stroke="#48766a" stroke-dasharray="3 4" />
      <circle
        v-if="mode === 'band'"
        v-for="v in [point.low, point.high]"
        :cx="x(day)"
        :cy="y(v)"
        r="3.5"
        fill="#6cbda9"
      />
      <circle
        :cx="x(day)"
        :cy="y(price)"
        r="4.5"
        fill="#087863"
        stroke="white"
        stroke-width="1.5"
      />
    </svg>
    <div class="pv-readout">
      <b>{{ day === 0 ? '估值日' : '第 ' + day + ' 日' }}</b>
      <template v-if="mode === 'band'">
        <span>
          P5　
          <b>{{ amount(point.low) }}</b>
        </span>
        <span>
          P50　
          <b>{{ amount(point.median) }}</b>
        </span>
        <span>
          P95　
          <b>{{ amount(point.high) }}</b>
        </span>
      </template>
      <template v-else>
        <span>
          价格
          <b>{{ amount(price) }}</b>
        </span>
        <span>
          路径赔款 A
          <b>{{ amount(path.payout_a) }} 元</b>
        </span>
        <span>
          B
          <b>{{ amount(path.payout_b) }} 元</b>
        </span>
      </template>
    </div>
    <small>
      {{
        mode === 'band'
          ? '各交易日的理论价格分位数，区间覆盖风险中性分布的中间 90%。'
          : '路径赔款为单条模拟的整单金额，未贴现、未加费。切换路径不影响保费。'
      }}
      估值日不参与采价。
    </small>
  </section>
</template>
