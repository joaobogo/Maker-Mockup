// Every tool Flowie has. If it is not in this object, Flowie cannot do it.
import { raidTools } from "./raid.js";
import { graphTools } from "./graph.js";
import { attioTools } from "./attio.js";
import { proposeTools } from "./propose.js";
import { dnsTools } from "./dns.js";
import { memoryTools } from "./memory.js";
import { skillTools } from "./skills.js";

export const tools = {
  raid: raidTools,
  graph: graphTools,
  attio: attioTools,
  propose: proposeTools,
  dns: dnsTools,
  memory: memoryTools,
  skills: skillTools,
};

/** Names as the model sees them (mcp__<server>__<tool>) — used for allowedTools. */
export function toolNames(registry = tools) {
  const out = [];
  for (const [server, config] of Object.entries(registry)) {
    const registered = config.instance?._registeredTools || {};
    for (const name of Object.keys(registered)) out.push(`mcp__${server}__${name}`);
  }
  return out.sort();
}
