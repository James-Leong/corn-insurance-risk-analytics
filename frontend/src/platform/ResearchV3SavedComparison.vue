<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { v3 } from './v3'
import ResearchV3Comparison from './ResearchV3Comparison.vue'
import { checkRun, checkSample, sameResult, sameWindows } from './researchV3Validation'
import type { Report, ReportEntry, ReportSummary } from './researchV3Types'

const props = defineProps<{
  projectId: string
  current: Report
  entries: ReportEntry[]
}>()
const emit = defineEmits<{ close: [] }>()
const panel = ref<HTMLElement>()
const selected = ref('')
const pair = ref<{ current: Report; other: Report }>()
const loading = ref(false)
const error = ref('')

function sameSample(a: ReportSummary, b: ReportSummary) {
  return (
    a.status === 'succeeded' &&
    b.status === 'succeeded' &&
    a.project_id === props.projectId &&
    b.project_id === props.projectId &&
    !!a.dataset_id &&
    !!a.content_hash &&
    !!a.data_version &&
    a.dataset_id === b.dataset_id &&
    a.content_hash === b.content_hash &&
    a.data_version === b.data_version &&
    a.as_of === b.as_of &&
    a.ticker === b.ticker &&
    a.price_field === b.price_field &&
    a.aggregation === b.aggregation &&
    a.unit === b.unit &&
    a.target_dates?.length === 5 &&
    b.target_dates?.length === 5 &&
    a.target_dates.join() === b.target_dates.join() &&
    a.settings?.folds === b.settings?.folds
  )
}
const candidates = computed(() =>
  props.entries.filter(
    (r): r is ReportSummary =>
      r.status === 'succeeded' && r.id !== props.current.id && sameSample(props.current, r),
  ),
)

function validateDetail(detail: Report, summary: ReportSummary) {
  if (
    detail.id !== summary.id ||
    detail.report_id !== summary.id ||
    detail.run_id !== summary.run_id ||
    !sameSample(detail, summary) ||
    detail.dataset.content_hash !== detail.content_hash ||
    detail.dataset.data_version !== detail.data_version ||
    detail.dataset.as_of !== detail.as_of ||
    detail.dataset.ticker !== detail.ticker ||
    detail.dataset.price_field !== detail.price_field ||
    detail.dataset.target_dates.join() !== detail.target_dates.join() ||
    detail.prediction !== summary.prediction ||
    detail.actual !== summary.actual ||
    detail.model_version !== summary.model_version ||
    detail.settings.model_id !== summary.settings.model_id ||
    detail.settings.alpha !== summary.settings.alpha ||
    detail.settings.neighbors !== summary.settings.neighbors ||
    detail.settings.window !== summary.settings.window ||
    detail.settings.factors.join() !== summary.settings.factors.join()
  ) {
    throw new Error('报告与原记录不一致，请退出对比并重新加载。')
  }
  checkSample(detail.dataset)
  checkRun(detail, detail.dataset)
}

watch(selected, async (id, _, onCleanup) => {
  pair.value = undefined
  error.value = ''
  loading.value = false
  if (!id) return
  const candidate = candidates.value.find((r) => r.id === id)
  if (!candidate) {
    error.value = '请选择同一冻结样本和验证区间的有效报告。'
    return
  }
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  const { signal } = controller
  const read = (key: string) =>
    v3<Report>(
      '/research/reports/' +
        encodeURIComponent(key) +
        '?project_id=' +
        encodeURIComponent(props.projectId),
      { signal },
    )
  loading.value = true
  try {
    // Recheck both reports through the project-scoped read API, without creating a run.
    const [current, other] = await Promise.all([read(props.current.id), read(id)])
    if (signal.aborted || selected.value !== id) return
    validateDetail(current, props.current)
    validateDetail(other, candidate)
    if (
      !sameResult(current, props.current) ||
      !sameWindows(current, other) ||
      current.actual !== other.actual ||
      current.dataset.history.length !== other.dataset.history.length ||
      current.dataset.history.some(
        (bar, i) =>
          bar.date !== other.dataset.history[i].date || bar.value !== other.dataset.history[i].value,
      ) ||
      ![current, other].every(
        (r) =>
          (r.fixings == null && r.actual == null) ||
          (r.fixings?.length === 5 &&
            r.fixings.every(
              (bar, i) =>
                bar.date === props.current.fixings?.[i].date &&
                bar.value === props.current.fixings?.[i].value,
            )),
      )
    ) {
      throw new Error('两份报告的采价、验证窗口或基线不一致，已停止对比。')
    }
    pair.value = { current, other }
  } catch (e) {
    if (!signal.aborted && selected.value === id)
      error.value = e instanceof Error ? e.message : '无法读取报告，请退出后重试。'
  } finally {
    if (!signal.aborted && selected.value === id) loading.value = false
  }
})

