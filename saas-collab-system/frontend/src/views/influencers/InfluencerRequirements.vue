<template>
  <main class="requirement-desk">
    <header class="desk-banner">
      <div>
        <small>达人管理 / 需求工作台</small>
        <h1>达人模块需求反馈</h1>
        <p>集中查看历史需求、任务安排和处理进度。</p>
      </div>
      <a v-if="allowed" href="#new-requirement" @click.prevent="focusNewRequirement">提交新需求</a>
    </header>
    <p v-if="error" class="desk-message" role="alert">{{ error }}</p>
    <p v-if="notice" class="desk-message" role="status">{{ notice }}</p>
    <div v-if="allowed" class="desk-workspace">
    <section class="requirement-list" :aria-busy="loading" aria-labelledby="requirement-list-heading">
      <div class="list-heading">
        <div>
          <h2 id="requirement-list-heading">全部需求</h2>
          <p>同租户历史记录 · 最新提交优先</p>
        </div>
        <span class="total-badge">共 {{ count }} 条</span>
        <router-link v-if="requirementId" to="/influencers/requirements">返回全部需求</router-link>
      </div>
      <p v-if="!rows.length" class="empty-list">{{ loading ? '正在加载需求…' : '暂无需求。' }}</p>
      <article v-for="row in rows" :key="row.id">
        <div class="card-reference">
          <span>需求 #{{ row.id }}</span>
          <time :datetime="row.created_at">{{ time(row.created_at) }}</time>
        </div>
        <div class="requirement-heading">
          <h3>{{ row.title }}</h3>
          <span v-if="taskDispatchAvailable" class="priority-badge" :data-priority="row.priority">优先级：{{ priorityLabels[row.priority] || '普通' }}</span>
          <span v-if="row.tracking" class="progress-badge" :data-status="row.tracking.status">{{ trackingStatus(row.tracking) }}</span>
          <span v-else-if="taskDispatchAvailable" class="progress-badge" :data-status="row.status">{{ progressLabels[row.status] || '待接收' }}</span>
          <span v-if="row.rating" class="rating-badge" :data-rating="row.rating">评分：{{ ratingLabels[row.rating] }}</span>
        </div>
        <dl class="requirement-meta">
          <div><dt>发布人</dt><dd>{{ row.author__full_name || row.author__username || '未知' }}</dd></div>
          <div v-if="taskDispatchAvailable"><dt>任务派发人</dt><dd>{{ row.dispatcher__full_name || row.dispatcher__username || '未指定' }}</dd></div>
          <div v-if="row.tracking?.assignee_name"><dt>事件主处理人</dt><dd>{{ row.tracking.assignee_name }}</dd></div>
          <div v-else-if="assigneeAvailable"><dt>指定完成人</dt><dd>{{ row.assignee__full_name || row.assignee__username || '未指定' }}</dd></div>
          <div v-if="taskDispatchAvailable && !row.tracking"><dt>接收人</dt><dd>{{ row.accepted_by__full_name || row.accepted_by__username || '未接收' }}</dd></div>
          <div v-if="row.accepted_at && !row.tracking"><dt>接收时间</dt><dd>{{ time(row.accepted_at) }}</dd></div>
          <div v-if="row.estimated_minutes_saved != null"><dt>预计每次节省</dt><dd>{{ row.estimated_minutes_saved }} 分钟</dd></div>
        </dl>
        <div class="card-details">
          <div><h4>任务需求</h4><p>{{ row.description }}</p></div>
          <div v-if="row.problem_solved"><h4>为什么做这个任务</h4><p>{{ row.problem_solved }}</p></div>
        </div>
        <div v-if="row.can_edit || canReview || row.image_ids?.length || row.tracking?.id || row.can_start_tracking" class="progress-actions">
          <button v-if="row.tracking?.id" type="button" @click="openLinkedTracking(row)">查看事件跟踪</button>
          <button v-else-if="row.can_start_tracking" type="button"
            :disabled="loading || saving || updatingId !== null || editingId !== null || contentEditingId !== null"
            @click="startTracking(row)">发起事件跟踪</button>
          <button v-if="row.can_edit && contentEditingId !== row.id" type="button"
            :disabled="loading || saving || updatingId !== null || editingId !== null || contentEditingId !== null"
            @click="editContent(row)">修改</button>
          <template v-if="canReview">
            <button v-for="status in row.available_statuses" :key="status" type="button"
              :disabled="loading || saving || updatingId !== null || contentEditingId !== null || editingId !== null"
              @click="updateProgress(row, status)">
              {{ row.status === 'completed' && status === 'in_progress' ? '重新打开' : actionLabels[status] }}
            </button>
            <button v-if="editingId !== row.id" class="evaluation-toggle" type="button"
              :disabled="saving || updatingId !== null || contentEditingId !== null"
              @click="editEvaluation(row)">编辑任务安排和评估</button>
          </template>
          <button v-if="row.image_ids?.length && visibleImages(row).length < row.image_ids.length" type="button"
            :disabled="imageStates[row.id]?.loading" @click="showImages(row)">
            {{ imageStates[row.id]?.loading ? '加载图片中…' : imageStates[row.id]?.failed ? '重试未加载图片' : `查看图片（${row.image_ids.length}）` }}
          </button>
        </div>
        <form v-if="row.can_edit && contentEditingId === row.id" class="evaluation-form" aria-label="修改需求" @submit.prevent="saveContent(row)">
          <label>需求标题<input v-model="contentDraft.title" maxlength="120" required /></label>
          <label>任务需求<textarea v-model="contentDraft.description" maxlength="3000" rows="4" required /></label>
          <fieldset v-if="imageEditAvailable" class="attachment-panel edit-images">
            <legend>需求图片（{{ draftImages.length }}/3）</legend>
            <ol v-if="draftImages.length">
              <li v-for="(image, index) in draftImages" :key="image.key">
                <img v-if="image.url || displayedImages[row.id]?.[image.id]" :src="image.url || displayedImages[row.id]?.[image.id]"
                  :alt="`第 ${index + 1} 张需求图片`" />
                <span v-else>图片 {{ index + 1 }}</span>
                <button type="button" :disabled="index === 0 || draftBusy" @click="moveDraftImage(index, -1)">前移</button>
                <button type="button" :disabled="index === draftImages.length - 1 || draftBusy" @click="moveDraftImage(index, 1)">后移</button>
                <button type="button" :disabled="draftBusy" @click="removeDraftImage(index)">移除</button>
              </li>
            </ol>
            <label>添加图片<input type="file" accept="image/jpeg,image/png,image/webp" multiple
              :disabled="draftBusy || draftImages.length >= 3" @change="selectDraftImages" /></label>
            <small v-if="draftPreparing" role="status">正在处理图片…</small>
            <small v-if="draftImageError" role="alert">{{ draftImageError }}</small>
            <button v-if="imageStates[row.id]?.failed" type="button" :disabled="imageStates[row.id]?.loading"
              @click="showImages(row)">重试图片预览</button>
          </fieldset>
          <fieldset v-if="documentUploadAvailable" class="attachment-panel edit-images">
            <legend>需求文档（{{ (row.documents?.length || 0) + draftDocuments.length }}/3）</legend>
            <label>添加文档<input type="file" :accept="documentAccept" multiple
              :disabled="draftBusy || (row.documents?.length || 0) + draftDocuments.length >= 3"
              @change="selectDocuments($event, row)" /></label>
            <small>PDF、DOCX、XLSX、PPTX；单次合计不超过 3 MB。</small>
            <small v-if="draftDocumentError" role="alert">{{ draftDocumentError }}</small>
            <ol v-if="draftDocuments.length">
              <li v-for="(file, index) in draftDocuments" :key="index" class="document-item">
                <strong>{{ file.name }}</strong><button type="button" :disabled="draftBusy" @click="removeDocument(index, true)">移除</button>
              </li>
            </ol>
          </fieldset>
          <small v-if="contentError" role="alert">{{ contentError }}</small>
          <div class="progress-actions">
            <button type="submit" :disabled="loading || saving || draftBusy || contentOutdated">保存修改</button>
            <button type="button" :disabled="updatingId !== null" @click="closeEditContent">取消</button>
          </div>
        </form>
        <form v-if="canReview && editingId === row.id" class="evaluation-form" aria-label="编辑任务安排和评估" @submit.prevent="saveEvaluation(row)">
          <RequirementAssigneePicker v-if="assigneeAvailable && !row.tracking && row.status === 'pending'"
            v-model="evaluationAssignee" :url="url" :disabled="updatingId !== null" />
          <label>评分
            <select v-model="evaluation.rating" name="rating">
              <option value="">未评分</option>
              <option v-for="(label, key) in ratingLabels" :key="key" :value="key">{{ label }}</option>
            </select>
          </label>
          <div class="dispatcher-search">
            <label>搜索派发人
              <input v-model.trim="dispatcherQuery" maxlength="80" placeholder="姓名或账号" @keydown.enter.prevent="searchDispatchers" />
            </label>
            <button type="button" :disabled="!dispatcherQuery || dispatcherSearching" @click="searchDispatchers">搜索</button>
          </div>
          <small v-if="dispatcherMessage" role="status">{{ dispatcherMessage }}</small>
          <label>任务派发人
            <select v-model="evaluation.dispatcher_id" name="dispatcher">
              <option :value="null">未指定</option>
              <option v-for="person in dispatcherOptions" :key="person.id" :value="person.id">
                {{ person.full_name ? `${person.full_name}（${person.username}）` : person.username }}
              </option>
            </select>
          </label>
          <label>任务优先级
            <select v-model="evaluation.priority" name="priority">
              <option v-for="(label, key) in priorityLabels" :key="key" :value="key">{{ label }}</option>
            </select>
          </label>
          <label>为什么做这个任务<textarea v-model="evaluation.problem_solved" name="problem_solved" maxlength="1000" rows="2" /></label>
          <label class="minutes-field">预计每次节省时间（分钟）
            <input v-model="evaluation.estimated_minutes_saved" type="number" min="0" max="10080" step="1" />
          </label>
          <div class="progress-actions">
            <button type="submit" :disabled="loading || saving || updatingId !== null">保存任务安排和评估</button>
            <button type="button" :disabled="updatingId !== null" @click="editingId = null">取消</button>
          </div>
        </form>
        <small v-if="imageStates[row.id]?.failed && !imageStates[row.id]?.loading" role="status">部分图片未加载，可单独重试。</small>
        <div class="images">
          <button v-for="image in visibleImages(row)" :key="image.id" type="button" class="thumbnail-button"
            aria-label="查看原图" @click="openOriginal(row, image)">
            <img :src="image.src" alt="需求反馈图片预览" />
          </button>
        </div>
        <ul v-if="row.documents?.length" class="document-list" aria-label="需求文档">
          <li v-for="doc in row.documents" :key="doc.id" class="document-item">
            <strong>{{ doc.filename }}</strong><small>{{ Math.ceil(doc.size_bytes / 1024) }} KB</small>
            <button type="button" :disabled="downloadingDocument === doc.id" @click="downloadDocument(row, doc)">
              {{ downloadingDocument === doc.id ? '下载中…' : '下载文档' }}
            </button>
          </li>
        </ul>
      </article>
      <nav v-if="count > 20" aria-label="需求分页">
        <button :disabled="loading || updatingId !== null || contentEditingId !== null || page <= 1" @click="load(page - 1)">上一页</button>
        <span>第 {{ page }} 页 · 共 {{ count }} 条</span>
        <button :disabled="loading || updatingId !== null || contentEditingId !== null || page * 20 >= count" @click="load(page + 1)">下一页</button>
      </nav>
    </section>
    <form id="new-requirement" class="submission-panel" @submit="submit" @paste="pasteImages">
      <div>
        <h2>提交需求</h2>
        <p class="form-intro">需求正文和提交人对本租户有反馈权限的同事可见。请勿填写密码、令牌或客户隐私。</p>
      </div>
      <label>需求标题<input ref="titleInput" :value="title" @input="title = $event.target.value" required maxlength="120" placeholder="例如：送样列表希望支持按仓库筛选" /></label>
      <label>任务需求<textarea :value="description" @input="description = $event.target.value" required maxlength="3000" rows="4" /></label>
      <RequirementAssigneePicker v-if="assigneeAvailable" :key="assigneePickerKey"
        v-model="newAssignee" :url="url" :disabled="saving" />
      <label v-if="taskDispatchAvailable">为什么做这个任务（选填）<textarea v-model="problemSolved" maxlength="1000" rows="2" placeholder="例如：避免逐条查找并修改送样记录" /></label>
      <div v-if="taskDispatchAvailable" class="form-options">
        <label>任务优先级
          <select v-model="priority">
            <option v-for="(label, key) in priorityLabels" :key="key" :value="key">{{ label }}</option>
          </select>
        </label>
        <label>每次节省分钟数（选填）<input v-model="minutesSaved" type="number" min="0" max="10080" step="1" /></label>
      </div>
      <div class="attachment-panel">
        <label>补充图片<input type="file" accept="image/jpeg,image/png,image/webp" multiple :disabled="saving || preparingImages" @change="selectImages" /></label>
        <div class="paste-images" tabindex="0" role="group" aria-label="粘贴图片">点此粘贴截图（Ctrl+V 或 ⌘+V）</div>
        <small>最多 3 张，原图单张最多 10 MB。超过 2 MB 会自动压缩。仅提交人和审核人员可查看。</small>
        <p v-if="preparingImages" role="status">正在压缩图片，请稍等…</p>
        <p v-if="attachmentError" role="alert">{{ attachmentError }}</p>
        <button v-if="attachmentError" type="button" class="attachment-dismiss" @click="attachmentError = ''">不添加这批图片</button>
        <div v-if="selectedImages.length" class="images">
          <figure v-for="(image, index) in selectedImages" :key="image.url">
            <a :href="image.url" target="_blank" rel="noopener"><img :src="image.url" alt="待提交图片预览" /></a>
            <button type="button" :disabled="saving" @click="removeImage(index)">移除</button>
          </figure>
        </div>
      </div>
      <div v-if="documentUploadAvailable" class="attachment-panel edit-images">
        <label>补充文档<input type="file" :accept="documentAccept" multiple
          :disabled="saving || selectedDocuments.length >= 3" @change="selectDocuments($event)" /></label>
        <small>最多 3 份 PDF、DOCX、XLSX、PPTX，单次合计不超过 3 MB。仅提交人和审核人员可下载。</small>
        <small v-if="documentError" role="alert">{{ documentError }}</small>
        <ol v-if="selectedDocuments.length">
          <li v-for="(file, index) in selectedDocuments" :key="index" class="document-item">
            <strong>{{ file.name }}</strong><button type="button" :disabled="saving" @click="removeDocument(index, false)">移除</button>
          </li>
        </ol>
      </div>
      <div class="progress-actions">
        <button type="submit" :disabled="submitDisabled">{{ saving ? '提交中…' : '提交需求' }}</button>
        <button v-if="trackingReady && !requirementId" type="submit" value="track" :disabled="submitDisabled">提交并圈选发起跟踪</button>
      </div>
    </form>
    </div>
    <dialog ref="originalDialog" class="original-dialog" aria-labelledby="original-title" @close="closeOriginal">
      <div class="original-heading">
        <h2 id="original-title">需求图片</h2>
        <button type="button" @click="originalDialog.close()">关闭</button>
      </div>
      <img v-if="originalImage" :src="originalImage.src || originalImage.preview" alt="需求反馈图片" />
      <p v-if="originalImage?.loading" role="status">正在加载原图…</p>
      <p v-if="originalImage?.failed" role="alert">原图加载失败。<button type="button" @click="loadOriginal">重试</button></p>
    </dialog>
    <TrackingFloat v-if="trackingReady" requirements-only />
  </main>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';
