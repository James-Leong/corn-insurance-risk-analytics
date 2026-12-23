<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import type { BusinessRecord, Column, DataSeries, Observation } from './types'
import { fmt, label, tone } from './labels'
import { downloadCsv } from './api'
import { request } from './v3'
import DataImport from './DataImport.vue'
defineProps<{ canResearch: boolean }>()
const importing = ref(false),
  importNotice = ref('')
function openImport() {
  importing.value = true
  importNotice.value = ''
}
function imported(result: { row_count: number; duplicate?: boolean }) {
  importNotice.value = result.duplicate
    ? '内容一致，已复用原版本。'
    : '已补录 ' + result.row_count + ' 条研究资料，待核验。'
  void init()
}
function localTime(raw?: string) {
  if (!raw) return '—'
  if (!/(Z|[+-]\d\d:\d\d)$/.test(raw)) return raw.replace('T', ' ')
  const value = new Date(raw)
  return Number.isFinite(value.getTime()) ? value.toLocaleString('sv-SE', { timeZone: 'Asia/Shanghai' }) : '—'
}
import Icon from './Icon.vue'
import RecordTable from './RecordTable.vue'
import SeriesChart from './SeriesChart.vue'
type Catalog = {
  sources: Record<string, unknown>[]
  series: DataSeries[]
  models: { id: string; name: string }[]
  operators: { id: string; name: string }[]
}
const catalog = ref<Catalog | null>(null),
  selectedSeries = ref(''),
  observations = ref<Observation[]>([]),
  queryWarnings = ref<string[]>([])
const loading = ref(false),
  loadError = ref('')
