// Cost guard. Two jobs: nudge the owner at 80% of the daily budget, and stop
// answering when the budget is gone (rather than quietly running up a bill).
import { config } from "../config/flowie.config.js";
import * as store from "../store.js";
import { log } from "./log.js";

/** Pure decision function so the tests don't need a database. */
export function budgetState(usdSpent, budget = config.dailyBudgetUsd, warnAt = config.budgetWarnAt) {
  if (!budget || budget <= 0) return { level: "ok", spent: usdSpent, budget, fraction: 0 };
  const fraction = usdSpent / budget;
  if (fraction >= 1) return { level: "exhausted", spent: usdSpent, budget, fraction };
  if (fraction >= warnAt) return { level: "warn", spent: usdSpent, budget, fraction };
  return { level: "ok", spent: usdSpent, budget, fraction };
}

export function check() {
  return budgetState(store.spendToday().usd);
}

/** Record what a query cost and return the new state (+ whether to warn now). */
export function record(usd) {
  const row = store.addSpend(usd);
  const state = budgetState(row.usd);
  const shouldWarn = (state.level === "warn" || state.level === "exhausted") && !row.warned;
  if (shouldWarn) store.markWarned();
  if (state.level !== "ok") log.warn("spend." + state.level, { usd: row.usd, budget: state.budget });
  return { ...state, shouldWarn, calls: row.calls };
}

export function warningText(state) {
  const pct = Math.round(state.fraction * 100);
  return state.level === "exhausted"
    ? `Heads up: I've hit today's model budget ($${state.budget}). I'm pausing until midnight ${config.timezone} — raise DAILY_BUDGET_USD if you need me sooner.`
    : `Heads up: I'm at ${pct}% of today's model budget ($${state.spent.toFixed(2)} of $${state.budget}).`;
}
