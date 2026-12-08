import { requestWithMockFallback } from './request';
const call = (method, url, data) => requestWithMockFallback({ method, url, data }, () => ({success:false,message:'模拟环境不支持负责人管理'}), 'products.assignments');
export const fetchAssignmentOptions = () => call('get', '/api/internal/products/spu-assignment-options/');
export const fetchSpuAssignment = id => call('get', `/api/internal/products/spus/${id}/assignment/`);
export const saveSpuAssignment = (id, data) => call('patch', `/api/internal/products/spus/${id}/assignment/`, data);
import { downloadApiFile } from './request';
export const downloadAssignmentTemplate = () => downloadApiFile('/api/internal/products/spu-assignments/template/', 'SPU负责人模板.xlsx');
export const previewAssignmentImport = file => { const data=new FormData(); data.append('file',file); return call('post','/api/internal/products/spu-assignments/import-preview/',data); };
export const confirmAssignmentImport = rows => call('post','/api/internal/products/spu-assignments/import/',{rows});
