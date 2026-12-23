<template>
  <el-dialog :model-value="true" :title="importing ? '导入登记' : '订单推广登记 · 批量登记'" width="min(1280px, 96vw)"
    :close-on-click-modal="false" :close-on-press-escape="!busy" :show-close="!busy" @update:model-value="emit('close')">
    <el-form label-position="top" :disabled="busy" @submit.prevent>
      <template v-if="importing">
        <div class="batch-actions">
          <input type="file" accept=".xlsx" aria-label="选择 Excel 工作簿" :disabled="busy" @change="chooseFile">
          <el-button @click="download">下载通用模板</el-button>
        </div>
        <p>每次导入一个国家，逐行读取汇率（1 元人民币兑换当地币）。已匹配订单默认取平台实付。未匹配时请填写店铺编码、登记日期和实付。</p>
        <div v-if="sheets.length" class="batch-inputs">
          <el-form-item label="工作表"><el-select v-model="sheet" @change="readSheet">
            <el-option v-for="name in sheets" :key="name" :label="name" :value="name" />
          </el-select></el-form-item>
          <el-form-item label="国家 / 币种"><el-select v-model="country" placeholder="请选择国家" @change="startPart">
            <el-option label="泰国 · THB" value="TH" /><el-option label="菲律宾 · PHP" value="PH" />
          </el-select></el-form-item>
          <el-form-item label="本次范围"><el-select v-model="part" :disabled="source.length <= 500" @change="startPart">
            <el-option v-for="i in Math.ceil(source.length / 500)" :key="i" :value="i - 1"
              :label="'第 ' + ((i - 1) * 500 + 1) + '–' + Math.min(i * 500, source.length) + ' 单'" />
          </el-select></el-form-item>
        </div>
      </template>
      <div v-else class="batch-inputs">
        <el-form-item label="平台订单号">
          <el-input v-model="numbers" type="textarea" :rows="3" placeholder="粘贴订单号，每行一个，最多 500 单" @input="items = []" />
        </el-form-item>
        <el-form-item label="批次汇率 · 1 元兑换当地币">
          <el-input v-model="rate" inputmode="decimal" placeholder="例如 9.15" @input="changed = true" />
        </el-form-item>
      </div>
      <details v-if="!importing && !items.length">
        <summary>未匹配订单 · 单笔补录</summary>
        <div class="batch-inputs">
          <el-form-item label="店铺编码"><el-input v-model.trim="manual.store_code" /></el-form-item>
          <el-form-item label="登记日期"><el-input v-model="manual.expense_date" type="date" /></el-form-item>
          <el-form-item label="登记实付（当地币）"><el-input v-model.trim="manual.order_amount" /></el-form-item>
        </div>
      </details>
      <p>菲律宾默认单价 7 元，泰国 8 元，空包费 1 元。登记实付可修改，平台原值不变。费用按店铺当地下单日归属。</p>
      <el-alert v-if="error" :title="error" type="error" :closable="false" />
      <div v-if="importing && items.length" class="selection">
        <el-button link @click="selectRows('all')">全选可用行</el-button>
        <el-button link @click="selectRows('valid')">仅选完整行</el-button>
        <el-button link @click="selectRows('none')">取消全选</el-button>
        <span>已选 {{ selected.length }} / {{ items.length }} 单 · 异常 {{ issues }} 行</span>
      </div>
      <el-table v-if="items.length" :data="items" :row-key="importing ? 'line' : 'number'" max-height="410">
        <el-table-column v-if="importing" label="行号" width="90">
          <template #default="{ row }"><el-checkbox v-model="row.checked" :disabled="!!row.blocked" @change="changed = true">{{ row.line }}</el-checkbox></template>
        </el-table-column>
        <el-table-column label="订单号 / 店铺" min-width="190">
          <template #default="{ row }"><strong>{{ row.number }}</strong><br>
            <span v-if="row.store">{{ row.platform }} · {{ row.store }} · {{ row.country }}</span>
            <span v-if="row.unlinked_number && !changed"> · 仅登记支出，待关联</span>
            <span v-if="issue(row)" class="issue">{{ issue(row) }}</span>
          </template>
        </el-table-column>
        <el-table-column v-if="importing" label="店铺编码" width="134">
          <template #default="{ row }">
            <el-input v-model.trim="row.store_code" :placeholder="row.store_hint || '自动匹配'" @input="row.error = ''; changed = true" />
          </template>
        </el-table-column>
        <el-table-column label="登记日期" width="170">
          <template #default="{ row }">
            <el-input v-if="importing && !row.order_id" v-model="row.expense_date" type="date" @input="row.error = ''; changed = true" />
            <span v-else>{{ row.expense_date }}</span>
          </template>
        </el-table-column>
        <el-table-column v-for="field in fields" :key="field.key" :label="field.label" :width="field.width || 106">
          <template #default="{ row }">
            <el-input v-model="row[field.key]" :aria-label="row.number + ' ' + field.label" inputmode="decimal"
              :disabled="!!row.blocked" :placeholder="field.placeholder" @input="row.error = ''; changed = true" />
            <small v-if="field.key === 'order_amount' && row.source_order_amount">原值 {{ row.source_order_amount }}</small>
          </template>
        </el-table-column>
        <el-table-column v-for="field in totals" :key="field.key" :label="field.label" align="right" min-width="105">
          <template #default="{ row }">{{ changed || !row.checked || issue(row) ? '—' : row[field.key] }}</template>
        </el-table-column>
      </el-table>
      <div class="batch-actions">
        <span v-if="items.length">共 {{ selected.length }} 单 <b v-if="!changed && !invalid">· 总支出 ¥ {{ total }}</b> · 确认后立即生效，已匹配订单自动标记</span>
        <el-button :disabled="busy" @click="emit('close')">取消</el-button>
        <el-button type="primary" :loading="busy" :disabled="disabled" @click="submit">
          {{ !items.length || !items.some(r => r.cost_cny) ? '匹配订单' : changed ? '重新核算' : '确认登记' }}
        </el-button>
      </div>
    </el-form>
  </el-dialog>
