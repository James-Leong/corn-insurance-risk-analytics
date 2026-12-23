<script setup lang="ts">
import BasisSummary from './BasisSummary.vue'
import { useAvailability } from './pilot'
import { computed, nextTick, ref, watch } from 'vue'
import ProposalV3 from './ProposalV3.vue'
import PlanAdvice from './PlanAdvice.vue'
import {
  quoteLabel,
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
}>()
const emit = defineEmits<{
  'view-selection': [id: string]
  refresh: []
  revise: []
  present: []
  update: [proposal: Proposal, handoff?: Handoff]
  navigate: [page: string]
}>()
function archivedTier(id: string | null) {
  const row = props.proposal.advice?.rows.find((r) => r.basis_id === id)
  return row ? price(row.guarantee_price) + ' 档' : '无'
}
const handoff = computed(() =>
  props.workspace.handoffs.find(
    (h) =>
      keyOf(h) === keyOf(props.proposal) &&
      h.handoff_id === props.proposal.handoff_id &&
      h.quote_id === props.proposal.quote.quote_id &&
      h.customer_ref === props.proposal.customer_ref,
  ),
)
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
const latest = computed(
  () =>
    !props.workspace.proposals.some(
      (p) => p.proposal_id === props.proposal.proposal_id && p.version > props.proposal.version,
    ),
)
const customer = ref(props.proposal.customer_ref || ''),
  notice = ref(''),
  error = ref(''),
  busy = ref(false)