import { requestApi, fetchApiFile } from '../../api/request';
import RequirementAssigneePicker from './RequirementAssigneePicker.vue';
import TrackingFloat from '../../components/issueTracking/TrackingFloat.vue';
import { compressRequirementImage, IMAGE_INPUT_LIMIT, IMAGE_TYPES, IMAGE_UPLOAD_LIMIT } from './requirementImageCompression';

const url = '/api/internal/influencers/requirements/';
const props = defineProps({ requirementId: { type: String, default: '' } });
let listRequest = 0;
const titleInput = ref(null);
const title = ref('');
const description = ref('');
const problemSolved = ref('');
const priority = ref('normal');
const minutesSaved = ref('');
const allowed = ref(false);
const canReview = ref(false);
const taskDispatchAvailable = ref(false);
const assigneeAvailable = ref(false);
const trackingReady = ref(false);
const newAssignee = ref(null);
const assigneePickerKey = ref(0);
const evaluationAssignee = ref(null);
const imageEditAvailable = ref(false);
const documentUploadAvailable = ref(false);
const rows = ref([]);
const page = ref(1);
const count = ref(0);
const error = ref('');
const notice = ref('');
const loading = ref(false);
const saving = ref(false);
const updatingId = ref(null);
const contentEditingId = ref(null);
const contentDraft = ref({});
const contentError = ref('');
const contentOutdated = ref(false);
const draftImages = ref([]);
const draftPreparing = ref(false);
const draftImageError = ref('');
const documentAccept = '.pdf,.docx,.xlsx,.pptx';
const documentMaxUpload = 3 * 1024 * 1024;
const selectedDocuments = ref([]);
const draftDocuments = ref([]);
const documentError = ref('');
const draftDocumentError = ref('');
const downloadingDocument = ref(null);
const draftBusy = computed(() => draftPreparing.value || updatingId.value !== null);
let draftGeneration = 0;
let draftKey = 0;
const editingId = ref(null);
const evaluation = ref({});
const dispatcherQuery = ref('');
const dispatcherOptions = ref([]);
const dispatcherSearching = ref(false);
const dispatcherMessage = ref('');
let dispatcherSearch = null;
const priorityLabels = { urgent: '紧急', high: '高', normal: '普通' };
const ratingLabels = { high: '高', medium: '中', low: '低' };
const progressLabels = { pending: '待接收', accepted: '已接收', in_progress: '处理中', completed: '已完成' };
const trackingLabels = { pending: '待办理', processing: '办理中', confirming: '待确认' };
function trackingStatus(tracking) {
  if (tracking.status === 'closed') return tracking.close_reason === 'completed' ? '已完成' : '已关闭';
  return trackingLabels[tracking.status] || '已关联事件跟踪';
}
function startTracking(row) {
  window.dispatchEvent(new CustomEvent('start-requirement-tracking', {
    detail: { id: row.id, title: row.title, assigneeId: row.tracking_default_assignee_id ?? null },
  }));
}
function openLinkedTracking(row) {
  window.dispatchEvent(new CustomEvent('open-event-tracking', { detail: { issueId: row.tracking.id } }));
}
const actionLabels = { accepted: '我来接收', in_progress: '开始处理', completed: '标记完成' };
const preparingImages = ref(false);
const attachmentError = ref('');
const selectedImages = ref([]);
const displayedImages = ref({});
const imageStates = ref({});
const imageRequests = new Map();
const originalDialog = ref(null);
const originalImage = ref(null);
let originalRequest = null;
let disposed = false;
function focusNewRequirement() {
  titleInput.value?.focus();
}
const allocatedUrls = new Set();
const objectUrl = file => {
  const value = URL.createObjectURL(file);
  allocatedUrls.add(value);
  return value;
};

