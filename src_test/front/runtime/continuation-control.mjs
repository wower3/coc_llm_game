import { canContinue, canOfferContinuation } from "./page-session.mjs?rev=d003-2";

export function renderContinuation(button, state) {
  if (!button) return;
  button.hidden = !canOfferContinuation(state);
  button.disabled = !canContinue(state);
}