const { inactive: unavailable, needsQuote } = useAvailability(() => props.workspace)
const inactive = computed(() => unavailable(props.proposal))
const eligible = computed(() => !needsQuote(props.proposal))
const validCustomer = computed(() => props.workspace.customers.some((c) => c.customer_ref === customer.value))
watch(
  () => props.proposal.customer_ref,
  (value) => {
    customer.value = value || ''
  },
)
const state = computed(() => {
  if (handoff.value) return status(handoff.value.status)
  if (props.proposal.handoff_id) return '原单待核实'
  if (!latest.value) return '历史版本'
  if (!eligible.value) return '待重新询价'
  return props.proposal.intent ? '已记录意向' : '未转交'
})
const paper = ref<InstanceType<typeof ProposalV3>>()
function print() {
  if (paper.value?.verification === 'ready') window.print()
}
// 同一版同一客户的重试复用请求号。原流水一旦存在，只能查单。
const intentIds = new Map<string, string>()
let transferId = ''
async function submit() {
  if (busy.value || !props.actions.includes('sales')) return
  const p = props.proposal
  const original = handoff.value?.handoff_id || p.handoff_id
  if (!original) {
    if (!canEdit.value || !latest.value || inactive.value || !validCustomer.value) return
    if (
      p.intent &&
      (!canTransfer.value ||
        !eligible.value ||
        customer.value !== p.customer_ref ||
        paper.value?.verification !== 'ready')
    )
      return
  }
  busy.value = true
  error.value = notice.value = ''
  const path = '/proposals/' + encodeURIComponent(p.proposal_id) + '/' + p.version
  try {
    if (!p.intent && !original) {
      const id = intentIds.get(customer.value) ?? requestId()
      intentIds.set(customer.value, id)
      const saved = await post<Proposal>(path + '/intent', { customer_ref: customer.value, request_id: id })
      if (
        keyOf(saved) !== keyOf(p) ||
        saved.customer_ref !== customer.value ||
        saved.quote.quote_id !== p.quote.quote_id
      )
        throw new Error('意向记录与本版建议书不符，请刷新后核实。')
      emit('update', saved)
    } else {
      const h = original
        ? await post<Handoff>('/handoffs/' + encodeURIComponent(original) + '/query')
        : await post<Handoff>(path + '/handoff', { request_id: (transferId ||= requestId()) })
      if (
        keyOf(h) !== keyOf(p) ||
        (original && h.handoff_id !== original) ||
        h.quote_id !== p.quote.quote_id ||
        h.customer_ref !== p.customer_ref
      )
        throw new Error('交接回执与本版建议书不符，请核实原流水。')
      emit('update', { ...p, handoff_id: h.handoff_id }, h)
      if (original) notice.value = '已查询原流水 · ' + status(h.status)
    }
  } catch (e) {
    error.value = (e as Error).message
    emit('refresh')
  } finally {
    busy.value = false
  }
}
</script>
<template>
  <div v-if="!receipts" class="v-split follow">
    <div class="v-stack">
      <div class="v-actions">
        <button class="v-btn primary" :disabled="paper?.verification !== 'ready'" @click="emit('present')">
          全屏讲解
        </button>
        <button class="v-btn" :disabled="paper?.verification !== 'ready'" @click="print">打印建议书</button>
        <button
          v-if="canEdit && latest && !handoff && !proposal.handoff_id"
          class="v-btn"
          @click="emit('revise')"
        >
          调整方案 · 重新询价
        </button>
      </div>
      <div v-if="paper?.verification === 'failed'" class="v-warn" role="alert">
        原版比较资料不完整，请刷新。
        <button class="v-link" @click="emit('refresh')">刷新</button>
      </div>
      <details v-if="proposal.advice" class="v-card notes advice-history" data-testid="advice-history">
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
      <ProposalV3
        ref="paper"
        :key="keyOf(proposal) + proposal.quote.quote_id"
        :proposal="proposal"
        :archived="!eligible || !latest"
      />
      <details class="v-card notes">
        <summary>查看选档与计费记录</summary>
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
        <span
          class="v-tag"
          :class="{
            attention:
              handoff && ['pending', 'supplement', 'quote_changed', 'transferred'].includes(handoff.status),
          }"
        >
          {{ state }}
        </span>
      </div>
      <BasisSummary
        v-if="proposal.basis"
        :basis="proposal.basis"
        :tons="proposal.quote.insured_tons"
        :archived="inactive"
      />
      <p v-if="inactive" role="alert" class="v-warn">
        本版保障档位已不可售。{{
          handoff || proposal.handoff_id
            ? '原交接仍可查单和核验。'
            : latest
              ? '请调整方案，选择有效版本并重新询价。'
              : '历史版本仅可回看，请切换至最新版本。'
        }}
      </p>
      <p v-if="!handoff">意向仅供跟进，客户确认与签署由保司渠道办理。</p>
      <form
        v-if="!handoff && !proposal.handoff_id && latest && !inactive && canEdit"
        @submit.prevent="submit"
      >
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
          <div v-else class="v-note">
            <b>已记录意向 · {{ proposal.customer_ref }}</b>
            <div>{{ keyOf(proposal) }} · 条款 {{ proposal.product.terms_version }}</div>
            <div>{{ proposal.quote.insured_tons }} 吨 · 保费 {{ price(proposal.quote.premium) }} 元</div>
            <div v-if="proposal.quote.official_quote_id">
              保司报价号 {{ proposal.quote.official_quote_id }}
            </div>
          </div>
          <p v-if="!validCustomer">请在保司原渠道核实客户档案，缺档时先补齐资料。</p>
          <p v-if="!eligible" class="v-warn">
            {{ quoteLabel(proposal.quote) }}，请重新询价并保存新版本后交接。
          </p>
          <button v-if="!proposal.intent" class="v-btn primary" :disabled="!validCustomer">记录意向</button>
          <button
            v-else-if="canTransfer"
            class="v-btn primary"
            :disabled="!eligible || !validCustomer || paper?.verification !== 'ready'"
          >
            转保司投保
          </button>
          <p v-else>请由获交接授权的经办人办理。</p>
        </fieldset>
      </form>
      <template v-else-if="handoff">
        <dl class="references">
          <dt>交接流水</dt>
          <dd>{{ handoff.handoff_id }}</dd>
          <dt>客户引用</dt>
          <dd>{{ handoff.customer_ref }}</dd>
          <dt>保司报价号</dt>
          <dd>{{ proposal.quote.official_quote_id || '未返回' }}</dd>
          <dt>受理号</dt>
          <dd>{{ handoff.acceptance_no || '待返回' }}</dd>
          <dt>保单号</dt>
          <dd>{{ handoff.policy_no || '待返回' }}</dd>
        </dl>
        <p
          v-if="handoff.reason && !handoff.receipts.some((r) => r.reason === handoff?.reason)"
          class="v-warn"
        >
          {{ handoff.reason }}
        </p>
        <p v-if="handoff.status === 'supplement'">请在保司原渠道补件，再按原流水查单。</p>
        <p v-if="handoff.status === 'pending'">请勿再次提交，按原流水查询受理结果。</p>
        <p v-if="handoff.status === 'transferred'">
          请在保司投保入口凭交接流水核实原单，跳转成功不能证明已受理。
        </p>
        <p v-if="handoff.status === 'quote_changed'" class="v-warn">
          原 V{{ handoff.version }} 保费 {{ price(handoff.original_premium) }} 元，保司最新保费
          {{ price(handoff.external_premium) }}
          元。请在原渠道核对差异并重新确认。原单已锁定，如需重新询价请新建方案。
        </p>
        <div class="v-actions">
          <button
            v-if="handoff.status !== 'unverified'"
            class="v-btn primary"
            :disabled="busy"
            @click="submit"
          >
            按原流水查单
          </button>
          <p v-else class="v-warn">回执资料不全，请到保司原渠道核对交接流水。</p>
          <button v-if="evidence" ref="verifyButton" class="v-btn" @click="showReceipt">
            核验采价与资金
          </button>
        </div>
        <div class="v-row">
          <h3 v-if="handoff.receipts.length">回执记录（{{ handoff.receipts.length }}）</h3>
          <small>进度更新 · {{ time(handoff.updated_at) }}（北京）</small>
        </div>
        <div v-for="r in handoff.receipts" :key="r.receipt_id" class="event">
          <div class="v-row">
            <b>{{ status(r.status) }}</b>
            <small>{{ time(r.created_at) }}</small>
          </div>
          <small v-if="r.event_id">回执号 {{ r.event_id }}</small>
          <p v-if="r.reason">{{ r.reason }}</p>
        </div>
      </template>
      <button v-else-if="proposal.handoff_id" class="v-btn" :disabled="busy" @click="submit">
        按原流水查单
      </button>
      <p v-else-if="!canEdit">团队记录只读，请联系原经办人办理。</p>
      <p v-else-if="!latest">历史版本只读，请切换到最新版本办理。</p>
      <p v-if="notice" role="status">{{ notice }}</p>
      <div v-if="error" role="alert" class="gg-error">{{ error }}</div>
    </section>
  </div>
  <section v-else-if="evidence && handoff" ref="receiptPanel" class="v-card v-receipt">
    <div class="v-row">
      <h2 ref="receiptHeading" tabindex="-1">保司回执 · 只读核验</h2>
      <div class="v-row">
        <span :class="evidence.verified ? 'v-tag' : 'v-warn'">{{ evidence.verification_summary }}</span>
        <button class="v-btn" :disabled="busy" @click="submit">按原流水查单</button>
        <button class="v-link" @click="returnToHandoff">返回交接</button>
      </div>
    </div>
    <div v-if="error" class="gg-error" role="alert">{{ error }}</div>
    <p v-if="notice" role="status">{{ notice }}</p>
    <div class="receipt-refs">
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
  <section v-else class="v-card">
    当前版本暂无可核验的回执明细，可返回跟进查看进度。
    <button class="v-btn" @click="emit('navigate', 'follow')">返回跟进</button>
  </section>
</template>
<style scoped>
.transfer,
.notes,
.v-receipt {
  overflow-wrap: anywhere;
}
.notes summary {
  cursor: pointer;
  color: var(--v-primary, #2456a6);
}
.references {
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
.attention {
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
