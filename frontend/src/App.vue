<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import './platform.css'
import './v3.css'
import Icon from './platform/Icon.vue'
import DecisionModule from './platform/DecisionModule.vue'
import DataCenter from './platform/DataCenter.vue'
import ResearchV3 from './platform/ResearchV3.vue'
import PricingV6 from './platform/PricingV6.vue'
import MonitorV6 from './platform/MonitorV6.vue'
import DesignV3 from './platform/DesignV3.vue'
import { useFollowState } from './platform/followState'
import { rememberExpiry } from './platform/farmerTrial'
import ScenarioV3 from './platform/ScenarioV3.vue'
import FollowV3 from './platform/FollowV3.vue'
import PlanFinder from './platform/PlanFinder.vue'
import { clearDraft, startDraft, storeDraft, type ScenarioInput } from './platform/designDraft'
import {
  v3,
  signIn,
  portalSignIn,
  restoreSession,
  SessionError,
  bindSession,
  revokeSession,
  keyOf,
  type Workspace,
  type Employee,
  type Proposal,
  type Handoff,
} from './platform/v3'

import type { Judgment } from './platform/decisionTypes'

const modules: { title: string; icon: string; pages: Record<string, string>; action: string }[] = [
  {
    title: '数据中心',
    icon: 'research',
    action: 'read',
    pages: {
      home: '监控首页',
      decision: '供需态势',
      futures: '期货看板',
      'agri-risk': '农情与政策',
      data: '数据查询',
    },
  },
  {
    title: '模型测算',
    icon: 'spark',
    action: 'research',
    pages: { experiments: '研究预测', pricing: '档位对比', reports: '测算报告' },
  },
  { title: '方案设计', icon: 'policy', action: 'sales', pages: { design: '方案设计' } },
  {
    title: '展业与跟进',
    icon: 'file',
    action: 'sales',
    pages: { follow: '建议书与交接', receipts: '回执核验' },
  },
]
const pricingBasisKey = 'grainguard.selectionReport.v8'
const pricingBasis = ref('')
const scope = ref<'mine' | 'team'>('mine')
const judgment = ref<Judgment>()
const basis = ref('')
const trial = ref<InstanceType<typeof ScenarioV3>>()
function printProposal() {
  if (trial.value?.canPrint) window.print()
}
const user = ref<Employee>(),
  workspace = ref<Workspace>()
const page = ref('home'),
  selected = ref(''),
  designRevision = ref(0),
  reportId = ref('')
const policyCategory = ref('all'),
  policyCountry = ref('all')
const active = computed(() => modules.find((m) => Object.hasOwn(m.pages, page.value)) || modules[0])
const current = computed(() => workspace.value?.proposals.find((p) => keyOf(p) === selected.value))
const follow = ref<InstanceType<typeof FollowV3>>()
const followKey = computed(() => {
  const p = current.value
  return p && JSON.stringify([
    user.value?.id, workspace.value?.project_id, p.actor_id, keyOf(p), p.quote.quote_id, p.quote.official_quote_id,
  ])
})
const followWrites = ref(new Map<string, { saving: boolean; error?: string }>())
const currentWrite = computed(() => followWrites.value.get(followKey.value ?? ''))
// 仅供当前窗口退出讲解时恢复，客户引用不写入浏览器存储。
let returnToFollow: { key: string; customer: string; scroll: number } | undefined
const followState = useFollowState(() => workspace.value)
const presenting = computed(() => current.value && followState(current.value))
const canSell = computed(() => !!user.value?.actions.includes('sales'))
const canResearch = computed(() => !!user.value?.actions.includes('research'))
const monitor = ref<InstanceType<typeof MonitorV6>>()
const marketTicker = ref(''),
  regionCode = ref(''),
  policyId = ref('')
