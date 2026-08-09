// Talk to Flowie from a terminal — the same brain, the same tools, the same
// tier enforcement, no Teams and (with MOCK=1) no credentials at all.
//
//   MOCK=1 npm run repl
//   MOCK=1 npm run repl -- --user Fabiana --channel
//   MOCK=1 npm run repl -- --skill command-center
//
// This is how you tune persona.md without waiting on the Azure portal.
import readline from "node:readline";
import { config } from "../config/flowie.config.js";
import { handleMessage, runSkill } from "../brain.js";
import { registerSender } from "../lib/messaging.js";
import * as store from "../store.js";
import { releaseProposal } from "../lib/release.js";

const args = process.argv.slice(2);
const flag = (name, dflt) => {
  const i = args.indexOf(`--${name}`);
  return i === -1 ? dflt : args[i + 1] ?? true;
};

const user = flag("user", "John");
const isChannel = args.includes("--channel");
const conversationId = flag("conversation", "repl:local");

// Cards and proactive messages land on stdout instead of in Teams.
registerSender({
  toConversation: async (_id, activity) => {
    if (activity.type === "typing") return { id: null };
    print("flowie", activity.text || "[card]");
    if (activity.attachments?.length) {
      const card = activity.attachments[0].content;
      print("card", JSON.stringify(card.body?.map((b) => b.text || b.facts).filter(Boolean), null, 2));
    }
    return { id: `repl-activity-${Date.now()}` };
  },
  toKey: async (key, activity) => (print(`→ @${key}`, activity.text || "[card]"), { id: null }),
});

const skill = flag("skill", null);
if (skill) {
  const out = await runSkill(skill, { input: args.slice(args.indexOf("--skill") + 2).join(" "), source: "repl" });
  console.log(out);
  process.exit(0);
}

console.log(
  [
    `Flowie REPL — ${config.mock ? "MOCK data" : "LIVE data"}, model ${config.models.default}, ` +
      `${config.readOnly ? "read-only" : "writes enabled"}`,
    `You are "${user}" in a ${isChannel ? "channel" : "DM"}.`,
    `Commands: /approve <proposalId>  /pending  /audit  /notes  /quit`,
    "",
  ].join("\n")
);

const rl = readline.createInterface({ input: process.stdin, output: process.stdout, prompt: `${user}> ` });
rl.prompt();

rl.on("line", async (line) => {
  const text = line.trim();
  if (!text) return rl.prompt();

  try {
    if (text === "/quit" || text === "/exit") return rl.close();
    if (text === "/pending") {
      const rows = store.pendingProposals(null);
      print("info", rows.length ? rows.map((r) => `${r.id} — ${r.summary}`).join("\n") : "nothing pending");
      return rl.prompt();
    }
    if (text === "/audit") {
      print("info", store.recentAudit(15).map((r) => `${r.ts.slice(11, 19)} ${r.ok ? "ok  " : "FAIL"} ${r.tool} — ${r.actor}`).join("\n") || "empty");
      return rl.prompt();
    }
    if (text === "/notes") {
      print("info", store.notes(null, 15).map((n) => `[${n.scope}] ${n.note}`).join("\n") || "empty");
      return rl.prompt();
    }
    if (text.startsWith("/approve ")) {
      // Pretend to be the first configured approver, so the release path is
      // exercised end to end rather than stubbed.
      const identity = { name: user, aadObjectId: config.approvers[0] || user.toLowerCase() };
      const res = await releaseProposal(text.split(" ")[1], identity, "approve");
      print("info", `proposal ${res.status} (${res.mode || "n/a"})`);
      return rl.prompt();
    }

    const reply = await handleMessage({ text, user, conversationId, isChannel, actorIdentity: { name: user } });
    print("flowie", reply.text);
    if (reply.budgetWarning) print("budget", reply.budgetWarning);
  } catch (err) {
    print("error", err.message);
  }
  rl.prompt();
});

rl.on("close", () => process.exit(0));

function print(who, what) {
  const colors = { flowie: "\x1b[36m", error: "\x1b[31m", info: "\x1b[90m", budget: "\x1b[33m", card: "\x1b[90m" };
  console.log(`\n${colors[who] || ""}${who}:\x1b[0m ${what}\n`);
}
