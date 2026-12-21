import { canContinue, canOfferContinuation } from "./page-session.mjs?rev=case-1";

export function renderContinuation(button, state) {
  if (!button) return;
  button.hidden = !canOfferContinuation(state);
  button.disabled = !canContinue(state);
}
