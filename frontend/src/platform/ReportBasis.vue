<script setup lang="ts">
import { time, type Selection } from './v3'
defineProps<{ selection: Selection; canResearch?: boolean }>()
const emit = defineEmits<{ 'view-selection': [id: string] }>()
</script>
<template>
  <section class="v-note selection-card">
    <div class="v-row">
      <strong>候选组合 · V{{ selection.version }}</strong>
      <button
        v-if="canResearch"
        type="button"
        class="v-link"
        @click="emit('view-selection', selection.selection_id)"
      >
        复查报告
      </button>
    </div>
    <p>{{ selection.highlight }}</p>
    <details>
      <summary>适用范围与期限</summary>
      <small>{{ selection.scope }} · 有效至 {{ time(selection.expires_at) }}（北京）</small>
    </details>
  </section>
</template>
<style scoped>
.selection-card {
  overflow-wrap: anywhere;
  font-size: 13px;
  line-height: 1.5;
  padding: 8px 12px;
}
.selection-card p {
  margin: 2px 0;
}
.selection-card summary {
  cursor: pointer;
  color: var(--v-primary, #2456a6);
  font-size: 12px;
}
@media print {
  .selection-card {
    display: none !important;
  }
}
</style>
