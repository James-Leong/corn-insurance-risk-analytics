<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { BusinessRecord, Column } from './types'
import { date, fmt, label, tone } from './labels'
import Icon from './Icon.vue'

const props = withDefaults(
  defineProps<{
    records: BusinessRecord[]
    columns: Column[]
    title?: string
    searchable?: boolean
    searchPlaceholder?: string
    statusLabel?: string
    empty?: string
    emptyHint?: string
    selectable?: boolean
  }>(),
  {
    searchable: true,
    searchPlaceholder: '搜索表中内容',
    statusLabel: '业务状态',
    empty: '当前条件下暂无记录',
    emptyHint: '可调整查询条件，或通过页面操作创建业务记录。',
    selectable: true,
  },
)
const emit = defineEmits<{ select: [record: BusinessRecord]; export: [records: BusinessRecord[]] }>()
const search = ref('')
const status = ref('')
const sortKey = ref('')
const ascending = ref(true)
const page = ref(1)
const pageSize = 8
const statuses = computed(() => [...new Set(props.records.map((r) => r.status).filter(Boolean))])

function format(value: unknown, kind?: Column['format']) {
  if (value == null || value === '') return '—'
  if (kind === 'status') return label(value)
  if (kind === 'date') return date(value)
  if (kind === 'percent') return fmt(Number(value) * 100, 4) + '%'
  if (kind === 'money') return '¥ ' + fmt(value)
  if (kind === 'tons') return fmt(value) + ' 吨'
  if (kind === 'number') return fmt(value)
  if (typeof value === 'object') return Array.isArray(value) ? value.join('、') : '查看详情'
  return label(value)
}

// 只索引实际渲染的单元格和副标题。原始比例等长小数须整值匹配，以免误中无关数字片段。
function searchCell(value: unknown, kind?: Column['format']) {
  const text = format(value, kind).toLowerCase()
  const numeric = typeof value === 'number' || (kind && ['money', 'tons', 'number', 'percent'].includes(kind))
  return {
    text,
    ungrouped: numeric ? text.replaceAll(',', '') : '',
    raw: numeric && value != null ? String(value) : '',
  }
}
const searchIndex = computed(() =>
  props.records.map((record) =>
    props.columns.flatMap((col) => {
      const cells = [searchCell(record[col.key], col.format)]
      if (col.secondary) cells.push(searchCell(record[col.secondary]))
      return cells
    }),
  ),
)

function compare(a: BusinessRecord, b: BusinessRecord) {
  const av = a[sortKey.value]
  const bv = b[sortKey.value]
  const aMissing = av == null || av === ''
  const bMissing = bv == null || bv === ''
  if (aMissing || bMissing) return Number(aMissing) - Number(bMissing)
  const order =
    typeof av === 'number' && typeof bv === 'number'
      ? av - bv
      : String(av).localeCompare(String(bv), 'zh-CN', { numeric: true })
  return ascending.value ? order : -order
}
const filtered = computed(() => {
  const query = search.value.trim().toLowerCase()
  const rows = props.records.filter((record, index) => {
    if (status.value && record.status !== status.value) return false
    return (
      !query ||
      searchIndex.value[index].some(
        (cell) => cell.text.includes(query) || cell.ungrouped.includes(query) || cell.raw === query,
      )
    )
  })
  return sortKey.value ? rows.sort(compare) : rows
})

// 导出使用全部已筛选、已排序的行，只有屏幕显示时才分页。
const pageCount = computed(() => Math.max(1, Math.ceil(filtered.value.length / pageSize)))
const offset = computed(() => (page.value - 1) * pageSize)
const paged = computed(() => filtered.value.slice(offset.value, offset.value + pageSize))
watch([search, status, sortKey, ascending, () => props.records.length], () => {
  page.value = 1
})
watch(pageCount, (count) => {
  page.value = Math.min(count, page.value)
})
watch(statuses, (values) => {
  if (status.value && !values.includes(status.value)) status.value = ''
})
function sort(key: string) {
  ascending.value = sortKey.value === key ? !ascending.value : true
  sortKey.value = key
}
</script>
<template>
  <section class="gg-ledger">
    <div v-if="title || searchable" class="gg-table-tools">
      <div class="gg-table-title">
        <h3 v-if="title">{{ title }}</h3>
        <span>{{ filtered.length }} 条记录</span>
      </div>
      <div v-if="searchable" class="gg-table-controls">
        <label class="gg-search">
          <Icon name="search" :size="16" />
          <input v-model="search" aria-label="搜索当前列表" :placeholder="searchPlaceholder" />
        </label>
        <select v-if="statusLabel && statuses.length" v-model="status" :aria-label="'筛选' + statusLabel">
          <option value="">全部{{ statusLabel }}</option>
          <option v-for="s in statuses" :key="s" :value="s">{{ label(s) }}</option>
        </select>
        <button
          class="gg-btn gg-btn-quiet"
          :disabled="!filtered.length"
          title="导出全部筛选结果，顺序与表格一致"
          @click="emit('export', filtered)"
        >
          <Icon name="download" :size="15" />
          导出
        </button>
      </div>
    </div>
    <div class="gg-table-overflow">
      <table class="gg-table">
        <thead>
          <tr>
            <th v-for="col in columns" :key="col.key" :style="{ minWidth: col.width }" @click="sort(col.key)">
              <button>
                {{ col.label }}
                <span class="gg-sort">{{ sortKey === col.key ? (ascending ? '↑' : '↓') : '↕' }}</span>
              </button>
            </th>
            <th v-if="selectable" class="gg-table-operation">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="record in paged"
            :key="record.id"
            :class="{ 'gg-clickable': selectable }"
            @click="selectable && emit('select', record)"
          >
            <td
              v-for="(col, i) in columns"
              :key="col.key"
              :class="{
                'gg-primary-cell': i === 0,
                'gg-numeric': ['number', 'tons', 'money', 'percent'].includes(col.format || ''),
              }"
            >
              <span v-if="col.format === 'status'" class="gg-badge" :class="`gg-${tone(record[col.key])}`">
                <i />
                {{ format(record[col.key], col.format) }}
              </span>
              <template v-else>{{ format(record[col.key], col.format) }}</template>
              <small v-if="col.secondary">{{ format(record[col.secondary]) }}</small>
            </td>
            <td v-if="selectable">
              <button class="gg-text-btn" @click.stop="emit('select', record)">
                查看
                <Icon name="chevron" :size="13" />
              </button>
            </td>
          </tr>
          <tr v-if="!filtered.length">
            <td :colspan="columns.length + (selectable ? 1 : 0)">
              <div class="gg-empty">
                <Icon name="file" :size="28" />
                <strong>{{ empty }}</strong>
                <span>{{ emptyHint }}</span>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <div class="gg-table-foot">
      <span>
        显示 {{ filtered.length ? offset + 1 : 0 }}–{{ offset + paged.length }} / {{ filtered.length }} 条
      </span>
      <div>
        <button aria-label="上一页" :disabled="page <= 1" @click="page--">‹</button>
        <span>{{ page }} / {{ pageCount }}</span>
        <button aria-label="下一页" :disabled="page >= pageCount" @click="page++">›</button>
      </div>
    </div>
  </section>
</template>
