<script setup lang="ts">
import { price, time, type Basis } from './v3'

defineProps<{ basis: Basis; tons: number; archived?: boolean }>()
</script>

<template>
  <section class="signed-basis v-note" data-testid="basis-summary" :data-basis-id="basis.basis_id">
    <strong
      >{{ archived ? '原可售依据' : '可售依据' }} · {{ basis.product.ticker }} ·
      {{ basis.product_version }}</strong
    >
    <div>
      条款 {{ basis.terms_version }} · 保障价 {{ price(basis.guarantee_price) }} 元/吨 ·
      <span>保障 {{ price(tons) }} 吨</span>
    </div>
    <details>
      <summary>查看目录信息</summary>
      <div>可售依据号 {{ basis.basis_id }}</div>
      <div>产品回执 {{ basis.receipt_id }}</div>
      <div>有效期（北京时间）{{ time(basis.adopted_at) }} 至 {{ time(basis.expires_at) }}</div>
      <div v-if="basis.product.tons_options?.length">
        可保 {{ basis.product.tons_options.join(' / ') }} 吨 · 五日结算均价
      </div>
      <div v-if="basis.product.regions?.length && basis.product.sale_periods?.length">
        {{ basis.product.regions.join('、') }} · 拟售期 {{ basis.product.sale_periods.join('、') }}
      </div>
    </details>
  </section>
</template>

<style scoped>
.signed-basis {
  background: var(--v-soft, #edf4ff);
  color: var(--ink);
  overflow-wrap: anywhere;
  font-size: 14px;
  line-height: 1.65;
}
.signed-basis span {
  white-space: nowrap;
}
.signed-basis summary {
  cursor: pointer;
  font-size: 13px;
  color: var(--v-primary, #2456a6);
}
@media print {
  .signed-basis {
    display: none !important;
  }
}
</style>
