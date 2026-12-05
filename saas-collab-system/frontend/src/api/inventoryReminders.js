import { requestApi, fetchApiFile } from './request';
const checked = async config => { const r = await requestApi(config); if (r?.success === false) throw new Error(r.message || '请求失败'); return r; };
const base = '/api/internal/inventory/settings/reminders/';
export const listReminders = () => checked({ method: 'get', url: base });
export const reminderOptions = () => checked({ method: 'get', url: `${base}options/` });
export const saveReminder = (payload) => { const { id, ...data } = payload; if (!data.next_run_at) delete data.next_run_at; return checked({ method: id ? 'patch' : 'post', url: id ? `${base}${id}/` : base, data }); };
export const getReminderReport = (id) => checked({ method: 'get', url: `/api/internal/inventory/reminder-reports/${encodeURIComponent(id)}/` });
export const getReminderReportIssues = (id) => checked({ method: 'get', url: `/api/internal/inventory/reminder-reports/${encodeURIComponent(id)}/issues/` });
export const createReminderReportIssues = (id, data) => checked({ method: 'post', url: `/api/internal/inventory/reminder-reports/${encodeURIComponent(id)}/issues/`, data });
export const exportReminderReport = async (id) => { const r = await fetchApiFile(`/api/internal/inventory/reminder-reports/${encodeURIComponent(id)}/?export=csv`); if (!r.success) throw new Error(r.message || '导出失败'); return r.blob; };


export const getInventorySettings = () => checked({ method: 'get', url: '/api/internal/inventory/settings/' });
export const updateInventorySettings = (data) => checked({ method: 'patch', url: '/api/internal/inventory/settings/', data });
