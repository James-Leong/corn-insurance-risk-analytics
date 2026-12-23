<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { amount, percent, timestamp } from './pricingV6'
import {
  comparisonApi,
  groupContracts,
  checkComparison,
  type Contract,
  type Evaluation,
} from './pricingV6Pilot'
import PricingV6Evidence from './PricingV6Evidence.vue'

const props = defineProps<{
  projectId: string
  employeeId?: string
  history: boolean
  canPublish: boolean
  canSell: boolean
  selectionId?: string | null
}>()
const emit = defineEmits<{ design: [selectionId: string] }>()
const controller = new AbortController()
const api = comparisonApi(props.projectId, controller.signal)
onBeforeUnmount(() => controller.abort())
const catalog = ref<Contract[]>([])
const records = ref<Evaluation[]>([])
const invalid = ref(0)
const groups = computed(() => groupContracts(catalog.value))
const index = ref(0)
const group = computed(() => groups.value[index.value])
const product = computed(() => group.value?.rows[0]?.product)
const quantities = computed(() =>
  [...new Set(group.value?.rows.flatMap((b) => b.product.tons_options))].sort((a, b) => a - b),
)
const quantity = ref(0)
const fee = ref(10)
const interest = ref(2)
const selected = ref<string[]>([])
const eligible = computed(
  () =>
    group.value?.rows.filter(
      (b) => b.product.tons_options.includes(quantity.value) && b.premium_per_ton != null,
    ) ?? [],
)
const busy = ref('')
const error = ref('')
const result = ref<Evaluation>()

watch(group, () => {
  quantity.value = quantities.value.includes(100) ? 100 : quantities.value[0]
})
watch(eligible, (rows) => {
  selected.value = rows.map((b) => b.basis_id)
})
watch([selected, quantity, fee, interest], () => {
  result.value = undefined
  error.value = ''
})

async function perform(label: string, task: () => Promise<void>) {
  if (busy.value) return
  busy.value = label
  error.value = ''
  result.value = undefined
  try {
    await task()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '测算服务暂不可用，请稍后重试。'
  } finally {
    busy.value = ''
  }
}

function load(selection?: string | null) {
  return perform('读取中', async () => {
    if (props.history) {
      const data = await api.list()
      records.value = data.items
      invalid.value = data.invalid_count
      if (selection) {
        const found = records.value.find((e) =>
          e.versions.some((v) => v.selection_id === selection),
        )
        if (!found) throw new Error('当前测算记录中未找到该版本，仅作者可查看内部明细。')
        result.value = found
      }
    } else {
      catalog.value = []
      index.value = 0
      catalog.value = (await api.catalog()).items
    }
  })
}
onMounted(() => load(props.selectionId))

function compare() {
  if (!selected.value.length) return
  const input = {
    basis_ids: selected.value,
    quantity: quantity.value,
    expense_rate: Math.round(fee.value * 100) / 10000,
    risk_free_rate: Math.round(interest.value * 100) / 10000,
  }
  return perform('正在核对行情并测算', async () => {
    const response = await api.compare(input)
    checkComparison(response, input, eligible.value)
    result.value = response
  })
}
function openRecord(id: string) {
  return perform('读取报告', async () => {
    const response = await api.detail(id)
    if (response.evaluation_id !== id) throw new Error('报告编号不符，请刷新记录。')
    result.value = response
  })
}
</script>

