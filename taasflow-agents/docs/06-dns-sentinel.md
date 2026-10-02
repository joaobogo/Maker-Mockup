# BOT-06 · DNS Sentinel

**Pure PA — no model call** · every 30 minutes

Polls DNS for every domain you own, compares against a stored baseline, and
pages you when something changes.

| | |
|---|---|
| Connections | SharePoint · Teams · HTTP |
| Rubric | none |
| Runtime cost | ≈ zero |

> **Build this one first.** No rubric, no model, no Excel, no dedupe — three
> connections and a comparison. It exercises the SharePoint state pattern
> and the Teams alert path that every other bot depends on, and it is the
> only bot in Part 1 that pays for itself the first time it fires.
>
> This flow would have turned the Aug 6 `taasflow.com` outage from ~12
> silent hours into a 30-minute page.

---

## Trigger

**Recurrence** — interval 30, frequency Minute. No timezone or day
restrictions: DNS breaks at 03:00 on a Sunday.

---

## 1 · Domains

**SharePoint · Get items** → list `Domains`, top 100.

Add every domain you are responsible for, client domains included. The bot
costs nothing per domain and the client whose MX you are not watching is the
one that will break.

---

## 2 · Apply to each domain × each type

**Apply to each** over the domains, then a nested **Apply to each** over a
**Compose** array:

```
["MX", "NS", "TXT", "A"]
```

Set **concurrency 1 on the outer loop** — this loop writes to AgentState,
and parallel SharePoint item creates on first run will produce duplicate
baseline rows.

### 2a · Resolve

**HTTP**

```
Method: GET
URI: https://dns.google/resolve?name=@{items('For_each_domain')?['Title']}&type=@{items('For_each_type')}
```

Use the premium HTTP action. You have the licence for the rest of the fleet
anyway, and the alternative connectors add auth you do not need here.

Set **Settings → Retry Policy → Exponential, count 2**. A single failed
resolve should not page you; two in a row is worth knowing about.

### 2b · Normalise

The whole flow turns on this being stable. DNS answers come back in
arbitrary order, and an unsorted comparison will page you every 30 minutes
forever.

**Select** `Extract_data`:

```
From:   @coalesce(body('HTTP')?['Answer'], json('[]'))
Map:    @item()?['data']
```

**Compose** `Current`:

```
@{join(sort(body('Extract_data')), '|')}
```

`sort()` is the load-bearing function here. Also note `coalesce` — a domain
with no TXT records returns no `Answer` key at all, and without the fallback
the Select throws.

> **TTL and case.** Some resolvers vary the case of MX targets and the
> trailing dot. If you get false alerts in the first day, add
> `toLower(replace(item()?['data'], '.|', '|'))` into the Select mapping and
> re-baseline. Normalise first, alert second.

### 2c · Compare to baseline

**Compose** `StateKey`:

```
dns-@{items('For_each_domain')?['Title']}-@{items('For_each_type')}
```

**SharePoint · Get items** → `AgentState`, filter
`Title eq '@{outputs('StateKey')}'`, top 1.

**Condition — first run?**

```
@empty(body('Get_baseline')?['value'])
```

True → **SharePoint · Create item** with Title = `StateKey`, Value =
`outputs('Current')`. **No alert.** Seeding a baseline is not a change, and
a first run that pages you for every record of every domain is a first run
that gets the flow turned off.

False → **Condition**:

```
@not(equals(outputs('Current'),
            first(body('Get_baseline')?['value'])?['Value']))
```

### 2d · Alert

Inside the change branch, **Condition** on the MX-gone case:

```
@and(equals(items('For_each_type'), 'MX'), empty(outputs('Current')))
```

**True — email is down:**

```
🚨 @{items('For_each_domain')?['Title']} MX RECORDS GONE — email down.

Fix: registrar → DNS → MX record
  @{replace(items('For_each_domain')?['Title'], '.', '-')}.mail.protection.outlook.com
  priority 0

Was: @{first(body('Get_baseline')?['value'])?['Value']}
```

**False — ordinary drift:**

```
@{items('For_each_domain')?['Title']} @{items('For_each_type')} changed
  was: @{first(body('Get_baseline')?['value'])?['Value']}
  now: @{outputs('Current')}
```

Send it to both:

- **Teams · Post message in a chat with Flow bot** → `@parameters('taas_JohnUpn')`
- **HTTP** → `POST https://slack.com/api/chat.postMessage`, Bearer token,
  body `{"channel":"#alerts","text":"..."}`

Two channels because this is the alert that matters at 03:00 and Teams push
notifications are not reliable enough to be the only path.

### 2e · Record the drift — do not overwrite the baseline

**SharePoint · Create or Update item** → key `dns-{domain}-{type}-drift`,
Value = `outputs('Current')`.

The baseline stays until you explicitly accept it. This is what stops the
flow alerting once and then treating the broken state as normal — the
opposite behaviour, where drift silently becomes the new baseline, is how
monitoring systems lie to you.

The cost is that an unaccepted change re-alerts every 30 minutes. That is
intended. Accept it or fix it.

---

## 3 · BOT-06b Accept

Separate flow. **Trigger: Manually trigger a flow**, with two text inputs:
`Domain` and `Type`. It appears as a button in the Power Automate mobile app.

1. **SharePoint Get items** → `dns-{Domain}-{Type}-drift`
2. **SharePoint Update item** → `dns-{Domain}-{Type}`, Value = the drift value
3. **SharePoint Update item** → clear the drift key
4. **Teams** confirm: `baseline accepted for {Domain} {Type}`
5. AgentLog row

One tap after an intentional DNS change. Build it at the same time as Bot 6
— without it, your first legitimate DNS change gives you a 30-minute alarm
you can only silence by turning the flow off.

---

## 4 · Monday-only branch: expiry

**Condition** — run this section only when it is Monday and early:

```
@and(equals(dayOfWeek(convertFromUtc(utcNow(),'E. South America Standard Time')), 1),
     less(int(convertFromUtc(utcNow(),'E. South America Standard Time','HH')), 1))
```

**HTTP** → `GET https://rdap.org/domain/@{items('For_each_domain')?['Title']}`

**Filter array** on `body('HTTP')?['events']` where
`@equals(item()?['eventAction'], 'expiration')`, then:

```
@less(sub(ticks(first(body('Filter_expiry'))?['eventDate']), ticks(utcNow())),
      mul(30, 864000000000))
```

→ alert: `⚠️ {domain} expires {date} — under 30 days`.

Auto-renew fails silently more often than it should, usually because of an
expired card. Thirty days is enough warning to fix a payment method without
drama.

> **TLS expiry is not covered.** Power Automate cannot run `openssl`, and
> there is no native cert-inspection action. Options: skip it (Microsoft and
> GoDaddy auto-renew cover most of your surface), or add an HTTP call to a
> cert-info API later and compare `valid_to` the same way as the RDAP check
> above. Skipping is defensible; pretending it is covered is not.

---

## 5 · Log

One **AgentLog** row per run: Bot `BOT-06`, Status `ok`, Summary
`N domains × 4 types · M changes`.

At 48 runs a day this list grows fast. Either log only when `M > 0`, or set
a view filter and clear the list monthly. Logging only on change is the
better default here — the run history in Power Automate already tells you
the flow is alive.

---

## Cost

No model calls. The only spend is Power Automate action consumption, which
is covered by the premium licence you already hold for the rest of the
fleet. Run it every 30 minutes and do not think about it again.