function selectDocuments(event, row = null) {
  const files = [...event.target.files];
  event.target.value = '';
  if (!files.length || saving.value || updatingId.value !== null || (row && contentEditingId.value !== row.id)) return;
  const selection = row ? draftDocuments : selectedDocuments;
  const fieldError = row ? draftDocumentError : documentError;
  if (selection.value.length + files.length + (row?.documents?.length || 0) > 3 ||
      [...selection.value, ...files].reduce((size, file) => size + file.size, 0) > documentMaxUpload ||
      files.some(file => !file.size || file.name.length > 180 || !/\.(pdf|docx|xlsx|pptx)$/i.test(file.name))) {
    fieldError.value = '请选择有效的 PDF、DOCX、XLSX 或 PPTX，每条最多 3 份，单次合计不超过 3 MB。';
    return;
  }
  fieldError.value = '';
  selection.value.push(...files);
}

function removeDocument(index, draft) {
  (draft ? draftDocuments : selectedDocuments).value.splice(index, 1);
  (draft ? draftDocumentError : documentError).value = '';
}

async function downloadDocument(row, doc) {
  if (downloadingDocument.value === doc.id) return;
  error.value = '';
  downloadingDocument.value = doc.id;
  try {
    const result = await fetchApiFile(`${url}${row.id}/documents/${doc.id}/`, { timeout: 15000 });
    if (!result.success) throw new Error('document unavailable');
    if (disposed) return;
    const href = objectUrl(result.blob);
    const link = document.createElement('a');
    link.href = href;
    link.download = doc.filename;
    link.click();
    setTimeout(() => {
      if (allocatedUrls.delete(href)) URL.revokeObjectURL(href);
    }, 1000);
  } catch {
    if (!disposed) error.value = '文档暂时无法下载，请确认权限后重试。';
  } finally {
    if (downloadingDocument.value === doc.id) downloadingDocument.value = null;
  }
}
function removeImage(index) {
  const [image] = selectedImages.value.splice(index, 1);
  URL.revokeObjectURL(image.url);
  allocatedUrls.delete(image.url);
}
function selectImages(event) {
  const files = [...event.target.files];
  event.target.value = '';
  addImages(files);
}
function pasteImages(event) {
  const clipboard = event.clipboardData;
  if (!clipboard) return;
  const files = Array.from(clipboard.files || []).filter(file => file.type.startsWith('image/'));
  if (!files.length) {
    for (const item of Array.from(clipboard.items || [])) {
      if (item.kind !== 'file' || !item.type.startsWith('image/')) continue;
      const file = item.getAsFile();
      if (file) files.push(file);
    }
  }
  if (!files.length) return;
  event.preventDefault();
  addImages(files);
}
async function prepareImages(files) {
  const prepared = [];
  for (const file of files) {
    const upload = file.size > IMAGE_UPLOAD_LIMIT ? await compressRequirementImage(file) : file;
    if (upload.size > IMAGE_UPLOAD_LIMIT) throw new Error('Image compression failed');
    prepared.push(upload);
  }
  return prepared;
}

