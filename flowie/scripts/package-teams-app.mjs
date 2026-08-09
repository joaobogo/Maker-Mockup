// Builds teams/flowie-teams-app.zip — the thing you upload in Teams admin
// centre. Substitutes the real app id and endpoint domain from .env so the
// manifest in git stays free of tenant specifics.
//
// Zip is written by hand (deflate + central directory) so this stays
// dependency-free; a Teams app package is three files.
import fs from "node:fs";
import path from "node:path";
import zlib from "node:zlib";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const TEAMS = path.join(ROOT, "teams");
const CRC_TABLE = Array.from({ length: 256 }, (_, n) => {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});

loadEnv(path.join(ROOT, ".env"));

const appId = process.env.MicrosoftAppId;
const host = (process.env.PUBLIC_HOST || "flowie.taasflow.com").replace(/^https?:\/\//, "").replace(/\/.*$/, "");
if (!appId) {
  console.error("MicrosoftAppId is not set (put it in .env). Cannot build the package.");
  process.exit(1);
}

for (const icon of ["color.png", "outline.png"]) {
  if (!fs.existsSync(path.join(TEAMS, icon))) {
    console.error(`teams/${icon} is missing — run \`npm run icons\` first.`);
    process.exit(1);
  }
}

const manifest = JSON.parse(fs.readFileSync(path.join(TEAMS, "manifest.json"), "utf8"));
manifest.id = appId;
manifest.bots[0].botId = appId;
if (manifest.webApplicationInfo) manifest.webApplicationInfo.id = appId;
manifest.validDomains = [host];

const files = [
  { name: "manifest.json", data: Buffer.from(JSON.stringify(manifest, null, 2)) },
  { name: "color.png", data: fs.readFileSync(path.join(TEAMS, "color.png")) },
  { name: "outline.png", data: fs.readFileSync(path.join(TEAMS, "outline.png")) },
];

const out = path.join(TEAMS, "flowie-teams-app.zip");
fs.writeFileSync(out, zip(files));
console.log(`wrote ${out}`);
console.log(`  app id : ${appId}`);
console.log(`  domain : ${host}  (messaging endpoint https://${host}/api/messages)`);
console.log(`Upload it: Teams admin centre → Teams apps → Manage apps → Upload new app.`);

// ── helpers ──────────────────────────────────────────────────────────────────

function loadEnv(file) {
  if (!fs.existsSync(file)) return;
  for (const line of fs.readFileSync(file, "utf8").split("\n")) {
    const m = /^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$/.exec(line);
    if (!m || line.trim().startsWith("#")) continue;
    if (process.env[m[1]] === undefined) process.env[m[1]] = m[2].replace(/^["']|["']$/g, "");
  }
}

function crc32(buf) {
  let c = 0xffffffff;
  for (const b of buf) c = CRC_TABLE[(c ^ b) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function zip(entries) {
  const chunks = [];
  const central = [];
  let offset = 0;
  // Fixed timestamp (2026-01-01 00:00) keeps the package byte-identical between
  // builds, so you can tell a real manifest change from a rebuild.
  const dosTime = 0;
  const dosDate = ((2026 - 1980) << 9) | (1 << 5) | 1;

  for (const { name, data } of entries) {
    const deflated = zlib.deflateRawSync(data, { level: 9 });
    const nameBuf = Buffer.from(name, "utf8");
    const crc = crc32(data);

    const local = Buffer.alloc(30);
    local.writeUInt32LE(0x04034b50, 0);
    local.writeUInt16LE(20, 4); // version needed
    local.writeUInt16LE(0, 6); // flags
    local.writeUInt16LE(8, 8); // deflate
    local.writeUInt16LE(dosTime, 10);
    local.writeUInt16LE(dosDate, 12);
    local.writeUInt32LE(crc, 14);
    local.writeUInt32LE(deflated.length, 18);
    local.writeUInt32LE(data.length, 22);
    local.writeUInt16LE(nameBuf.length, 26);
    chunks.push(local, nameBuf, deflated);

    const dir = Buffer.alloc(46);
    dir.writeUInt32LE(0x02014b50, 0);
    dir.writeUInt16LE(20, 4);
    dir.writeUInt16LE(20, 6);
    dir.writeUInt16LE(0, 8);
    dir.writeUInt16LE(8, 10);
    dir.writeUInt16LE(dosTime, 12);
    dir.writeUInt16LE(dosDate, 14);
    dir.writeUInt32LE(crc, 16);
    dir.writeUInt32LE(deflated.length, 20);
    dir.writeUInt32LE(data.length, 24);
    dir.writeUInt16LE(nameBuf.length, 28);
    dir.writeUInt32LE(offset, 42);
    central.push(dir, nameBuf);

    offset += local.length + nameBuf.length + deflated.length;
  }

  const centralBuf = Buffer.concat(central);
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0);
  end.writeUInt16LE(entries.length, 8);
  end.writeUInt16LE(entries.length, 10);
  end.writeUInt32LE(centralBuf.length, 12);
  end.writeUInt32LE(offset, 16);
  return Buffer.concat([...chunks, centralBuf, end]);
}
