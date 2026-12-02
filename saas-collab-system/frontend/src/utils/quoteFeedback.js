export function quoteFeedback(error, labels) {
 const result=error.result || error.response?.data || {};
 const fields={},global=[];
 const flatten=value=>Array.isArray(value)?value.map(flatten).join('；'):value&&typeof value==='object'?Object.values(value).map(flatten).join('；'):String(value??'');
 const data=result.data || {};
 for(const [key,value] of Object.entries(data)){const message=flatten(value);if(labels[key])fields[key]=message;else if(message)global.push(message);}
 const uncertain=/timeout|network|ECONNABORTED|Failed to fetch/i.test([error.code,result.code,error.message,result.message].join(' '));
 const messages=[...Object.entries(fields).map(([key,msg])=>`${labels[key]}：${msg}`),...global];
 return {fields,message:messages.join('；')||(uncertain?'发布结果尚未确认，请保留当前内容，核对报价历史后再操作。':error.message||result.message||'报价发布失败，请重试。')};
}