<script setup lang="ts">
import BasisSummary from './BasisSummary.vue'
import Icon from './Icon.vue'
import { matchesHandoff, useFollowState } from './followState'
import { computed, nextTick, ref, watch } from 'vue'
import ProposalV3 from './ProposalV3.vue'
import PlanAdvice from './PlanAdvice.vue'
import {
  v3,
  requestId,
  price,
  post,
  time,
  keyOf,
  status,
  type Handoff,
  type Proposal,
  type Workspace,
} from './v3'
const props = defineProps<{
  proposal: Proposal
  workspace: Workspace
  receipts: boolean
  canResearch?: boolean
  actions: string[]
  employeeId: string
  commit?: (request: () => Promise<[Proposal, Handoff?]>) => void
  saving?: boolean
  saveError?: string
}>()
const emit = defineEmits<{
  'view-selection': [id: string]
  refresh: []
  revise: []
  present: [customer: string]
  update: [proposal: Proposal, handoff?: Handoff]
  navigate: [page: string]
}>()
function archivedTier(id: string | null) {
  const row = props.proposal.advice?.rows.find((r) => r.basis_id === id)
  return row ? price(row.guarantee_price) + ' 档' : '无'
}
const follow = useFollowState(() => props.workspace)
const info = computed(() => follow(props.proposal))
const multipleVersions = computed(() =>
  props.workspace.proposals.some(
    (p) => p.proposal_id === props.proposal.proposal_id && p.version !== props.proposal.version,
  ),
)
const handoff = computed(() => info.value.handoff)
const evidence = computed(() => (props.actions.includes('details') ? handoff.value?.evidence : null))
const canEdit = computed(
  () => props.actions.includes('sales') && props.employeeId === props.proposal.actor_id,
)
const canTransfer = computed(() => canEdit.value && props.actions.includes('handoff'))
const fixingDays = computed(() =>
  props.proposal.product.fixing_dates.map((date) => ({
    date,
    price: evidence.value?.fixings?.find((r) => r.date === date)?.price,
  })),
)
const fundsDifference = computed(() => {
  const e = evidence.value
  if (e?.approved_amount == null || e.paid_amount == null || !e.funds?.length) return
  return Math.round(e.paid_amount * 100) - Math.round(e.approved_amount * 100)
})
const receiptPanel = ref<HTMLElement>()
const receiptHeading = ref<HTMLElement>()
const verifyButton = ref<HTMLButtonElement>()
const terms = computed(() => props.proposal.product)
// 只用核验通过的采价及规则回执解释金额，不以批准额或实付额代替规则额。
const explanation = computed(() => {
  const e = evidence.value
  if (
    !e?.checks?.fixings ||
    !e.checks.rule ||
    e.fixings?.length !== 5 ||
    fixingDays.value.some((f) => !Number.isFinite(f.price)) ||
    e.insured_tons !== props.proposal.quote.insured_tons ||
    e.settlement_price == null ||
    e.rule_amount == null ||
    !Number.isFinite(e.insured_tons) ||
    e.insured_tons <= 0
  )
    return
  const { guarantee_price, deductible_per_ton, payout_cap_per_ton } = terms.value
  if (
    ![guarantee_price, deductible_per_ton, payout_cap_per_ton, e.rule_amount, e.settlement_price].every(
      Number.isFinite,
    )
  )
    return
  return {
    prices: fixingDays.value.map((f) => price(f.price)).join(' + '),
    difference: guarantee_price - e.settlement_price - deductible_per_ton,
    perTon: e.rule_amount / e.insured_tons,
  }
})

