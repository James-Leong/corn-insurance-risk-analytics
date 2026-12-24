<script setup lang="ts">
import { computed, ref, watch, onMounted, onBeforeUnmount } from 'vue'
import type { FutureObservation } from './decisionTypes'
import { price } from './v3'
const props = defineProps<{ history: FutureObservation[]; ticker: string; guarantee?: number }>()
const period = ref(60)
const chart = ref<SVGSVGElement>()
const width = ref(740),
  height = ref(256)
let observer: ResizeObserver | undefined
onMounted(() => {
  observer = new ResizeObserver(([entry]) => {
    width.value = Math.max(240, entry.contentRect.width)
    height.value = Math.max(202, entry.contentRect.height)
  })
  if (chart.value) observer.observe(chart.value)
})
onBeforeUnmount(() => observer?.disconnect())
const valid = (n: number | null | undefined): n is number => n != null && Number.isFinite(n)
const points = computed(() =>
  props.history.slice(-period.value).map((row, i, all) => {
    // 计算展示区起点的均线时也使用此前的交易日。窗口缺一天就断开。
    const end = props.history.length - all.length + i + 1
    const window = props.history
      .slice(Math.max(end - 5, 0), end)
      .map((r) => r.settle_price)
      .filter(valid)
    return { ...row, mean: window.length === 5 ? window.reduce((a, b) => a + b, 0) / 5 : null }
  }),
)
const cursor = ref<number>()
watch(points, () => (cursor.value = undefined))
const selected = computed(() => points.value[cursor.value ?? points.value.length - 1])
const prices = computed(() =>
  [...points.value.flatMap((r) => [r.settle_price, r.mean]), props.guarantee].filter(valid),
)
const axis = computed(() => {
  if (!prices.value.length) return []
  const min = Math.min(...prices.value),
    max = Math.max(...prices.value)
  const rough = Math.max((max - min) / 4, 0.01)
  const power = 10 ** Math.floor(Math.log10(rough))
  const step = ([1, 2, 2.5, 5, 10].find((n) => n * power >= rough) ?? 10) * power
  const low = Math.floor((min - step * 0.18) / step) * step
  const count = Math.ceil((max + step * 0.18 - low) / step)
  return Array.from({ length: count + 1 }, (_, i) => low + i * step)
})
const top = 13,
  left = 52
const right = computed(() => width.value - 13)
const bottom = computed(() => height.value - 26)
const plotBottom = computed(() => Math.round(bottom.value * 0.7))
const peak = computed(() => Math.max(0, ...points.value.map((row) => row.volume).filter(valid)))
const x = (i: number) =>
  left + (right.value - left) * (points.value.length === 1 ? 0.5 : i / Math.max(1, points.value.length - 1))
const y = (v: number) =>
  plotBottom.value - ((plotBottom.value - top) * (v - axis.value[0])) / (axis.value.at(-1)! - axis.value[0])