function marketDetail(ticker: string) {
  navigate('futures')
  marketTicker.value = ticker
}
function regionDetail(code: string) {
  policyId.value = ''
  navigate('agri-risk')
  regionCode.value = code
}
function policyDetail(id: string) {
  policyCategory.value = policyCountry.value = 'all'
  navigate('agri-risk')
  policyId.value = id
}
const visibleModules = computed(() => modules.filter((m) => user.value?.actions.includes(m.action)))
const canTeam = computed(() => !!user.value?.actions.includes('team'))
const filtersKey = 'grainguard.filters.v8'
function rememberFilters() {
  if (!user.value) return
  sessionStorage.setItem(
    filtersKey,
    JSON.stringify({
      basis: basis.value,
      region: regionCode.value,
      ticker: marketTicker.value,
      policy: policyId.value,
      scope: scope.value,
      category: policyCategory.value,
      country: policyCountry.value,
    }),
  )
}
watch([basis, regionCode, marketTicker, policyId, scope, policyCategory, policyCountry], rememberFilters)
function changeScope(next: 'mine' | 'team') {
  if (scope.value === next || (next === 'team' && !canTeam.value)) return
  selected.value = ''
  workspace.value = undefined
  scope.value = next
  void refresh()
}
function useJudgment(item: Judgment) {
  judgment.value = item
  navigate('experiments')
}
const selectionKey = 'grainguard.selection.v3'
const reportKey = 'grainguard.report.v3'
const projectKey = 'grainguard.project.v3'
const scenarioKey = 'grainguard.scenarios.v3'
const scenarios = ref<Record<string, ScenarioInput>>({})
function rememberScenario(input: ScenarioInput) {
  if (!user.value || !current.value) return
  scenarios.value[keyOf(current.value)] = input
  sessionStorage.setItem(scenarioKey, JSON.stringify(scenarios.value))
}
function clearSelections() {
  returnToFollow = undefined
  clearDraft()
  sessionStorage.removeItem(filtersKey)
  basis.value = marketTicker.value = regionCode.value = policyId.value = ''
  policyCategory.value = policyCountry.value = 'all'
  scope.value = 'mine'
  judgment.value = undefined
  pricingBasis.value = ''
  sessionStorage.removeItem(pricingBasisKey)
  sessionStorage.removeItem(reportKey)
  sessionStorage.removeItem(selectionKey)
  sessionStorage.removeItem(scenarioKey)
  sessionStorage.removeItem(projectKey)
  scenarios.value = {}
}
const presentationKey = 'grainguard.presentation.v3'
const presentingKey = () => sessionStorage.getItem(presentationKey)
watch(
  selected,
  (value) => {
    if (value && user.value) sessionStorage.setItem(selectionKey, value)
    else sessionStorage.removeItem(selectionKey)
  },
  { flush: 'sync' },
)
const presentation = ref(!!presentingKey()),
  busy = ref(false),
  error = ref('')
