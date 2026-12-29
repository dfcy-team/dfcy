<template>
  <LazadaFlashWorkspace v-if="canViewFlash && route.query.activity === 'lazada-flash'" @back="back" />
  <FlashSalesWorkspace v-else-if="inFlash" @back="back" />
  <DiscountWorkspace v-else-if="discountPlatform && canViewDiscounts" :platform="discountPlatform" @back="back" />
  <section v-else class="campaign-entry">
    <h1>平台活动</h1>
    <p>选择活动类型，管理店铺活动与执行结果。</p>
    <div v-if="canViewFlash || canViewDiscounts" class="campaign-groups">
      <section class="platform-group" aria-labelledby="campaign-shopee">
        <h2 id="campaign-shopee">Shopee</h2>
        <div class="platform-entries paired-entries">
          <button v-if="canViewFlash" class="campaign-link" @click="enter">
            <span><strong>店内闪购</strong><small>店铺运行与闪购补建</small></span><span aria-hidden="true">→</span>
          </button>
          <button v-if="canViewDiscounts" class="campaign-link" @click="enterDiscount('shopee')">
            <span><strong>折扣活动</strong><small>快速改价与活动管理</small></span><span aria-hidden="true">→</span>
          </button>
        </div>
      </section>
      <section v-if="canViewDiscounts" class="platform-group" aria-labelledby="campaign-tiktok">
        <h2 id="campaign-tiktok">{{ platforms.tiktok }}</h2>
        <button class="campaign-link" @click="enterDiscount('tiktok')">
          <span><strong>折扣活动</strong><small>快速改价与活动管理</small></span><span aria-hidden="true">→</span>
        </button>
      </section>
      <section class="platform-group" aria-labelledby="campaign-lazada">
        <h2 id="campaign-lazada">Lazada</h2>
        <div class="platform-entries paired-entries">
          <button v-if="canViewDiscounts" class="campaign-link" @click="enterDiscount('lazada')">
            <span><strong>促销价管理</strong><small>SKU 促销价格与时间管理</small></span><span aria-hidden="true">→</span>
          </button>
          <button v-if="canViewFlash" class="campaign-link" @click="router.push({ query: { activity: 'lazada-flash' } })">
            <span><strong>店内闪购</strong><small>查看店铺闪购场次与商品数量</small></span><span aria-hidden="true">→</span>
          </button>
        </div>
      </section>
      <section v-for="market in (canViewDiscounts ? regionalMarkets : [])" :key="market" class="platform-group">
        <h2>{{ market === 'ozon' ? 'OZON' : 'WB' }}</h2>
        <button class="campaign-link" @click="router.push('/marketing/campaigns/' + market)">
          <span><strong>平台促销活动</strong><small>拉取店铺活动与起止时间</small></span><span aria-hidden="true">→</span>
        </button>
      </section>
    </div>
    <el-empty v-if="!canViewFlash && !canViewDiscounts" description="暂无平台活动" />
  </section>
</template>

<script setup>
import FlashSalesWorkspace from './FlashSalesWorkspace.vue';
import { computed, defineAsyncComponent } from 'vue';
import { platforms } from '../../api/discounts';
const LazadaFlashWorkspace = defineAsyncComponent(() => import('./LazadaFlashWorkspace.vue'));
const DiscountWorkspace = defineAsyncComponent(() => import('./DiscountWorkspace.vue'));
import { useRoute, useRouter } from 'vue-router';
import { useAuthStore } from '../../stores/auth';
const route = useRoute(), router = useRouter();
const regionalMarkets = ['ozon', 'wildberries'].filter(market =>
  router.getRoutes().some(route => route.path === '/marketing/campaigns/' + market));
const auth = useAuthStore();
const canViewFlash = computed(() => auth.hasPermission('marketing.flash_sales.view'));
const canViewDiscounts = computed(() => auth.hasPermission('marketing.discounts.view'));
const discountPlatform = computed(() => route.query.activity === 'discount' && Object.hasOwn(platforms, route.query.platform) ? route.query.platform : '');
const inFlash = computed(() => canViewFlash.value && (route.query.activity === 'flash' || (!route.query.activity && Boolean(route.query.tab || route.query.batch))));
function enter() {router.push({query:{...route.query,activity:'flash',tab:'stores'}});}
function enterDiscount(platform) {router.push({query:{activity:'discount',platform}});}
function back() {const {activity,platform,tab,batch,...query} = route.query;router.push({query});}
</script>

<style scoped>
.campaign-entry {padding:20px 24px}.campaign-entry h1 {font-size:22px;margin:0 0 8px}.campaign-entry > p {color:var(--el-text-color-regular);line-height:1.6;margin:0}
.campaign-groups {max-width:560px;margin-top:24px}.platform-group + .platform-group {margin-top:22px}.platform-group h2 {font-size:14px;font-weight:600;color:var(--el-text-color-regular);margin:0 0 10px}
.platform-entries {display:grid;gap:12px}.paired-entries {grid-template-columns:repeat(2,minmax(0,1fr))}.platform-group > .campaign-link {width:calc((100% - 12px)/2)}
.campaign-link {display:flex;align-items:center;justify-content:space-between;gap:12px;width:100%;min-width:0;box-sizing:border-box;padding:16px;text-align:left;font:inherit;color:var(--el-text-color-primary);background:var(--el-bg-color);border:1px solid var(--el-border-color);border-radius:10px;cursor:pointer;transition:background-color 150ms ease-out,border-color 150ms ease-out,transform 150ms ease-out}
.campaign-link strong {display:block;font-size:16px;line-height:1.5}.campaign-link small {display:block;margin-top:4px;font-size:13px;line-height:1.5;color:var(--el-text-color-regular)}.campaign-link > span:last-child {color:var(--el-text-color-secondary)}
.campaign-link > span:last-child {transition:transform 150ms ease-out}.campaign-link:hover {border-color:var(--el-color-primary-light-5);background:var(--el-color-primary-light-9)}.campaign-link:hover > span:last-child {transform:translateX(3px)}.campaign-link:active {transform:scale(.985)}.campaign-link:focus-visible {outline:2px solid var(--el-color-primary);outline-offset:3px}
@media(max-width:640px){.paired-entries {grid-template-columns:1fr}.campaign-link,.platform-group > .campaign-link {width:100%;max-width:274px}}
@media(prefers-reduced-motion:reduce){.campaign-link,.campaign-link > span:last-child {transition:none}.campaign-link:active,.campaign-link:hover > span:last-child {transform:none}}
</style>