</template>

<script setup>
import { computed, ref } from 'vue';
import { ElDialog } from 'element-plus';
import { downloadApiFile } from '../api/request';
import { promotionRows } from './promotionImport';

const props = defineProps({ importing: Boolean, initialNumber: String, request: { type: Function, required: true } });
const emit = defineEmits(['close', 'saved']);
const base = '/api/internal/commerce/registrations/promotion/';
const manual = ref({ store_code: '', expense_date: '', order_amount: '' });
const numbers = ref(props.initialNumber || ''), rate = ref(''), items = ref([]);
const busy = ref(false), changed = ref(false), error = ref('');
let workbook = [];
const file = ref(null), sheets = ref([]), sheet = ref(''), country = ref(''), source = ref([]), part = ref(0);
const currency = computed(() => props.importing ? (country.value === 'PH' ? 'PHP' : 'THB') : items.value[0]?.currency);
const fields = computed(() => [
  { key: 'order_amount', label: '登记实付 (' + currency.value + ')', width: 142, placeholder: '取平台实付' },
  ...(props.importing ? [{ key: 'exchange_rate', label: '文件汇率', width: 124 }] : []),
  { key: 'unit_price', label: '单价（元）' }, { key: 'empty_fee', label: '空包费（元）' },
]);
const totals = computed(() => [
  { key: 'fee_amount', label: '发包价（元）' },
  { key: 'cost', label: '支出 (' + currency.value + ')' },
  { key: 'cost_cny', label: '支出（元）' },
]);
const selected = computed(() => items.value.filter(row => row.checked));
const total = computed(() => (selected.value.reduce((n, r) => n + Math.round(Number(r.cost_cny) * 100), 0) / 100).toFixed(2));
const validRate = v => /^\d+(\.\d{1,10})?$/.test(v) && Number(v) > 0;
function issue(row) {
  if (row.blocked || row.error) return row.blocked || row.error;
  if (props.importing && !validRate(row.exchange_rate)) return '请填写有效汇率';
  if (!row.unit_price || !row.empty_fee) return '请填写单价和空包费';
  if (['unit_price', 'empty_fee', 'order_amount'].some(key => row[key] !== '' && !/^\d+(\.\d{1,2})?$/.test(row[key]))) return '金额最多两位小数';
  if (row.order_id && row.order_amount !== '' && Number(row.order_amount) <= 0) return '实付须大于零';
  return '';
}
const issues = computed(() => items.value.filter(issue).length);
const invalid = computed(() => !selected.value.length || selected.value.some(issue));
const disabled = computed(() => props.importing ? !country.value || invalid.value :
  !numbers.value.trim() || !validRate(rate.value.trim()) || (items.value.length > 0 && invalid.value));