async function showReceipt() {
  emit('navigate', 'receipts')
  await nextTick()
  const panel = receiptPanel.value
  if (!panel) return
  receiptHeading.value?.focus({ preventScroll: true })
  // 短屏仅移动容纳完整回执所需的距离。长回执从标题开始，其他流水保留自然滚动。
  const { top, bottom } = panel.getBoundingClientRect()
  const overflow = bottom + 12 - window.innerHeight
  if (overflow > 0) window.scrollBy({ top: Math.min(overflow, top - 12), behavior: 'instant' })
}
async function returnToHandoff() {
  emit('navigate', 'follow')
  await nextTick()
  verifyButton.value?.focus()
}
const checkLabels = {
  fixings: '合同采价',
  rule: '规则计赔',
  assessment: '人工核定',
  approval: '批准金额',
  funds: '资金合计',
}
const customer = ref(props.proposal.customer_ref || '')
const notice = ref('')
const error = ref('')
const refreshing = ref(false)
const busy = computed(() => props.saving || refreshing.value)
const selectedCustomer = computed(() =>
  props.workspace.customers.find((c) => c.customer_ref === customer.value),
)
const canRevise = computed(() => canEdit.value && info.value.latest && !props.proposal.handoff_id)
const canRefresh = computed(() => !!props.proposal.handoff_id && props.actions.includes('sales') &&
  (canEdit.value || props.actions.includes('team')))
watch(() => props.proposal.customer_ref, (value) => {
  customer.value = value || ''
})

const differenceLabel = computed(() => {
  const { originalPremium, difference } = info.value
  if (difference == null) return '差额待核实'
  if (difference === 0) return '与原保费相同'
  const delta = Math.abs(difference)
  const rate = originalPremium ? '（' + price(delta / originalPremium * 100) + '%）' : ''
  return (difference > 0 ? '增加 ' : '减少 ') + price(delta) + ' 元' + rate
})
const advice: Record<string, string> = {
  pending: '请凭交接流水向保司查询受理结果，勿重复提交。',
  supplement: '请按回执要求在保司原渠道补件，再刷新进度。',
  draft: '请在保司原渠道核对草稿并完成投保手续，等待受理回执。',
  transferred: '请凭交接流水在保司原渠道核实是否受理，勿重复提交。',
  quote_changed: '回传金额仅供核对，请客户在保司原渠道重新确认保费。',
  accepted: '请核对受理号，等待保司回传出单结果。',
  issued: '请核对保单号和保障信息，后续进度以保司回执为准。',
  settled: '请核对保司结案记录，实际到账情况以保司确认为准。',
}
const guidance = computed(() => {
  if (handoff.value?.status === 'settled' && evidence.value?.verified === false)
    return '保司已回传结案进度，回执明细仍待核实。请核验采价与资金。'
  return advice[handoff.value?.status ?? ''] || '原单资料待核实，请凭交接流水联系保司，勿重复提交。'
})
const emptyReceipt = computed(() => {
  if (!props.proposal.handoff_id)
    return ['本版尚未交接', '交接后，保司回传的采价与资金明细可在此核验。']
  if (!props.actions.includes('details'))
    return ['无回执明细查看权限', '请联系有明细查看权限的经办人核验采价与资金。']
  if (!handoff.value || handoff.value.status === 'unverified')
    return ['原单待核实', '本版与交接记录暂无法核对，请返回跟进核实原流水。']
  if (!handoff.value.receipts.length)
    return ['尚未收到保司回执', '已生成交接流水，可稍后刷新办理进度。']
  return ['仅收到办理进度', '保司尚未回传采价或资金明细，可稍后刷新办理进度。']
})
const historyOpen = ref(false)
const events = computed(() => {
  const rows = handoff.value?.receipts ?? []
  return historyOpen.value ? rows : rows.slice(-3)
})
const clipboard = ref<'copied' | 'manual'>()
const fallback = ref<HTMLInputElement>()
async function copyHandoff() {
  const id = props.proposal.handoff_id
  if (!id) return
  clipboard.value = undefined
  try {
    await navigator.clipboard.writeText(id)
    clipboard.value = 'copied'
  } catch {
    clipboard.value = 'manual'
    await nextTick()
    fallback.value?.select()
  }
}
const presentButton = ref<HTMLButtonElement>()
function resume(previous?: string) {
  const p = props.proposal
  if (
    previous && canEdit.value && !info.value.inactive &&
    !p.intent && !p.customer_ref && !p.handoff_id && !handoff.value &&
    props.workspace.customers.some((c) => c.customer_ref === previous)
  ) customer.value = previous
  presentButton.value?.focus({ preventScroll: true })
}
defineExpose({ resume })
const paper = ref<InstanceType<typeof ProposalV3>>()
function print() {
  if (paper.value?.verification === 'ready') window.print()
}
// 只读刷新与意向、投保分开处理，查询失败时保留已核对过的资料。
async function refreshProgress() {
  const p = props.proposal
  if (busy.value || !canRefresh.value || !p.handoff_id) return
  refreshing.value = true
  error.value = notice.value = ''
  const previous = handoff.value
  try {
    const h = await v3<Handoff>('/handoffs/' + encodeURIComponent(p.handoff_id))
    if (p !== props.proposal || previous !== handoff.value) return
    if (!matchesHandoff(p, h)) throw new Error('交接回执与本版建议书不符，请核实原流水。')
    const known = new Set(previous?.receipts.map((r) => r.receipt_id))
    const added = h.receipts.filter((r) => !known.has(r.receipt_id)).length
    notice.value = added ? '已更新 ' + added + ' 条回执' : '已刷新，暂无新回执'
    emit('update', p, h)
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    refreshing.value = false
  }
}

