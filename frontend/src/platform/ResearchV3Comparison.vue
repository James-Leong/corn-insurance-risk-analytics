<script setup lang="ts">
import { computed } from 'vue'
import type { Run } from './researchV3Types'
import { factorNames, sameWindows } from './researchV3Validation'

const props = defineProps<{ run: Run; previous?: Run; saved?: boolean }>()
const currentLabel = computed(() => (props.saved ? '当前' : '本次'))
const priorLabel = computed(() => (props.saved ? '对照' : '上次'))
const label = (item: Run) => (item === props.run ? currentLabel.value : priorLabel.value)
const prior = computed(() =>
  props.previous && sameWindows(props.previous, props.run) ? props.previous : undefined,
)
const rows = computed(() => (prior.value ? [prior.value, props.run] : [props.run]))
const decimals = new Intl.NumberFormat('zh-CN', {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
  useGrouping: false,
})
const metric = (value: number) => value.toFixed(4)
const factorChanged = computed(
  () =>
    prior.value &&
    [...prior.value.settings.factors].sort().join() !==
      [...props.run.settings.factors].sort().join(),
)
const delta = (a: number, b: number) => {
  const change = a - b
  if (Math.abs(change) < 1e-8) return '持平'
  return (change > 0 ? '+' : '−') + metric(Math.abs(change))
}
const errors = computed(() =>
  props.run.validation.map((v, i) => {
    const model = Math.abs(v.prediction - v.actual)
    const baseline = Math.abs(v.baseline - v.actual)
    const bars = [
      { label: currentLabel.value, value: model, kind: 'current' },
      { label: '基线', value: baseline, kind: 'base' },
    ]
    if (prior.value)
      bars.unshift({
        label: priorLabel.value,
        value: Math.abs(prior.value.validation[i].prediction - v.actual),
        kind: 'prev',
      })
    return { start: v.start, end: v.end, bars, better: model < baseline }
  }),
)
const max = computed(() =>
  Math.max(1, ...errors.value.flatMap((row) => row.bars.map((b) => b.value))),
)
</script>