function validImages(files, existingCount) {
  return existingCount + files.length <= 3 && files.every(file =>
    file.size && file.size <= IMAGE_INPUT_LIMIT && IMAGE_TYPES.includes(file.type));
}

async function addImages(files) {
  if (saving.value || preparingImages.value || !files.length) return;
  if (!validImages(files, selectedImages.value.length)) {
    attachmentError.value = '最多添加 3 张 JPG、PNG 或 WebP 图片，原图必须非空且单张不超过 10 MB。';
    return;
  }
  attachmentError.value = '';
  preparingImages.value = files.some(file => file.size > IMAGE_UPLOAD_LIMIT);
  try {
    const prepared = preparingImages.value ? await prepareImages(files) : files;
    if (!disposed) selectedImages.value.push(...prepared.map(file => ({ file, url: objectUrl(file) })));
  } catch {
    attachmentError.value = '图片无法压缩到 2 MB 以内，请重新截图、缩小图片或取消本批图片后再提交。';
  } finally {
    preparingImages.value = false;
  }
}
function visibleImages(row) {
  const urls = displayedImages.value[row.id];
  return (row.image_ids || []).filter(id => urls?.[id]).map(id => ({ id, src: urls[id] }));
}

async function showImages(row) {
  if (disposed || imageRequests.has(row.id)) return;
  displayedImages.value[row.id] ??= {};
  const images = displayedImages.value[row.id];
  const missing = row.image_ids.filter(id => !images[id]);
  if (!missing.length) return;
  const controller = new AbortController();
  imageRequests.set(row.id, controller);
  imageStates.value[row.id] = { loading: true, failed: false };
  try {
    const loaded = await Promise.allSettled(missing.map(async id => {
      const response = await fetchApiFile(`${url}${row.id}/images/${id}/?variant=preview`, { timeout: 12000, signal: controller.signal });
      if (!response.success) throw new Error('image unavailable');
      if (!disposed && !controller.signal.aborted) images[id] = objectUrl(response.blob);
    }));
    if (!disposed && !controller.signal.aborted) {
      imageStates.value[row.id] = { loading: false, failed: loaded.some(result => result.status === 'rejected') };
    }
  } finally {
    if (imageRequests.get(row.id) === controller) imageRequests.delete(row.id);
  }
}

