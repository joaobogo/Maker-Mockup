/**
 * Bot 21 — Ad Watchdog · Google Ads Script
 * ----------------------------------------------------------------------------
 * Posts yesterday's numbers to the Power Automate webhook once a day. Scripts are
 * copy-paste and need no developer token, no OAuth app, and no approval process —
 * which is the entire reason this bot skips the Google Ads API.
 *
 * SETUP (per account, ~2 minutes)
 *   1. Google Ads → Tools & Settings → Bulk Actions → Scripts → + New script
 *   2. Paste this file. Set WEBHOOK_URL and SHARED_SECRET below.
 *   3. Authorize → Preview → Run. Then schedule: Daily, 07:00 account time.
 *
 * MCC SETUP (recommended once you pass ~4 accounts)
 *   Put this in the manager account as an "Account script" and set IS_MCC = true.
 *   One script, one schedule, every account — instead of N copies to keep in sync.
 *
 * The book's version was 15 lines. This one adds the things that bite in month two:
 * retries, a shared secret, currency, campaign-level detail, budget-capped detection,
 * conversion-lag honesty, and a payload version so the flow can evolve without
 * breaking every account at once.
 */

// ============================ CONFIGURE ME ==================================
var WEBHOOK_URL   = 'PA_WEBHOOK_URL';        // taasflow_Bot21WebhookUrl
var SHARED_SECRET = 'CHANGE_ME';             // must equal taasflow_Bot21Secret in PA
var IS_MCC        = false;                   // true when installed on a manager account
var ACCOUNT_LABEL = '';                      // MCC only: restrict to accounts with this label
var CLIENT_SLUG   = '';                      // optional: matches Clients.Slug for RAID context
// ============================================================================

var PAYLOAD_VERSION = 2;
var DATE_RANGE = 'YESTERDAY';
var MAX_ATTEMPTS = 3;

function main() {
  if (IS_MCC) {
    runAcrossMcc();
  } else {
    var payload = collect(AdsApp.currentAccount());
    send(payload);
  }
}

// --------------------------------------------------------------------- MCC

function runAcrossMcc() {
  var selector = AdsManagerApp.accounts();
  if (ACCOUNT_LABEL) selector = selector.withCondition("LabelNames CONTAINS '" + ACCOUNT_LABEL + "'");
  var accounts = selector.get();
  var batch = [];
  var failures = [];

  while (accounts.hasNext()) {
    var account = accounts.next();
    AdsManagerApp.select(account);
    try {
      batch.push(collect(account));
    } catch (e) {
      // One broken account must not stop the other nineteen from reporting.
      failures.push({ account: account.getName(), error: String(e) });
      Logger.log('FAILED ' + account.getName() + ': ' + e);
    }
  }

  for (var i = 0; i < batch.length; i++) send(batch[i]);
  if (failures.length) {
    send({
      version: PAYLOAD_VERSION, secret: SHARED_SECRET, kind: 'collection_error',
      date: yesterdayIso(), failures: failures
    });
  }
}

// ----------------------------------------------------------------- collect

function collect(account) {
  var stats = account.getStatsFor(DATE_RANGE);
  var currency = account.getCurrencyCode();

  return {
    version: PAYLOAD_VERSION,
    secret: SHARED_SECRET,
    kind: 'daily',
    date: yesterdayIso(),
    account: account.getName(),
    account_id: account.getCustomerId(),
    client_slug: CLIENT_SLUG,
    currency: currency,
    timezone: account.getTimeZone(),

    cost: round2(stats.getCost()),
    clicks: stats.getClicks(),
    impressions: stats.getImpressions(),
    conversions: round2(stats.getConversions()),
    conversion_value: round2(safe(function () { return stats.getConversionValue(); }, 0)),
    ctr: round4(stats.getCtr()),

    campaigns: campaignRows(),
    disapproved: disapprovedAds(),
    budget_capped: budgetCappedCampaigns(),
    zero_impression_campaigns: zeroImpressionCampaigns(),

    // Conversions for "yesterday" are incomplete for any account with a real
    // consideration cycle. PA uses this to soften conversion-drop alerts on
    // accounts where the lag window is long.
    conversion_lag_warning: true
  };
}

function campaignRows() {
  var rows = [];
  var it = AdsApp.campaigns()
    .withCondition('campaign.status = ENABLED')
    .forDateRange(DATE_RANGE)
    .get();
  while (it.hasNext()) {
    var c = it.next();
    var s = c.getStatsFor(DATE_RANGE);
    if (s.getImpressions() === 0 && s.getCost() === 0) continue;   // keep the payload small
    rows.push({
      name: c.getName(),
      cost: round2(s.getCost()),
      clicks: s.getClicks(),
      impressions: s.getImpressions(),
      conversions: round2(s.getConversions())
    });
  }
  rows.sort(function (a, b) { return b.cost - a.cost; });
  return rows.slice(0, 25);
}

