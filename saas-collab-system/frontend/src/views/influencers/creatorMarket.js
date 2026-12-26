const countries = [
  ['PH', '菲律宾', 'Philippines'],
  ['MY', '马来西亚', 'Malaysia'],
  ['TH', '泰国', 'Thailand'],
  ['VN', '越南', 'Vietnam'],
  ['SG', '新加坡', 'Singapore'],
  ['ID', '印度尼西亚', 'Indonesia', '印尼'],
  ['CN', '中国', 'China'],
  ['US', '美国', 'United States'],
  ['GB', '英国', 'United Kingdom'],
  ['JP', '日本', 'Japan']
];

export const creatorMarketOptions = countries.map(([value, label]) => ({ value, label }));
const marketAliases = new Map(countries.flatMap(([code, ...names]) =>
  [code, ...names].map((alias) => [alias.toLowerCase(), code])
));

export function creatorMarketCode(value) {
  return marketAliases.get(String(value ?? '').trim().toLowerCase()) || '';
}

export function creatorMarketLabel(value) {
  if (!String(value ?? '').trim()) return '—';
  return creatorMarketOptions.find(({ value: code }) => code === creatorMarketCode(value))?.label || '待核验';
}
