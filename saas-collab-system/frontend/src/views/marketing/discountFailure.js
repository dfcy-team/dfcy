const failed = new Set(['skipped', 'failed', 'uncertain', 'dispatch_failed', 'changed', 'blocked', 'conflict']);

const actions = [
  [/低于平台最低价|高于平台最高价|折扣超过平台上限/, '请在卖家中心核对该规格允许的价格区间和折扣上限，调整目标价后重新预览。'],
  [/促销活动冲突/, '请检查该规格同时参加的促销及活动时间，确认冲突解除后再预览。'],
  [/可用库存不足/, '请核对该规格的可售库存及活动占用量，库存恢复后再预览。'],
  [/商品已删除|商品不存在|规格不存在/, '请刷新店铺商品和活动，核对商品 ID 与规格 ID，移除已失效的配置。'],
  [/活动已结束/, '请重新选择进行中的活动，核对起止时间。'],
  [/平台服务异常/, '请等待平台服务恢复，先核对活动中的实际价格。'],
  [/促销价须低于原价/, '请核对商品原价，填写低于原价的目标促销价。'],
  [/规格标识无效|商品标识无效/, '请重新同步活动，核对平台商品和规格标识。'],
  [/未识别逐项原因/, '平台返回的原因尚未识别，请凭活动和规格标识核查。'],
  [/未取得具体错误信息/, '未取得具体错误信息，请核对卖家中心的活动状态和商品限制。'],
];

