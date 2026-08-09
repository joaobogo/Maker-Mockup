import { config } from "../config/flowie.config.js";

const LEVELS = { error: 0, warn: 1, info: 2, debug: 3 };
const threshold = LEVELS[config.logLevel] ?? 2;

const emit = (level, msg, extra) => {
  if (LEVELS[level] > threshold) return;
  const line = { t: new Date().toISOString(), level, msg, ...(extra || {}) };
  const out = level === "error" || level === "warn" ? process.stderr : process.stdout;
  out.write(JSON.stringify(line) + "\n");
};

export const log = {
  error: (m, e) => emit("error", m, e),
  warn: (m, e) => emit("warn", m, e),
  info: (m, e) => emit("info", m, e),
  debug: (m, e) => emit("debug", m, e),
};
