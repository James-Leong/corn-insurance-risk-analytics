<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import Icon from './Icon.vue'
import { useFollowState } from './followState'
import { keyOf, price, status, time, type Proposal, type Workspace } from './v3'

const props = defineProps<{
  workspace: Workspace
  current?: Proposal
  home?: boolean
  actions?: string[]
  scope?: 'mine' | 'team'
}>()
const emit = defineEmits<{
  open: [p: Proposal]
  create: []
  all: []
  scope: [value: 'mine' | 'team']
}>()
const keyword = ref(''),
  filter = ref(''),
  expanded = ref(false)
const toggle = ref<HTMLButtonElement>()
const pageSize = props.home ? 4 : 10
const limit = ref(pageSize)
const follow = useFollowState(() => props.workspace)
const rows = computed(() => props.workspace.proposals.map((p) => ({ p, ...follow(p) })))
// 仅保留进度的流水不参与选单，同一版本的错配回执也不能作为独立记录展示。
const progressOnly = computed(() => {
  const versions = new Set(props.workspace.proposals.map(keyOf))
  return props.workspace.handoffs.filter((h) => !versions.has(keyOf(h)))
})
const hasWarnings = computed(() => props.workspace.warnings?.length || progressOnly.value.length)
const states = computed(() => {
  const values = new Set(rows.value.map((row) => row.state))
  // 报价到期可能让最后一条记录移出筛选，仍须显示当前筛选条件。
  if (filter.value) values.add(filter.value)
  return [...values]
})
const normalize = (text: string) => text.toLowerCase().replace(/[\s·]+/g, '')
const matches = computed(() => {
  const term = normalize(keyword.value)
  return rows.value
    .filter(({ p, state, handoff: h, customerName }) => {
      if (filter.value && filter.value !== state) return false
      if (!term) return true
      return [
        customerName,
        p.customer_ref,
        keyOf(p),
        p.quote.region,
        p.basis_id,
        p.selection_id,
        p.product.terms_version,
        p.quote.official_quote_id,
        p.handoff_id,
        p.product.product_version,
        String(p.product.guarantee_price),
        p.quote.quote_id,
        h?.draft_no,
        h?.acceptance_no,
        h?.policy_no,
        ...(h?.receipts?.map((r) => r.event_id) ?? []),
      ].some((s) => s && normalize(s).includes(term))
    })
    .sort(({ p: a, priority: left }, { p: b, priority: right }) =>
      left - right || (a.proposal_id === b.proposal_id
        ? b.version - a.version
        : Date.parse(b.recorded_at ?? b.created_at) - Date.parse(a.recorded_at ?? a.created_at)))
})
const versions = computed(() =>
  props.workspace.proposals
    .filter((p) => p.proposal_id === props.current?.proposal_id)
    .sort((a, b) => b.version - a.version),
)
const selected = computed(() => versions.value.find((p) => p.version === props.current?.version))
const active = computed(() => !!filter.value || !!keyword.value.trim())
const showList = computed(() => props.home || !selected.value || expanded.value || active.value)
watch(
  () => props.scope,
  () => {
    keyword.value = filter.value = ''
    expanded.value = false
    limit.value = pageSize
  },
)
watch([keyword, filter], () => (limit.value = pageSize))
async function select(p: Proposal) {
  const fromList = showList.value
  expanded.value = false
  keyword.value = filter.value = ''
  emit('open', p)
  if (fromList && !props.home) {
    await nextTick()
    toggle.value?.focus({ preventScroll: true })
  }
}
function changeVersion(event: Event) {
  const p = versions.value.find((p) => keyOf(p) === (event.target as HTMLSelectElement).value)
  if (p) select(p)
}
</script>
<template>
  <section
    class="v-card finder"
    :class="{ compact: !home }"
    :data-current="selected && !showList ? keyOf(selected) : undefined"
  >
    <div class="v-row finder-toolbar">
      <h2>{{ home ? '跟进待办' : '建议书台账' }}</h2>
      <div v-if="actions?.includes('team')" class="v-actions v-versions" role="group" aria-label="跟进范围">
        <button :aria-pressed="scope !== 'team'" @click="emit('scope', 'mine')">我的</button>
        <button :aria-pressed="scope === 'team'" @click="emit('scope', 'team')">团队</button>
      </div>
      <button v-if="home" class="v-link" @click="emit('all')">全部方案 →</button>
      <div v-if="rows.length" class="finder-search">
        <div>
          <Icon name="search" :size="17" />
          <input
            v-model="keyword"
            type="search"
            aria-label="按客户名称、客户引用、建议书编号、流水、受理号或保单号查找"
            placeholder="客户、建议书或业务编号"
            title="可搜索客户名称、客户引用、建议书编号、流水、受理号或保单号"
          />
        </div>
        <select v-model="filter" aria-label="筛选跟进状态">
          <option value="">全部状态</option>
          <option v-for="s in states" :key="s">{{ s }}</option>
        </select>
      </div>
      <select
        v-if="selected && !showList && versions.length > 1"
        class="finder-version"
        aria-label="切换版本"
        :value="keyOf(selected)"
        @change="changeVersion"
      >
        <option v-for="p in versions" :key="keyOf(p)" :value="keyOf(p)">
          V{{ p.version }} · {{ follow(p).latest ? '最新' : '历史' }}
        </option>
      </select>
      <button
        v-if="!home && selected && !active"
        ref="toggle"
        class="v-link finder-toggle"
        :aria-expanded="expanded"
        @click="expanded = !expanded"
      >
        {{ expanded ? '收起列表' : '展开列表' }}
        <Icon name="down" :size="16" />
      </button>
      <button
        v-if="actions?.includes('sales') && (!home || !rows.length)"
        class="v-btn"
        @click="emit('create')"
      >
        <Icon name="plus" :size="16" />新建方案
      </button>
    </div>
    <aside v-if="hasWarnings" class="v-warn finder-warning" role="alert">
      <b>部分记录需在保司原渠道核实，请勿重复提交。</b>
      <div v-for="warning in workspace.warnings" :key="warning">{{ warning }}</div>
      <div v-for="h in progressOnly" :key="h.handoff_id">
        {{ keyOf(h) }} · 原流水 {{ h.handoff_id }} ·
        {{ h.status === 'settled' && h.evidence?.verified === false ? '回执待核实' : status(h.status) }}（只读）
      </div>
    </aside>
    <p v-if="!rows.length && !hasWarnings">暂无建议书</p>
    <template v-if="rows.length && showList">
      <div v-if="active || !home" class="v-row">
        <small role="status">
          <template v-if="!matches.length">未找到匹配版本，请调整客户、编号或状态。</template>
          <template v-else>共 {{ matches.length }} 个版本，请核对客户和版本后打开。</template>
        </small>
        <button v-if="active" class="v-link" @click="keyword = filter = ''">清空筛选</button>
      </div>
      <template v-if="home">
        <button v-if="selected && !active" class="v-line v-resume" @click="select(selected)">
          继续上次 · {{ selected.quote.region }} · V{{ selected.version }}
          <b>{{ selected.quote.insured_tons }} 吨 →</b>
        </button>
        <button
          v-for="{ p, state, latest, tone, customerName } in matches.slice(0, limit)"
          :key="keyOf(p)"
          class="v-line"
          @click="select(p)"
        >
          <span>
            <b :title="p.proposal_id">
              {{ p.customer_ref ? customerName : p.quote.region }} · {{ p.proposal_id.slice(-6) }}
            </b>
            · V{{ p.version }} {{ latest ? '最新' : '历史版本' }}
            <small>
              {{ p.customer_ref ? p.quote.region + ' · ' : '' }}保障价 {{ p.product.guarantee_price }} ·
              {{ p.quote.insured_tons }} 吨 · {{ time(p.created_at) }}
            </small>
            <small v-if="p.handoff_id">流水 {{ p.handoff_id }}</small>
          </span>
          <span class="v-tag" :class="tone">{{ state }}</span>
        </button>
      </template>
      <table v-else-if="matches.length" aria-label="建议书列表">
        <thead>
          <tr>
            <th scope="col">客户</th>
            <th scope="col">保障方案</th>
            <th scope="col">跟进状态</th>
            <th scope="col">建议书编号与版本</th>
            <th scope="col">创建时间</th>
            <th scope="col">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="{ p, state, customerName, tone, latest } in matches.slice(0, limit)"
            :key="keyOf(p)"
            :aria-current="p === selected ? 'true' : undefined"
          >
            <td>
              <b>{{ customerName }}</b>
              <small v-if="p.customer_ref && customerName !== p.customer_ref">{{ p.customer_ref }}</small>
            </td>
            <td>
              {{ p.quote.region }}
              <small>{{ price(p.product.guarantee_price) }} 元/吨 · {{ price(p.quote.insured_tons) }} 吨</small>
            </td>
            <td><span class="v-tag" :class="tone">{{ state }}</span></td>
            <td>
              V{{ p.version }} · {{ latest ? '最新' : '历史版本' }}
              <b v-if="p === selected" class="finder-selected">当前</b>
              <small>{{ p.proposal_id }}</small>
              <small v-if="p.handoff_id">流水 {{ p.handoff_id }}</small>
            </td>
            <td><time :datetime="p.created_at">{{ time(p.created_at) }}</time></td>
            <td>
              <button class="v-link" :aria-label="'打开 ' + keyOf(p)" @click="select(p)">
                打开
              </button>
            </td>
          </tr>
        </tbody>
      </table>
      <button v-if="matches.length > limit" class="v-link" @click="limit += 10">
        显示更多（共 {{ matches.length }} 个版本）
      </button>
    </template>
  </section>
  <div v-if="selected && !home" v-show="!showList" class="finder-detail">
    <slot />
  </div>
