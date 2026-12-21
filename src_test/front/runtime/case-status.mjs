import { exactKeys } from './sse.mjs';
import { PageError } from './api.mjs?rev=case-1';

export function validateCaseStatus(value) {
  if (!exactKeys(value, ['status']) || !['open', 'closing', 'closed'].includes(value.status))
    throw new PageError('page_protocol_invalid');
  return structuredClone(value);
}

export function isCaseClosed(state) {
  return ['closing', 'closed'].includes(state.caseStatus?.status);
}

export function renderCaseCompletion(panel, state) {
  if (!panel) return;
  const visible = state.phase === 'room' && isCaseClosed(state);
  panel.hidden = !visible;
  const closing = state.caseStatus?.status === 'closing';
  const title = visible
    ? closing ? '本次调查正在收尾' : '本次调查已结案' : '';
  const description = visible
    ? closing ? '结局记录仍会继续送达。你可以回看调查记录和资料。'
      : '调查记录、角色资料和调查笔记已保留，仍可随时回看。' : '';
  for (const [selector, value] of [['[data-case-title]', title], ['[data-case-description]', description]]) {
    const element = panel.querySelector(selector);
    if (element.textContent !== value) element.textContent = value;
  }
}
