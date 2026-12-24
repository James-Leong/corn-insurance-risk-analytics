<script setup lang="ts">
import { useAvailability } from './pilot'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { DecisionDashboard, DecisionFutures, MarketCard } from './decisionTypes'
import { v3, keyOf, price, status, type Workspace, type Proposal } from './v3'
import MarketTrendV6 from './MarketTrendV6.vue'
import Icon from './Icon.vue'
import JudgmentEditor from './JudgmentEditor.vue'
import type { Judgment } from './decisionTypes'
import './monitorV6.css'

const props = defineProps<{
  scope: 'mine' | 'team'
  canTeam: boolean
  workspace?: Workspace
  canSell: boolean
  canResearch: boolean
  busy: boolean
  businessError: boolean
}>()
const emit = defineEmits<{
  scope: [scope: 'mine' | 'team']
  navigate: [id: string]
  design: [id: string, region: string]
  judgment: [item: Judgment]
  open: [p: Proposal]
  refresh: []
  market: [ticker: string]
  region: [code: string]
  policy: [id: string]
}>()
const basis = defineModel<string>('basis', { required: true })
const region = defineModel<string>('regionCode', { required: true })
const snapshot = ref<DecisionDashboard>()
const futures = ref<DecisionFutures>()
const loading = ref(true),
  marketError = ref(''),
  contextError = ref('')
const root = ref<HTMLElement>(),
  screenButton = ref<HTMLButtonElement>(),
  wide = ref(false)