const sessionKey = 'grainguard.employee.v3'
const username = ref('')
const password = ref('')
const restoring = ref(true)
const portalAvailable = ref(false)
watch(
  () => !restoring.value && !presentation.value && !user.value,
  async (showLogin, _, onCleanup) => {
    portalAvailable.value = false
    if (!showLogin) return
    const controller = new AbortController()
    onCleanup(() => controller.abort())
    const result = await v3<{ available: boolean }>('/session/portal', {
      signal: controller.signal,
      redirect: 'error',
    }).catch(() => null)
    if (!controller.signal.aborted) portalAvailable.value = result?.available === true
  },
)
let generation = 0
let workspaceRequest = 0
let expiry = 0
let expiryTimer = 0
let navigation = 0
function navigate(id: string, basisId = '') {
  navigation++
  if (id === 'show') id = 'follow'
  if (!visibleModules.value.some((m) => Object.hasOwn(m.pages, id))) id = 'home'
  if (id !== 'agri-risk') policyId.value = ''
  if (id === 'pricing') {
    pricingBasis.value = basisId
    if (basisId) sessionStorage.setItem(pricingBasisKey, basisId)
    else sessionStorage.removeItem(pricingBasisKey)
  }
  if (id === 'reports') reportId.value = sessionStorage.getItem(reportKey) || ''
  page.value = id
  if (location.hash !== '#' + id) {
    if (!location.hash || location.hash === '#show') history.replaceState(null, '', '#' + id)
    else history.pushState(null, '', '#' + id)
  }
  window.scrollTo(0, 0)
}
// 离开定价页、更新授权或发起更新的刷新后，不执行旧跳转。
async function pricingDestination() {
  if (!canSell.value || !canResearch.value || page.value !== 'pricing') return
  const g = generation,
    route = navigation
  const request = refresh()
  const ticket = workspaceRequest
  await request
  if (g === generation && route === navigation && ticket === workspaceRequest && !error.value)
    return workspace.value
}
async function designWithBasis(id: string) {
  if (id && (await pricingDestination())) design('', undefined, id)
}
function designFromMonitor(id: string, region: string) {
  const w = workspace.value
  if (!w || !canSell.value) return
  const basis = w.bases.find((b) => b.basis_id === id)
  if (!basis || !region || !basis.product.regions.includes(region)) {
    if (!window.confirm('监测地区或所选档位与可售目录不匹配。是否按保司目录重新选择投保地区和保障档位？'))
      return
    return design()
  }
  const draft = startDraft({ ...w, bases: [basis, ...w.bases.filter((b) => b !== basis)] })
  draft.region = region
  storeDraft(draft)
  designRevision.value++
  navigate('design')
}
function design(report = '', p?: Proposal, basisId?: string) {
  if (!workspace.value || !canSell.value) return
  storeDraft(startDraft(workspace.value, report, p, basisId))
  designRevision.value++
  navigate('design')
}
function open(p: Proposal, id = 'follow') {
  selected.value = keyOf(p)
  navigate(id)
}
function rememberReport(id: string) {
  // 只在下次进入时读取，避免向研究页回传选择并触发再次加载。
  if (user.value && id) sessionStorage.setItem(reportKey, id)
}
function viewReport(id: string) {
  rememberReport(id)
  navigate('reports')
}
function saved(p: Proposal) {
  clearDraft()
  update(p)
  open(p)
}
// 跟进页可以在提交期间卸载。写入结果仅归属发起时的会话、经办人和原版本。
async function commitFollow(request: () => Promise<[Proposal, Handoff?]>) {
  const p = current.value
  const key = followKey.value
  const project = workspace.value?.project_id
  const g = generation
  if (!key || !p || !project || !canSell.value || currentWrite.value?.saving) return
  const sameSession = () =>
    g === generation && user.value?.id === p.actor_id && user.value.project_ids[0] === project
  if (!sameSession()) return
  followWrites.value.set(key, { saving: true })
  try {
    const [saved, handoff] = await request()
    if (!sameSession()) return
    // 范围切换或重新加载后，旧响应不能覆盖新快照中的目录、版本和回执。
    if (workspace.value?.project_id === project && workspace.value.proposals.includes(p))
      update(saved, handoff)
    else await refresh()
    if (sameSession()) followWrites.value.delete(key)
  } catch (e) {
    if (!sameSession()) return
    await refresh()
    if (sameSession()) followWrites.value.set(key, { saving: false, error: (e as Error).message })
  }
}
function update(p: Proposal, h?: Handoff) {
  const w = workspace.value
  if (!w || (scope.value === 'mine' && p.actor_id !== user.value?.id)) return
  // 先发出的工作台快照可能不含刚写入的建议书或回执。
  workspaceRequest++
  busy.value = false
  error.value = ''
  w.proposals = [p, ...w.proposals.filter((x) => keyOf(x) !== keyOf(p))]
  if (h) w.handoffs = [h, ...w.handoffs.filter((x) => x.handoff_id !== h.handoff_id)]
}
async function refresh() {
  const g = generation
  const request = ++workspaceRequest
  busy.value = true
  error.value = ''
  try {
    const [data] = await Promise.all([
      canSell.value ? v3<Workspace>('/workspace?scope=' + scope.value) : undefined,
      monitor.value?.load(),
    ])
    if (g === generation && request === workspaceRequest) workspace.value = data
  } catch (e) {
    if (g === generation && request === workspaceRequest) {
      workspace.value = undefined
      error.value = (e as Error).message
    }
  } finally {
    if (g === generation && request === workspaceRequest) busy.value = false
  }
}
async function enter(mode: 'password' | 'portal' | 'restore', token = '') {
  if (busy.value) return
  const restore = mode === 'restore'
  const g = ++generation
  busy.value = true
  error.value = ''
  try {
    const pending = restore
      ? restoreSession(token)
      : mode === 'portal'
        ? portalSignIn()
        : signIn(username.value, password.value)
    password.value = ''
    const response = await pending
    if (g !== generation) return
    username.value = ''
    const previousProject = sessionStorage.getItem(projectKey)
    const project = response.user.project_ids[0]
    if (!project || !response.user.actions.includes('read')) throw new SessionError(403)
    bindSession(response.token, project)
    if (!restore || previousProject !== response.user.id + '@' + project) clearSelections()
    sessionStorage.setItem(projectKey, response.user.id + '@' + project)
    if (!restore) {
      sessionStorage.removeItem(presentationKey)
      sessionStorage.setItem(sessionKey, response.token)
    }
    if (g !== generation) return
    expiry = Date.parse(response.expires_at)
    if (!Number.isFinite(expiry) || expiry <= Date.now()) return expire()
    expiryTimer = window.setTimeout(expire, expiry - Date.now())
    user.value = response.user
    const filters = JSON.parse(sessionStorage.getItem(filtersKey) || '{}')
    basis.value = filters.basis || ''
    regionCode.value = filters.region || ''
    marketTicker.value = filters.ticker || ''
    policyId.value = filters.policy || ''
    policyCategory.value = filters.category || 'all'
    policyCountry.value = filters.country || 'all'
    scope.value = canTeam.value && filters.scope === 'team' ? 'team' : 'mine'
    if (!canSell.value) {
      clearDraft()
      sessionStorage.removeItem(selectionKey)
      sessionStorage.removeItem(scenarioKey)
    } else if (restore) {
      scenarios.value = JSON.parse(sessionStorage.getItem(scenarioKey) || '{}') || {}
    }
    selected.value = restore && canSell.value ? sessionStorage.getItem(selectionKey) || '' : ''
    const route = presentation.value ? 'follow' : location.hash.slice(1) || 'home'
    navigate(route, restore ? sessionStorage.getItem(pricingBasisKey) || '' : '')
    await refresh()
  } catch (e) {
    if (g !== generation) return
    reset()
    error.value = restore
      ? '无法恢复会话，请重新登录。'
      : e instanceof SessionError ? e.message : '登录服务暂不可用，请稍后重试。'
  } finally {
    if (g === generation) busy.value = restoring.value = false
  }
}
function reset() {
  const landing = !user.value && ['#show', '#follow'].includes(location.hash) ? 'follow' : 'home'
  generation++
  followWrites.value.clear()
  clearTimeout(expiryTimer)
  expiry = 0
  bindSession('')
  sessionStorage.removeItem(sessionKey)
  clearSelections()
  if (presentation.value) sessionStorage.setItem(presentationKey, 'locked')
  else sessionStorage.removeItem(presentationKey)
  user.value = workspace.value = undefined
  username.value = password.value = ''
  reportId.value = selected.value = error.value = ''
  busy.value = restoring.value = false
  page.value = landing
  history.replaceState(null, '', '#' + landing)
  if (document.fullscreenElement) void document.exitFullscreen().catch(() => {})
}
async function logout() {
  const pending = revokeSession()
  reset()
  const g = generation
  try {
    await pending
  } catch {
    if (g === generation) error.value = '本机已退出，无法确认服务端会话是否已注销。请联系管理员。'
  }
}
function expire() {
  reset()
  error.value = '登录已失效，请重新登录。'
}
function checkExpiry() {
  if (expiry && Date.now() >= expiry) expire()
}
function hideCachedPage(event: PageTransitionEvent) {
  if (event.persisted) document.documentElement.style.visibility = 'hidden'
}
function restoreCachedPage(event: PageTransitionEvent) {
  if (event.persisted) location.reload()
}
const customerView = ref<HTMLElement>()
const fullscreen = ref(!!document.fullscreenElement)
const fullscreenError = ref('')
function syncFullscreen() {
  fullscreen.value = !!document.fullscreenElement
  fullscreenError.value = ''
}
async function toggleFullscreen() {
  try {
    if (document.fullscreenElement) await document.exitFullscreen()
    else await document.documentElement.requestFullscreen()
  } catch {
    fullscreenError.value = '暂时无法切换全屏，可在当前窗口继续讲解。'
  }
}
async function present(customer: string) {
  if (!current.value || !followKey.value || !canSell.value || page.value !== 'follow') return
  returnToFollow = { key: followKey.value, customer, scroll: window.scrollY }
  sessionStorage.setItem(presentationKey, keyOf(current.value))
  syncFullscreen()
  presentation.value = true
  await nextTick()
  customerView.value?.focus({ preventScroll: true })
  window.scrollTo(0, 0)
}
async function close() {
  if (document.fullscreenElement) await document.exitFullscreen().catch(() => {})
  const previous = returnToFollow
  returnToFollow = undefined
  sessionStorage.removeItem(presentationKey)
  presentation.value = false
  if (!canSell.value) return
  if (location.hash !== '#follow') history.replaceState(null, '', '#follow')
  await nextTick()
  const same = previous?.key === followKey.value ? previous : undefined
  if (same) window.scrollTo(0, same.scroll)
  follow.value?.resume(same?.customer)
}
function readHash() {
  if (!user.value || presentation.value) return
  navigate(location.hash.slice(1) || 'home')
}
onMounted(() => {
  document.title = '穗安 · 玉米价格险'
  window.addEventListener('hashchange', readHash)
  window.addEventListener('session-ended', expire)
  document.addEventListener('fullscreenchange', syncFullscreen)
  document.addEventListener('visibilitychange', checkExpiry)
  window.addEventListener('pagehide', hideCachedPage)
  window.addEventListener('pageshow', restoreCachedPage)
  const token = sessionStorage.getItem(sessionKey)
  if (token) void enter('restore', token)
  else reset()
})
onBeforeUnmount(() => {
  window.removeEventListener('hashchange', readHash)
  clearTimeout(expiryTimer)
  window.removeEventListener('session-ended', expire)
  document.removeEventListener('fullscreenchange', syncFullscreen)
  document.removeEventListener('visibilitychange', checkExpiry)
  window.removeEventListener('pagehide', hideCachedPage)
  window.removeEventListener('pageshow', restoreCachedPage)
})
</script>