function openOriginal(row, image) {
  originalImage.value = { rowId: row.id, imageId: image.id, preview: image.src, src: '', loading: false, failed: false };
  originalDialog.value.showModal();
  loadOriginal();
}

async function loadOriginal() {
  if (!originalImage.value || originalRequest) return;
  const image = originalImage.value;
  const controller = new AbortController();
  originalRequest = controller;
  image.loading = true;
  image.failed = false;
  try {
    const response = await fetchApiFile(`${url}${image.rowId}/images/${image.imageId}/`, {
      timeout: 15000, signal: controller.signal,
    });
    if (!response.success) throw new Error('full image unavailable');
    if (originalRequest === controller && !disposed) image.src = objectUrl(response.blob);
  } catch {
    if (originalRequest === controller) image.failed = true;
  } finally {
    if (originalRequest === controller) {
      originalRequest = null;
      image.loading = false;
    }
  }
}

function closeOriginal() {
  originalRequest?.abort();
  originalRequest = null;
  const src = originalImage.value?.src;
  if (src && allocatedUrls.delete(src)) URL.revokeObjectURL(src);
  originalImage.value = null;
}

onUnmounted(() => {
  disposed = true;
  closeOriginal();
  for (const request of imageRequests.values()) request.abort();
  for (const value of allocatedUrls) URL.revokeObjectURL(value);
  allocatedUrls.clear();
});
const formatter = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', dateStyle: 'medium', timeStyle: 'short' });
const time = value => formatter.format(new Date(value));

async function load(next = 1) {
  const ticket = ++listRequest;
  loading.value = true;
  error.value = '';
  try {
    const params = { page: next };
    if (/^[1-9]\d{0,18}$/.test(props.requirementId)) params.requirement_id = props.requirementId;
    const result = await requestApi({ method: 'get', url, params });
    if (disposed || ticket !== listRequest) return;
    if (!result.success) {
      allowed.value = false;
      error.value = result.http_status === 403 ? '当前账号没有需求反馈权限。' : '需求加载失败，请刷新重试。';
      return;
    }
    allowed.value = true;
    taskDispatchAvailable.value = result.data.task_dispatch_available === true;
    assigneeAvailable.value = result.data.assignee_available === true;
    trackingReady.value = result.data.tracking_ready === true;
    imageEditAvailable.value = result.data.image_edit_available === true;
    documentUploadAvailable.value = result.data.document_upload_available === true;
    canReview.value = taskDispatchAvailable.value && result.data.can_review;
    rows.value = result.data.results;
    page.value = result.data.page;
    count.value = result.data.count;
  } catch {
    if (!disposed && ticket === listRequest) error.value = '需求加载失败，请刷新重试。';
  } finally {
    if (!disposed && ticket === listRequest) loading.value = false;
  }
}

const submitDisabled = computed(() => saving.value || updatingId.value !== null || preparingImages.value
  || Boolean(attachmentError.value) || !title.value.trim() || !description.value.trim());
async function submit(event) {
  event.preventDefault();
  if (submitDisabled.value) return;
  const trackAfterSave = trackingReady.value && event.submitter?.value === 'track';
  saving.value = true;
  error.value = '';
  notice.value = '';
  try {
    const data = new FormData();
    data.append('title', title.value);
    data.append('description', description.value);
    if (assigneeAvailable.value && newAssignee.value) data.append('assignee_id', String(newAssignee.value.id));
    if (taskDispatchAvailable.value) {
      data.append('priority', priority.value);
      if (problemSolved.value.trim()) data.append('problem_solved', problemSolved.value.trim());
      if (minutesSaved.value !== '') data.append('estimated_minutes_saved', String(minutesSaved.value));
    }
    for (const image of selectedImages.value) data.append('images', image.file);
    if (documentUploadAvailable.value) {
      for (const document of selectedDocuments.value) data.append('documents', document);
    }
    const result = await requestApi({ method: 'post', url, data });
    if (!result.success) {
      error.value = '未能确认提交结果，请先刷新需求列表核对，再决定是否重试。';
      return;
    }
    title.value = '';
    description.value = '';
    newAssignee.value = null;
    assigneePickerKey.value++;
    problemSolved.value = '';
    priority.value = 'normal';
    minutesSaved.value = '';
    while (selectedImages.value.length) removeImage(0);
    selectedDocuments.value = [];
    documentError.value = '';
    notice.value = '需求已提交。';
    await load();
    if (trackAfterSave) {
      const row = rows.value.find(item => item.id === result.data?.id);
      if (row?.can_start_tracking) startTracking(row);
      else notice.value = '需求已提交，可在需求卡片上发起事件跟踪。';
    }
  } catch {
    error.value = '未能确认提交结果，请先刷新需求列表核对，再决定是否重试。';
  } finally {
    saving.value = false;
  }
}

