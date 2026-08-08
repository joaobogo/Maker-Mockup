# audit.jq — Stage 1 of Bot 3 (Weekly RAID Review).
#
# Deterministic hygiene checks over a RAID workbook export. No model involved:
# same input + same "now" must always produce the same bytes out, because the
# health score is compared week over week.
#
# Invoked by scripts/raid-audit.sh as:
#   jq -n -f audit.jq \
#      --slurpfile wbf workbook.json --slurpfile cfgf raid.config.json \
#      --slurpfile statef state/status-snapshots.json \
#      --arg now 2026-08-10 --arg nowiso 2026-08-10T11:00:00Z
#
# Emits the audit object plus a "_next_state" key; the shell peels _next_state
# off into state/ and writes the rest to /tmp/audit.json.

($wbf[0])                as $wb
| ($cfgf[0])             as $cfg
| ($statef[0] // {})     as $state

# ── string / date helpers ───────────────────────────────────────────────────
| def trim:
    if . == null then ""
    else (tostring | sub("^[ \t\r\n]+"; "") | sub("[ \t\r\n]+$"; ""))
    end;

  # Field accessor: always a trimmed string, never null.
  def f($k): (.[$k] // "") | trim;

  # Normalise any date-ish value to YYYY-MM-DD, or "" if it isn't one.
  # Everything downstream compares dates as strings, which is safe for this
  # format and sidesteps timezone drift entirely.
  def dt: trim | .[0:10] | if test("^[0-9]{4}-[0-9]{2}-[0-9]{2}$") then . else "" end;

  def epochd: strptime("%Y-%m-%d") | mktime | (. / 86400) | floor;
  def days_since($d): ($now | epochd) - ($d | epochd);

  # Monday of the week containing $now. 1970-01-01 was a Thursday (index 3).
  def week_of:
    ($now | epochd) as $e
    | (($e + 3) % 7) as $dow
    | (($e - $dow) * 86400) | strftime("%Y-%m-%d");

# ── row model ───────────────────────────────────────────────────────────────
# Flatten every tab into one list, stamping each row with the tab it came from.
  def rows: [ $wb.tabs | to_entries[] | .key as $t | .value[] | . + {Tab: $t} ];

  def rkey: f("Tab") + ":" + f("Id");

  def is_open:
    (f("Status") | ascii_downcase) as $st
    | ($cfg.closed_statuses | map(ascii_downcase) | index($st)) == null;

  def is_crm: (f("Tab") | ascii_downcase) == ($cfg.crm_tab | ascii_downcase);

  def canon_owner:
    f("Owner") as $o
    | if $o == "" then "unassigned"
      else (($cfg.owner_aliases // {})[$o | ascii_downcase]) // $o
      end;

  # Cross-tab links, as a list of ids this row points at.
  def refs:
    (.Refs // .Ref // [])
    | (if type == "array" then . else (tostring | split(",")) end)
    | map(trim) | map(select(. != ""));

# ── enrichment: when did this row last actually change? ─────────────────────
# Priority: an explicit LastModified beats our own snapshot, which beats
# AddedAt. The signature is what "changed" means here — status, owner or due
# date moving. Item text edits are deliberately not counted as movement.
  def enriched:
    [ rows[]
      | . as $r
      | ($r | rkey)                                as $k
      | ($r.LastModified | dt)                     as $lm
      | ($r.AddedAt | dt)                          as $added
      | (($r | f("Status")) + "|" + ($r | f("Owner")) + "|" + ($r.DueDate | dt)) as $sig
      | ($state[$k] // null)                       as $snap
      | ( if $lm != "" then $lm
          elif ($snap != null and $snap.sig == $sig and ($snap.since | dt) != "")
            then ($snap.since | dt)
          elif $added != "" then $added
          else $now
          end )                                    as $since0
      | (if $since0 > $now then $now else $since0 end) as $since
      | $r + { _key: $k, _sig: $sig, _since: $since, _idle: days_since($since) }
    ];

# ── finding constructor ─────────────────────────────────────────────────────
# severity_hint is a nudge for Stage 2, not a verdict. Client-facing and
# risk-tab rows outrank internal chores of the same kind — that is the whole
# "rank by consequence, not count" instruction expressed as data.
  def sev($code):
    (($cfg.severity_base[$code]) // 2)
    + (if f("Tab") == ($cfg.risk_tab // "Risks") then 1 else 0 end)
    + (if f("Client") != "" then 1 else 0 end);

  def finding($code; $detail):
    { code:          $code,
      severity_hint: sev($code),
      tab:           f("Tab"),
      id:            f("Id"),
      item:          f("Item"),
      owner:         canon_owner,
      client:        f("Client"),
      status:        f("Status"),
      due_date:      (.DueDate | dt),
      idle_days:     (._idle // null),
      detail:        $detail };

# ── fuzzy duplicate helpers ─────────────────────────────────────────────────
  def toks:
    ascii_downcase | gsub("[^a-z0-9]+"; " ") | split(" ")
    | map(select(length > 2)) | unique;

  def jac($a; $b):
    (($a - ($a - $b)) | length) as $i
    | ((($a + $b) | unique) | length) as $u
    | (if $u == 0 then 0 else ($i / $u) end);

# ── run the checks ──────────────────────────────────────────────────────────
  enriched as $E
| ($E | map(select(is_open))) as $OPEN
| (($cfg.not_duplicates // []) | map(sort | join("|"))) as $ndpairs

# 1. owner blank on an open item
| ( $OPEN | map(select(f("Owner") == ""))
          | map(finding("UNOWNED"; "Open item with nobody on it.")) ) as $unowned

# 2. due date blank on open items (CRM runs on NextTouch instead)
| ( $OPEN | map(select(is_crm | not))
          | map(select((.DueDate | dt) == ""))
          | map(finding("UNDATED"; "Open item with no due date.")) ) as $undated

# 3. due date past AND status still open
| ( $OPEN | map(select((.DueDate | dt) != "" and (.DueDate | dt) < $now))
          | map(finding("OVERDUE";
              "Due " + (.DueDate | dt) + " ("
              + (days_since(.DueDate | dt) | tostring) + "d ago), still \""
              + f("Status") + "\".")) ) as $overdue

# 4. status unchanged >= stale_days
| ( $OPEN | map(select(._idle >= $cfg.stale_days))
          | map(finding("STALE";
              "No status/owner/date movement in " + (._idle | tostring)
              + " days (since " + ._since + ").")) ) as $stale

# 5. done here, but a linked row in another tab still says open
| ( [ range(0; ($E | length)) as $i
      | range($i + 1; ($E | length)) as $j
      | { a: $E[$i], b: $E[$j] } as $p
      | select( ((($p.a | refs) | index($p.b | f("Id"))) != null)
             or ((($p.b | refs) | index($p.a | f("Id"))) != null)
             or ((($p.a | f("Id")) == ($p.b | f("Id")))
                 and (($p.a | f("Tab")) != ($p.b | f("Tab")))) )
      | select(($p.a | is_open) != ($p.b | is_open))
      | (if ($p.a | is_open) then { done: $p.b, open: $p.a }
                             else { done: $p.a, open: $p.b } end) as $q
      | $q.done
      | finding("CONTRADICTION";
          "Closed as \"" + f("Status") + "\" here, but linked row "
          + ($q.open | f("Id")) + " in " + ($q.open | f("Tab"))
          + " is still \"" + ($q.open | f("Status")) + "\".")
    ] ) as $contradiction

# 6. CRM rows whose NextTouch has slipped into the past
| ( $OPEN | map(select(is_crm))
          | map(select((.NextTouch | dt) != "" and (.NextTouch | dt) < $now))
          | map(finding("CRM_OVERDUE";
              "NextTouch was " + (.NextTouch | dt) + " ("
              + (days_since(.NextTouch | dt) | tostring) + "d ago).")) ) as $crm_overdue

# 7. duplicate-looking rows: same client, similar item text
| ( [ ($OPEN | map(select(f("Client") != "")))
      | group_by(f("Client") | ascii_downcase)[] as $g
      | range(0; ($g | length)) as $i
      | range($i + 1; ($g | length)) as $j
      | { a: $g[$i], b: $g[$j] } as $p
      | select(($ndpairs | index([($p.a | f("Id")), ($p.b | f("Id"))] | sort | join("|"))) == null)
      | jac(($p.a | f("Item") | toks); ($p.b | f("Item") | toks)) as $sim
      | select($sim >= $cfg.duplicate_threshold)
      | $p.a
      | finding("DUPLICATE";
          "Looks like a duplicate of " + ($p.b | f("Id")) + " in "
          + ($p.b | f("Tab")) + " — \"" + ($p.b | f("Item")) + "\" ("
          + (($sim * 100) | floor | tostring) + "% token overlap).")
    ] ) as $duplicate

# ── assemble ────────────────────────────────────────────────────────────────
| ( $unowned + $undated + $overdue + $stale
    + $contradiction + $crm_overdue + $duplicate ) as $all_unsorted

| ( $all_unsorted
    | sort_by([(- .severity_hint), .code, .tab, .id]) ) as $findings

| ( $stale | map(select(.tab == ($cfg.risk_tab // "Risks"))) ) as $stale_risks

| ( 100
    - 2 * ($unowned | length)
    - 1 * ($undated | length)
    - 3 * ($stale_risks | length) ) as $raw_score

| ( (($cfg.owners // []) | map({ key: ., value: 0 }) | from_entries)
    + { unassigned: 0 }
    + ($findings | group_by(.owner)
                 | map({ key: .[0].owner, value: length })
                 | from_entries) ) as $by_owner

# Health column write-back values. Deterministic and ordered by how much the
# flag should pull someone's attention: no owner beats late beats stalled.
| ( [ $E[]
      | { tab:  f("Tab"),
          id:   f("Id"),
          flag: ( if (is_open | not) then "OK"
                  elif f("Owner") == "" then "UNOWNED"
                  elif ((.DueDate | dt) != "" and (.DueDate | dt) < $now) then "OVERDUE"
                  # A CRM row's NextTouch is its due date by another name.
                  elif (is_crm and (.NextTouch | dt) != "" and (.NextTouch | dt) < $now)
                    then "OVERDUE"
                  elif ._idle >= $cfg.stale_days then "STALE"
                  else "OK" end ) }
    ] | sort_by([.tab, .id]) ) as $health_flags

| { generated_at: $nowiso,
    today:        $now,
    week_of:      week_of,
    source:       ($wb.source // "unknown"),
    row_count:    ($E | length),
    open_count:   ($OPEN | length),

    score:  (if $raw_score < 0 then 0 elif $raw_score > 100 then 100 else $raw_score end),
    score_inputs: { unowned:     ($unowned | length),
                    undated:     ($undated | length),
                    stale_risks: ($stale_risks | length),
                    formula:     "100 - 2*unowned - 1*undated - 3*stale_risks" },

    counts: { unowned:       ($unowned | length),
              undated:       ($undated | length),
              overdue:       ($overdue | length),
              stale:         ($stale | length),
              stale_risks:   ($stale_risks | length),
              contradiction: ($contradiction | length),
              crm_overdue:   ($crm_overdue | length),
              duplicate:     ($duplicate | length),
              total:         ($findings | length) },

    by_owner: $by_owner,

    untouched_risks: ( $stale
                       | map(select(.tab == ($cfg.risk_tab // "Risks")
                                    and .idle_days >= $cfg.untouched_days))
                       | sort_by(- .idle_days) ),

    findings:      $findings,
    health_flags:  $health_flags,

    _next_state: ( $E | map({ key: ._key, value: { sig: ._sig, since: ._since } })
                      | from_entries ) }