let sequence = 0
async function load() {
  const current = ++sequence
  loading.value = true
  marketError.value = contextError.value = ''
  const [overview, series] = await Promise.allSettled([
    v3<DecisionDashboard>(
      '/decision/dashboard' + (basis.value ? '?basis_id=' + encodeURIComponent(basis.value) : ''),
    ),
    v3<DecisionFutures>('/decision/futures'),
  ])
  if (current !== sequence) return
  loading.value = false
  snapshot.value = overview.status === 'fulfilled' ? overview.value : undefined
  if (snapshot.value) {
    basis.value = snapshot.value.basis_id || ''
    if (!regions.value.some((r) => r.region_code === region.value))
      region.value =
        regions.value.find((r) => saleRegions.value.some((name) => name.endsWith(r.region_name)))
          ?.region_code ||
        regions.value[0]?.region_code ||
        ''
  }
  if (!snapshot.value) contextError.value = '市场概览暂不可用，合约对照和区域数据未能更新。'
  const data = series.status === 'fulfilled' ? series.value : undefined
  const expected = snapshot.value?.product.contract || data?.default_ticker
  const card = snapshot.value?.market.cards.find((c) => c.ticker === expected)
  futures.value = undefined
  if (!data?.history?.length || data.ticker !== expected)
    marketError.value = '产品指定合约的历史行情暂不可用。'
  else if (
    data.as_of !== data.history.at(-1)?.date ||
    data.latest?.settle_price !== data.history.at(-1)?.settle_price ||
    (card &&
      (card.source_version !== data.source_version ||
        card.as_of !== data.as_of ||
        card.settle_price !== data.latest?.settle_price))
  )
    marketError.value = '行情快照版本不一致，请刷新后核对。'
  else {
    futures.value = data
    if (data.latest?.settle_price == null) marketError.value = '最近交易日缺少结算价，未使用其他价格替代。'
    else if (snapshot.value && !card) contextError.value = '合约对照中缺少指定合约，暂不计算跨期价差。'
  }
}
watch(basis, (id) => {
  if (id !== snapshot.value?.basis_id && (id || snapshot.value?.basis_id)) void load()
})
defineExpose({ load })
const cards = computed(() =>
  [...(snapshot.value?.market.cards || [])].sort(
    (a, b) =>
      Number(b.is_product_contract) - Number(a.is_product_contract) ||
      String(b.as_of).localeCompare(String(a.as_of)),
  ),
)
const marketSource = computed(() => {
  const data = futures.value
  if (!data) return ''
  const name = data.source_name?.trim()
  if (name) return name
  if (data.source_uri && URL.canParse(data.source_uri)) {
    const url = new URL(data.source_uri)
    if (url.protocol === 'https:' || url.protocol === 'http:') return url.hostname
  }
  return data.source_id?.trim() || ''
})
const main = computed(() => futures.value?.latest)
const ticker = computed(() =>
  (
    snapshot.value?.product.contract ||
    futures.value?.ticker ||
    props.workspace?.product?.ticker ||
    ''
  ).toUpperCase(),
)
const reference = computed(() =>
  !contextError.value && futures.value?.as_of
    ? cards.value.find(
        (c) => !c.is_product_contract && c.as_of === futures.value?.as_of && c.settle_price != null,
      )
    : undefined,
)
const spread = computed(() =>
  main.value?.settle_price != null && reference.value?.settle_price != null
    ? main.value.settle_price - reference.value.settle_price
    : null,
)
const rolling = computed(() => {
  const prices =
    futures.value?.history
      .slice(-20)
      .map((r) => r.settle_price)
      .filter((v): v is number => v != null) || []
  return prices.length === 20 ? price(Math.min(...prices)) + ' – ' + price(Math.max(...prices)) : '—'
})
const changeText = (n?: number | null) => (n == null ? '—' : (n > 0 ? '+' : '') + price(n))
const percent = (n?: number | null) => (n == null ? '—' : changeText(n * 100) + '%')
const direction = (n?: number | null) => (!n ? '' : n > 0 ? 'rise' : 'fall')
const dateOf = (value?: string | null) => value?.slice(0, 10) || '—'
const agri = computed(() => snapshot.value?.agri_risk)
const regions = computed(
  () =>
    agri.value?.regional_observations?.map((r) => {
      const risks = agri.value?.all_assessments
        ?.filter((a) => a.region_code === r.region_code && Number.isFinite(a.probability))
        .sort((a, b) => b.probability - a.probability)
      return { ...r, risk: risks?.[0] }
    }) || [],
)
const saleRegions = computed(
  () => snapshot.value?.basis_options?.find((b) => b.basis_id === snapshot.value?.basis_id)?.regions || [],
)
const monitored = computed(() => regions.value.find((r) => r.region_code === region.value)?.region_name || '')
const saleRegion = computed(() => saleRegions.value.find((name) => name.endsWith(monitored.value)))
const supply = computed(() => snapshot.value?.supply_demand)
const metrics = computed(() =>
  ['production', 'domestic_consumption', 'imports_my', 'stock_change'].map((id) =>
    supply.value?.metrics.find((m) => m.id === id),
  ),
)
const policies = computed(() =>
  [...(snapshot.value?.policy.items || [])]
    .sort((a, b) => String(b.published_at).localeCompare(String(a.published_at)))
    .slice(0, 3),
)
const { needsQuote } = useAvailability(() => props.workspace)
const queue = computed(() => {
  const w = props.workspace
  if (!w) return []
  const transfers = new Map(w.handoffs.map((h) => [keyOf(h), h]))
  const versions = new Map<string, Proposal>()
  for (const p of w.proposals) {
    const latest = versions.get(p.proposal_id)
    if (!latest || p.version > latest.version) versions.set(p.proposal_id, p)
  }
  return w.proposals
    .filter((p) => p.handoff_id || versions.get(p.proposal_id) === p)
    .map((p) => {
      const h = transfers.get(keyOf(p))
      const anomaly = h?.status === 'settled' && h.evidence?.verified === false
      const action = anomaly
        ? '回执待核实'
        : h
          ? status(h.status)
          : p.handoff_id
            ? '原单待核实'
            : needsQuote(p)
              ? '待重新询价'
              : p.intent
                ? '意向待转交'
                : ''
      const priority =
        anomaly ||
        (!h && !!p.handoff_id) ||
        ['pending', 'unverified', 'supplement', 'quote_changed', 'transferred'].includes(h?.status || '')
      return {
        p,
        action,
        priority,
        date: h?.updated_at || p.created_at,
        active: !!action && (!h || h.status !== 'settled' || anomaly),
      }
    })
    .sort(
      (a, b) =>
        Number(b.priority) - Number(a.priority) ||
        Number(b.active) - Number(a.active) ||
        b.date.localeCompare(a.date),
    )
})
const tasks = computed(() => queue.value.filter((x) => x.active))
const pending = computed(() => tasks.value.filter((x) => x.priority).length)
const linked = computed(() => props.workspace?.handoffs.length)
const followRows = computed(() => tasks.value.slice(0, 4))
function historical(card: MarketCard) {
  return !!card.as_of && !!futures.value?.as_of && card.as_of < futures.value.as_of
}
async function restoreBasis() {
  basis.value = ''
  await nextTick()
  await load()
}
function go(id: string) {
  if (id === 'futures' && snapshot.value?.market.default_ticker) {
    emit('market', snapshot.value.market.default_ticker)
    return
  }
  emit('navigate', id)
}
function drill(card: MarketCard) {
  emit('market', card.ticker)
}
async function toggle() {
  const target = root.value
  if (!target) return
  if (wide.value) {
    wide.value = false
    if (document.fullscreenElement === target) await document.exitFullscreen().catch(() => {})
  } else {
    wide.value = true
    if (target.requestFullscreen) await target.requestFullscreen().catch(() => {})
    target.scrollTop = 0
  }
  await nextTick()
  screenButton.value?.focus({ preventScroll: true })
}
function screenChanged() {
  if (!document.fullscreenElement) wide.value = false
}
function escape(e: KeyboardEvent) {
  if (e.key === 'Escape' && wide.value) void toggle()
}
onMounted(() => {
  void load()
  document.addEventListener('fullscreenchange', screenChanged)
  window.addEventListener('keydown', escape)
})
onBeforeUnmount(() => {
  sequence++
  document.removeEventListener('fullscreenchange', screenChanged)
  window.removeEventListener('keydown', escape)
  if (root.value && document.fullscreenElement === root.value) void document.exitFullscreen().catch(() => {})
})
</script>
<template>
  <section class="monitor" ref="root" :class="{ wide }" aria-label="玉米价格险监控" :aria-busy="loading">
    <header class="mon-head">
      <div class="mon-title">
        <h1>玉米态势</h1>
        <span>{{ loading ? '行情读取中' : '历史行情 · ' + dateOf(futures?.as_of) }}</span>
      </div>
      <div class="mon-actions">
        <select aria-label="监测地区" v-if="regions.length" v-model="region">
          <option v-for="r in regions" :key="r.region_code" :value="r.region_code">
            {{ r.region_name }}
          </option>
        </select>
        <select
          aria-label="保障档位"
          v-if="snapshot?.basis_options?.length"
          v-model="basis"
          :disabled="loading"
        >
          <option v-for="b in snapshot.basis_options" :value="b.basis_id" :key="b.basis_id">
            {{ b.name }} · {{ price(b.guarantee_price) }} 元/吨
          </option>
        </select>
        <button v-else-if="basis && !loading" class="mon-link" @click="restoreBasis">恢复可用档位</button>
        <JudgmentEditor
          v-if="canResearch && snapshot && monitored"
          :key="region + basis"
          :dashboard="snapshot"
          :current-region="monitored"
          :disabled="loading"
          @judgment="emit('judgment', $event)"
        />
        <button v-if="canResearch" class="mon-action pricing" @click="go('pricing')">
          <Icon name="research" :size="17" />
          档位对比
        </button>
        <button
          v-if="canSell"
          class="mon-action create"
          :disabled="!workspace || loading"
          @click="emit('design', basis, saleRegion || '')"
        >
          <Icon name="plus" :size="17" />
          新建方案
        </button>
        <button
          class="mon-action"
          aria-label="刷新工作台"
          :disabled="loading || busy"
          @click="emit('refresh')"
        >
          <Icon name="refresh" :size="16" />
          刷新
        </button>
        <button ref="screenButton" class="mon-action" :aria-pressed="wide" @click="toggle">
          <svg
            width="16"
            height="16"
            viewBox="0 0 20 20"
            fill="none"
            stroke="currentColor"
            stroke-width="1.7"
            aria-hidden="true"
          >
            <path :d="wide ? 'M2 6h4V2m8 0v4h4M2 14h4v4m8 0v-4h4' : 'M2 7V2h5m6 0h5v5M2 13v5h5m6 0h5v-5'" />
          </svg>
          {{ wide ? '退出全屏监控' : '全屏监控' }}
        </button>
      </div>
    </header>
    <p v-if="monitored && saleRegions.length && !saleRegion" class="v-warn">
      当前查看{{ monitored }}农情。所选档位适用于{{ saleRegions.join('、') }}，新建方案时请核对投保地区。
    </p>
    <div v-if="marketError || contextError" class="mon-alert" role="alert">
      <Icon name="warning" :size="16" />
      <span>{{ marketError }} {{ contextError }}</span>
      <button class="v-link" @click="emit('refresh')">重新加载监控</button>
    </div>
    <div class="mon-kpis">
      <button class="focus-price" @click="go('futures')">
        <span>
          {{ ticker }} 结算价
          <small>元/吨</small>
        </span>
        <strong>{{ price(main?.settle_price) }}</strong>
        <small :class="direction(main?.settle_change)">
          较前日 {{ changeText(main?.settle_change) }}　{{ percent(main?.settle_change_ratio) }}
        </small>
      </button>
      <button @click="go('futures')">
        <span>
          跨期价差
          <small>元/吨</small>
        </span>
        <strong>{{ changeText(spread) }}</strong>
        <small>{{ reference ? ticker + ' − ' + reference.ticker.toUpperCase() : '暂无同日对照合约' }}</small>
      </button>
      <button @click="go('futures')">
        <span>
          成交量
          <small>手</small>
        </span>
        <strong>{{ price(main?.volume) }}</strong>
        <small>持仓量 {{ price(main?.open_interest) }} 手</small>
      </button>
      <button @click="go('futures')">
        <span>
          近 20 日结算区间
          <small>元/吨</small>
        </span>
        <strong>{{ rolling }}</strong>
        <small>收盘价 {{ price(main?.close_price) }} 元/吨</small>
      </button>
    </div>
    <div class="mon-center">
      <section class="mon-card mon-trend">
        <MarketTrendV6
          v-if="futures"
          :guarantee="!loading && snapshot?.basis_id ? snapshot.product.guarantee_price : undefined"
          :history="futures.history"
          :ticker="ticker"
        />
        <p class="mon-blank" v-else>{{ loading ? '正在读取结算行情…' : '暂无可用走势' }}</p>
      </section>
      <div class="mon-side">
        <section class="mon-card">
          <header>
            <h2>合约对照</h2>
            <button class="mon-link" aria-label="期货行情详情" @click="go('futures')">
              期货看板
              <Icon name="chevron" :size="14" />
            </button>
          </header>
          <div class="mon-contracts" v-if="cards.length">
            <div>
              <span>合约</span>
              <span>交易日</span>
              <span>结算价（元/吨）</span>
              <span>日涨跌</span>
            </div>
            <button
              v-for="c in cards"
              :key="c.ticker"
              @click="drill(c)"
              :class="{ designated: c.is_product_contract, historical: historical(c) }"
            >
              <b>{{ c.ticker.toUpperCase() }}</b>
              <span>
                {{ dateOf(c.as_of) }}
                <small v-if="historical(c)">历史</small>
              </span>
              <b>{{ price(c.settle_price) }}</b>
              <b :class="direction(c.settle_change_ratio)">{{ percent(c.settle_change_ratio) }}</b>
            </button>
          </div>
          <p v-else class="mon-blank">{{ loading ? '读取中…' : '暂无合约数据' }}</p>
        </section>
        <section v-if="canSell" class="mon-card mon-work">
          <header>
            <div class="mon-scopes">
              <button :aria-pressed="scope === 'mine'" @click="emit('scope', 'mine')">我的待办</button>
              <button v-if="canTeam" :aria-pressed="scope === 'team'" @click="emit('scope', 'team')">
                团队待办
              </button>
            </div>
            <button @click="go('follow')" class="mon-link">
              全部方案
              <Icon name="chevron" :size="14" />
            </button>
          </header>
          <p v-if="businessError" class="mon-blank">业务记录更新失败，请刷新工作台。</p>
          <template v-else-if="workspace">
            <div class="mon-counts">
              <span>
                待跟进
                <b>{{ tasks.length }}</b>
              </span>
              <span>
                优先处理
                <b :class="{ attention: pending }">{{ pending }}</b>
              </span>
              <span>
                累计交接
                <b>{{ linked }}</b>
              </span>
            </div>
            <div v-if="followRows.length" class="mon-tasks">
              <button
                v-for="latest in followRows"
                :key="keyOf(latest.p)"
                class="mon-task"
                @click="emit('open', latest.p)"
              >
                <span>
                  {{ latest.p.quote.region.split('·').at(-1) }} · {{ latest.p.quote.insured_tons }} 吨
                  <small>尾号 {{ latest.p.proposal_id.slice(-6) }} / V{{ latest.p.version }}</small>
                </span>
                <strong :class="{ attention: latest.priority }">{{ latest.action }} ›</strong>
              </button>
            </div>
            <p v-else class="mon-blank">暂无待跟进意向或交接</p>
          </template>
          <p v-else class="mon-blank">{{ busy ? '业务数据读取中…' : '业务记录暂不可用' }}</p>
        </section>
        <section v-else class="mon-card mon-work">
          <header>
            <h2>定价与研究</h2>
            <button v-if="canResearch" class="mon-link" @click="go('reports')">测算报告 ›</button>
          </header>
          <p>{{ canResearch ? '按合约选择样本，比较模型与基线。' : '查看市场数据与来源版本。' }}</p>
          <button v-if="canResearch" class="mon-link" @click="go('experiments')">运行测算 →</button>
        </section>
      </div>
    </div>
    <div class="mon-lower">
      <section class="mon-card">
        <header>
          <h2>产区农情</h2>
          <button class="mon-link" aria-label="农情详情" @click="go('agri-risk')">
            农情与政策
            <Icon name="chevron" :size="14" />
          </button>
        </header>
        <div v-if="regions.length" class="mon-regions">
          <div>
            <span>产区</span>
            <span>均温</span>
            <span>土壤饱和度</span>
            <span>风险最高项</span>
          </div>
          <button
            v-for="r in regions"
            :key="r.region_code"
            :class="{ chosen: region === r.region_code }"
            @click="emit('region', r.region_code)"
          >
            <b>{{ r.region_name }}</b>
            <span>{{ price(r.temperature_c) }} ℃</span>
            <span>{{ r.soil_saturation == null ? '—' : price(r.soil_saturation * 100) + '%' }}</span>
            <span :class="{ attention: r.risk && r.risk.risk_level !== 'low' }">
              {{ r.risk ? r.risk.hazard_name + ' ' + price(r.risk.probability * 100) + '%' : '未评估' }}
            </span>
          </button>
        </div>
        <p v-else class="mon-blank">暂无区域观测</p>
        <small v-if="regions.length">
          观测 {{ dateOf(regions.find((r) => r.region_code === region)?.observation_date) }} · 区域风险评估
        </small>
      </section>
      <section class="mon-card">
        <header>
          <h2>中国玉米供需</h2>
          <button class="mon-link" @click="go('decision')">
            态势详情
            <Icon name="chevron" :size="14" />
          </button>
        </header>
        <div class="mon-supply" v-if="supply?.metrics.length">
          <span v-for="(m, i) in metrics" :key="i">
            {{ ['产量', '国内消费', '进口', '结余变化'][i] }}
            <strong>{{ m?.value == null ? '—' : price(m.value / 10000) }}</strong>
          </span>
        </div>
        <p v-else class="mon-blank">暂无供需数据</p>
        <small v-if="supply?.metrics.length">
          {{ supply.source_name ? supply.source_name + ' · ' : '' }}{{ supply.marketing_year }}
          {{ supply.statistic_status }} · 万吨 ·
          {{ dateOf(supply.published_at) }}
        </small>
      </section>
      <section class="mon-card">
        <header>
          <h2>政策动态</h2>
          <button class="mon-link" @click="emit('policy', 'all')">
            全部政策
            <Icon name="chevron" :size="14" />
          </button>
        </header>
        <button v-for="item in policies" :key="item.id" class="mon-event" @click="emit('policy', item.id)">
          <time>{{ item.effective_at ? dateOf(item.effective_at) : '待核实' }}</time>
          <span>{{ item.title || item.name }}</span>
        </button>
        <p v-if="!policies.length" class="mon-blank">暂无政策记录</p>
        <small v-else>日期为生效日 · 按发布日期排序</small>
      </section>
    </div>
    <footer class="mon-footer">
      <span
        ><template v-if="marketSource">行情来源 · {{ marketSource }}　</template>历史结算价仅供参考</span
      >
      <div>
        <button @click="go('data')" class="mon-link">数据中心 ›</button>
        <button v-if="canResearch && canSell" class="mon-link" @click="go('experiments')">运行测算 →</button>
        <button v-if="canResearch" @click="go('reports')" class="mon-link">查看测算报告</button>
      </div>
    </footer>
  </section>
</template>