async function updateProgress(row, status) {
  if (contentEditingId.value !== null || !row.available_statuses?.includes(status)) return;
  await updateRequirement(row, { status }, '需求进度已更新。');
}

function editContent(row) {
  if (!row.can_edit || !row.content_revision) return;
  closeEditContent();
  contentDraft.value = { title: row.title, description: row.description, content_revision: row.content_revision };
  contentError.value = '';
  contentOutdated.value = false;
  contentEditingId.value = row.id;
  draftImages.value = (row.image_ids || []).map(id => ({ id, key: `saved:${id}` }));
  if (imageEditAvailable.value && draftImages.value.length) showImages(row);
}

function closeEditContent() {
  draftGeneration += 1;
  for (const image of draftImages.value) releaseDraftPreview(image);
  draftImages.value = [];
  draftDocuments.value = [];
  draftDocumentError.value = '';
  draftPreparing.value = false;
  draftImageError.value = '';
  contentEditingId.value = null;
}

function releaseDraftPreview(image) {
  if (!image.url) return;
  URL.revokeObjectURL(image.url);
  allocatedUrls.delete(image.url);
}

function removeDraftImage(index) {
  if (draftBusy.value) return;
  const [image] = draftImages.value.splice(index, 1);
  if (image) releaseDraftPreview(image);
  draftImageError.value = '';
}

function moveDraftImage(index, delta) {
  const next = index + delta;
  if (draftBusy.value || next < 0 || next >= draftImages.value.length) return;
  const items = draftImages.value;
  [items[index], items[next]] = [items[next], items[index]];
}

async function selectDraftImages(event) {
  const files = [...event.target.files];
  event.target.value = '';
  if (!files.length || draftBusy.value || contentEditingId.value === null) return;
  if (!validImages(files, draftImages.value.length)) {
    draftImageError.value = '最多保留 3 张 JPG、PNG 或 WebP 图片，原图单张不超过 10 MB。';
    return;
  }
  const generation = draftGeneration;
  draftImageError.value = '';
  draftPreparing.value = true;
  try {
    const prepared = await prepareImages(files);
    if (!disposed && generation === draftGeneration) {
      draftImages.value.push(...prepared.map(file => ({ key: `draft:${++draftKey}`, file, url: objectUrl(file) })));
    }
  } catch {
    if (generation === draftGeneration) draftImageError.value = '图片压缩失败，请缩小图片后再添加。';
  } finally {
    if (generation === draftGeneration) draftPreparing.value = false;
  }
}

function contentPayload(row, data) {
  const ids = row.image_ids || [];
  const imagesChanged = imageEditAvailable.value && (draftImages.value.length !== ids.length ||
      draftImages.value.some((image, index) => image.id !== ids[index]));
  const documents = documentUploadAvailable.value ? draftDocuments.value : [];
  if (!imagesChanged && !documents.length) return data;
  const form = new FormData();
  for (const [key, value] of Object.entries(data)) form.append(key, value);
  for (const document of documents) form.append('documents', document);
  if (imagesChanged) {
    let uploadIndex = 0;
    const order = draftImages.value.map(image => {
      if (image.id != null) return image.id;
      form.append('images', image.file);
      return `new:${uploadIndex++}`;
    });
    form.append('image_order', JSON.stringify(order));
  }
  return form;
}

async function saveContent(row) {
  if (!row.can_edit || contentEditingId.value !== row.id || contentOutdated.value ||
      loading.value || saving.value || draftBusy.value) return;
  const data = { ...contentDraft.value, title: contentDraft.value.title.trim(), description: contentDraft.value.description.trim() };
  if (!data.title || !data.description) {
    contentError.value = '请填写需求标题和正文。';
    return;
  }
  updatingId.value = row.id;
  contentError.value = '';
  notice.value = '';
  try {
    const payload = contentPayload(row, data);
    const result = await requestApi({ method: 'patch', url: `${url}${row.id}/content/`, data: payload });
    if (!result.success) {
      if (result.http_status === 409 || result.http_status === 403 || result.http_status === 404) {
        contentOutdated.value = true;
        await load(page.value);
        error.value ||= '需求或修改权限已变化，请核对最新记录。';
        if (!rows.value.some(item => item.id === row.id && item.can_edit)) closeEditContent();
        contentError.value = '需求已变化，可复制当前草稿，取消后重新打开修改。';
      } else {
        contentError.value = '修改未确认，请核对输入后重试。';
      }
      return;
    }
    closeEditContent();
    notice.value = '需求已修改。';
    await load(page.value);
    const refreshed = rows.value.find(item => item.id === row.id);
    if (payload instanceof FormData && payload.has('image_order') && refreshed) {
      imageRequests.get(row.id)?.abort();
      imageRequests.delete(row.id);
      delete imageStates.value[row.id];
      const images = displayedImages.value[row.id] || {};
      for (const [id, value] of Object.entries(images)) {
        if ((refreshed.image_ids || []).some(imageId => String(imageId) === id)) continue;
        URL.revokeObjectURL(value);
        allocatedUrls.delete(value);
        delete images[id];
      }
      if (refreshed.image_ids?.length) showImages(refreshed);
    }
  } catch {
    contentError.value = '未能确认修改结果，请重新打开页面核对。';
  } finally {
    updatingId.value = null;
  }
}

