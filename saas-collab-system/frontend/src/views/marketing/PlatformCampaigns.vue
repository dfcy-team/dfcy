<template>
  <LazadaFlashWorkspace v-if="canView && route.query.activity === 'lazada-flash'" @back="router.push({query: {}})" />
  <section v-else class="campaigns-empty">
    <h1>平台活动</h1>
    <section v-if="canView" aria-labelledby="campaign-lazada">
      <h2 id="campaign-lazada">Lazada</h2>
      <button class="campaign-link" @click="router.push({query: {activity: 'lazada-flash'}})">
        <span><strong>店内闪购</strong><small>查看店铺闪购场次与商品数量</small></span>
        <span aria-hidden="true">→</span>
      </button>
    </section>
    <el-empty v-else description="暂无平台活动" />
  </section>
</template>

<script setup>
import { computed, defineAsyncComponent } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useAuthStore } from '../../stores/auth';

const LazadaFlashWorkspace = defineAsyncComponent(() => import('./LazadaFlashWorkspace.vue'));
const auth = useAuthStore();
const route = useRoute(), router = useRouter();
const canView = computed(() => auth.hasPermission('marketing.flash_sales.view'));
</script>

<style scoped>
.campaigns-empty { padding: 24px; }
h2 { font-size: 14px; }
.campaign-link {
  display: flex; align-items: center; justify-content: space-between;
  width: min(100%, 280px); padding: 16px; text-align: left; cursor: pointer;
  background: var(--el-bg-color); color: var(--el-text-color-primary);
  border: 1px solid var(--el-border-color); border-radius: 8px;
}
.campaign-link:hover { border-color: var(--el-color-primary); }
small { display: block; margin-top: 6px; color: var(--el-text-color-regular); }
</style>