</template>
<style scoped>
.finder {
  container-type: inline-size;
}
.finder-detail {
  display: contents;
}
.finder-warning {
  max-height: 10rem;
  overflow: auto;
  font-size: 13px;
}
.finder .urgent {
  background: #fff2d8;
  color: #814411;
}
.finder .neutral {
  background: #eef2f8;
  color: #43546d;
}
.finder .v-line {
  overflow-wrap: anywhere;
}
.finder .v-versions {
  gap: 4px;
}
.finder .v-versions [aria-pressed='true'] {
  background: var(--v-soft);
  color: var(--v-primary);
}
.finder-search {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 158px;
  gap: 10px;
  width: 100%;
}
.finder-search div {
  position: relative;
}
.finder-search svg {
  position: absolute;
  left: 10px;
  top: 50%;
  transform: translateY(-50%);
  color: var(--muted);
  pointer-events: none;
}
.finder-search input {
  padding-left: 34px;
  text-overflow: ellipsis;
}
.finder.compact .finder-search {
  flex: 1 1 380px;
}
.finder-toolbar .v-btn,
.finder-toolbar .finder-toggle,
.finder-toolbar input,
.finder-toolbar select {
  height: 38px;
  min-height: 38px;
  padding-block: 6px;
}
.finder-toolbar .v-btn {
  padding-inline: 12px;
}
.finder-toolbar .v-btn:hover {
  background: var(--v-soft);
  border-color: var(--v-primary);
  color: var(--v-primary);
}
.finder-toolbar .finder-version {
  width: 116px;
}
.finder-toggle {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.finder-toggle[aria-expanded='true'] svg {
  transform: rotate(180deg);
}
.finder table {
  width: 100%;
  border-collapse: collapse;
  table-layout: fixed;
  text-align: left;
  color: var(--ink);
}
.finder th,
.finder td {
  padding: 10px 12px;
  border-bottom: 1px solid var(--line);
}
.finder th {
  background: #f3f6fa;
  color: var(--muted);
  font-weight: 550;
  font-size: 13px;
}
.finder th:nth-child(4) {
  width: 25%;
}
.finder th:nth-child(5) {
  width: 13%;
}
.finder th:last-child {
  width: 70px;
}
.finder tr[aria-current] {
  background: var(--v-soft);
}
.finder-selected {
  font-size: 12px;
  color: var(--v-primary);
  margin-left: 5px;
}
.finder tbody tr:hover {
  background: #f6f9ff;
}
.finder td small {
  display: block;
  margin-top: 2px;
}
.finder td .v-tag {
  display: inline-block;
  white-space: normal;
}
.finder td button {
  min-height: 36px;
  width: 100%;
}
@container (max-width: 920px) {
  .finder.compact .finder-search {
    order: 1;
    flex-basis: 100%;
  }
}
@container (max-width: 760px) {
  .finder thead {
    position: absolute;
    clip-path: inset(50%);
    width: 1px;
    height: 1px;
    overflow: hidden;
  }
  .finder tbody tr {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
    padding: 10px;
    gap: 6px;
    border-top: 1px solid var(--line);
  }
  .finder td {
    border: 0;
    padding: 0;
  }
  .finder td:nth-child(3) {
    grid-area: 1 / 2;
    text-align: right;
  }
  .finder td:nth-child(2),
  .finder td:nth-child(4) {
    grid-column: 1 / -1;
  }
  .finder td small {
    display: inline;
    margin-left: 5px;
  }
  .finder td time {
    font-size: 12px;
    color: var(--muted);
  }
  .finder td button {
    min-width: 54px;
  }
}
@container (max-width: 580px) {
  .compact .finder-toolbar {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 116px;
    gap: 8px;
  }
  .compact .finder-search {
    display: contents;
  }
  .compact .finder-search div,
  .compact .finder-search:not(:has(+ .finder-version)) select {
    grid-column: 1 / -1;
  }
  .compact .finder-version {
    width: 100%;
  }
  .compact .v-versions,
  .compact .v-btn {
    grid-column: 2;
    justify-self: end;
  }
}
@container (max-width: 480px) {
  .finder-search {
    grid-template-columns: minmax(0, 1fr);
  }
}
@media print {
  .finder {
    display: none !important;
  }
}
</style>
