<script setup lang="ts">
import { useAvailability } from './pilot'
import { computed, ref, watch } from 'vue'
import { keyOf, status, time, type Proposal, type Workspace } from './v3'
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
  filter = ref('')
const handoffs = computed(() => new Map(props.workspace.handoffs.map((h) => [keyOf(h), h])))
const newest = computed(() => {
  const versions = new Map<string, number>()
  for (const p of props.workspace.proposals)
    versions.set(p.proposal_id, Math.max(versions.get(p.proposal_id) || 0, p.version))
  return versions
})
const isLatest = (p: Proposal) => p.version === newest.value.get(p.proposal_id)
const { needsQuote } = useAvailability(() => props.workspace)
function state(p: Proposal) {
  const h = handoffs.value.get(keyOf(p))
  if (h) return status(h.status)
  if (p.handoff_id) return '原单待核实'
  if (!isLatest(p)) return '历史版本'
  if (needsQuote(p)) return '待重新询价'
  return p.intent ? '已记录意向' : '待讲解'
}
const states = computed(() => [...new Set(props.workspace.proposals.map(state))])
const urgent = new Set(['pending', 'supplement', 'quote_changed', 'transferred', 'unverified'])
function priority(p: Proposal) {
  const h = handoffs.value.get(keyOf(p))
  if (h) return urgent.has(h.status) ? 0 : 2
  return p.handoff_id ? 0 : isLatest(p) ? 1 : 2
}
const normalize = (text: string) => text.toLowerCase().replace(/[\s·]+/g, '')
const matches = computed(() => {
  const term = normalize(keyword.value)
  return props.workspace.proposals
    .filter((p) => {
      if (filter.value && filter.value !== state(p)) return false
      if (!term) return true
      const h = handoffs.value.get(keyOf(p))
      return [
        keyOf(p),
        p.basis_id,
        p.selection_id,
        p.product.terms_version,
        p.quote.official_quote_id,
        p.handoff_id,
        p.customer_ref,
        p.product.product_version,
        String(p.product.guarantee_price),
        p.quote.quote_id,
        h?.handoff_id,
        h?.draft_no,
        h?.acceptance_no,
        h?.policy_no,
        ...(h?.receipts.map((r) => r.event_id) ?? []),
      ].some((s) => s && normalize(s).includes(term))
    })
    .sort((a, b) => priority(a) - priority(b) || Date.parse(b.created_at) - Date.parse(a.created_at))
})
const versions = computed(() =>
  props.workspace.proposals
    .filter((p) => p.proposal_id === props.current?.proposal_id)
    .sort((a, b) => b.version - a.version),
)
const active = computed(() => !!filter.value || !!keyword.value.trim())
const selectedMatch = computed(() => {
  const key = props.current && keyOf(props.current)
  return matches.value.some((p) => keyOf(p) === key) ? key : ''
})
const expanded = ref(false)
const limit = ref(4)
watch(
  () => props.scope,
  () => {
    keyword.value = filter.value = ''
    limit.value = 4
  },
)
watch([keyword, filter], () => (limit.value = 4))
function select(p: Proposal) {
  expanded.value = false
  keyword.value = filter.value = ''
  emit('open', p)
}
function change(event: Event) {
  const p = matches.value.find((p) => keyOf(p) === (event.target as HTMLSelectElement).value)
  if (p) select(p)
}
</script>
<template>
  <section class="v-card finder" :class="{ compact: !home }">
    <div class="v-row">
      <h2>{{ home ? '跟进待办' : '建议书台账' }}</h2>
      <div v-if="actions?.includes('team')" class="v-actions v-versions" role="group" aria-label="跟进范围">
        <button :aria-pressed="scope !== 'team'" @click="emit('scope', 'mine')">我的</button>
        <button :aria-pressed="scope === 'team'" @click="emit('scope', 'team')">团队</button>
      </div>
      <button
        v-if="!home && current && !active"
        class="v-link"
        :aria-expanded="expanded"
        @click="expanded = !expanded"
      >
        {{ expanded ? '收起列表' : '展开列表' }}
      </button>
      <button v-if="home" class="v-link" @click="emit('all')">全部方案 →</button>
    </div>
    <div v-if="workspace.proposals.length" class="v-search">
      <input
        v-model="keyword"
        type="search"
        aria-label="按编号查找"
        placeholder="建议书版本、流水、受理号或保单号"
      />
      <select v-model="filter" aria-label="筛选跟进状态">
        <option value="">全部状态</option>
        <option v-for="s in states" :key="s">{{ s }}</option>
      </select>
      <label v-if="!home">
        建议书版本
        <select aria-label="建议书版本" :value="selectedMatch" :disabled="!matches.length" @change="change">
          <option value="" disabled>
            {{ matches.length ? '请选择建议书编号与版本' : '没有匹配的建议书' }}
          </option>
          <option v-for="p in matches" :key="keyOf(p)" :value="keyOf(p)">
            {{ keyOf(p) }} · 保障价 {{ p.product.guarantee_price }} · {{ p.quote.insured_tons }} 吨 ·
            {{ state(p) }}{{ isLatest(p) ? ' · 最新' : '' }}
          </option>
        </select>
      </label>
      <button v-if="!home" class="v-link" @click="emit('create')">＋ 新建方案</button>
    </div>
    <div v-if="!home && current && !active" class="v-actions v-versions">
      <small>同一建议书</small>
      <button
        v-for="p in versions"
        :key="keyOf(p)"
        :aria-pressed="keyOf(current) === keyOf(p)"
        @click="select(p)"
      >
        V{{ p.version }} · {{ p.quote.insured_tons }} 吨 · {{ isLatest(p) ? '最新' : '历史版本' }}
      </button>
    </div>
    <div v-if="!workspace.proposals.length" class="v-row">
      <p>暂无建议书</p>
      <button v-if="actions?.includes('sales')" class="v-link" @click="emit('create')">＋ 新建方案</button>
    </div>
    <template v-else-if="home || active || !current || expanded">
      <div v-if="active" class="v-row">
        <small role="status">
          {{
            matches.length
              ? '找到 ' + matches.length + ' 个版本，点击打开'
              : '未找到匹配版本，请调整编号或状态。'
          }}
        </small>
        <button class="v-link" @click="keyword = filter = ''">清空筛选</button>
      </div>
      <button
        v-if="home && current && selectedMatch && !active"
        class="v-line v-resume"
        @click="select(current)"
      >
        继续上次 · {{ current.quote.region }} · V{{ current.version }}
        <b>{{ current.quote.insured_tons }} 吨 →</b>
      </button>
      <button v-for="p in matches.slice(0, limit)" :key="keyOf(p)" class="v-line" @click="select(p)">
        <span>
          <b :title="p.proposal_id"
            >{{ p.quote.region }} · {{ home ? p.proposal_id.slice(-6) : p.proposal_id }}</b
          >
          · V{{ p.version }} {{ isLatest(p) ? '最新' : '历史版本' }}
          <small>
            保障价 {{ p.product.guarantee_price }} · {{ p.quote.insured_tons }} 吨 · {{ time(p.created_at) }}
          </small>
          <small v-if="p.handoff_id">流水 {{ p.handoff_id }}</small>
        </span>
        <span class="v-tag" :class="{ urgent: priority(p) === 0 }">{{ state(p) }}</span>
      </button>
      <button v-if="matches.length > limit" class="v-link" @click="limit += 10">
        显示更多（共 {{ matches.length }} 个版本）
      </button>
    </template>
  </section>
  <slot v-if="!active || selectedMatch" />
</template>
<style scoped>
.finder .urgent {
  background: #fff2d8;
  color: #814411;
}
.finder .v-line {
  overflow-wrap: anywhere;
}
.finder .v-versions [aria-pressed='true'] {
  background: var(--v-soft, #edf4ff);
  color: var(--v-primary, #2456a6);
}
@media print {
  .finder {
    display: none !important;
  }
}
</style>
