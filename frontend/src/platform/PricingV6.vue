<script setup lang="ts">
import { ref, watch } from 'vue'
import PricingV6Free from './PricingV6Free.vue'
import PricingV6Pilot from './PricingV6Pilot.vue'
import './pricingV6Pilot.css'

const props = defineProps<{
  projectId: string
  employeeId?: string
  canResearch: boolean
  canPublish: boolean
  canSell: boolean
  selectionId?: string | null
}>()
const emit = defineEmits<{ design: [selectionId: string] }>()
const tabs = ['档位对比', '测算记录', '自由试算'] as const
const page = ref<(typeof tabs)[number]>(tabs[0])
watch(
  () => [props.projectId, props.employeeId, props.selectionId],
  () => {
    page.value = props.selectionId ? tabs[1] : tabs[0]
  },
  { immediate: true },
)
</script>

<template>
  <section v-if="canResearch" class="price-pilot" data-testid="pricing-v8">
    <header class="pe-nav">
      <nav aria-label="定价业务">
        <button v-for="tab in tabs" :key="tab" :aria-pressed="page === tab" @click="page = tab">
          {{ tab }}
        </button>
      </nav>
      <span>内部研究 · 正式报价以保司回价为准</span>
    </header>
    <PricingV6Free
      v-if="page === '自由试算'"
      :key="projectId + employeeId"
      :project-id="projectId"
    />
    <PricingV6Pilot
      v-else
      :key="[projectId, employeeId, canPublish, canSell, page, selectionId].join('/')"
      :project-id="projectId"
      :employee-id="employeeId"
      :history="page === '测算记录'"
      :selection-id="selectionId"
      :can-publish="canPublish"
      :can-sell="canSell"
      @design="emit('design', $event)"
    />
  </section>
</template>