<template>
  <div class="rv-compare">
    <div class="rv-row">
      <h3>滚动验证 · {{ run.settings.folds }} 个五日窗口</h3>
      <span>同一冻结样本 · 价格和误差均为元/吨</span>
    </div>
    <p v-if="previous && !prior" class="rv-mismatch" role="status">
      上次与本次的样本或验证窗口不同，已隐藏跨次比较。请保持同一冻结样本和验证窗口数。
    </p>
    <div class="rv-scroll">
      <table aria-label="同窗模型与基线对照">
        <thead>
          <tr>
            <th>测算</th>
            <th>模型与参数</th>
            <th>使用因子</th>
            <th>五日预测</th>
            <th>平均绝对误差 MAE</th>
            <th>RMSE</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in rows" :key="item.id" :class="{ 'rv-current': item === run }">
            <th scope="row">
              {{ label(item) }}
              <small v-if="saved">{{ item.id.slice(-4) }}</small>
            </th>
            <td>
              {{ item.model_name }}
              <br />
              <span>
                回看 {{ item.settings.window }} 日 ·
                {{
                  item.settings.model_id === 'ridge'
                    ? '正则 ' + item.settings.alpha
                    : '近邻 ' + item.settings.neighbors
                }}
              </span>
            </td>
            <td>
              <span
                v-for="k in item.settings.factors"
                :key="k"
                class="rv-factor"
                :class="{
                  'rv-changed': prior && !(item === run ? prior : run).settings.factors.includes(k),
                }"
              >
                {{ factorNames[k] }}
              </span>
            </td>
            <td>{{ saved ? metric(item.prediction) : decimals.format(item.prediction) }}</td>
            <td>{{ metric(item.metrics.model.mae) }}</td>
            <td>{{ metric(item.metrics.model.rmse) }}</td>
          </tr>
          <tr>
            <th scope="row">基线</th>
            <td>前五日均价</td>
            <td>无</td>
            <td>{{ saved ? metric(run.baseline) : decimals.format(run.baseline) }}</td>
            <td>{{ metric(run.metrics.baseline.mae) }}</td>
            <td>{{ metric(run.metrics.baseline.rmse) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-if="prior" class="rv-delta" role="status">
      <strong>{{ saved ? '当前报告 − 对照报告' : '本次相对上次' }}</strong>
      <span>
        预测
        <b>{{ delta(run.prediction, prior.prediction) }}</b>
      </span>
      <span>
        MAE
        <b>{{ delta(run.metrics.model.mae, prior.metrics.model.mae) }}</b>
      </span>
      <span>
        RMSE
        <b>{{ delta(run.metrics.model.rmse, prior.metrics.model.rmse) }}</b>
      </span>
      <span>{{ factorChanged ? '黄色标注差异因子' : '两次因子相同' }}</span>
    </div>
    <div class="rv-row">
      <h3>逐窗绝对误差 · 越低越好</h3>
      <div class="rv-legend">
        <span v-if="prior" class="prev">
          {{ priorLabel }}{{ saved ? ' · ' + prior.id.slice(-4) : '' }}
        </span>
        <span class="current">{{ currentLabel }}{{ saved ? ' · ' + run.id.slice(-4) : '' }}</span>
        <span class="base">基线</span>
      </div>
    </div>
    <div class="rv-scroll">
      <div
        class="rv-bars"
        :style="{
          gridTemplateColumns:
            'repeat(' + errors.length + ', minmax(' + (prior ? 'var(--group)' : '72px') + ',1fr))',
        }"
      >
        <div
          class="rv-group"
          v-for="row in errors"
          :key="row.end"
          :title="row.start + ' 至 ' + row.end"
        >
          <div class="rv-sticks">
            <div
              v-for="bar in row.bars"
              :key="bar.kind"
              :class="bar.kind"
              class="rv-stick"
              :style="{ height: (bar.value / max) * 100 + '%' }"
              :aria-label="row.end + ' ' + bar.label + '绝对误差 ' + bar.value.toFixed(2)"
            >
              <b>{{ bar.value.toFixed(1) }}</b>
            </div>
          </div>
          <span>{{ row.end.slice(5) }}</span>
        </div>
      </div>
    </div>
    <span>
      横轴为各窗口最后采价日，纵轴从零起。共 {{ errors.length }} 窗，{{
        currentLabel
      }}误差低于基线的有
      {{ errors.filter((row) => row.better).length }}
      窗。验证均在截至日或之前，历史表现不保证单次预测效果。
    </span>
  </div>
</template>

<style scoped>
.rv-compare {
  display: grid;
  gap: 12px;
  min-width: 0;
  grid-template-columns: minmax(0, 1fr);
}
.rv-compare table {
  font-size: 14px;
}
.rv-compare th small {
  display: block;
  color: #546c65;
}
.rv-compare :is(th, td):nth-child(-n + 3) {
  text-align: left;
}
.rv-compare td:nth-child(3) {
  white-space: normal;
  min-width: 155px;
  max-width: 300px;
}
.rv-compare tbody th {
  background: transparent;
}
.rv-current {
  background: #ecf7f1;
  color: #095f4d;
  font-weight: 600;
}
.rv-current td:nth-child(n + 4) {
  font-size: 17px;
}
.rv-factor {
  display: inline-block;
  padding: 2px 6px;
  margin: 2px;
  border: 1px solid #d6e3de;
  border-radius: 5px;
  background: white;
  color: #30483f;
}
.rv-changed,
.rv-mismatch {
  background: #fff1c8;
  border-color: #eab54a;
  color: #724715;
}
.rv-mismatch {
  padding: 8px 12px;
  border-radius: 8px;
}
.rv-delta,
.rv-legend {
  display: flex;
  align-items: center;
  gap: 8px 20px;
  flex-wrap: wrap;
}
.rv-delta {
  background: #f3f7f5;
  padding: 10px 14px;
  border-radius: 8px;
}
.rv-delta span,
.rv-legend span {
  font-size: 14px;
  color: #334e44;
}
.rv-delta b {
  font-size: 16px;
  color: #095f4d;
}
.rv-delta span:last-child {
  margin-left: auto;
  font-size: 12px;
}
.rv-bars {
  display: grid;
  padding: 23px 0 0;
  --group: 114px;
}
.rv-group {
  text-align: center;
  min-width: 0;
}
.rv-sticks {
  display: flex;
  justify-content: center;
  align-items: end;
  gap: clamp(12px, 1.3vw, 20px);
  height: 112px;
  border-bottom: 1px solid #cad8d3;
  background: repeating-linear-gradient(
    0deg,
    transparent,
    transparent 36px,
    #e4ede9 36px,
    #e4ede9 37px
  );
}
.prev {
  --series: #8699ae;
}
.current {
  --series: #116956;
}
.base {
  --series: #e0a337;
}
.rv-legend span::before {
  content: '';
  display: inline-block;
  width: 11px;
  height: 11px;
  border-radius: 3px;
  margin-right: 5px;
  background: var(--series);
}
.rv-stick {
  background: var(--series);
  width: 20px;
  position: relative;
  border-radius: 4px 4px 0 0;
}
.rv-stick b {
  position: absolute;
  bottom: 100%;
  left: 50%;
  transform: translateX(-50%);
  font-size: 13px;
  font-weight: 600;
  color: #26453a;
  white-space: nowrap;
}
.rv-group span {
  display: block;
  margin-top: 5px;
  font-size: 13px;
}
@container (max-width:970px) {
  .rv-bars {
    --group: 87px;
  }
  .rv-sticks {
    gap: 12px;
  }
  .rv-stick {
    width: 16px;
  }
  .rv-stick b {
    font-size: 11px;
  }
}
</style>
