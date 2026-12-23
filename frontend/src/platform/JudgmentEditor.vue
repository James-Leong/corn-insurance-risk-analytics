<script setup lang="ts">
import { computed, ref, watch, onBeforeUnmount } from 'vue'
import type { DecisionDashboard, Judgment, JudgmentContext } from './decisionTypes'
import { request, requestId } from './v3'
const props = defineProps<{ dashboard: DecisionDashboard; currentRegion: string; disabled?: boolean }>()
const emit = defineEmits<{ judgment: [item: Judgment] }>()
const savedItems = ref<Judgment[]>([])
const listError = ref('')
let alive = true
onBeforeUnmount(() => {
  alive = false
})
async function open() {
  scope.value = 'latest'
  editor.value?.showModal()
  listError.value = ''
  try {
    const result = await request<{ items: Judgment[] }>('/decision/judgments')
    if (alive) savedItems.value = result.items
  } catch (e) {
    if (alive) listError.value = (e as Error).message
  }
}
function useSaved(item: Judgment) {
  editor.value?.close()
  emit('judgment', item)
}
const editor = ref<HTMLDialogElement>()
const chosen = ref<string[]>([]),
  opinion = ref(''),
  reason = ref(''),
  saveError = ref(''),
  saving = ref(false)
const scope = ref<JudgmentContext['scope']>('latest')
const valuation = ref<JudgmentContext>()
const loading = ref(false)
const latest = computed(
  () =>
    props.dashboard.market.as_of || props.dashboard.market.cards.find((c) => c.is_product_contract)?.as_of,
)
const asOf = computed(() => (scope.value === 'valuation' ? valuation.value?.as_of : latest.value))
const materials = computed(() => {
  const items = scope.value === 'valuation' ? valuation.value?.materials : props.dashboard.materials
  return items?.filter((m) => !m.region || m.region === props.currentRegion) || []
})
let sequence = 0
watch(
  [scope, () => props.dashboard, () => props.currentRegion],
  async () => {
    const seq = ++sequence
    const { basis_id, valuation_as_of, product } = props.dashboard
    chosen.value = []
    opinion.value = reason.value = saveError.value = ''
    valuation.value = undefined
    loading.value = false
    if (scope.value !== 'valuation' || !basis_id || !valuation_as_of) return
    loading.value = true
    try {
      const row = await request<JudgmentContext>(
        '/decision/judgment-context?' + new URLSearchParams({ basis_id, scope: 'valuation' }),
      )
      if (!alive || seq !== sequence) return
      if (
        row.scope !== 'valuation' ||
        row.basis_id !== basis_id ||
        row.as_of !== valuation_as_of ||
        row.ticker.toUpperCase() !== product.contract.toUpperCase()
      )
        throw new Error('估值资料与所选产品不一致，请刷新后核对。')
      valuation.value = row
    } catch (e) {
      if (alive && seq === sequence) saveError.value = (e as Error).message
    } finally {
      if (alive && seq === sequence) loading.value = false
    }
  },
  { flush: 'sync' },
)
let lastPayload = '',
  requestKey = ''
async function saveJudgment() {
  if (saving.value || loading.value || !asOf.value) return
  const refs = materials.value
    .filter((m) => chosen.value.includes(m.id))
    .map(({ id, version }) => ({ id, version }))
  if (!refs.length || !opinion.value.trim() || !reason.value.trim()) {
    saveError.value = '请勾选参考资料并填写判断意见和理由。'
    return
  }
  const input = {
    basis_id: props.dashboard.basis_id,
    scope: scope.value,
    region: props.currentRegion,
    as_of: asOf.value,
    opinion: opinion.value.trim(),
    reason: reason.value.trim(),
    materials: refs,
  }
  const serialized = JSON.stringify(input)
  if (lastPayload !== serialized) {
    requestKey = requestId()
    lastPayload = serialized
  }
  saving.value = true
  saveError.value = ''
  try {
    const saved = await request<Judgment>('/decision/judgments', { ...input, request_id: requestKey })
    if (!alive) return
    editor.value?.close()
    emit('judgment', saved)
  } catch (e) {
    saveError.value = (e as Error).message
  } finally {
    saving.value = false
  }
}
</script>
<template>
  <button class="v-btn judgment-open" :disabled="disabled || !latest" @click="open">记录业务判断</button>
  <dialog
    ref="editor"
    class="judgment-dialog"
    aria-labelledby="judgment-title"
    @cancel="saving && $event.preventDefault()"
  >
    <form class="v-stack" @submit.prevent="saveJudgment">
      <div class="v-row">
        <h2 id="judgment-title">记录业务判断</h2>
        <button type="button" class="v-link" :disabled="saving" @click="editor?.close()">取消</button>
      </div>
      <div class="v-row">
        <strong>{{ currentRegion }} · {{ dashboard.product.contract.toUpperCase() }}</strong>
        <label class="gg-field"
          ><select aria-label="资料时点" v-model="scope" :disabled="saving">
            <option value="latest">最新行情日 · {{ latest }}</option>
            <option value="valuation" :disabled="!dashboard.valuation_as_of || !dashboard.basis_id">
              产品估值日 · {{ dashboard.valuation_as_of || '暂无' }}
            </option>
          </select></label
        >
      </div>
      <small v-if="loading" role="status">正在核对估值日可用资料…</small>
      <small v-else-if="asOf">仅列 {{ asOf }} 北京时间 18 时前可得资料。切换时点会清空本次输入。</small>
      <fieldset :disabled="saving || loading">
        <legend>引用资料</legend>
        <label v-for="m in materials" :key="m.id">
          <input type="checkbox" :value="m.id" v-model="chosen" />
          <span
            >{{ m.title }} <small>{{ m.as_of.slice(0, 10) }}</small></span
          >
        </label>
        <p v-if="!materials.length && !loading && !saveError">暂无本地区可用资料</p>
      </fieldset>
      <label class="gg-field"
        >判断意见<textarea
          v-model="opinion"
          maxlength="1000"
          required
          :disabled="saving"
          rows="2"
          aria-label="判断意见"
        />
      </label>
      <label class="gg-field"
        >判断理由<textarea
          v-model="reason"
          maxlength="2000"
          required
          :disabled="saving"
          rows="2"
          aria-label="判断理由"
        />
      </label>
      <p v-if="saveError" class="v-warn" role="alert">{{ saveError }}</p>
      <button class="v-btn primary" :disabled="saving || loading || !materials.length">
        {{ saving ? '正在保存…' : '保存并带入测算' }}
      </button>
    </form>
    <details class="judgment-history">
      <summary>已存业务判断</summary>
      <p v-if="listError">{{ listError }}</p>
      <p v-else-if="!savedItems.length">暂无已存记录</p>
      <article v-for="item in savedItems" :key="item.id">
        <strong>{{ item.region }} · {{ item.ticker }} · {{ item.as_of }}</strong>
        <p>{{ item.opinion }}</p>
        <p>{{ item.reason }}</p>
        <details>
          <summary>资料与版本</summary>
          <p v-for="m in item.materials" :key="m.id">
            {{ m.title }} · {{ m.as_of.slice(0, 10) }} · {{ m.version }}
          </p>
        </details>
        <button class="v-link" :disabled="saving" @click="useSaved(item)">带入测算</button>
      </article>
    </details>
  </dialog>
</template>
