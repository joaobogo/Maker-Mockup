// The RAID workbook — the company's plan of record.
// read (free) · add/update (act + report) · delete (does not exist)
import { z } from "zod";
import { createSdkMcpServer } from "@anthropic-ai/claude-agent-sdk";
import { defineTool, TIER, text, currentContext } from "../lib/tiers.js";
import { tableColumns, tableRows, workbookAppend, workbookUpdate } from "../lib/graph.js";

const TABLES = ["tblWorkplan", "tblWeeklyRAID", "tblCRM"];
const Table = z.enum(TABLES);

const matches = (row, filter) =>
  Object.entries(filter || {}).every(([k, v]) =>
    String(row[k] ?? "").toLowerCase().includes(String(v).toLowerCase())
  );

/** Stamp only columns the sheet actually has, so a renamed sheet fails loudly
 *  on the user's data and silently on our bookkeeping — not the other way round. */
function stamp(columns, row, fields) {
  for (const [k, v] of Object.entries(fields)) if (columns.includes(k)) row[k] = v;
  return row;
}

export const raidTools = createSdkMcpServer({
  name: "raid",
  version: "2.0.0",
  instructions:
    "The RAID workbook: tblWorkplan (the plan), tblWeeklyRAID (risks, actions, issues, decisions), " +
    "tblCRM (pipeline). Rows are never deleted — close them by setting Status.",
  tools: [
    defineTool(
      "read_rows",
      TIER.READ,
      "Read rows from a RAID table, optionally filtered by column substrings. Returns rows with a _index you need for update_row.",
      {
        table: Table,
        filter: z
          .record(z.string(), z.string())
          .optional()
          .describe('e.g. {"Client":"Highlander","Status":"Open"} — substring, case-insensitive'),
        limit: z.number().int().min(1).max(200).default(50),
      },
      async ({ table, filter, limit }) => {
        const rows = (await tableRows(table)).filter((r) => matches(r, filter));
        const head = rows.slice(0, limit);
        return text(
          `${rows.length} row(s) in ${table}${filter ? ` matching ${JSON.stringify(filter)}` : ""}` +
            (rows.length > head.length ? ` (showing ${head.length})` : "") +
            `\n${JSON.stringify(head, null, 2)}`
        );
      }
    ),

    defineTool(
      "columns",
      TIER.READ,
      "List the column names of a RAID table. Use before add_row if you are unsure of the schema.",
      { table: Table },
      async ({ table }) => text(`${table}: ${(await tableColumns(table)).join(", ")}`)
    ),

    defineTool(
      "add_row",
      TIER.ACT,
      "Append a row to a RAID table. Stamps AddedBy=flowie and who asked. Report exactly what you added afterwards.",
      {
        table: Table,
        row: z.record(z.string(), z.string()).describe("column name → value; unknown columns are rejected"),
      },
      async ({ table, row }) => {
        const columns = await tableColumns(table);
        const ctx = currentContext();
        const stamped = stamp(columns, { ...row }, {
          AddedBy: "flowie",
          AddedAt: new Date().toISOString(),
          RequestedBy: ctx.actor,
        });
        await workbookAppend(table, stamped);
        return text(`Added to ${table}: ${JSON.stringify(stamped)}`);
      }
    ),

    defineTool(
      "update_row",
      TIER.ACT,
      "Update fields on one row of a RAID table, addressed by the _index from read_rows. Closing an item means setting Status, not removing the row.",
      {
        table: Table,
        index: z.number().int().min(0).describe("_index from read_rows"),
        fields: z.record(z.string(), z.string()),
      },
      async ({ table, index, fields }) => {
        const columns = await tableColumns(table);
        const ctx = currentContext();
        const patch = stamp(columns, { ...fields }, {
          UpdatedBy: "flowie",
          UpdatedAt: new Date().toISOString(),
          RequestedBy: ctx.actor,
        });
        await workbookUpdate(table, index, patch);
        return text(`Updated ${table} row ${index}: ${JSON.stringify(patch)}`);
      }
    ),

    defineTool(
      "overdue",
      TIER.READ,
      "Everything past its due date across the workplan and the weekly RAID. Use for the brief and for 'what's late?'.",
      { asOf: z.string().optional().describe("ISO date; defaults to today") },
      async ({ asOf }) => {
        const cutoff = asOf ? new Date(asOf) : new Date();
        const out = [];
        for (const table of ["tblWorkplan", "tblWeeklyRAID"]) {
          for (const row of await tableRows(table)) {
            const due = row.Due || row.DueDate || row.Deadline;
            const status = String(row.Status || "").toLowerCase();
            if (!due || ["done", "closed", "cancelled", "canceled"].includes(status)) continue;
            const d = new Date(due);
            if (!Number.isNaN(+d) && d < cutoff) out.push({ table, ...row, _daysLate: Math.floor((cutoff - d) / 86_400_000) });
          }
        }
        out.sort((a, b) => b._daysLate - a._daysLate);
        return text(out.length ? JSON.stringify(out, null, 2) : "Nothing overdue.");
      }
    ),
  ],
});