export function failureReason(platform, row) {
  if (!failed.has(row.status)) return null;
  const message = String(row.message || '').replace('未分类#fc7cecfa5ec2', 'code=E0501');
  const uncertain = row.status === 'uncertain';
  const before = /写前核对/.test(message);
  const readback = /写后回读|回查未确认/.test(message);
  const read = /读取被拒绝|平台读取失败/.test(message);
  let stage = readback ? '写后回读' : before ? '写前核对，未提交' : read ? '读取失败' :
    /写入被拒绝|平台逐项拒绝/.test(message) ? '平台拒绝' : '执行失败';
  let reason = '';
  let advice = '请核对活动状态、商品规格和价格规则。';
  const codes = Array.from(message.matchAll(/\bcode=([a-zA-Z0-9_.-]{1,96})(?![a-zA-Z0-9_.-])/g), m => m[1]);
  const details = [message.match(/\bHTTP [1-5]\d\d\b/)?.[0], codes.join(' / '),
    message.includes('SKU_PRICE') ? 'SKU_PRICE' : ''].filter(Boolean).join(' · ');
  const action = actions.find(([pattern]) => pattern.test(message));
  if (row.status === 'conflict') {
    stage = '配置冲突';
    reason = row.target?.rows?.length ? '第 ' + row.target.rows.join('、') + ' 行同时命中，优先级相同' : '配置冲突，原行未知';
    advice = '核对这些行的规格范围和目标价，删除重复配置。';
  } else if (/来源不完整|分页未完成/.test(message)) {
    stage = '来源不完整';
    reason = '未取得完整商品或规格信息，无法确认匹配';
    advice = '请核对商品标识及同步结果，不要根据缺失数据改价。';
  } else if (row.status === 'skipped') {
    stage = '未匹配';
    reason = message.includes('查无商品') ? '店铺商品目录中查无商品' :
      message.includes('规格不符') ? '已找到 SPU，规格编码不符' :
      message.includes('未参加所选活动') ? '商品未参加所选活动' : '所选活动无匹配记录，具体原因未知';
    advice = '核对店铺、活动和 Seller SKU 原始编码，包括前导零和分隔符。';
  } else if (row.status === 'dispatch_failed') {
    stage = '任务投递';
    reason = message.includes('未启用') ? '任务服务未启用，未提交' : '任务未投递到平台';
    advice = '请先检查任务服务和队列状态。';
  } else if (/前序操作中断/.test(message)) {
    stage = '未提交';
    reason = '前序中断，本项未提交';
    advice = '请先处理同组前面失败或待核对的记录。';
  } else if (/Readonly discount sync execution budget exhausted/i.test(message)) {
    stage = '读取中断';
    reason = '同步读取超时，未完成的数据未标为成功';
    advice = '请检查当前同步进度，必要时缩小活动范围。';
  } else if (/预算|达到20片/.test(message)) {
    stage = '读取中断';
    reason = '读取任务达到时间或分片上限';
    advice = '请缩小活动范围，并核对已有同步进度。';
  } else if (/内存/.test(message)) {
    stage = '资源保护';
    reason = '可用内存不足或任务内存达到上限';
    advice = '请等任务释放内存，或缩小单批范围。';
  } else if (/活动SKU未在店铺商品中找到/.test(message)) {
    reason = '活动 SKU 与店铺商品不匹配';
    advice = '请核对当前商品链接、规格和 Seller SKU。';
  } else if (row.status === 'changed' || /来源已变化/.test(message)) {
    stage = '写前核对';
    reason = '商品、活动或价格已变化';
    advice = '请刷新商品和活动，核实当前价格后重新预览。';
  } else if (platform === 'shopee' && codes.includes('discount.item_status_invalid')) {
    if (message.includes('商品已下架')) {
      reason = '商品已下架，无法修改折扣价（根据同步商品档案）';
      advice = '请在 Shopee 卖家中心核对该商品 ID，重新上架后同步商品和活动，再重新预览。';
    } else {
      reason = 'Shopee 商品状态无效，无法修改折扣价';
      advice = '请按商品 ID 核对上架和审核状态，同步商品后再核对。';
    }
  } else if (action) {
    reason = message.match(action[0])[0];
    advice = action[1];
  } else if (/价格锁定/.test(message)) {
    reason = '平台明确提示价格锁定';
    advice = '请在卖家中心核对锁价活动和结束时间。';
  } else if (/卖家权限受限|接口权限不足|商品编辑受限/.test(message)) {
    reason = message.match(/卖家权限受限|接口权限不足|商品编辑受限/)[0];
    advice = '请核对店铺权限和商品可编辑状态。';
  } else if (/签名无效|签名不完整|code=106001\b/.test(message)) {
    reason = '接口签名校验失败';
    advice = '请技术人员核对签名参数和请求时间。';
  } else if (/授权校验失败|授权已过期|授权凭据无效|code=IllegalAccessToken\b/.test(message)) {
    reason = '店铺授权校验失败';
    advice = '请在授权中心核对店铺连接和授权有效期。';
  } else if (/限流|HTTP 429|ApiCallLimit/.test(message)) {
    reason = '接口限流';
    advice = '请等平台限流解除后再检查。';
  } else if (/超时|timeout_uncertain|network_uncertain|网络异常/.test(message)) {
    reason = /超时|timeout/.test(message) ? '平台请求超时' : '网络连接异常';
    advice = '请检查网络和平台响应情况。';
  } else if (/平台响应格式无效|平台响应缺少业务结果|平台逐项结果格式无效/.test(message)) {
    reason = '平台响应格式异常，无法确认结果';
    advice = '请技术人员检查接口返回字段。';
  } else if (platform === 'tiktok' && /products/.test(message) && /required|缺少商品列表/.test(message)) {
    reason = '平台提示缺少商品列表';
    advice = '请技术人员核对商品列表及必填字段。';
  } else if (/促销价须低于原价|价格无效|商品标识无效|规格标识无效|活动已结束|参数无效|缺少参数/.test(message)) {
    reason = message.match(/促销价须低于原价|价格无效|商品标识无效|规格标识无效|活动已结束|参数无效|缺少参数/)[0];
  } else if (platform === 'lazada' && message.includes('SKU_PRICE')) {
    reason = '本次请求涉及 SKU 价格，具体原因未确认';
    if (!read && !before && !readback && !uncertain) reason = '本次请求的价格更新被拒绝，具体原因未确认';
    advice = '请在卖家中心核对活动锁价、促销价限制和商品编辑权限。';
  } else if (platform === 'shopee' && /Shopee: [A-Za-z ,.!-]{1,96}$/.test(message)) {
    reason = message.slice(message.lastIndexOf('Shopee: '));
    advice = '请按平台提示核对所选活动和对应规格。';
  } else if (platform === 'shopee' && /未识别平台错误码/.test(message)) {
    reason = 'Shopee 返回错误，执行记录未保留原始错误码';
    advice = '请按平台标识和执行时间查询 Shopee 接口日志，核实前勿重复提交。';
  } else if (platform === 'shopee' && codes.length && /平台逐项拒绝|写入被拒绝/.test(message)) {
    reason = 'Shopee 拒绝请求，错误码 ' + codes.join(' / ');
    advice = '请按错误码、平台标识和执行时间核查 Shopee 接口日志。';
  } else if (/平台拒绝本次操作|写入被拒绝|平台逐项拒绝|读取被拒绝|平台读取失败|待核对|回查未确认/.test(message)) {
    reason = readback ? '未确认平台最终价格' : read || before ? '未能读取平台数据' :
      uncertain ? '未收到可确认的执行结果' : '平台拒绝请求，未记录更具体的原因';
  } else if (message && !/https?:|token|secret|signature|cookie|未分类#|code=|req-/i.test(message)) {
    reason = message;
  } else {
    reason = '未记录具体原因';
  }
  const example = message.match(/；实际编码示例：(.+)$/);
  if (row.status === 'skipped' && example) reason += '；实际编码示例：' + example[1];
  if (/未提交/.test(message) && !before && !stage.includes('未提交') && !reason.includes('未提交') && !uncertain) stage += '，未提交';
  if (uncertain) {
    stage = readback ? '写后回读 · 待核对' : '结果待核对';
    advice = '先只读回查平台结果，请勿重复提交。';
  }
  const actual = row.target?.readback_price;
  const target = row.target?.after?.price ?? row.target?.requested_price;
  if ([actual, target].every(v => v != null && String(v).trim() && Number.isFinite(Number(v))) && Number(actual) !== Number(target)) {
    reason += '。回读价 ' + actual + ' 与目标价 ' + target + ' 不一致';
  }
  const retry = uncertain || readback ? '先回查，勿重复提交' :
    /限流|HTTP 429/.test(message) && /未提交|写前核对|读取失败/.test(message) ? '限流解除后重新核对' :
    /平台逐项拒绝|写入被拒绝/.test(message) ? '核实拒绝原因后重新预览，勿直接重试' :
    '先处理原因，再重新核对';
  return {stage, reason, advice, details, retry};
}

export function failureGroups(rows) {
  const groups = new Map();
  for (const {failure} of rows) {
    if (!failure) continue;
    const key = failure.stage + '/' + failure.reason;
    if (!groups.has(key)) groups.set(key, {...failure, key, count:0});
    groups.get(key).count++;
  }
  return [...groups.values()].sort((a,b) => b.count - a.count);
}
