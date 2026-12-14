// Self-contained presentation translations; this code does not rewrite DATA.
const CATALOG = __TRANSLATIONS__;
const ENUM_ZH = __ENUM_ZH__;
let language = document.documentElement.dataset.uiLanguage || DATA.language || 'zh';
const aliases = new Map();
for (const [key, values] of Object.entries(CATALOG)) {
  for (const value of values) if (!/\{\d+\}/.test(value)) aliases.set(value, key);
}
const patterns = Object.keys(CATALOG).filter(key => /\{\d+\}/.test(key)).map(key => ({key,
  regex: new RegExp('^' + key.split(/(\{\d+\})/).map(part => /^\{\d+\}$/.test(part) ? '(.*?)' : part.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('') + '$', 's')
}));
const translationCache = new Map();
function t(value, depth = 0) {
  if (value == null) return value;
  const text = String(value), cacheKey = language + '\0' + text;
  if (depth > 4) return text;
  if (translationCache.has(cacheKey)) return translationCache.get(cacheKey);
  let key = Object.prototype.hasOwnProperty.call(CATALOG, text) ? text : aliases.get(text), result;
  if (key) result = language === 'zh' ? (ENUM_ZH[key] || key) : CATALOG[key][language === 'en' ? 0 : 1];
  else {
    for (const item of patterns) {
      const match = text.match(item.regex);
      if (match) {
        let template = language === 'zh' ? item.key : CATALOG[item.key][language === 'en' ? 0 : 1];
        result = template.replace(/\{(\d+)\}/g, (_, i) => t(match[Number(i) + 1], depth + 1));
        break;
      }
    }
  }
  if (result === undefined) result = text;
  if (translationCache.size > 4096) translationCache.clear();
  translationCache.set(cacheKey, result);
  return result;
}
const originalText = new WeakMap();
const reportConfigsById = new Map(DATA.configs.map(config => [config.id,config]));
function reportConfig(id){return reportConfigsById.get(id)}
function reportConfigLabel(id){
  if(!id)return '—';
  const config=reportConfig(id);
  if(!config)return String(id);
  const ports=config.antennas.map(a=>'Ant'+a.port).join(' + ');
  const automatic=t(config.antennas.length===1?'单天线（{0}）':'多天线（{0}）').replace('{0}',ports);
  const name=language==='zh'?config.name:config.display_names?.[language]||automatic;
  return id+' · '+name+(config.archived?' · '+t('已停用'):'');
}
function keepOptions(select,items){
  const previous=select.value;
  options(select,items);
  if(items.some(([value])=>String(value)===previous))select.value=previous;
}
function refreshReportNames(){
  keepOptions($('cfg'),DATA.configs.map(c=>[c.id,reportConfigLabel(c.id)]));
  const runs=[[temperatureRuns,'planeTempRun'],[cool,'coolRun'],[dynamicRuns,'dynamicRun']];
  for(const [entries,id] of runs){
    const select=$(id);
    select.setAttribute('data-no-i18n','');
    keepOptions(select,entries.map(r=>{
      const dimension=id==='dynamicRun'?`${r.conditions.settings.target_speed_mps} m/s`:`${r.conditions.actual_distance_m} m`;
      return [r.id,`#${r.id} · ${reportConfigLabel(r.conditions.config.id)} · ${dimension}`];
    }));
  }
  for(const cell of document.querySelectorAll('[data-report-config]'))cell.textContent=reportConfigLabel(cell.dataset.reportConfig);
}
function localizeDOM() {
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) nodes.push(walker.currentNode);
  for (const node of nodes) {
    if (['SCRIPT','STYLE'].includes(node.parentElement?.tagName) || node.parentElement?.closest('[data-no-i18n]')) continue;
    const previous = originalText.get(node), current = node.nodeValue;
    const raw = previous && previous.rendered === current ? previous.raw : current;
    const trimmed = raw.trim();
    if (!trimmed) continue;
    const rendered = raw.slice(0, raw.indexOf(trimmed)) + t(trimmed) + raw.slice(raw.indexOf(trimmed) + trimmed.length);
    node.nodeValue = rendered;originalText.set(node, {raw, rendered});
  }
  document.title = t('RFID空间信号实验报告');
}
function installLanguages() {
  const picker = document.getElementById('language');picker.value = language;
  function apply() {
    document.documentElement.lang = {zh:'zh-CN',en:'en',ja:'ja'}[language];
    document.documentElement.dataset.uiLanguage = language;
    refreshReportNames();refreshSpatialView();drawTemperature();drawDynamic();drawPlaneTemperature();localizeDOM();
  }
  picker.onchange = () => {language = picker.value;apply()};
  // Redraw uses canonical messages; retained DOM nodes remember their original text.
  for (const name of ['draw','drawTemperature','drawDynamic','drawPlaneTemperature','detail']) {
    const original = window[name];
    window[name] = function(...args) {const result = original(...args);localizeDOM();return result};
  }
  apply();
}
