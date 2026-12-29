<template>
  <section class="market-sales" aria-label="达人合作出单数据">
    <h3>达人合作出单数据</h3>
    <div class="period">
      <el-date-picker v-model="range" type="daterange" value-format="YYYY-MM-DD" :clearable="false"
                      :disabled="saving" range-separator="至" @change="load" />
      <el-button size="small" :disabled="saving" @click="load(null)">近 7 天</el-button>
    </div>
    <small>北京日期，最多 31 天，截至昨日。严格归属、已结算未退款，GMV 按预估计佣金额分币种统计。</small>
    <p v-if="loading" role="status">正在加载出单明细…</p>
    <p v-else-if="error" role="alert">{{ error }} <el-button link @click="load(range)">重试</el-button></p>
    <template v-else>
      <details v-for="market in markets" :key="market.code" :open="market.code === firstMarket">
        <summary>
          <b>{{ market.name }} {{ market.code }}</b>
          <span>GMV {{ amount(market) }}</span>
          <span>{{ market.quantity }} 件 · {{ market.stores.size }} 家店</span>
        </summary>
        <p v-if="!market.stores.size">当前范围内暂无可见出单记录</p>
        <div v-for="shop in market.stores.values()" :key="shop.id" class="shop">
          <strong>{{ shop.code }} · GMV {{ amount(shop) }} · {{ shop.quantity }} 件</strong>
          <div class="scroll">
            <table>
              <thead><tr><th>商品名称 / 商品 ID</th><th>GMV</th><th>件数</th><th>视频风格</th></tr></thead>
              <tbody>
                <tr v-for="item in shop.rows" :key="item.product_id + ':' + item.currency">
                  <td>{{ item.name || '未命名商品' }}<br><small>{{ item.product_id }}</small></td>
                  <td>{{ money(item.gmv, item.currency) }}</td><td>{{ item.quantity }}</td>
                  <td>
                    <button v-if="editable && item.product_id" :disabled="saving" @click="edit(item)">
                      {{ item.style || '填写风格' }}
                    </button>
                    <span v-else>{{ item.style || '—' }}</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </details>
    </template>
  </section>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue';
import { ElMessage, ElMessageBox } from 'element-plus';
import { fetchCreatorMarketSales, saveCreatorProductStyle } from '../../api/influencers';

const props = defineProps({ creatorId: { type: Number, required: true }, editable: Boolean });
const range = ref(null);
const loading = ref(false);
const saving = ref(false);
const error = ref('');
const products = ref([]);
let requestId = 0;

// The API returns DECIMAL(20,4) strings. Add exact units and round only for display.
function gmvUnits(value) {
  const parts = /^(-?)(\d+)(?:\.(\d{1,4}))?$/.exec(String(value));
  return parts ? BigInt(parts[1] + parts[2] + (parts[3] || '').padEnd(4, '0')) : null;
}

function accumulate(group, row) {
  group.quantity += row.quantity;
  const previous = group.totals[row.currency];
  const units = gmvUnits(row.gmv);
  group.totals[row.currency] = units === null || previous === null ? null : (previous ?? 0n) + units;
}
const markets = computed(() => {
  const list = [['PH', '菲律宾'], ['MY', '马来西亚'], ['TH', '泰国']].map(([code, name]) => ({
    code, name, quantity: 0, totals: {}, stores: new Map()
  }));
  for (const row of products.value) {
    const market = list.find(entry => entry.code === row.market);
    if (!market) continue;
    const shop = market.stores.get(row.store_id) ?? {
      id: row.store_id, code: row.store, quantity: 0, totals: {}, rows: []
    };
    market.stores.set(shop.id, shop);
    shop.rows.push(row);
    accumulate(shop, row);
    accumulate(market, row);
  }
  return list;
});
const firstMarket = computed(() => markets.value.find(m => m.stores.size)?.code);
function money(value, currency) {
  const units = typeof value === 'bigint' ? value : gmvUnits(value);
  if (units === null) return currency + ' 待补齐';
  const cents = ((units < 0n ? -units : units) + 50n) / 100n;
  const sign = units < 0n && cents !== 0n ? '-' : '';
  return currency + ' ' + sign + (cents / 100n).toLocaleString('zh-CN') + '.' +
    String(cents % 100n).padStart(2, '0');
}
const amount = group => Object.entries(group.totals).map(([currency, value]) => money(value, currency)).join(' / ') || '—';

async function load(dates) {
  const id = ++requestId;
  loading.value = true;
  error.value = '';
  products.value = [];
  range.value = dates;
  try {
    const result = await fetchCreatorMarketSales(props.creatorId, dates ? { start_date: dates[0], end_date: dates[1] } : {});
    if (id !== requestId) return;
    if (!result?.success || !Array.isArray(result.data?.products)) throw new Error();
    products.value = result.data.products;
    range.value = [result.data.start_date, result.data.end_date];
  } catch {
    if (id === requestId) error.value = '出单明细加载失败，请检查日期范围和权限。';
  } finally {
    if (id === requestId) loading.value = false;
  }
}

async function edit(item) {
  if (saving.value || !props.editable) return;
  saving.value = true;
  try {
    const answer = await ElMessageBox.prompt(item.store + ' · ' + item.product_id, '编辑视频风格', {
      inputValue: item.style, inputPattern: /^.{0,120}$/, inputErrorMessage: '最多 120 个字符',
      confirmButtonText: '保存', cancelButtonText: '取消'
    });
    const style = (answer.value || '').trim();
    if (style === item.style) return;
    const { store_id, product_id, version } = item;
    const result = await saveCreatorProductStyle(props.creatorId, { store_id, product_id, version, style });
    if (!result?.success) throw new Error();
    for (const row of products.value) {
      if (row.store_id === store_id && row.product_id === product_id) {
        row.style = result.data.style;
        row.version = result.data.version;
      }
    }
    ElMessage.success('视频风格已保存');
  } catch (e) {
    if (!['cancel', 'close'].includes(e)) ElMessage.error('保存失败，请刷新明细后重试');
  } finally {
    saving.value = false;
  }
}
onMounted(() => load(null));
</script>

<style scoped>
.market-sales { color: #243b48; font-size: 13px; margin: 18px 0; }
.period, summary { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.period { margin-bottom: 6px; }
small, p { color: #596d79; }
details { border: 1px solid #dbe6e3; border-radius: 6px; margin-top: 8px; }
summary { cursor: pointer; background: #f1f8f5; color: #155245; padding: 10px; }
summary::before { content: '▸'; }
details[open] summary::before { content: '▾'; }
summary span:last-child { margin-left: auto; }
.shop, p { padding: 10px; }
.scroll { overflow-x: auto; }
table { width: 100%; min-width: 415px; border-collapse: collapse; margin-top: 6px; }
th, td { text-align: left; padding: 7px 4px; border-bottom: 1px solid #e5ebef; overflow-wrap: anywhere; }
th { background: #f6f8fa; }
td:first-child { width: 38%; }
td:last-child { width: 24%; }
button { color: #076b65; border: none; background: transparent; padding: 0; cursor: pointer; overflow-wrap: anywhere; }
</style>