const dirty = ref(false)
const startDate = ref(''),
  endDate = ref(''),
  asOf = ref(new Date().toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' }) + 'T23:59'),
  availability = ref('source_published')
const endInput = ref<HTMLInputElement>()
const cutoffInput = ref<HTMLInputElement>()
const advanced = ref<HTMLDetailsElement>()
let querySequence = 0,
  alive = true
watch(
  [selectedSeries, startDate, endDate, asOf, availability],
  () => {
    if (!catalog.value) return
    querySequence++
    dirty.value = true
    observations.value = []
    queryWarnings.value = []
    loadError.value = ''
    loading.value = false
  },
  { flush: 'sync' },
)
onBeforeUnmount(() => {
  alive = false
  querySequence++
})
const series = computed(() => catalog.value?.series.find((s) => s.id === selectedSeries.value))
const source = computed(() => catalog.value?.sources.find((s) => s.id === series.value?.source_id))
const available = computed(
  () =>
    catalog.value?.series.filter((s) => ['available', 'manual_unverified'].includes(s.status || '')) || [],
)
const lastValue = computed(() => observations.value.filter((o) => o.value != null).at(-1))
const ratioSeries = computed(() => ['比例', 'ratio', 'fraction'].includes(series.value?.unit || ''))
const latestDisplay = computed(() =>
  lastValue.value?.value == null
    ? '—'
    : fmt(lastValue.value.value * (ratioSeries.value ? 100 : 1), ratioSeries.value ? 4 : 2),
)
const showVersions = ref(false)
const dataCols = computed<Column[]>(() => [
  { key: 'date', label: '统计期间 / 交易日' },
  {
    key: 'value',
    label: ratioSeries.value ? '观测值（%）' : '观测值',
    format: ratioSeries.value ? 'percent' : 'number',
  },
  { key: 'source_published_at', label: '来源发布时间' },
  { key: 'first_seen_at', label: '平台首次可得时间' },
  { key: 'source_revision', label: '来源修订' },
  { key: 'statistic_status', label: '统计属性' },
  { key: showVersions.value ? 'release_id' : 'shortVersion', label: '发布版本' },
  { key: 'quality_flag', label: '质量标识' },
])
function exportObservations(records: BusinessRecord[]) {
  if (dirty.value || loading.value || loadError.value || !records.length) return
  const columns = dataCols.value.map((col) =>
    col.key === 'shortVersion' ? { ...col, key: 'release_id' } : col,
  )
  if (!ratioSeries.value) {
    downloadCsv('玉米数据观测', columns, records)
    return
  }
  downloadCsv(
    '玉米数据观测',
    [...columns, { key: 'raw_ratio', label: '比例原值' }],
    records.map((r) => ({
      ...r,
      raw_ratio: r.value,
      value: r.value == null ? '' : (Number(r.value) * 100).toFixed(4),
    })),
  )
}
async function query() {
  if (!selectedSeries.value) return
  const seq = ++querySequence
  const seriesId = selectedSeries.value
  dirty.value = false
  loadError.value = ''
  observations.value = []
  queryWarnings.value = []
  if (startDate.value && endDate.value && startDate.value > endDate.value) {
    loadError.value = '查询起点不能晚于终点，请核对样本起止日。'
    endInput.value?.focus()
    return
  }
  if (!asOf.value) {
    loadError.value = '请选择信息截止时间。'
    if (advanced.value) advanced.value.open = true
    cutoffInput.value?.focus()
    return
  }
  loading.value = true
  try {
    const r = await request<{ series: DataSeries; observations: Observation[]; warnings: string[] }>(
      '/data/query',
      {
        series_id: seriesId,
        ...(startDate.value ? { start_date: startDate.value } : {}),
        ...(endDate.value ? { end_date: endDate.value } : {}),
        as_of: `${asOf.value}:00+08:00`,
        availability_mode: availability.value,
      },
    )
    if (!alive || seq !== querySequence || seriesId !== selectedSeries.value) return
    if (r.series.id !== seriesId) throw new Error('返回的指标与当前查询不符，请重新查询。')
    observations.value = r.observations.map((o) => ({
      ...o,
      source_published_at: localTime(o.source_published_at),
      first_seen_at: localTime(o.first_seen_at),
    }))
    queryWarnings.value = r.warnings || []
  } catch (e) {
    if (alive && seq === querySequence) {
      observations.value = []
      loadError.value = (e as Error).message
    }
  } finally {
    if (alive && seq === querySequence) loading.value = false
  }
}
async function init() {
  loading.value = true
  loadError.value = ''
  try {
    const result = await request<Catalog>('/data/catalog')
    if (!alive) return
    catalog.value = result
    selectedSeries.value = available.value[0]?.id || result.series[0]?.id || ''
  } catch (e) {
    loadError.value = (e as Error).message
  } finally {
    loading.value = false
  }
  if (alive && selectedSeries.value) await query()
}
onMounted(init)
</script>
<template>
  <div v-if="loadError" class="gg-error" role="alert">
    <Icon name="warning" :size="18" />
    <span>{{ loadError }}</span>
    <button class="gg-text-btn" @click="catalog ? query() : init()">重新加载</button>
  </div>
  <DataImport v-if="importing && canResearch" @close="importing = false" @imported="imported" />
  <p v-if="importNotice" role="status">{{ importNotice }}</p>
  <div class="gg-context-strip">
    <span>
      <Icon name="research" :size="17" />
      来源、发布时间与版本可追溯
    </span>
    <p>时间均为北京时间</p>
    <button
      v-if="canResearch"
      class="v-btn"
      @click="openImport"
    >
      补录研究资料
    </button>
  </div>
  <section class="gg-card gg-data-query">
    <div class="gg-card-heading">
      <div>
        <h2>玉米主题数据浏览</h2>
        <p>按具体合约、贸易或供需指标查询</p>
      </div>
      <span class="gg-chip">{{ available.length }} 条已接入序列</span>
    </div>
    <div class="gg-query-grid">
      <label class="gg-field gg-query-series">
        <span>指标 / 合约 / 国家</span>
        <select v-model="selectedSeries" aria-label="选择数据指标">
          <option v-for="s in catalog?.series" :key="s.id" :value="s.id">
            {{ s.name }}{{ s.status !== 'available' ? ` · ${label(s.status)}` : '' }}
          </option>
        </select>
      </label>
      <label class="gg-field">
        <span>样本起日</span>
        <input v-model="startDate" aria-label="样本起日" type="date" />
      </label>
      <label class="gg-field">
        <span>样本止日</span>
        <input ref="endInput" v-model="endDate" aria-label="样本止日" type="date" />
      </label>
      <button class="gg-btn gg-btn-primary" :disabled="loading || !selectedSeries" @click="query">
        <span v-if="loading" class="gg-spinner" />
        <Icon v-else name="search" :size="16" />
        查询
      </button>
    </div>
    <details ref="advanced" class="gg-query-advanced">
      <summary>历史可用时点与版本</summary>
      <div class="gg-form-grid">
        <label class="gg-field">
          <span>信息截止时间</span>
          <input ref="cutoffInput" v-model="asOf" aria-label="信息截止时间" type="datetime-local" />
        </label>
        <label class="gg-field">
          <span>历史可用时点</span>
          <select v-model="availability" aria-label="历史可用时点">
            <option value="source_published">来源发布时间</option>
            <option value="platform_available">平台首次可用时间</option>
          </select>
        </label>
      </div>
    </details>
    <p v-if="dirty" class="v-warn" role="status">条件已变更，请重新查询后查看或导出数据。</p>
  </section>
  <section class="gg-card gg-series-panel">
    <div class="gg-card-heading">
      <div>
        <span class="gg-overline">{{ source?.name || series?.source || '来源待确认' }}</span>
        <h2>{{ series?.name || '选择指标查看数据' }}</h2>
        <p>{{ series?.definition || series?.description || '指标定义及使用口径随查询结果显示' }}</p>
      </div>
      <div class="gg-series-value">
        <strong>
          {{ latestDisplay }}
          <small>{{ ratioSeries ? '%' : series?.unit }}</small>
        </strong>
        <span>{{ dirty ? '待查询' : lastValue?.date || '暂无观测' }}</span>
      </div>
    </div>
    <div v-if="loading" class="gg-loading">
      <span class="gg-spinner" />
      正在读取来源数据…
    </div>
    <SeriesChart v-else-if="!dirty && !loadError" :points="observations" :unit="series?.unit" />
    <div v-if="!loading && !dirty && !loadError" class="gg-series-foot">
      <span>
        <i class="gg-dot gg-dot-indigo" />
        {{ observations.length }} 个观测 · 缺失不补零
      </span>
      <span>
        信息截至 {{ asOf.replace('T', ' ') }} ·
        {{ availability === 'source_published' ? '来源发布时间' : '平台首次可用时间' }}
      </span>
    </div>
  </section>
  <div v-for="w in queryWarnings" :key="w" class="gg-notice">
    <Icon name="info" :size="16" />
    <span>{{ w }}</span>
  </div>
  <label v-if="observations.length" class="version-check"
    ><input type="checkbox" v-model="showVersions" />显示完整发布版本号</label
  >
  <RecordTable
    :key="querySequence"
    title="观测与发布版本"
    search-placeholder="搜索日期、观测值或发布版本"
    status-label="质量标识"
    empty-hint="请核对所选指标、样本区间和信息截止时间。"
    :empty="
      dirty
        ? '条件已变更，请重新查询'
        : loading
          ? '正在查询…'
          : loadError
            ? '查询未完成'
            : '当前条件下暂无观测'
    "
    :records="
      observations.map((o, i) => ({
        ...o,
        shortVersion:
          o.release_id?.length && o.release_id.length > 16
            ? o.release_id.slice(0, 7) + '…' + o.release_id.slice(-5)
            : o.release_id,
        id: String(i),
        version: 1,
        status: o.quality_flag || '',
      }))
    "
    :columns="dataCols"
    :selectable="false"
    @export="exportObservations"
  />
  <section class="gg-card">
    <div class="gg-card-heading">
      <div>
        <h2>数据来源与统计口径</h2>
        <p>按业务主题、来源和发布版本浏览，保留完整统计口径</p>
      </div>
      <Icon name="building" :size="20" />
    </div>
    <div class="gg-source-grid">
      <article v-for="s in catalog?.sources" :key="String(s.id)">
        <div>
          <strong>{{ s.name }}</strong>
          <span class="gg-badge" :class="`gg-${tone(s.status)}`">{{ label(s.status) }}</span>
        </div>
        <p>{{ s.note || '以当前来源及发布版本为准。' }}</p>
        <a
          v-if="/^https?:\/\//i.test(String(s.source_uri))"
          :href="String(s.source_uri)"
          target="_blank"
          rel="noopener noreferrer"
        >
          查看来源
          <Icon name="external" :size="12" />
        </a>
      </article>
    </div>
  </section>
</template>
