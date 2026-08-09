// run_skill — the bridge between "Flowie, run the brief" and the cron job.
// Both call the same rubric file in skills/, so there is exactly one definition
// of how a recurring job is done.
import fs from "node:fs";
import path from "node:path";
import { z } from "zod";
import { createSdkMcpServer } from "@anthropic-ai/claude-agent-sdk";
import { defineTool, TIER, text } from "../lib/tiers.js";
import { ROOT } from "../config/flowie.config.js";

export const SKILLS_DIR = path.join(ROOT, "skills");

export function listSkills() {
  if (!fs.existsSync(SKILLS_DIR)) return [];
  return fs
    .readdirSync(SKILLS_DIR, { withFileTypes: true })
    .filter((d) => d.isDirectory() && fs.existsSync(path.join(SKILLS_DIR, d.name, "SKILL.md")))
    .map((d) => {
      const body = fs.readFileSync(path.join(SKILLS_DIR, d.name, "SKILL.md"), "utf8");
      return { name: d.name, ...frontMatter(body), body };
    });
}

export function loadSkill(name) {
  const dir = path.join(SKILLS_DIR, path.basename(name));
  const file = path.join(dir, "SKILL.md");
  if (!fs.existsSync(file)) {
    throw new Error(`No skill "${name}". Available: ${listSkills().map((s) => s.name).join(", ") || "none"}`);
  }
  const body = fs.readFileSync(file, "utf8");
  return { name: path.basename(name), ...frontMatter(body), body };
}

/** Minimal YAML front-matter reader — description and tier only. */
export function frontMatter(body) {
  const m = /^---\n([\s\S]*?)\n---\n?/.exec(body);
  const meta = { description: "", tier: TIER.READ };
  if (!m) return meta;
  for (const line of m[1].split("\n")) {
    const kv = /^(\w+):\s*(.*)$/.exec(line.trim());
    if (!kv) continue;
    if (kv[1] === "description") meta.description = kv[2].replace(/^["']|["']$/g, "");
    if (kv[1] === "tier") meta.tier = kv[2].trim();
  }
  return meta;
}

export const skillTools = createSdkMcpServer({
  name: "skills",
  version: "2.0.0",
  instructions:
    "Recurring jobs, defined once as rubric files. A skill runs in its own sub-session and inherits its own tier " +
    "rules — running one does not let you skip an approval.",
  tools: [
    defineTool(
      "list_skills",
      TIER.READ,
      "The rubrics Flowie can run, with what each is for.",
      {},
      async () => {
        const skills = listSkills();
        if (!skills.length) return text("No skills installed.");
        return text(skills.map((s) => `• ${s.name} — ${s.description} [tier: ${s.tier}]`).join("\n"));
      }
    ),

    defineTool(
      "run_skill",
      TIER.READ, // the sub-session's own tools enforce their tiers; this only starts it
      "Run a rubric (e.g. command-center, meeting-prep, account-intel) in a sub-session and return its output.",
      {
        name: z.string(),
        input: z.string().default("").describe("free-text parameters, e.g. a client name or a date"),
      },
      async ({ name, input }) => {
        // Lazy import: brain.js owns the tool registry, so importing it at module
        // load would close a cycle.
        const { runSkill } = await import("../brain.js");
        const output = await runSkill(name, { input, source: "tool" });
        return text(output);
      }
    ),
  ],
});