<template>
  <section v-if="history && !result" class="pe-box">
    <header class="pe-row">
      <h2>我的测算记录</h2>
      <button class="pe-btn" :disabled="!!busy" @click="load()">刷新记录</button>
    </header>
    <p v-if="invalid">{{ invalid }} 份记录未通过校验，已隐藏。</p>
    <div v-if="records.length" class="pe-scroll">
      <table>
        <thead>
          <tr>
            <th>测算时间（北京）</th>
            <th>合约 / 估值日</th>
            <th>保障价（元/吨）</th>
            <th>保障量（吨）</th>
            <th>费用占比</th>
            <th>发布版本数</th>
            <th>报告</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in records" :key="r.evaluation_id">
            <td>
              {{ timestamp(r.created_at)
              }}<small :title="r.evaluation_id">编号末八位 {{ r.evaluation_id.slice(-8) }}</small>
            </td>
            <td>
              {{ r.market.symbol }}<small>{{ r.market.as_of }}</small>
            </td>
            <td>{{ r.items.map((b) => b.guarantee_price).join(' / ') }}</td>
            <td>{{ r.quantity }}</td>
            <td>{{ percent(r.expense_rate) }}</td>
            <td>{{ r.versions.length }}</td>
            <td>
              <button class="pe-btn" :disabled="!!busy" @click="openRecord(r.evaluation_id)">
                查看测算
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else-if="!busy && !error">暂未保存档位测算。</p>
  </section>
  <button v-else-if="history" class="pe-btn" @click="load()">返回测算记录</button>
  <form v-else class="pe-box" @submit.prevent="compare">
    <header class="pe-row">
      <h2>合同与测算条件</h2>
      <button class="pe-btn" type="button" :disabled="!!busy" @click="load()">刷新目录</button>
    </header>
    <fieldset v-if="product" class="pe-stack" :disabled="!!busy">
      <label v-if="groups.length > 1"
        >地区 · 拟售期 · 产品及条款
        <select v-model="index">
          <option v-for="(g, i) in groups" :key="g.key" :value="i">{{ g.label }}</option>
        </select>
      </label>
      <strong v-else>{{ group.label }}</strong>
      <p>
        估值日 {{ product.as_of }}
        <template v-if="product.price_field === 'settlePrice'"> · 采价依据为结算价</template>
        · 采价日 {{ product.fixing_dates.join('、') }}　每吨免赔
        {{ product.deductible_per_ton }} 元，上限 {{ product.payout_cap_per_ton }} 元
      </p>
      <p v-if="product.price_field !== 'settlePrice'" class="pe-warning">
        当前模型仅支持按结算价采价。请核对产品条款后再测算。
      </p>
      <div class="pe-inline">
        <strong>测算档位</strong>
        <label v-for="row in group.rows" :key="row.basis_id" class="pe-choice">
          <input
            v-model="selected"
            type="checkbox"
            :value="row.basis_id"
            :disabled="!eligible.includes(row)"
          />
          {{ row.guarantee_price }} 元/吨
          <small>{{
            row.premium_per_ton == null ? '目录单价缺失' : '目录 ' + amount(row.premium_per_ton)
          }}</small>
        </label>
      </div>
      <div class="pe-inputs">
        <label
          >保障量（吨）
          <select v-model="quantity" required>
            <option v-for="q in quantities" :key="q" :value="q">{{ q }}</option>
          </select>
        </label>
        <label
          >费用占比（%）<input
            v-model.number="fee"
            required
            type="number"
            min="0"
            max="30"
            step="0.01"
        /></label>
        <label
          >年利率（%）<input
            v-model.number="interest"
            required
            type="number"
            min="-10"
            max="100"
            step="0.01"
        /></label>
        <button
          class="pe-btn primary"
          :disabled="!selected.length || product.price_field !== 'settlePrice'"
        >
          对比测算
        </button>
      </div>
      <p>费用按总保费占比计算（0–30%），年利率采用连续复利。测算结果自动保存在个人记录中。</p>
    </fieldset>
    <p v-else-if="!busy && !error">当前没有可供测算的产品。</p>
  </form>
  <p v-if="busy" role="status">{{ busy }}…</p>
  <p v-if="error" role="alert" class="pe-warning">{{ error }}</p>
  <PricingV6Evidence
    v-if="result"
    :key="result.evaluation_id"
    :project-id="projectId"
    :employee-id="employeeId"
    :report="result"
    :can-publish="canPublish"
    :can-sell="canSell"
    :selection-id="history ? selectionId : null"
    @design="emit('design', $event)"
  />
</template>