// 同一版同一客户的重试复用请求号。原流水一旦存在，只能查单。
const intentIds = new Map<string, string>()
let transferId = ''
function submit() {
  const p = props.proposal
  const refId = selectedCustomer.value?.customer_ref
  if (busy.value || !canRevise.value || info.value.inactive || !refId || !props.commit) return
  if (
    p.intent &&
    (!canTransfer.value || info.value.needsQuote || refId !== p.customer_ref ||
      paper.value?.verification !== 'ready')
  ) return
  const path = '/proposals/' + encodeURIComponent(p.proposal_id) + '/' + p.version
  // 切换版本会卸载本组件。由工作台接收原版结果，避免切单后向其他版本回写。
  props.commit(async () => {
    if (!p.intent) {
      const id = intentIds.get(refId) ?? requestId()
      intentIds.set(refId, id)
      const saved = await post<Proposal>(path + '/intent', { customer_ref: refId, request_id: id })
      if (
        keyOf(saved) !== keyOf(p) ||
        saved.actor_id !== p.actor_id ||
        saved.customer_ref !== refId ||
        saved.quote.quote_id !== p.quote.quote_id ||
        !saved.intent
      )
        throw new Error('意向记录与本版建议书不符，请刷新后核实。')
      return [saved]
    }
    const h = await post<Handoff>(path + '/handoff', { request_id: (transferId ||= requestId()) })
    const updated = { ...p, handoff_id: h.handoff_id }
    if (!matchesHandoff(updated, h))
      throw new Error('交接回执与本版建议书不符，请核实原流水。')
    return [updated, h]
  })
}
</script>
<template>
  <div v-if="!receipts" class="v-split follow">
    <header class="v-card identity" data-testid="follow-identity">
      <div>
        <div class="v-actions">
          <Icon name="user" />
          <h2>{{ proposal.customer_ref ? info.customerName : '未关联客户' }}</h2>
          <span>{{ proposal.quote.region }}</span>
          <span v-if="!canEdit" class="muted">团队记录只读</span>
        </div>
        <div class="v-actions context">
          <span>{{ keyOf(proposal) }}</span>
          <b v-if="multipleVersions">{{ info.latest ? '最新版本' : '历史版本' }}</b>
          <span v-if="info.archived">已归档 · 仅供回看</span>
          <span v-else-if="proposal.handoff_id">原单已锁定</span>
        </div>
      </div>
      <div class="v-actions">
        <button
          ref="presentButton"
          class="v-btn"
          :class="{ primary: !proposal.intent && !proposal.handoff_id && !selectedCustomer && !info.needsQuote && canEdit }"
          :disabled="busy || paper?.verification !== 'ready'"
          @click="emit('present', !proposal.intent && selectedCustomer ? customer : '')"
        >
          <Icon name="eye" :size="17" />客户讲解
        </button>
        <button class="v-btn" :disabled="paper?.verification !== 'ready'" @click="print">打印原建议书</button>
      </div>
    </header>
    <div class="v-stack proposal">
      <ProposalV3
        ref="paper"
        :key="keyOf(proposal) + proposal.quote.quote_id"
        :proposal="proposal"
        :archived="info.needsQuote"
        :quote-changed="info.changed"
        :quote-label="info.quoteLabel"
        :catalog-label="info.catalogLabel"
      />
      <button v-if="paper?.verification === 'failed'" class="v-link" @click="emit('refresh')">
        刷新原版资料
      </button>
      <details v-if="proposal.advice && proposal.comparison?.rows" class="v-card notes advice-history" data-testid="advice-history">
        <summary>
          <strong>选档回顾</strong>
          <template v-if="proposal.advice.recommended_basis_id"> · 当时推荐 {{ archivedTier(proposal.advice.recommended_basis_id) }}
          </template>
          <template v-if="proposal.advice.alternative_basis_id">
            · 备选 {{ archivedTier(proposal.advice.alternative_basis_id) }}
          </template>
          · 业务选择 {{ price(proposal.quote.guarantee_price) }} 档
        </summary>
        <p>保存于 {{ time(proposal.created_at) }}（北京）· 仅供内部复核</p>
        <p v-if="proposal.reason">选档理由 · {{ proposal.reason }}</p>
        <PlanAdvice
          v-if="'upgrades' in proposal.advice"
          :average="proposal.comparison.settlement_price"
          :local="proposal.comparison.local_price"
          :advice="proposal.advice"
          :comparison-rows="proposal.comparison.rows"
          :chosen="proposal.basis_id"
          :authorized="!!proposal.selection?.has_forecast"
          archived
        />
        <div v-else>
          <p>旧版记录 · 保障 {{ price(proposal.advice.request.insured_tons) }} 吨 · 保费预算
            {{ proposal.advice.request.budget == null ? '未设' : price(proposal.advice.request.budget) + ' 元' }}
            · 最低情景赔款
            {{ proposal.advice.request.min_payout == null ? '未设' : price(proposal.advice.request.min_payout) + ' 元' }}
          </p>
          <template v-if="proposal.selection?.has_forecast">
            <p>原下调幅度 {{ price(proposal.advice.request.stress_drop) }} 元/吨，预测
              {{ price(proposal.advice.forecast) }} → {{ price(proposal.advice.forecast_stress) }}，
              前五日均价 {{ price(proposal.advice.baseline) }} → {{ price(proposal.advice.baseline_stress) }} 元/吨。
            </p>
            <p v-for="r in proposal.advice.rows" :key="r.basis_id">
              {{ price(r.guarantee_price) }} 档 · 总保费 {{ price(r.premium) }} 元
              · 两情景赔款 {{ price(r.forecast_payout) }} / {{ price(r.baseline_payout) }} 元
              <span v-if="r.below_reference"> · 回价低于模型含费参考</span>
            </p>
            <p>{{ proposal.advice.message }} {{ proposal.advice.rule }}</p>
          </template>
        </div>
      </details>
      <details class="v-card notes">
        <summary>查看选档与计费记录</summary>
        <BasisSummary
          v-if="proposal.basis"
          :basis="proposal.basis"
          :tons="proposal.quote.insured_tons"
          :archived="info.inactive || !!proposal.handoff_id"
        />
        <p v-if="proposal.reason && !proposal.advice">选档理由 · {{ proposal.reason }}</p>
        <template v-if="proposal.selection">
          <div class="v-row">
            <strong>候选档位报告 · V{{ proposal.selection.version }}</strong>
            <button
              v-if="canResearch"
              class="v-link"
              @click="emit('view-selection', proposal.selection.selection_id)"
            >
              查看测算记录
            </button>
          </div>
          <p>讲解重点 · {{ proposal.selection.highlight }}</p>
          <p>适用条件 · {{ proposal.selection.scope }}</p>
          <small>引用版本有效期至 {{ time(proposal.selection.expires_at) }}（北京）</small>
        </template>
        <div
          v-for="row in proposal.comparison?.rows?.filter((r) => r.basis_id)"
          :key="row.basis_id + '-' + row.insured_tons"
          class="event"
        >
          <b>{{ price(row.guarantee_price) }} 档 · {{ row.insured_tons }} 吨</b>
          <p v-if="row.official_quote_id">保司报价号 {{ row.official_quote_id }}</p>
          <p v-if="row.source_id && row.source_id !== row.official_quote_id">
            计费来源号 {{ row.source_id }}
          </p>
          <p v-if="row.quote_id">计费记录 {{ row.quote_id }}</p>
          <small v-if="row.issued_at">计费时间 {{ time(row.issued_at) }}（北京）</small>
          <small v-if="row.expires_at"> · 有效期至 {{ time(row.expires_at) }}（北京）</small>
        </div>
      </details>
    </div>
    <section class="v-card transfer" aria-label="投保交接">
      <div class="v-row">
        <h2>投保交接</h2>
        <span class="v-tag" :class="info.tone">{{ info.state }}</span>
      </div>
      <template v-if="proposal.handoff_id">
        <div v-if="info.changed" class="premium" data-testid="premium-change">
          <span>原保费<b>{{ price(info.originalPremium) }} 元</b></span>
          <Icon name="arrow" :size="19" />
          <span>保司回传<b>{{ price(info.externalPremium) }} 元</b></span>
          <strong>{{ differenceLabel }}</strong>
        </div>
        <small v-if="info.changed && handoff?.status !== 'quote_changed'">
          以上为历史变价记录，实际保费请向保司核实。
        </small>
        <p class="guidance">{{ guidance }}</p>
        <p v-if="handoff?.reason && !events.some((r) => r.reason === handoff?.reason)">
          {{ handoff.reason }}
        </p>
        <div class="v-actions">
          <button
            v-if="canRefresh"
            class="v-btn"
            :class="{ primary: !evidence }"
            :disabled="busy"
            @click="refreshProgress"
          >
            <Icon name="refresh" :size="16" />{{ busy ? '正在刷新…' : '刷新办理进度' }}
          </button>
          <button v-if="evidence" ref="verifyButton" class="v-btn primary" @click="showReceipt">
            核验采价与资金
          </button>
          <button class="v-link" @click="copyHandoff">复制交接流水</button>
        </div>
        <small v-if="canRefresh">按原流水读取已收回执，不会确认保费或重复投保。</small>
        <p v-if="notice" role="status">{{ notice }}</p>
        <div v-if="error" role="alert" class="gg-error">{{ error }}</div>
        <p v-if="clipboard === 'copied'" role="status">交接流水已复制</p>
        <template v-if="clipboard === 'manual'">
          <p role="status">复制失败，请手动复制交接流水</p>
          <input ref="fallback" aria-label="交接流水" readonly :value="proposal.handoff_id" />
        </template>
        <details class="notes references">
          <summary>交接流水与相关编号</summary>
          <dl>
            <dt>交接流水</dt>
            <dd>{{ proposal.handoff_id }}</dd>
            <dt>客户引用</dt>
            <dd>{{ proposal.customer_ref || '未返回' }}</dd>
            <dt>保司报价号</dt>
            <dd>{{ proposal.quote.official_quote_id || '未返回' }}</dd>
            <template v-if="handoff?.draft_no">
              <dt>草稿号</dt>
              <dd>{{ handoff.draft_no }}</dd>
            </template>
            <dt>受理号</dt>
            <dd>{{ handoff?.acceptance_no || '未返回' }}</dd>
            <dt>保单号</dt>
            <dd>{{ handoff?.policy_no || '未返回' }}</dd>
          </dl>
        </details>
        <template v-if="handoff">
          <div class="v-row timeline">
            <h3>回执记录（{{ handoff.receipts.length }}）</h3>
            <small>进度更新 {{ time(handoff.updated_at) }}（北京）</small>
          </div>
          <button
            v-if="handoff.receipts.length > 3"
            class="v-link"
            :aria-expanded="historyOpen"
            @click="historyOpen = !historyOpen"
          >
            {{ historyOpen ? '仅看最近 3 条' : '查看更早的回执' }}
          </button>
          <ol v-if="events.length" class="events">
            <li v-for="r in events" :key="r.receipt_id">
              <div class="v-row">
                <b>{{ status(r.status) }}</b>
                <small>{{ time(r.created_at) }}</small>
              </div>
              <small v-if="r.event_id">回执号 {{ r.event_id }}</small>
              <p v-if="r.reason">{{ r.reason }}</p>
            </li>
          </ol>
          <p v-else>尚未收到保司回执。</p>
        </template>
      </template>
      <template v-else-if="canRevise">
        <p v-if="info.needsQuote">请调整方案，重新询价并保存新版本后再交接。</p>
        <form v-if="!info.inactive" @submit.prevent="submit">
          <fieldset :disabled="busy">
            <label v-if="!proposal.intent">
              保司客户引用
              <select v-model="customer" required>
                <option value="">选择已建档客户</option>
                <option v-for="c in workspace.customers" :key="c.customer_ref" :value="c.customer_ref">
                  {{ c.label }} · {{ c.customer_ref }}
                </option>
              </select>
            </label>
            <div v-else class="v-note intent">
              <strong>客户引用 {{ proposal.customer_ref }}</strong>
              <div>{{ price(proposal.quote.guarantee_price) }} 档 · {{ proposal.quote.insured_tons }} 吨 ·
                保费 {{ price(proposal.quote.premium) }} 元</div>
              <div v-if="proposal.quote.official_quote_id">保司报价号 {{ proposal.quote.official_quote_id }}</div>
            </div>
            <p v-if="!selectedCustomer && (proposal.intent || !workspace.customers.length)">
              请在保司原渠道核实客户档案，缺档时先补齐资料。
            </p>
            <small>意向仅供跟进，客户确认与签署由保司渠道办理。</small>
            <button
              v-if="!proposal.intent"
              class="v-btn"
              :class="{ primary: selectedCustomer && !info.needsQuote }"
              :disabled="!selectedCustomer"
            >记录意向</button>
            <button
              v-else-if="canTransfer"
              class="v-btn primary"
              :disabled="info.needsQuote || !selectedCustomer || paper?.verification !== 'ready'"
            >
              转保司投保
            </button>
            <p v-else>请由获交接授权的经办人办理。</p>
          </fieldset>
        </form>
        <button
          class="v-btn"
          :class="{ primary: info.needsQuote }"
          :disabled="busy"
          @click="emit('revise')"
        >
          调整方案 · 重新询价
        </button>
      </template>
      <p v-else-if="!canEdit">请联系原经办人办理。</p>
      <p v-else>本版只读，请核实最新版本 V{{ info.latestVersion }} 的资料后再办理。</p>
      <small v-if="saving" role="status">正在提交本版资料，请勿重复办理。</small>
      <div v-else-if="saveError" role="alert" class="gg-error">{{ saveError }}</div>
    </section>
  </div>
  <section v-else-if="evidence && handoff" ref="receiptPanel" class="v-card v-receipt">
    <div class="v-row">
      <h2 ref="receiptHeading" tabindex="-1">保司回执 · 只读核验</h2>
      <div class="v-row">
        <span :class="evidence.verified ? 'v-tag' : 'v-warn'">{{ evidence.verification_summary }}</span>
        <button v-if="canRefresh" class="v-btn" :disabled="busy" @click="refreshProgress">刷新办理进度</button>
        <button class="v-link" @click="returnToHandoff">返回交接</button>
      </div>
    </div>
    <div v-if="error" class="gg-error" role="alert">{{ error }}</div>
    <p v-if="notice" role="status">{{ notice }}</p>
    <small v-if="canRefresh">按原流水读取已收回执，不会确认保费或重复投保。</small>
    <div class="receipt-refs">
      <strong>{{ info.customerName }} · {{ proposal.quote.region }}</strong>
      <strong>建议书 {{ keyOf(proposal) }}</strong>
      <span>交接 {{ handoff.handoff_id }}</span>
      <span>保单 {{ handoff.policy_no || '未返回' }}</span>
      <span>回执 {{ evidence.receipt_id }}</span>
      <span v-if="proposal.basis_id">可售依据 {{ proposal.basis_id }}</span>
    </div>
    <small v-if="evidence.verification_scope">{{ evidence.verification_scope }}</small>
    <div class="v-row">
      <h3>{{ evidence.ticker }} · 合同五日结算价（元/吨）</h3>
      <span v-if="explanation">
        合同均价 = （{{ explanation.prices }}）÷ 5 =
        <strong>{{ price(evidence.settlement_price) }} 元/吨</strong>
      </span>
    </div>
    <div class="v-fix">
      <span v-for="f in fixingDays" :key="f.date">
        {{ f.date }}
        <b>{{ f.price == null ? '待补送' : price(f.price) }}</b>
      </span>
    </div>
    <div v-if="explanation" class="v-note v-rule-equation">
      <span>
        保障价 {{ price(terms.guarantee_price) }} − 均价 {{ price(evidence.settlement_price) }} − 免赔
        {{ price(terms.deductible_per_ton) }} = {{ price(explanation.difference) }} 元/吨，最低 0 元、封顶
        {{ price(terms.payout_cap_per_ton) }} 元/吨
      </span>
      <strong>
        规则参考额 = {{ price(explanation.perTon) }} 元/吨 × {{ price(evidence.insured_tons) }} 吨 =
        {{ price(evidence.rule_amount) }} 元
      </strong>
    </div>
    <div v-else class="v-warn">
      <template v-if="fixingDays.some((day) => day.price == null)">
        采价未齐，暂不计算合同均价和规则额。请按原流水补查。
      </template>
      <template v-else>采价或规则信息待核实，暂不展示算式。</template>
    </div>
    <div class="v-stats">
      <span
        v-for="(n, title) in {
          规则参考额: explanation ? evidence.rule_amount : null,
          人工核定: evidence.assessed_amount,
          批准金额: evidence.approved_amount,
          资金实付: evidence.paid_amount,
        }"
        :key="title"
      >
        {{ title }}（元）
        <b>{{ price(n) }}</b>
      </span>
    </div>
    <p v-if="evidence.assessed_amount != null">
      <span v-if="explanation && evidence.adjustment_amount != null">
        核定与规则额差额 {{ price(evidence.adjustment_amount) }} 元 ·
      </span>
      核定依据 {{ evidence.assessment_reason || '未返回' }}
    </p>
    <div class="v-actions">
      <span v-for="(label, id) in checkLabels" :key="id" :class="evidence.checks?.[id] ? 'v-tag' : 'v-warn'">
        {{ label }} · {{ evidence.checks?.[id] ? '通过' : '待核实' }}
      </span>
    </div>
    <p v-for="message in evidence.verification_messages" :key="message" class="v-warn" role="alert">
      {{ message }}
    </p>
    <p v-if="fundsDifference != null" :class="fundsDifference ? 'v-warn' : 'v-note'">
      资金实付合计 − 批准金额 = {{ price(fundsDifference / 100) }} 元。
      {{ fundsDifference ? '请按原流水补查并向保司核实差异。' : '两项金额一致。' }}
    </p>
    <div v-if="evidence.funds?.length" class="v-table">
      <table>
        <thead>
          <tr>
            <th>资金流水</th>
            <th>关联保单</th>
            <th>实付金额（元）</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="f in evidence.funds" :key="f.fund_no">
            <td>{{ f.fund_no || '未返回' }}</td>
            <td>{{ handoff.policy_no || '未返回' }}</td>
            <td>{{ price(f.amount) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else>本次回执未附资金流水。</p>
    <small>仅展示保司回传记录。到账与结案状态请以保司确认为准。</small>
  </section>
  <section v-else class="v-card receipt-empty" data-testid="receipt-empty">
    <div class="v-row">
      <h2>{{ emptyReceipt[0] }}</h2>
      <small>{{ info.customerName }} · {{ proposal.quote.region }} · {{ keyOf(proposal) }}</small>
    </div>
    <p>{{ emptyReceipt[1] }}</p>
    <div class="v-actions">
      <button v-if="canRefresh" class="v-btn" :disabled="busy" @click="refreshProgress">刷新办理进度</button>
      <button class="v-btn" @click="returnToHandoff">返回跟进</button>
    </div>
    <p v-if="notice" role="status">{{ notice }}</p>
    <p v-if="error" role="alert" class="gg-error">{{ error }}</p>
  </section>
</template>
<style scoped>
.follow {
  gap: 14px;
}
.identity {
  grid-column: 1 / -1;
  flex-direction: row;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  padding: 12px 20px;
  gap: 10px;
}
.identity svg,
.context b,
.transfer [role='status'] {
  color: var(--primary);
}
.identity .context,
.muted {
  color: var(--muted);
  font-size: 13px;
}
.identity .context {
  margin-top: 3px;
  gap: 2px 10px;
}
.identity .v-btn,
.transfer .v-btn {
  min-height: 36px;
  padding: 7px 13px;
  border-radius: 6px;
}
.identity .primary svg {
  color: white;
}
.transfer {
  padding: 18px 20px;
  gap: 11px;
}
.transfer .v-tag {
  border-radius: 5px;
  font-size: 13px;
  padding: 3px 10px;
}
.transfer .guidance {
  color: var(--ink);
}
.transfer .v-actions {
  gap: 12px;
}
.transfer .neutral {
  background: #eef2f8;
  color: #43546d;
}
.intent,
.premium {
  background: #f4f7fc;
  color: var(--ink);
}
.premium {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px 12px;
  padding: 12px 14px;
  border-radius: 7px;
  font-size: 13px;
  color: var(--muted);
}
.premium b {
  display: block;
  font-size: 19px;
  color: var(--ink);
}
.premium strong {
  color: #874711;
  font-size: 15px;
  margin-left: auto;
}
.references,
.timeline {
  border-top: 1px solid var(--line);
  padding-top: 10px;
}
.timeline h3 {
  font-size: 14px;
}
.events {
  list-style: none;
  padding: 0;
  margin: 0 0 0 5px;
}
.events li {
  position: relative;
  padding: 0 0 14px 16px;
  border-left: 1px solid var(--line);
}
.events li::before {
  content: '';
  position: absolute;
  left: -5px;
  top: 6px;
  background: #9dafc5;
  border-radius: 50%;
  width: 9px;
  height: 9px;
}
.events li:last-child {
  padding-bottom: 0;
  border-left-color: transparent;
}
.events li:last-child::before {
  background: var(--primary);
  box-shadow: 0 0 0 3px var(--v-soft);
}
.proposal {
  gap: 10px;
}
.proposal > .notes {
  padding: 12px 20px;
  display: block;
}
@media screen and (max-width: 880px) {
  .proposal {
    order: 1;
  }
}
@media screen and (max-width: 525px) {
  .transfer,
  .proposal > .notes {
    padding: 14px;
  }
  .identity {
    padding: 10px 14px;
    gap: 7px;
  }
  .identity .v-actions {
    gap: 5px 8px;
  }
  .premium strong {
    margin-left: 0;
    font-size: 14px;
  }
  .premium {
    gap: 3px 8px;
    padding: 10px;
  }
  .premium b {
    font-size: 17px;
  }
}
.transfer,
.notes,
.v-receipt {
  overflow-wrap: anywhere;
}
.notes summary {
  cursor: pointer;
  color: var(--v-primary, #2456a6);
}
.references dl {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 7px 16px;
  margin: 0;
  font-size: 14px;
}
.references dt {
  color: var(--muted);
}
.references dd {
  margin: 0;
  color: var(--ink);
  user-select: all;
}
.urgent {
  background: #fff2d8;
  color: #814411;
}
.notes[open] > * + * {
  margin-top: 8px;
}
.advice-history {
  padding: 12px 16px;
  font-size: 13px;
  line-height: 1.55;
}
.advice-history summary {
  color: var(--primary);
  cursor: pointer;
}
.event {
  border-top: 1px solid var(--line);
  padding-top: 10px;
}
.event p {
  margin-top: 4px;
}
@media print {
  .transfer,
  .identity,
  .notes,
  .v-receipt {
    display: none !important;
  }
}
.v-receipt {
  gap: 10px;
}
.v-receipt h2:focus-visible {
  outline: 2px solid var(--v-primary, #2456a6);
  outline-offset: 4px;
  border-radius: 3px;
}
.receipt-refs,
.v-rule-equation {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 5px 20px;
}
.receipt-refs {
  color: var(--muted);
}
.receipt-refs strong {
  color: var(--ink);
}
.v-rule-equation {
  justify-content: space-between;
  padding: 10px 16px;
}
.v-rule-equation strong {
  font-size: 16px;
}
.v-receipt .v-table td:last-child {
  font-size: 16px;
  font-weight: 700;
}
</style>