<template>
  <div class="gg v3">
    <main v-if="restoring" class="v-empty">正在恢复会话…</main>
    <main v-else-if="presentation" ref="customerView" class="v-present" aria-label="客户讲解" tabindex="-1">
      <header class="v-row">
        <div class="v-logo">
          <Icon name="grain" />
          <span>穗安<span class="v-product-name"> · 玉米价格险</span></span>
        </div>
        <div class="v-actions">
          <button class="v-btn" :disabled="!trial?.canPrint" @click="printProposal">打印原建议书</button>
          <button v-if="trial" class="v-btn" @click="toggleFullscreen">
            {{ fullscreen ? '退出全屏' : '全屏' }}
          </button>
          <button class="v-btn" @click="close">退出讲解</button>
        </div>
        <small v-if="fullscreenError && trial" role="status">{{ fullscreenError }}</small>
      </header>
      <div v-if="user && canSell && current && keyOf(current) === presentingKey()" class="v-customer">
        <ScenarioV3
          :key="keyOf(current)"
          ref="trial"
          :proposal="current"
          :archived="!presenting?.latest || presenting.needsQuote"
          :quote-changed="presenting?.changed"
          :initial="scenarios[keyOf(current)]"
          @quote-expired="(p, data) => p === current && rememberExpiry(p, data)"
          @change-scenario="rememberScenario"
        />
      </div>
      <p v-else>本次建议书不可用，请退出讲解后重新选择。</p>
    </main>
    <main v-else-if="!user" class="gg-login">
      <section class="gg-login-story">
        <div class="gg-brand gg-login-brand">
          <span><Icon name="grain" :size="27" /></span>
          <div><strong>GrainGuard<span>穗安</span></strong><small>玉米价格险</small></div>
        </div>
        <div class="gg-login-story-main">
          <h1>跟踪玉米行情，<br />设计保障方案。</h1>
          <div class="gg-login-flow">
            <div v-for="(m, i) in modules" :key="m.title">
              <span>0{{ i + 1 }}</span><Icon :name="m.icon" :size="21" /><strong>{{ m.title }}</strong>
            </div>
          </div>
        </div>
        <div class="gg-orbit gg-orbit-one" />
        <div class="gg-orbit gg-orbit-two" />
      </section>
      <section class="gg-login-panel">
        <div class="gg-login-form">
          <h2>员工登录</h2>
          <p>使用员工账号登录玉米价格险工作台。</p>
          <form method="post" @submit.prevent="enter('password')">
            <label class="gg-field">
              <span>员工账号</span>
              <input v-model="username" name="username" autocomplete="username" autocapitalize="none"
                spellcheck="false" maxlength="80" required :disabled="busy" />
            </label>
            <label class="gg-field">
              <span>密码</span>
              <input v-model="password" name="password" type="password" autocomplete="current-password"
                maxlength="200" required :disabled="busy" />
            </label>
            <div v-if="error" class="gg-error" role="alert"><Icon name="warning" :size="17" />{{ error }}</div>
            <button type="submit" class="gg-btn gg-btn-primary gg-login-submit" :disabled="busy">
              {{ busy ? '正在登录…' : '登录' }}<Icon name="arrow" :size="18" />
            </button>
            <button v-if="portalAvailable" type="button" class="gg-btn gg-login-submit"
              :disabled="busy" @click="enter('portal')">通过员工门户登录</button>
          </form>
        </div>
      </section>
    </main>
    <div v-else class="shell">
      <aside class="shell-side">
        <a class="shell-brand" href="#home" @click.prevent="navigate('home')"
          ><Icon name="grain" :size="27" /><b>穗安</b><span>玉米价格险</span></a
        >
        <nav aria-label="主导航" data-testid="module-nav">
          <button
            v-for="m in visibleModules"
            :key="m.title"
            :aria-current="active === m ? 'page' : undefined"
            @click="navigate(Object.keys(m.pages)[0])"
          >
            <Icon :name="m.icon" />{{ m.title }}
          </button>
        </nav>
      </aside>
      <main class="v-main shell-main">
        <header class="shell-top">
          <nav aria-label="页面导航" data-testid="page-nav">
            <button
              v-for="(label, id) in active.pages"
              :key="id"
              :aria-current="page === id ? 'page' : undefined"
              @click="navigate(String(id))"
            >
              {{ label }}
            </button>
          </nav>
          <div>
            <span><Icon name="building" :size="15" />{{ user.organization }}</span>
            <span v-if="user.display_name">{{ user.display_name }}</span>
            <button aria-label="退出登录" title="退出登录" @click="logout">
              <Icon name="logout" :size="17" />
            </button>
          </div>
        </header>
        <p v-if="error" class="v-warn" role="alert">
          {{ error }} <button class="v-link" @click="refresh">重新加载</button>
        </p>
        <template v-if="page === 'home'">
          <MonitorV6
            ref="monitor"
            :workspace="workspace"
            :can-sell="canSell"
            :can-research="canResearch"
            :busy="busy"
            :business-error="!!error"
            :can-team="canTeam"
            :scope="scope"
            @scope="changeScope"
            v-model:basis="basis"
            v-model:region-code="regionCode"
            @navigate="navigate"
            @design="designFromMonitor"
            @judgment="useJudgment"
            @open="open"
            @refresh="refresh"
            @market="marketDetail"
            @region="regionDetail"
            @policy="policyDetail"
          />
          <PlanFinder
            v-if="workspace && canSell"
            home
            :workspace="workspace"
            :current="current"
            :actions="user.actions"
            :scope="scope"
            @scope="changeScope"
            @open="open"
            @create="design()"
            @all="navigate('follow')"
          />
        </template>
        <DataCenter v-else-if="page === 'data'" :can-research="canResearch" />
        <PricingV6
          v-else-if="page === 'pricing' && canResearch"
          :project-id="user.project_ids[0]"
          :selection-id="pricingBasis || undefined"
          :can-research="canResearch"
          :can-sell="canSell"
          :employee-id="user.id"
          :can-publish="user.actions.includes('publish')"
          @design="designWithBasis"
        />
        <DecisionModule
          v-else-if="['decision', 'futures', 'agri-risk'].includes(page)"
          :page="page"
          :project-id="user.project_ids[0]"
          :region="workspace?.product?.regions[0] || ''"
          :initial-ticker="marketTicker"
          :basis-id="basis"
          @judgment="useJudgment"
          @ticker="marketTicker = $event"
          @region="regionCode = $event"
          :initial-region="regionCode"
          :initial-policy="policyId"
          v-model:policy-category="policyCategory"
          v-model:policy-country="policyCountry"
          :can-sell="canSell"
          :can-research="canResearch"
          @navigate="navigate"
        />
        <ResearchV3
          v-else-if="page === 'reports' || page === 'experiments'"
          :page="page"
          :project-id="user.project_ids[0]"
          :report-id="reportId"
          :can-team="canTeam"
          :judgment="judgment"
          :can-research="canResearch"
          @selected-report="rememberReport"
          @navigate="navigate"
        />
        <div v-else-if="!workspace || !canSell" class="v-card">
          {{ busy ? '正在读取业务记录…' : '业务记录暂不可用，请重新加载。' }}
        </div>
        <DesignV3
          v-else-if="page === 'design'"
          :key="designRevision"
          :workspace="workspace"
          :actions="user.actions"
          @view-report="viewReport"
          :can-research="canResearch"
          @view-selection="(id: string) => navigate('pricing', id)"
          @refresh="refresh"
          @saved="saved"
          @open="open"
          @follow="navigate('follow')"
          @reset="design()"
        />
        <template v-else>
          <PlanFinder
            :workspace="workspace"
            :current="current"
            :actions="user.actions"
            :scope="scope"
            @scope="changeScope"
            @open="(p) => open(p, page)"
            @create="design()"
          >
            <FollowV3
              v-if="current"
              ref="follow"
              :key="followKey"
              :commit="commitFollow"
              :saving="currentWrite?.saving"
              :save-error="currentWrite?.error"
              :workspace="workspace"
              :proposal="current"
              :actions="user.actions"
              :employee-id="user.id"
              :can-research="canResearch"
              @view-selection="(id: string) => navigate('pricing', id)"
              :receipts="page === 'receipts'"
              @refresh="refresh"
              @revise="design('', current)"
              @present="present"
              @update="update"
              @navigate="navigate"
            />
          </PlanFinder>
        </template>
      </main>
    </div>
  </div>
</template>