function editEvaluation(row) {
  evaluationAssignee.value = row.assignee_id ? {
    id: row.assignee_id, full_name: row.assignee__full_name, username: row.assignee__username,
  } : null;
  evaluation.value = {
    dispatcher_id: row.dispatcher_id ?? null,
    priority: row.priority || 'normal',
    rating: row.rating || '',
    problem_solved: row.problem_solved || '',
    estimated_minutes_saved: row.estimated_minutes_saved ?? '',
  };
  dispatcherSearch = null;
  dispatcherSearching.value = false;
  dispatcherQuery.value = '';
  dispatcherMessage.value = '';
  dispatcherOptions.value = row.dispatcher_id ? [
    { id: row.dispatcher_id, full_name: row.dispatcher__full_name, username: row.dispatcher__username },
  ] : [];
  editingId.value = row.id;
}

async function searchDispatchers() {
  if (!dispatcherQuery.value || dispatcherSearching.value) return;
  const ticket = Symbol();
  dispatcherSearch = ticket;
  dispatcherSearching.value = true;
  dispatcherMessage.value = '';
  try {
    const result = await requestApi({ method: 'get', url, params: { dispatcher_q: dispatcherQuery.value } });
    if (dispatcherSearch !== ticket) return;
    if (!result.success) throw new Error('Dispatcher search failed');
    const matches = result.data.results;
    const selected = dispatcherOptions.value.find(person => person.id === evaluation.value.dispatcher_id);
    dispatcherOptions.value = selected && !matches.some(person => person.id === selected.id) ? [selected, ...matches] : matches;
    if (!matches.length) dispatcherMessage.value = '没有找到符合条件的账号。';
  } catch {
    if (dispatcherSearch === ticket) dispatcherMessage.value = '派发人搜索失败，请重试。';
  } finally {
    if (dispatcherSearch === ticket) dispatcherSearching.value = false;
  }
}

async function saveEvaluation(row) {
  if (editingId.value !== row.id) return;
  const minutes = evaluation.value.estimated_minutes_saved;
  const assigneeId = evaluationAssignee.value?.id ?? null;
  const saved = await updateRequirement(row, {
    ...evaluation.value, estimated_minutes_saved: minutes === '' ? null : Number(minutes),
    ...(assigneeAvailable.value && !row.tracking && row.status === 'pending' && assigneeId !== (row.assignee_id ?? null)
      ? { assignee_id: assigneeId } : {}),
  }, '需求评估已更新。');
  if (saved) editingId.value = null;
}

async function updateRequirement(row, data, successNotice) {
  if (!canReview.value || loading.value || saving.value || updatingId.value !== null) return false;
  updatingId.value = row.id;
  error.value = '';
  notice.value = '';
  try {
    const result = await requestApi({ method: 'patch', url: `${url}${row.id}/progress/`, data });
    await load(page.value);
    if (!result.success) {
      error.value ||= '需求未更新，请核对权限和填写内容。';
      return false;
    }
    notice.value = successNotice;
    return true;
  } catch {
    error.value = '未能确认更新结果，请刷新列表核对。';
    return false;
  } finally {
    updatingId.value = null;
  }
}
function refreshTracking() {
  if (!loading.value && !saving.value && updatingId.value === null && contentEditingId.value === null) load(page.value);
}
function showTrackingStartError(event) {
  error.value = event.detail;
}
onMounted(() => {
  load();
  window.addEventListener('issue-tracking-updated', refreshTracking);
  window.addEventListener('requirement-tracking-start-error', showTrackingStartError);
});
onUnmounted(() => {
  window.removeEventListener('issue-tracking-updated', refreshTracking);
  window.removeEventListener('requirement-tracking-start-error', showTrackingStartError);
});
watch(() => props.requirementId, () => load());
</script>

