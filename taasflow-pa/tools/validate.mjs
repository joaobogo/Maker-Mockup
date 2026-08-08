#!/usr/bin/env node
/**
 * Validates every artefact in this kit before it goes anywhere near a tenant.
 *
 * Power Automate reports a malformed definition as "the flow could not be saved", with no
 * line number, after you have already clicked through an import wizard. Everything here is
 * a check that turns one of those into a message with a path in it.
 *
 *   node tools/validate.mjs [--quiet]
 */

import { readFileSync, readdirSync, existsSync, statSync } from 'node:fs';
import { join, dirname, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const problems = [];
const notes = [];
let checks = 0;

const fail = (file, msg) => problems.push({ file: relative(ROOT, file), msg });
const note = (file, msg) => notes.push({ file: relative(ROOT, file), msg });
const ok = () => { checks++; };

// ---------------------------------------------------------------- helpers

/**
 * Balanced-delimiter check for Power Automate expressions.
 * Quotes in PA expressions are single, escaped by doubling ('' inside a literal).
 */
export function checkExpressionBalance(expr) {
  const stack = [];
  const pairs = { '(': ')', '[': ']' };
  let inString = false;

  for (let i = 0; i < expr.length; i++) {
    const ch = expr[i];
    if (inString) {
      if (ch === "'") {
        if (expr[i + 1] === "'") { i++; continue; }   // doubled = escaped quote
        inString = false;
      }
      continue;
    }
    if (ch === "'") { inString = true; continue; }
    if (ch === '(' || ch === '[') { stack.push(ch); continue; }
    if (ch === ')' || ch === ']') {
      const open = stack.pop();
      if (!open) return `unbalanced: stray '${ch}'`;
      if (pairs[open] !== ch) return `mismatched: '${open}' closed by '${ch}'`;
    }
  }
  if (inString) return 'unterminated string literal';
  if (stack.length) return `unbalanced: ${stack.length} unclosed '${stack[stack.length - 1]}'`;
  return null;
}

/**
 * Extract the bodies of every `@{...}` interpolation in a string.
 *
 * A regex cannot do this. These expressions build JSON payloads, so their string literals
 * are full of `{` and `}` — a non-greedy `@\{(.*?)\}` stops inside the first embedded
 * literal and reports a perfectly valid expression as broken. Scan instead, tracking
 * single-quoted literals (where `''` is an escaped quote) and brace depth.
 */
export function extractInterpolations(s) {
  const out = [];
  for (let i = 0; i < s.length - 1; i++) {
    if (s[i] !== '@' || s[i + 1] !== '{') continue;
    if (i > 0 && s[i - 1] === '@') continue;             // @@{ is a literal escape
    let depth = 1, inString = false, j = i + 2;
    for (; j < s.length && depth > 0; j++) {
      const ch = s[j];
      if (inString) {
        if (ch === "'") {
          if (s[j + 1] === "'") { j++; continue; }
          inString = false;
        }
        continue;
      }
      if (ch === "'") { inString = true; continue; }
      if (ch === '{') depth++;
      else if (ch === '}') depth--;
    }
    if (depth === 0) { out.push(s.slice(i + 2, j - 1)); i = j - 1; }
    else out.push(s.slice(i + 2));                        // genuinely unclosed — let the balance check say so
  }
  return out;
}

/** Every @{...} interpolation and every leading @expression in a definition. */
function* walkExpressions(node, path = '$') {
  if (typeof node === 'string') {
    if (node.startsWith('@') && !node.startsWith('@@') && !node.startsWith('@{')) {
      yield { path, expr: node.slice(1) };
    }
    for (const expr of extractInterpolations(node)) yield { path, expr };
    return;
  }
  if (Array.isArray(node)) {
    for (let i = 0; i < node.length; i++) yield* walkExpressions(node[i], `${path}[${i}]`);
    return;
  }
  if (node && typeof node === 'object') {
    for (const [k, v] of Object.entries(node)) yield* walkExpressions(v, `${path}.${k}`);
  }
}

/** Every action in a definition, including nested If/Switch/Foreach/Scope branches. */
function* walkActions(actions, scope = 'root') {
  for (const [name, action] of Object.entries(actions || {})) {
    yield { name, action, scope };
    for (const key of ['actions', 'else']) {
      if (action[key]?.actions) yield* walkActions(action[key].actions, name);
      else if (key === 'actions' && action.actions) yield* walkActions(action.actions, name);
    }
    for (const branch of Object.values(action.cases || {})) {
      if (branch.actions) yield* walkActions(branch.actions, name);
    }
    if (action.default?.actions) yield* walkActions(action.default.actions, name);
  }
}

const dirs = (p) => existsSync(p) ? readdirSync(p).filter((d) => statSync(join(p, d)).isDirectory()) : [];
const files = (p, ext) => existsSync(p) ? readdirSync(p).filter((f) => f.endsWith(ext)) : [];

// ---------------------------------------------------------------- 1. flows

const VALID_CLASSES = ['PURE_PA', 'PA_PLUS_KEY', 'HYBRID'];
const flowDirs = dirs(join(ROOT, 'flows'));

if (!flowDirs.length) fail(join(ROOT, 'flows'), 'no flow folders found');

const referencedRubrics = new Set();
const referencedParams = new Set();

for (const d of flowDirs) {
  const defPath = join(ROOT, 'flows', d, 'definition.json');
  if (!existsSync(defPath)) { fail(defPath, 'missing definition.json'); continue; }

  let def;
  try {
    def = JSON.parse(readFileSync(defPath, 'utf8'));
    ok();
  } catch (err) {
    fail(defPath, `invalid JSON — ${err.message}`);
    continue;
  }

  if (!def.$schema) fail(defPath, 'missing $schema');
  if (!def.triggers || !Object.keys(def.triggers).length) fail(defPath, 'no trigger defined');
  if (!def.actions || !Object.keys(def.actions).length) fail(defPath, 'no actions defined');
  ok();

  const meta = def['x-taasflow'];
  if (!meta) fail(defPath, 'missing x-taasflow metadata block');
  else {
    if (typeof meta.bot !== 'number') fail(defPath, 'x-taasflow.bot must be a number');
    if (!VALID_CLASSES.includes(meta.class)) {
      fail(defPath, `x-taasflow.class must be one of ${VALID_CLASSES.join(', ')} — got ${meta.class}`);
    }
    ok();
  }

  // --- action-level checks
  const allActions = [...walkActions(def.actions)];
  const namesByScope = new Map();
  for (const { name, action, scope } of allActions) {
    if (!action.type) fail(defPath, `action "${name}" has no type`);
    if (!namesByScope.has(scope)) namesByScope.set(scope, new Set());
    namesByScope.get(scope).add(name);
  }
  ok();

  // runAfter must point at a sibling in the same scope
  for (const { name, action, scope } of allActions) {
    for (const dep of Object.keys(action.runAfter || {})) {
      const siblings = namesByScope.get(scope);
      if (!siblings?.has(dep)) {
        fail(defPath, `action "${name}" runAfter references "${dep}", which is not a sibling action`);
      }
    }
  }
  ok();

  // --- expression checks
  for (const { path, expr } of walkExpressions(def)) {
    const problem = checkExpressionBalance(expr);
    if (problem) fail(defPath, `${problem} at ${path} — ${expr.slice(0, 90)}${expr.length > 90 ? '…' : ''}`);

    for (const m of expr.matchAll(/parameters\('([^']+)'\)/g)) {
      const p = m[1];
      if (p.startsWith('rubric_')) referencedRubrics.add(p);
      else if (p.startsWith('taasflow_')) referencedParams.add(p);
      else if (!p.startsWith('$')) note(defPath, `parameter "${p}" follows no naming convention`);
    }
  }
  ok();

  // --- JavaScriptCode actions must be parseable JavaScript
  for (const { name, action } of allActions) {
    if (action.type !== 'JavaScriptCode') continue;
    const code = action.inputs?.code;
    if (!code) { fail(defPath, `JavaScriptCode action "${name}" has no code`); continue; }
    try {
      new Function(`"use strict"; const workflowContext = {}; ${code}`);
      ok();
    } catch (err) {
      fail(defPath, `JavaScriptCode action "${name}" does not parse — ${err.message}`);
    }
  }

  // --- companion doc: the click-path a human follows to build this in the PA designer
  if (!existsSync(join(ROOT, 'flows', d, 'BUILD.md'))) fail(join(ROOT, 'flows', d, 'BUILD.md'), 'missing');
  else ok();
}

// ---------------------------------------------------------------- 2. rubrics

const rubricFiles = new Set(files(join(ROOT, 'rubrics'), '.txt').map((f) => f.replace(/\.txt$/, '')));
for (const ref of referencedRubrics) {
  const expected = ref.replace(/^rubric_/, '').replace(/_/g, '-');
  if (!rubricFiles.has(expected)) {
    fail(join(ROOT, 'rubrics', `${expected}.txt`), `referenced as parameters('${ref}') but no such rubric file`);
  } else ok();
}

for (const f of files(join(ROOT, 'rubrics'), '.txt')) {
  const body = readFileSync(join(ROOT, 'rubrics', f), 'utf8');
  if (!/OUTPUT/i.test(body)) fail(join(ROOT, 'rubrics', f), 'no OUTPUT contract section');
  if (!/JSON only|JSON:/i.test(body)) {
    note(join(ROOT, 'rubrics', f), 'does not say "JSON only" — flows ParseJson the reply, so the contract must be explicit');
  }
  ok();
}

// ------------------------------------------------- 3. environment variables

const envDoc = existsSync(join(ROOT, 'foundation/environment-variables.md'))
  ? readFileSync(join(ROOT, 'foundation/environment-variables.md'), 'utf8')
  : '';

for (const p of referencedParams) {
  if (!envDoc.includes(p)) {
    fail(join(ROOT, 'foundation/environment-variables.md'), `flows reference ${p} but it is not documented`);
  } else ok();
}

// -------------------------------------------------------- 4. scripts & docs

for (const required of [
  'scripts/bot22a-qa.mjs',
  'scripts/bot21-google-ads-script.js',
  'tools/make-metrics-workbook.py',
  'foundation/provision-sharepoint.ps1',
  'docs/rollout-plan.md',
  'docs/cost-model.md',
  'docs/ownership-matrix.md',
  'README.md',
]) {
  if (!existsSync(join(ROOT, required))) fail(join(ROOT, required), 'missing');
  else ok();
}

const adsScript = existsSync(join(ROOT, 'scripts/bot21-google-ads-script.js'))
  ? readFileSync(join(ROOT, 'scripts/bot21-google-ads-script.js'), 'utf8')
  : '';
if (adsScript && !/var WEBHOOK_URL\s*=\s*'PA_WEBHOOK_URL'/.test(adsScript)) {
  fail(join(ROOT, 'scripts/bot21-google-ads-script.js'), 'WEBHOOK_URL looks pre-filled — never commit a live webhook URL');
} else ok();

if (adsScript && !/SHARED_SECRET\s*=\s*'CHANGE_ME'/.test(adsScript)) {
  fail(join(ROOT, 'scripts/bot21-google-ads-script.js'), 'SHARED_SECRET looks pre-filled — never commit a live secret');
} else ok();

// -------------------------------------------------------------- 5. report

const w = (s, n) => String(s).padEnd(n);
console.log('');
console.log(`Validated ${flowDirs.length} flows, ${rubricFiles.size} rubrics — ${checks} checks run.`);

if (notes.length) {
  console.log(`\n${notes.length} note${notes.length === 1 ? '' : 's'}:`);
  for (const n of notes) console.log(`  · ${w(n.file, 46)} ${n.msg}`);
}

if (problems.length) {
  console.log(`\n${problems.length} problem${problems.length === 1 ? '' : 's'}:\n`);
  for (const p of problems) console.log(`  ✗ ${w(p.file, 46)} ${p.msg}`);
  console.log('');
  process.exit(1);
}

console.log('\n✓ everything checks out\n');
