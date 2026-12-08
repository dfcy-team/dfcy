<template>
  <div ref="imageElement" class="inventory-business-image">
    <img v-if="imageUrl && !imageFailed" :src="imageUrl" :alt="alt" loading="lazy" @error="imageFailed = true" />
    <span v-else>{{ loading ? '加载中' : imagePath ? '图片暂不可用' : '无图片' }}</span>
  </div>
</template>

<script setup>
import { ref, watch } from 'vue';
import { useLazyApiImage } from '../../composables/useLazyApiImage';

const props = defineProps({ imagePath: { type: String, default: '' }, alt: { type: String, default: '商品图片' } });
const imageElement = ref(null);
const imageFailed = ref(false);
const allowedImagePath = () => /^\/api\/internal\/commerce\/inventory\/country-decisions\/\d+\/skus\/\d+\/image\/$/.test(props.imagePath) ? props.imagePath : '';
const { imageUrl, loading } = useLazyApiImage(imageElement, allowedImagePath);
watch(() => props.imagePath, () => { imageFailed.value = false; });
</script>

<style scoped>
.inventory-business-image{display:inline-flex;width:42px;height:42px;align-items:center;justify-content:center;overflow:hidden;border:1px solid #e5e7eb;border-radius:5px;background:#fff;color:#98a2b3;font-size:11px;line-height:1.2;text-align:center}.inventory-business-image img{display:block;width:100%;height:100%;object-fit:contain}.inventory-business-image span{padding:3px}
</style>
