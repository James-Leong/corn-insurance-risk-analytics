<script setup lang="ts">
import { computed } from 'vue'
import { amount, timestamp } from './pricingV6'
import { fieldName, type Forecast, type Judgment } from './pricingV6Research'

const props = defineProps<{
  source: Forecast
  judgments: Judgment[]
  pending: boolean
}>()
const judgment = computed(() =>
  props.judgments.find(
    (j) =>
      j.id === props.source.judgment_id &&
      j.as_of === props.source.cutoff &&
      j.ticker.toUpperCase() === props.source.ticker,
  ),
)
</script>

<template>
  <div class="pe-trace" data-testid="pricing-research-source">
    <strong>{{ source.name }} · 第 {{ source.version }} 版</strong>
    <p>研究报告 {{ source.id }} · 截至 {{ timestamp(source.as_of) }}（北京）</p>
    <p>
      {{ source.ticker }} {{ fieldName(source.price_field) }} ·
      {{ source.target_dates.join('、') }} · 预测均价 {{ amount(source.prediction) }} 元/吨
    </p>
    <p>研究结论　{{ source.conclusion }}</p>
    <template v-if="judgment">
      <p>业务判断　{{ judgment.region }} · {{ judgment.as_of }} · {{ judgment.opinion }}</p>
      <p>判断理由　{{ judgment.reason }}</p>
      <details class="pe-details">
        <summary>判断编号与引用资料</summary>
        <p>{{ judgment.id }}</p>
        <p v-for="m in judgment.materials" :key="m.id">{{ m.title }} · 资料版本 {{ m.version }}</p>
      </details>
    </template>
    <p v-else-if="source.judgment_id">
      {{ pending ? '正在核对业务判断…' : '暂无法核对业务判断' }} {{ source.judgment_id }}
    </p>
    <p v-else>该预测未关联业务判断。</p>
  </div>
</template>
