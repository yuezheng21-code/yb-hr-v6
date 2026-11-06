import { uiText } from './uiText.js';
import { currentLanguage } from './locale.js';

// Input accepts ungrouped decimal values. Do not reinterpret grouping as a different quantity.
export function parseWorkQuantity(value) {
  if (value == null) return undefined;
  const text = String(value).trim().replace(/[٠-٩]/g, c => String(c.charCodeAt(0) - 0x660))
    .replace(/[۰-۹]/g, c => String(c.charCodeAt(0) - 0x6f0)).replace(/[٫,]/g, '.');
  if (text === '') return 0; // Existing finish flow: blank means no additional quantity.
  if (!/^\d+(?:\.\d+)?$/.test(text)) return undefined;
  const number = Number(text);
  return Number.isFinite(number) && number <= Number.MAX_SAFE_INTEGER ? number : undefined;
}

const UNITS = new Set(['件', '箱', '托盘', '单', '小时']);
export const unitLabel = (unit, lang) => UNITS.has(unit) ? uiText(unit, lang) : unit || '';
const PAUSES = { wait_goods: '等货', wait_truck: '等车 / 等柜', equipment: '设备故障', break: '休息',
  other_job: '调去别的任务', waiting_instruction: '等指令', waiting_release: '等甲方放行 / 工单', other: '其他' };
export const pauseLabel = (key, fallback, lang) => PAUSES[key] ? uiText(PAUSES[key], lang) : fallback || key;
export function quantityPrompt(action, unit, lang = currentLanguage()) {
  const label = action === 'progress' ? '本次增加数量' : '本次完成数量（没有可留空）';
  // Unicode isolation works in native prompt strings where HTML <bdi> cannot be used.
  return `${uiText(label, lang)} · ${uiText('单位', lang)}: \u2068${unitLabel(unit || '件', lang)}\u2069\n${uiText('请输入非负数量，不要使用千位分隔符。', lang)}`;
}