async function download() {
  try {
    const result = await downloadApiFile(base + 'template/', '订单推广登记通用模板.xlsx');
    if (result?.success === false) throw new Error(result.message);
  } catch (e) { error.value = e.message || '模板下载失败'; }
}
async function chooseFile(event) {
  file.value = event.target.files[0];
  workbook = []; sheets.value = []; items.value = []; source.value = []; error.value = '';
  const current = file.value;
  if (!current) return;
  if (!/\.xlsx$/i.test(current.name) || current.size > 5 * 1024 * 1024) {
    error.value = '请选择不超过 5 MB 的 .xlsx 文件。'; return;
  }
  country.value = current.name.includes('泰国') ? 'TH' : current.name.includes('菲律宾') ? 'PH' : '';
  busy.value = true;
  try {
    const { default: read } = await import('read-promotion-xlsx/browser');
    workbook = await read(current);
    sheets.value = workbook.map(entry => entry.sheet);
    sheet.value = sheets.value.find(name => name.trim() === '汇总') || sheets.value[0];
    readSheet();
  } catch { error.value = '无法读取文件，请使用未加密的 Excel 工作簿。'; }
  finally { busy.value = false; }
}
function readSheet() {
  source.value = []; items.value = []; part.value = 0;
  try {
    source.value = promotionRows(workbook.find(entry => entry.sheet === sheet.value).data);
    startPart();
  } catch (e) { error.value = e.message || '工作表读取失败'; }
}
function startPart() {
  if (!source.value.length) return;
  error.value = ''; changed.value = true;
  items.value = country.value ? source.value.slice(part.value * 500, part.value * 500 + 500).map(row => ({
    ...row, checked: !row.blocked, unit_price: row.unit_price || (country.value === 'TH' ? '8' : '7'),
    empty_fee: row.empty_fee || '1',
  })) : [];
}
function selectRows(mode) {
  for (const row of items.value) row.checked = !row.blocked && (mode === 'all' || (mode === 'valid' && !issue(row)));
  changed.value = true;
}
async function submit() {
  if (busy.value || disabled.value) return;
  const preview = !items.value.length || changed.value;
  const orders = items.value.length ? selected.value.map(row => {
    const { number, order_id, source_order_amount, currency, expense_date } = row;
    const entry = { number, order_id, source_order_amount, currency, expense_date, store_code: row.store_code, store_hint: row.store_hint };
    for (const { key } of fields.value) if (row[key] !== '') entry[key] = row[key];
    if (props.importing) entry.line = row.line;
    return entry;
  }) : numbers.value.trim().split(/[\s,，]+/).filter(Boolean).map(number => ({ number }));
  if (!items.value.length && !props.importing && Object.values(manual.value).some(Boolean)) {
    if (orders.length !== 1) { error.value = '多笔未匹配订单请使用导入登记。'; return; }
    Object.assign(orders[0], Object.fromEntries(Object.entries(manual.value).filter(([, v]) => v)));
  }
  busy.value = true;
  error.value = '';
  try {
    const url = props.importing ? base + (preview ? 'import-preview/' : 'import-confirm/') : base;
    const data = props.importing ? { orders, country: country.value, file_name: file.value.name }
      : { preview, orders, exchange_rate: rate.value.trim() };
    const result = await props.request({ method: 'post', url, data });
    if (preview) {
      if (props.importing) {
        const byLine = new Map(result.items.map(row => [row.line, row]));
        for (const row of selected.value) {
          const match = byLine.get(row.line);
          if (!match) throw new Error('匹配结果不完整，请重新核对。');
          if (match.error) { row.error = match.error; row.checked = false; }
          else Object.assign(row, match, { error: '' });
        }
        if (result.items.some(r => r.error)) error.value = '异常行已取消勾选，请核对后确认其余订单。';
      } else items.value = result.items.map(row => ({ ...row, checked: true }));
      changed.value = false;
    } else emit('saved', result.items.length);
  } catch (e) {
    error.value = Object.values(e.fields || {}).flat().join('；') || e.message || '请求失败，请核对登记记录后重试。';
  } finally { busy.value = false; }
}
defineExpose({ busy });
</script>

<style scoped>
.batch-inputs { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 16px; }
.batch-actions, .selection { display: flex; flex-wrap: wrap; justify-content: flex-end; align-items: center; gap: 12px; margin: 16px 0; }
.batch-actions span, .batch-actions input { margin-right: auto; }
.selection { justify-content: flex-start; }
.issue, small { display: block; font-size: 12px; }
.issue { color: var(--el-color-danger); }
p, small { color: var(--el-text-color-secondary); }
</style>
