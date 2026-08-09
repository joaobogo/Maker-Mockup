// How Flowie speaks. server.js registers the real Bot Framework sender at
// startup; tools and cron call through here so they never import the adapter
// (and so `npm run repl` can swap in a console sender and exercise the same
// code paths without Teams).
import { log } from "./log.js";

let sender = null;

/**
 * @param {{ toConversation(conversationId, activity): Promise<{id?:string}>,
 *           toKey(key, activity): Promise<{id?:string}> }} impl
 */
export function registerSender(impl) {
  sender = impl;
}

export function senderRegistered() {
  return !!sender;
}

/** Send into a specific conversation (used for proposal cards and replies). */
export async function sendToConversation(conversationId, activity) {
  if (!sender) {
    log.warn("messaging.no_sender", { conversationId });
    return { id: null, delivered: false };
  }
  const res = await sender.toConversation(conversationId, normalize(activity));
  return { id: res?.id ?? null, delivered: true };
}

/** Send to a friendly key — 'john', 'alerts' — resolved from conversation_refs. */
export async function sendToKey(key, activity) {
  if (!sender) {
    log.warn("messaging.no_sender", { key });
    return { id: null, delivered: false };
  }
  const res = await sender.toKey(key, normalize(activity));
  return { id: res?.id ?? null, delivered: true };
}

function normalize(activity) {
  if (typeof activity === "string") return { type: "message", text: activity };
  return { type: "message", ...activity };
}