function disapprovedAds() {
  var out = [];
  var seen = {};
  var it = AdsApp.ads()
    .withCondition('ad_group_ad.policy_summary.approval_status != APPROVED')
    .withCondition('campaign.status = ENABLED')
    .withCondition('ad_group.status = ENABLED')
    .get();
  while (it.hasNext()) {
    var ad = it.next();
    var campaign = safe(function () { return ad.getCampaign().getName(); }, 'unknown');
    var adGroup = safe(function () { return ad.getAdGroup().getName(); }, 'unknown');
    var key = campaign + '|' + adGroup;
    if (seen[key]) { seen[key].count++; continue; }
    seen[key] = { campaign: campaign, ad_group: adGroup, count: 1 };
    out.push(seen[key]);
    if (out.length >= 40) break;
  }
  return out;
}

/**
 * A campaign that spent its whole budget is not necessarily a problem — but a campaign
 * that has been budget-capped every day for a week is money left on the table, and it
 * also explains a flat spend line that would otherwise look healthy.
 */
function budgetCappedCampaigns() {
  var out = [];
  var it = AdsApp.campaigns().withCondition('campaign.status = ENABLED').forDateRange(DATE_RANGE).get();
  while (it.hasNext()) {
    var c = it.next();
    var spend = c.getStatsFor(DATE_RANGE).getCost();
    var budget = safe(function () { return c.getBudget().getAmount(); }, 0);
    if (budget > 0 && spend >= budget * 0.95) {
      out.push({ name: c.getName(), spend: round2(spend), budget: round2(budget) });
    }
  }
  return out;
}

/** An enabled campaign with zero impressions yesterday is usually a broken thing. */
function zeroImpressionCampaigns() {
  var out = [];
  var it = AdsApp.campaigns().withCondition('campaign.status = ENABLED').forDateRange(DATE_RANGE).get();
  while (it.hasNext()) {
    var c = it.next();
    if (c.getStatsFor(DATE_RANGE).getImpressions() === 0) out.push(c.getName());
    if (out.length >= 20) break;
  }
  return out;
}

// -------------------------------------------------------------------- send

function send(payload) {
  if (WEBHOOK_URL === 'PA_WEBHOOK_URL') {
    Logger.log('WEBHOOK_URL is not configured — nothing sent. Payload was:\n' + JSON.stringify(payload, null, 2));
    return;
  }

  var options = {
    method: 'post',
    contentType: 'application/json',
    payload: JSON.stringify(payload),
    muteHttpExceptions: true
  };

  for (var attempt = 1; attempt <= MAX_ATTEMPTS; attempt++) {
    try {
      var res = UrlFetchApp.fetch(WEBHOOK_URL, options);
      var code = res.getResponseCode();
      if (code >= 200 && code < 300) {
        Logger.log('posted ' + (payload.account || payload.kind) + ' (' + code + ')');
        return;
      }
      // 4xx other than 429 will not fix themselves — stop burning the quota.
      if (code >= 400 && code < 500 && code !== 429) {
        Logger.log('permanent failure ' + code + ': ' + res.getContentText().slice(0, 300));
        return;
      }
      Logger.log('attempt ' + attempt + ' got ' + code);
    } catch (e) {
      Logger.log('attempt ' + attempt + ' threw: ' + e);
    }
    if (attempt < MAX_ATTEMPTS) Utilities.sleep(2000 * Math.pow(2, attempt - 1));
  }
  Logger.log('GAVE UP after ' + MAX_ATTEMPTS + ' attempts for ' + (payload.account || payload.kind));
}

// ----------------------------------------------------------------- helpers

function yesterdayIso() {
  var tz = AdsApp.currentAccount().getTimeZone();
  var d = new Date();
  d.setDate(d.getDate() - 1);
  return Utilities.formatDate(d, tz, 'yyyy-MM-dd');
}

function safe(fn, fallback) {
  try { var v = fn(); return (v === null || v === undefined) ? fallback : v; }
  catch (e) { return fallback; }
}

function round2(n) { return Math.round((Number(n) || 0) * 100) / 100; }
function round4(n) { return Math.round((Number(n) || 0) * 10000) / 10000; }

/* ---------------------------------------------------------------------------
 * LSA ACCOUNTS (Local Services Ads — Luke's, and most home-services clients)
 *
 * LSA has no Scripts support and no comparable API surface. The book's answer stands:
 * a weekly Microsoft Form with four fields (account, week ending, spend, leads) POSTs
 * to the same webhook with kind:"lsa_weekly". The PA flow runs the same threshold
 * checks against a 4-week trailing average instead of a 7-day one.
 *
 * It is a worse instrument. It is also the difference between noticing a dead LSA
 * account in seven days instead of at the monthly review.
 * ------------------------------------------------------------------------- */
