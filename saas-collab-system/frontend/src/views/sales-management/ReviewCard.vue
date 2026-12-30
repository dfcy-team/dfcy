<script setup>
import { stamp, stages } from './reviewWorkspace'
defineProps({row:Object})
</script>
<template>
    <article v-if="row.card">
      <b>站内 / 飞书卡片预览 · 不投递</b>
      <h3>{{row.card.title}} · 未投递</h3>
      <p>飞书可接收 {{row.card.receivable}} 人 · {{row.card.blocked || '仅预览'}} · 生成于 {{stamp(row.card.generated)}}</p>
      <p>群通知及原卡片更新未启用，仅生成当前预览。<template v-if="row.manage_feishu">前往<a href="/integrations/feishu?tab=notification" target="_blank" rel="noopener">飞书协同</a>的通知规则核对销售评论。</template><template v-else>请联系飞书管理员核对销售评论规则。</template></p>
      <p v-if="!row.card.feishu">飞书系统入口待配置，仅显示站内预览。</p>
      <p v-if="!row.card.receivable && !row.card.blocked">请检查负责人绑定，或联系管理员核对飞书协同中的销售评论通知规则。</p>
      <p>生成时 {{row.card.countdown}} · 北京时间 · 评价于 {{stamp(row.card.posted)}}</p>
      <p>{{row.card.platform}} · {{row.card.product}} · {{row.card.sku}} · {{row.card.stars}} 星</p>
      <blockquote>{{row.card.text}} {{row.card.chinese}}</blockquote>
      <p>{{row.card.owner_name}} · {{stages[row.card.state]}} · 截止 {{stamp(row.card.due)}}</p>
      <p v-for="r in row.card.routes" :key="r.channel+(r.id || r.name)">{{r.channel}} · {{r.role}} · {{r.name}} · {{r.reason}}</p>
      <a v-for="(url,label) in row.card.links" :key="url" :href="url">{{label}}</a>
    </article>
</template>
<style scoped>
article{padding:14px 18px;margin:16px 0;border:1px solid #dbe5ef;border-radius:10px}
article h3{font-size:16px}
article blockquote{margin:10px 0;background:#f4f7fa;white-space:pre-wrap;overflow-wrap:anywhere;padding:12px}
article a{margin-right:14px;color:#1469ce}
</style>