const ticks = computed(() => {
  const count = Math.min(points.value.length, Math.max(2, Math.floor(width.value / 110)))
  return Array.from({ length: count }, (_, i) =>
    Math.round((i * (points.value.length - 1)) / Math.max(count - 1, 1)),
  )
})
function line(key: 'settle_price' | 'mean') {
  let d = '',
    gap = true
  points.value.forEach((p, i) => {
    const value = p[key]
    if (!valid(value)) {
      gap = true
      return
    }
    d += (gap ? 'M' : 'L') + x(i) + ',' + y(value)
    gap = false
  })
  return d
}
const settleLine = computed(() => line('settle_price'))
const meanLine = computed(() => line('mean'))
const area = computed(() =>
  points.value.every((r) => valid(r.settle_price))
    ? settleLine.value + 'L' + right.value + ',' + plotBottom.value + 'H' + left + 'Z'
    : '',
)
const barHeight = (n: number) => (peak.value ? (n / peak.value) * (bottom.value - plotBottom.value - 12) : 0)
function position(i: number) {
  cursor.value = Math.min(points.value.length - 1, Math.max(0, i))
}
function inspect(e: PointerEvent) {
  if (!chart.value) return
  const ratio = (e.clientX - chart.value.getBoundingClientRect().left - left) / (right.value - left)
  position(Math.round(ratio * (points.value.length - 1)))
}
</script>
<template>
  <div class="trend">
    <header>
      <h2>
        {{ ticker.toUpperCase() }} 结算走势
        <span>元/吨</span>
      </h2>
      <div class="period" role="group" aria-label="走势区间">
        <button v-for="n in [20, 60, 120]" :key="n" :aria-pressed="period === n" @click="period = n">
          {{ n }} 交易日
        </button>
      </div>
    </header>
    <div class="legend" v-if="selected">
      <time>{{ selected.date }}</time>
      <span v-if="valid(guarantee)" style="color: #a64622"
        >保障价 <b>{{ price(guarantee) }}</b></span
      >
      <span>
        <i />
        结算价
        <b>{{ price(selected.settle_price) }}</b>
      </span>
      <span>
        <i class="mean" />
        5 日均线
        <b>{{ price(selected.mean) }}</b>
      </span>
      <span>
        <i class="vol" />
        成交量
        <b>{{ price(selected.volume) }}</b>
        手
      </span>
    </div>
    <div class="canvas">
      <svg
        ref="chart"
        :viewBox="'0 0 ' + width + ' ' + height"
        role="slider"
        tabindex="0"
        :aria-label="ticker.toUpperCase() + ' 历史结算价与成交量，左右键查看交易日'"
        :aria-valuemin="1"
        :aria-valuemax="points.length"
        :aria-valuenow="(cursor ?? points.length - 1) + 1"
        :aria-valuetext="
          selected?.date +
          ' 结算价 ' +
          price(selected?.settle_price) +
          ' 元/吨，成交量 ' +
          price(selected?.volume) +
          ' 手'
        "
        @pointermove="inspect"
        @pointerdown="inspect"
        @pointerleave="cursor = undefined"
        @blur="cursor = undefined"
        @keydown.left.prevent="position((cursor ?? points.length - 1) - 1)"
        @keydown.right.prevent="position((cursor ?? points.length - 1) + 1)"
        @keydown.home.prevent="position(0)"
        @keydown.end.prevent="position(points.length - 1)"
      >
        <defs>
          <linearGradient id="settle-fill" x1="0" y1="0" x2="0" y2="1">
            <stop stop-color="#3376c4" stop-opacity=".18" />
            <stop offset="1" stop-color="#3376c4" stop-opacity=".015" />
          </linearGradient>
        </defs>
        <template v-if="axis.length">
          <g v-for="a in axis" :key="a">
            <line :x1="left" :x2="right" :y1="y(a)" :y2="y(a)" stroke="#dfe9e7" stroke-dasharray="3 3" />
            <text :x="left - 9" :y="y(a) + 4" text-anchor="end">{{ price(a) }}</text>
          </g>
          <path :d="area" fill="url(#settle-fill)" />
          <line
            v-if="valid(guarantee)"
            data-testid="guarantee-line"
            :x1="left"
            :x2="right"
            :y1="y(guarantee)"
            :y2="y(guarantee)"
            stroke="#ba5428"
            stroke-width="1.7"
            stroke-dasharray="6 4"
          />
          <path :d="settleLine" stroke="#2456a6" fill="none" stroke-width="2.3" stroke-linejoin="round" />
          <path :d="meanLine" stroke="#c17b24" fill="none" stroke-width="1.75" stroke-linejoin="round" />
          <g v-if="selected">
            <line
              :x1="x(cursor ?? points.length - 1)"
              :x2="x(cursor ?? points.length - 1)"
              :y1="top"
              :y2="bottom"
              stroke="#78a097"
              stroke-dasharray="4 3"
            />
            <circle
              v-if="valid(selected.settle_price)"
              :cx="x(cursor ?? points.length - 1)"
              :cy="y(selected.settle_price)"
              r="5"
              fill="#2456a6"
              stroke="white"
              stroke-width="2"
            />
          </g>
        </template>
        <text v-else :x="width / 2" :y="plotBottom / 2" text-anchor="middle">所选区间无可用结算价</text>
        <g v-for="(p, i) in points" :key="p.date">
          <line
            v-if="valid(p.volume)"
            :x1="x(i)"
            :x2="x(i)"
            :y1="bottom"
            :y2="bottom - barHeight(p.volume)"
            :stroke-width="Math.min(12, ((right - left) / points.length) * 0.64)"
            :stroke="cursor === i ? '#428496' : '#a3c3cd'"
          />
        </g>
        <text :x="left - 9" :y="plotBottom + 20" text-anchor="end">
          {{ peak ? price(peak / 10000) : '—' }}
        </text>
        <text :x="left - 9" :y="plotBottom + 36" text-anchor="end">万手</text>
        <line :x1="left" :x2="right" :y1="bottom" :y2="bottom" stroke="#e1e9e7" />
        <text
          v-for="(i, j) in ticks"
          :key="i"
          :x="x(i)"
          :y="bottom + 19"
          :text-anchor="j === 0 ? 'start' : j === ticks.length - 1 ? 'end' : 'middle'"
        >
          {{ points[i].date.slice(5) }}
        </text>
      </svg>
    </div>
    <footer>
      <span>{{ points[0]?.date }} 至 {{ points.at(-1)?.date }} · {{ points.length }} 个交易日</span>
      <span>历史日行情</span>
    </footer>
  </div>
</template>
<style scoped>
.trend {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
  height: 100%;
}
header,
footer,
.legend,
.period,
.legend span {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
header,
footer {
  justify-content: space-between;
}
header h2 span,
footer,
.legend {
  font-size: 12px;
  color: #617572;
  font-weight: 400;
}
.period {
  background: #f0f4f3;
  border-radius: 8px;
  padding: 3px;
  gap: 2px;
}
.period button {
  background: none;
  color: #586e6c;
  border: 0;
  padding: 5px 10px;
  border-radius: 6px;
  font-size: 13px;
}
.period button[aria-pressed='true'] {
  color: #006456;
  background: white;
  box-shadow: 0 1px 4px #2745351f;
  font-weight: 650;
}
.legend {
  gap: 6px 20px;
  font-size: 13px;
}
.legend b {
  color: #213d3b;
}
.legend i {
  width: 16px;
  height: 3px;
  background: #2456a6;
  display: inline-block;
}
.legend .mean {
  background: #c17b24;
}
.legend .vol {
  background: #a3c3cd;
  height: 10px;
  width: 9px;
}
.canvas {
  position: relative;
  flex: 1;
  min-height: 220px;
}
svg {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  touch-action: pan-y;
  cursor: crosshair;
}
svg:focus-visible {
  outline: 2px solid #0f806d;
  border-radius: 8px;
}
text {
  font-size: 12px;
  fill: #617572;
}
@media (max-width: 620px) {
  .legend {
    gap: 5px 12px;
  }
  .period button {
    padding: 6px 12px;
  }
  .legend time {
    width: 100%;
  }
}
</style>