onMounted(() => {
  if (candidates.value.length === 1) selected.value = candidates.value[0].id
  panel.value?.focus({ preventScroll: true })
  panel.value?.scrollIntoView({ block: 'start' })
})
watch(
  pair,
  (value) => {
    if (value) panel.value?.scrollIntoView({ block: 'start' })
  },
  { flush: 'post' },
)
</script>

<template>
  <section
    ref="panel"
    class="gg-card rv-history-compare"
    tabindex="-1"
    aria-label="已保存报告对比"
    @keydown.esc="emit('close')"
  >
    <div class="rv-row">
      <h2>
        已保存报告对比 · {{ current.ticker }}
        {{ current.price_field === 'settlePrice' ? '结算价' : '收盘价' }}
      </h2>
      <button class="gg-btn" @click="emit('close')">退出对比</button>
    </div>
    <div class="rv-references">
      <label v-if="candidates.length">
        <span>
          对照报告　{{ selected }}
          <template v-if="pair">
            · 运行 {{ pair.other.run_id.slice(-4) }} ·
            {{ pair.other.model_version.replace(/^local-/, '') }}
          </template>
        </span>
        <select v-model="selected" aria-label="对照报告">
          <option value="" disabled>请选择同窗报告</option>
          <option v-for="entry in candidates" :key="entry.id" :value="entry.id">
            {{ entry.name }} · {{ entry.id.slice(-6) }}
          </option>
        </select>
      </label>
      <div>
        <span>
          当前报告　{{ current.id }} · 运行 {{ current.run_id.slice(-4) }} ·
          {{ current.model_version.replace(/^local-/, '') }}
        </span>
        <strong>{{ current.name }}</strong>
      </div>
    </div>
    <p v-if="!candidates.length" role="status">
      暂无可对比的报告。只有同一冻结样本、同一验证区间的其他有效报告才能对比。
    </p>
    <p v-else-if="error" class="rv-alert" role="alert">{{ error }}</p>
    <p v-else-if="loading" role="status">正在核对两份报告的冻结样本与逐窗记录…</p>
    <template v-else-if="pair">
      <div class="rv-row">
        <span>
          样本 {{ current.dataset_id }} · {{ current.dataset.history.length }} 个交易日 · 截至
          {{ current.dataset.cutoff }}
        </span>
        <span>
          验证 {{ current.validation[0].start }} 至 {{ current.validation.at(-1)?.end }}　预测
          {{ current.target_dates[0] }} 至 {{ current.target_dates[4] }}
          <template v-if="current.actual != null"> · 历史均价 {{ current.actual }} 元/吨</template>
        </span>
      </div>
      <ResearchV3Comparison :run="pair.current" :previous="pair.other" saved />
    </template>
    <span v-else>仅列出冻结样本相同、验证窗口数量一致的报告，选定后逐窗核对。</span>
  </section>
</template>

<style scoped>
.rv-history-compare {
  scroll-margin-top: 12px;
}
@media (max-height: 820px) {
  .gg .rv3 .rv-history-compare,
  .rv-history-compare :deep(.rv-compare) {
    gap: 8px;
  }
  .rv-history-compare :deep(td),
  .rv-history-compare :deep(th) {
    padding-block: 6px;
  }
}
.rv-references {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
.rv-references > div,
.rv-references > label {
  display: grid;
  gap: 4px;
  align-content: center;
  background: #edf7f2;
  border-left: 4px solid #116956;
  padding: 9px 14px;
  border-radius: 8px;
}
.rv-references > label {
  background: #f1f5f8;
  border-color: #8699ae;
}
.rv-references strong {
  font-size: 16px;
  padding-block: 6px;
}
@container (max-width:600px) {
  .rv-references {
    grid-template-columns: 1fr;
  }
}
</style>