<style scoped>
.requirement-desk {
  --desk-ink: #142d2b;
  --desk-muted: #526b68;
  --desk-line: #dce7e3;
  --desk-accent: #116453;
  display: grid;
  gap: 18px;
  color: var(--desk-ink);
}
.desk-banner {
  display: flex;
  flex-wrap: wrap;
  align-items: end;
  justify-content: space-between;
  gap: 18px;
  padding: clamp(18px, 3vw, 32px);
  background: radial-gradient(ellipse at 90% 0%, #288878 0%, transparent 58%), linear-gradient(120deg, #103d35, #176e5c);
  border-radius: 14px;
  color: white;
}
.desk-banner small { color: #c0e3d9; font-weight: 600; }
.desk-banner h1 { margin-top: 7px; font-size: clamp(23px, 3vw, 30px); line-height: 1.25; }
.desk-banner p { margin: 6px 0 0; color: #e1f2ec; }
.desk-banner a { padding: 8px 14px; border-radius: 7px; background: #f1faf4; color: #115445; font-weight: 650; text-decoration: none; }
.desk-message { margin: 0; padding: 10px 14px; background: #fff; border: 1px solid var(--desk-line); border-radius: 8px; }
.desk-workspace { display: grid; grid-template-columns: minmax(0, 1.8fr) minmax(300px, 1fr); gap: 18px; align-items: start; }
.requirement-list, .submission-panel { min-width: 0; padding: clamp(14px, 2vw, 22px); border: 1px solid var(--desk-line); border-radius: 12px; }
.requirement-list { display: grid; gap: 12px; background: #f5f8f6; }
.submission-panel { gap: 13px; background: #fff; }
.list-heading { display: flex; justify-content: space-between; align-items: center; gap: 10px; }
h1, h2, h3, h4 { margin: 0; }
h2 { font-size: 18px; }
.list-heading p, .form-intro { margin: 5px 0 0; color: var(--desk-muted); font-size: 12px; line-height: 1.6; }
.total-badge { border: 1px solid var(--desk-line); border-radius: 999px; padding: 4px 9px; background: #fff; color: var(--desk-accent); font-size: 12px; white-space: nowrap; }
.empty-list { margin: 0; padding: 22px 14px; text-align: center; color: var(--desk-muted); border: 1px dashed var(--desk-line); border-radius: 8px; }
form, label { display: grid; gap: 6px; }
label { align-content: start; min-width: 0; font-weight: 600; }
.form-options { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
input, textarea, select { width: 100%; box-sizing: border-box; padding: 8px; color: var(--desk-ink); border: 1px solid #c9d7d4; border-radius: 7px; background: #fff; font: inherit; font-weight: 400; }
button { width: fit-content; padding: 7px 12px; color: white; background: var(--desk-accent); border: 0; border-radius: 7px; cursor: pointer; }
button:disabled { opacity: .55; cursor: default; }
.attachment-panel { display: grid; gap: 8px; padding: 11px; background: #f5f8f6; border: 1px solid var(--desk-line); border-radius: 9px; }
.attachment-panel small { color: var(--desk-muted); line-height: 1.55; }
.edit-images { min-width: 0; margin: 8px 0; }
.edit-images legend { padding: 0 5px; font-weight: 600; }
.edit-images ol { display: grid; gap: 8px; margin: 0; padding: 0; list-style: none; }
.edit-images li { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.edit-images li img, .edit-images li span { display: grid; place-items: center; width: 86px; height: 60px; object-fit: contain; background: white; border: 1px solid var(--desk-line); border-radius: 5px; }
.document-list { display: grid; gap: 6px; padding: 0; list-style: none; }
.document-item { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.document-item strong { min-width: 0; overflow-wrap: anywhere; font-weight: 600; }
.thumbnail-button { padding: 0; border: 0; background: transparent; }
.original-dialog { width: min(94vw, 980px); max-height: 90vh; padding: 14px; border: 1px solid var(--desk-line); border-radius: 10px; }
.original-dialog::backdrop { background: #142d2bbb; }
.original-heading { display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; }
.original-heading h2 { margin: 0; font-size: 16px; }
.original-dialog img { display: block; max-width: 100%; max-height: 72vh; margin: auto; object-fit: contain; }
article { padding: 14px; background: white; border: 1px solid var(--desk-line); border-radius: 10px; overflow-wrap: anywhere; }
.card-reference { display: flex; flex-wrap: wrap; gap: 4px 12px; margin-bottom: 6px; color: var(--desk-muted); font-size: 12px; font-variant-numeric: tabular-nums; }
.card-reference span { color: var(--desk-accent); font-weight: 650; }
.requirement-heading, .progress-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 7px 10px; }
.requirement-heading h3 { font-size: 16px; line-height: 1.45; }
.requirement-meta { display: flex; flex-wrap: wrap; gap: 8px 16px; margin: 10px 0; font-size: 12px; }
.requirement-meta div { display: flex; flex-wrap: wrap; gap: 4px; }
.requirement-meta dt { color: var(--desk-muted); }
.requirement-meta dd { margin: 0; font-weight: 600; }
.card-details { display: grid; gap: 9px; margin: 11px 0; padding: 11px 12px; border-radius: 8px; background: #f6f9f7; }
.card-details h4 { font-size: 12px; color: var(--desk-accent); }
.card-details p { margin: 3px 0 0; white-space: pre-wrap; line-height: 1.55; }
.priority-badge, .progress-badge, .rating-badge { border-radius: 999px; padding: 2px 7px; color: #475569; background: #f1f5f9; font-size: 12px; white-space: nowrap; }
.priority-badge[data-priority="urgent"] { color: #9f1239; background: #ffe4e6; }
.priority-badge[data-priority="high"] { color: #92400e; background: #fef3c7; }
.progress-badge[data-status="accepted"] { color: #1e40af; background: #dbeafe; }
.progress-badge[data-status="in_progress"] { color: #92400e; background: #fef3c7; }
.progress-badge[data-status="completed"] { color: #166534; background: #dcfce7; }
.progress-actions { margin: 0 0 10px; }
.rating-badge[data-rating="high"] { color: #9f1239; background: #ffe4e6; }
.rating-badge[data-rating="medium"] { color: #92400e; background: #fef3c7; }
.rating-badge[data-rating="low"] { color: #166534; background: #dcfce7; }
.minutes-field { max-width: 360px; }
.evaluation-form { padding: 12px; margin: 8px 0; background: #f5f8f6; border: 1px solid var(--desk-line); border-radius: 8px; }
.dispatcher-search { display: flex; align-items: end; gap: 8px; }
.dispatcher-search label { flex: 1; max-width: 360px; }
nav { display: flex; align-items: center; justify-content: flex-end; flex-wrap: wrap; gap: 8px; }
.images { display: flex; flex-wrap: wrap; gap: 10px; }
.paste-images { padding: 8px 12px; border: 1px dashed #94a3b8; border-radius: 6px; color: #334155; background: #f8fafc; }
.paste-images:focus { outline: 2px solid #2459cf; outline-offset: 2px; }
.images figure { display: grid; gap: 4px; margin: 0; }
.images img { width: 128px; height: 96px; object-fit: contain; border: 1px solid #dce5ef; border-radius: 6px; }
[role="alert"] { color: #b42318; }
@media (max-width: 950px) {
  .desk-workspace { grid-template-columns: minmax(0, 1fr); }
}
@media (max-width: 420px) {
  .form-options { grid-template-columns: minmax(0, 1fr); }
}
</style>
