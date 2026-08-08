import { test, describe } from 'node:test';
import assert from 'node:assert/strict';
import {
  runQA, normaliseHost, hostMatches, isPreviewHost, normalisePhone, extractPhones,
  parseSitemapLocs, isSitemapIndex, extractTitle, extractMeta, extractCanonical,
  looksClientRendered, robotsBlocksEverything, parseRobotsTxt, renderTeamsCard,
  PASS, WARN, FAIL, INCONCLUSIVE,
} from '../scripts/bot22a-qa.mjs';

// --------------------------------------------------------------- fake network

/**
 * routes: { [exactUrl]: { status?, body?, headers?, url?, throws? } }
 * Matching is exact on purpose — prefix matching would let the "/" route swallow
 * "/sitemap-1.xml" and quietly hide the sitemap-index recursion.
 */
function fakeFetch(routes) {
  return async (url) => {
    const r = Object.prototype.hasOwnProperty.call(routes, url)
      ? routes[url]
      : { status: 404, body: 'Not found' };
    if (r.throws) throw new Error(r.throws);
    return {
      status: r.status ?? 200,
      url: r.url ?? url,
      headers: new Headers(r.headers ?? {}),
      text: async () => r.body ?? '',
    };
  };
}

const goodHome = `<!doctype html><html><head>
  <title>Metal Roofing in Franklin NC | Highlander Roofing</title>
  <meta name="description" content="Standing seam and architectural metal roofing across Franklin, Sylva, Highlands and Cashiers. Free estimates from a local crew.">
  <link rel="canonical" href="https://highlanderroofingnc.com/">
</head><body>
  <h1>Metal roofing built for the mountains</h1>
  <p>Call us at (828) 555-1234. We work across Macon and Jackson counties, and we have been
  putting standing seam roofs on mountain homes for eleven years. Every estimate is free and
  every crew is our own — we do not subcontract the install. Serving Franklin, Sylva,
  Highlands and Cashiers with same-week estimates and a written workmanship warranty.</p>
</body></html>`;

const goodSitemap = `<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://highlanderroofingnc.com/</loc></url>
  <url><loc>https://highlanderroofingnc.com/metal-roofing</loc></url>
  <url><loc>https://highlanderroofingnc.com/franklin-nc</loc></url>
</urlset>`;

const goodRobots = `User-agent: *
Allow: /

Sitemap: https://highlanderroofingnc.com/sitemap.xml`;

const HOST = 'https://highlanderroofingnc.com';
const baseRoutes = {
  [`${HOST}/sitemap.xml`]: { body: goodSitemap },
  [`${HOST}/robots.txt`]: { body: goodRobots },
  [`${HOST}/`]: { body: goodHome },
};

const byId = (report, id) => report.checks.find((c) => c.id === id);

// --------------------------------------------------------------- pure helpers

describe('host helpers', () => {
  test('normaliseHost strips scheme, www and path', () => {
    assert.equal(normaliseHost('https://www.example.com/a/b?c=1'), 'example.com');
    assert.equal(normaliseHost('example.com'), 'example.com');
    assert.equal(normaliseHost('HTTP://WWW.Example.COM'), 'example.com');
    assert.equal(normaliseHost(''), null);
    assert.equal(normaliseHost(null), null);
  });

  test('hostMatches accepts subdomains but not lookalikes', () => {
    assert.ok(hostMatches('example.com', 'example.com'));
    assert.ok(hostMatches('www.example.com', 'example.com'));
    assert.ok(hostMatches('blog.example.com', 'example.com'));
    assert.ok(!hostMatches('notexample.com', 'example.com'));
    assert.ok(!hostMatches('example.com.evil.net', 'example.com'));
  });

  test('isPreviewHost knows the builder hosts', () => {
    assert.ok(isPreviewHost('western-wnc-dominate.lovable.app'));
    assert.ok(isPreviewHost('thing.vercel.app'));
    assert.ok(isPreviewHost('localhost'));
    assert.ok(!isPreviewHost('highlanderroofingnc.com'));
  });
});

describe('phone helpers', () => {
  test('normalisePhone collapses formats to 10 digits', () => {
    assert.equal(normalisePhone('+1 (828) 555-1234'), '8285551234');
    assert.equal(normalisePhone('828.555.1234'), '8285551234');
    assert.equal(normalisePhone('8285551234'), '8285551234');
    assert.equal(normalisePhone(''), null);
  });

  test('extractPhones finds numbers in prose and tel: links', () => {
    const found = extractPhones('<a href="tel:+18285551234">call</a> or 828-555-9999');
    assert.ok(found.includes('8285551234'));
    assert.ok(found.includes('8285559999'));
  });

  test('extractPhones ignores script bodies', () => {
    const found = extractPhones('<script>var id="8285550000";</script><p>828-555-1234</p>');
    assert.deepEqual(found, ['8285551234']);
  });
});

describe('html helpers', () => {
  test('extractTitle collapses whitespace', () => {
    assert.equal(extractTitle('<title>  A\n  B </title>'), 'A B');
    assert.equal(extractTitle('<html></html>'), null);
  });

  test('extractMeta handles both attribute orders', () => {
    assert.equal(extractMeta('<meta name="description" content="x">', 'description'), 'x');
    assert.equal(extractMeta('<meta content="y" name="description">', 'description'), 'y');
  });

  test('extractCanonical reads href', () => {
    assert.equal(extractCanonical('<link rel="canonical" href="https://a.com/">'), 'https://a.com/');
    assert.equal(extractCanonical('<link rel="stylesheet" href="/x.css">'), null);
  });

  test('parseSitemapLocs handles CDATA and whitespace', () => {
    const locs = parseSitemapLocs('<url><loc> <![CDATA[https://a.com/x]]> </loc></url>');
    assert.deepEqual(locs, ['https://a.com/x']);
  });

  test('isSitemapIndex detects an index', () => {
    assert.ok(isSitemapIndex('<sitemapindex xmlns="..."></sitemapindex>'));
    assert.ok(!isSitemapIndex('<urlset></urlset>'));
  });

  test('looksClientRendered spots an empty shell but not a real page', () => {
    assert.ok(looksClientRendered('<html><body><div id="root"></div><script type="module" src="/x.js"></script></body></html>'));
    assert.ok(!looksClientRendered(goodHome));
  });
});

describe('robots.txt parsing', () => {
  test('blanket disallow is caught', () => {
    assert.ok(robotsBlocksEverything('User-agent: *\nDisallow: /'));
  });

  test('a disallow scoped to another agent is not a site block', () => {
    assert.ok(!robotsBlocksEverything('User-agent: BadBot\nDisallow: /\n\nUser-agent: *\nAllow: /'));
  });

  test('Allow: / in the same group re-opens the site', () => {
    assert.ok(!robotsBlocksEverything('User-agent: *\nDisallow: /\nAllow: /'));
  });

  test('comments are stripped and sitemaps collected', () => {
    const { sitemaps } = parseRobotsTxt('# hi\nSitemap: https://a.com/sitemap.xml # main');
    assert.deepEqual(sitemaps, ['https://a.com/sitemap.xml']);
  });
});

// --------------------------------------------------------------- end to end

describe('runQA - a healthy site', () => {
  test('passes every check', async () => {
    const report = await runQA(HOST, {
      fetchImpl: fakeFetch(baseRoutes),
      canonicalPhone: '+1 828 555 1234',
    });
    assert.equal(report.verdict, PASS, JSON.stringify(report.checks, null, 2));
    assert.equal(report.needs_deep_pass, false);
    assert.equal(byId(report, 'sitemap').verdict, PASS);
    assert.equal(byId(report, 'nap').verdict, PASS);
  });
});

describe('runQA - the Highlander bug', () => {
  test('sitemap pointing at the lovable preview host FAILS and names the host', async () => {
    const badSitemap = `<urlset>${Array.from({ length: 227 }, (_, i) =>
      `<url><loc>https://western-wnc-dominate.lovable.app/p${i}</loc></url>`).join('')}</urlset>`;
    const report = await runQA(HOST, {
      fetchImpl: fakeFetch({ ...baseRoutes, [`${HOST}/sitemap.xml`]: { body: badSitemap } }),
    });
    const chk = byId(report, 'sitemap');
    assert.equal(chk.verdict, FAIL);
    assert.match(chk.detail, /western-wnc-dominate\.lovable\.app/);
    assert.match(chk.detail, /227 of 227/);
    assert.match(chk.detail, /builder preview host/);
    assert.equal(report.verdict, FAIL);
  });

  test('a sitemap index whose children are off-host is caught one level down', async () => {
    const index = `<sitemapindex><sitemap><loc>${HOST}/sitemap-1.xml</loc></sitemap></sitemapindex>`;
    const child = `<urlset><url><loc>https://thing.lovable.app/a</loc></url></urlset>`;
    const report = await runQA(HOST, {
      fetchImpl: fakeFetch({
        ...baseRoutes,
        [`${HOST}/sitemap.xml`]: { body: index },
        [`${HOST}/sitemap-1.xml`]: { body: child },
      }),
    });
    assert.equal(byId(report, 'sitemap').verdict, FAIL);
    assert.match(byId(report, 'sitemap').detail, /thing\.lovable\.app/);
  });

  test('an SPA catch-all serving HTML at /sitemap.xml is a FAIL, not a pass', async () => {
    const report = await runQA(HOST, {
      fetchImpl: fakeFetch({ ...baseRoutes, [`${HOST}/sitemap.xml`]: { body: goodHome } }),
    });
    assert.equal(byId(report, 'sitemap').verdict, FAIL);
    assert.match(byId(report, 'sitemap').detail, /not XML/);
  });
});

describe('runQA - indexing blockers', () => {
  test('Disallow: / fails', async () => {
    const report = await runQA(HOST, {
      fetchImpl: fakeFetch({ ...baseRoutes, [`${HOST}/robots.txt`]: { body: 'User-agent: *\nDisallow: /' } }),
    });
    assert.equal(byId(report, 'robots').verdict, FAIL);
  });

  test('meta noindex fails', async () => {
    const html = goodHome.replace('<title>', '<meta name="robots" content="noindex, nofollow"><title>');
    const report = await runQA(HOST, { fetchImpl: fakeFetch({ ...baseRoutes, [`${HOST}/`]: { body: html } }) });
    assert.equal(byId(report, 'indexability').verdict, FAIL);
  });

  test('X-Robots-Tag: noindex header fails even with clean HTML', async () => {
    const report = await runQA(HOST, {
      fetchImpl: fakeFetch({ ...baseRoutes, [`${HOST}/`]: { body: goodHome, headers: { 'x-robots-tag': 'noindex' } } }),
    });
    assert.equal(byId(report, 'indexability').verdict, FAIL);
  });

  test('robots.txt Sitemap: on the wrong host fails', async () => {
    const report = await runQA(HOST, {
      fetchImpl: fakeFetch({
        ...baseRoutes,
        [`${HOST}/robots.txt`]: { body: 'User-agent: *\nAllow: /\nSitemap: https://thing.lovable.app/sitemap.xml' },
      }),
    });
    assert.equal(byId(report, 'robots').verdict, FAIL);
  });
});

describe('runQA - metadata', () => {
  test('placeholder title fails', async () => {
    const html = goodHome.replace(/<title>.*?<\/title>/, '<title>lovable-generated-site</title>');
    const report = await runQA(HOST, { fetchImpl: fakeFetch({ ...baseRoutes, [`${HOST}/`]: { body: html } }) });
    assert.equal(byId(report, 'title').verdict, FAIL);
  });

  test('canonical on the preview host fails', async () => {
    const html = goodHome.replace('https://highlanderroofingnc.com/', 'https://western-wnc-dominate.lovable.app/');
    const report = await runQA(HOST, { fetchImpl: fakeFetch({ ...baseRoutes, [`${HOST}/`]: { body: html } }) });
    assert.equal(byId(report, 'canonical').verdict, FAIL);
    assert.match(byId(report, 'canonical').detail, /builder preview host/);
  });

  test('missing canonical on a server-rendered page fails', async () => {
    const html = goodHome.replace(/<link rel="canonical"[^>]*>/, '');
    const report = await runQA(HOST, { fetchImpl: fakeFetch({ ...baseRoutes, [`${HOST}/`]: { body: html } }) });
    assert.equal(byId(report, 'canonical').verdict, FAIL);
  });
});

describe('runQA - the INCONCLUSIVE contract', () => {
  const shell = `<!doctype html><html><head></head><body>
    <div id="root"></div><script type="module" src="/assets/index.js"></script></body></html>`;

  test('a client-rendered shell yields INCONCLUSIVE, never PASS, on meta checks', async () => {
    const report = await runQA(HOST, { fetchImpl: fakeFetch({ ...baseRoutes, [`${HOST}/`]: { body: shell } }) });
    assert.equal(report.client_rendered, true);
    for (const id of ['title', 'description', 'canonical']) {
      assert.equal(byId(report, id).verdict, INCONCLUSIVE, `${id} must not claim a verdict it cannot test`);
    }
    assert.equal(report.verdict, INCONCLUSIVE);
    assert.equal(report.needs_deep_pass, true);
  });

  test('a real sitemap failure still outranks INCONCLUSIVE on a shell', async () => {
    const report = await runQA(HOST, {
      fetchImpl: fakeFetch({
        ...baseRoutes,
        [`${HOST}/`]: { body: shell },
        [`${HOST}/sitemap.xml`]: { body: '<urlset><url><loc>https://x.lovable.app/</loc></url></urlset>' },
      }),
    });
    assert.equal(report.verdict, FAIL);
  });

  test('no phone supplied means INCONCLUSIVE, not PASS', async () => {
    const report = await runQA(HOST, { fetchImpl: fakeFetch(baseRoutes) });
    assert.equal(byId(report, 'nap').verdict, INCONCLUSIVE);
  });
});

describe('runQA - NAP', () => {
  test('a different phone on the page warns and prints both numbers', async () => {
    const report = await runQA(HOST, { fetchImpl: fakeFetch(baseRoutes), canonicalPhone: '828-555-0000' });
    const chk = byId(report, 'nap');
    assert.equal(chk.verdict, WARN);
    assert.match(chk.detail, /8285551234/);
    assert.match(chk.detail, /8285550000/);
  });
});

describe('runQA - transport', () => {
  test('an unreachable homepage fails rather than throwing', async () => {
    const report = await runQA(HOST, {
      fetchImpl: fakeFetch({ ...baseRoutes, [`${HOST}/`]: { throws: 'ECONNREFUSED' } }),
    });
    assert.equal(byId(report, 'homepage').verdict, FAIL);
    assert.equal(report.verdict, FAIL);
  });

  test('a 404 homepage fails', async () => {
    const report = await runQA(HOST, {
      fetchImpl: fakeFetch({ ...baseRoutes, [`${HOST}/`]: { status: 404, body: 'nope' } }),
    });
    assert.equal(byId(report, 'homepage').verdict, FAIL);
  });

  test('an unfetchable homepage makes HTML checks INCONCLUSIVE, not FAIL', async () => {
    const report = await runQA(HOST, {
      fetchImpl: fakeFetch({ ...baseRoutes, [`${HOST}/`]: { status: 403, body: '' } }),
      canonicalPhone: '828-555-1234',
    });
    assert.equal(byId(report, 'homepage').verdict, FAIL);
    for (const id of ['title', 'description', 'canonical', 'indexability', 'nap']) {
      const chk = byId(report, id);
      assert.equal(chk.verdict, INCONCLUSIVE, `${id} must not claim a verdict about a page it never saw`);
      assert.match(chk.detail, /not retrieved/);
    }
  });

  test('--production-domain overrides the host derived from the URL', async () => {
    const report = await runQA('https://staging.highlanderroofingnc.com', {
      productionDomain: 'highlanderroofingnc.com',
      fetchImpl: fakeFetch({
        'https://staging.highlanderroofingnc.com/sitemap.xml': { body: goodSitemap },
        'https://staging.highlanderroofingnc.com/robots.txt': { body: goodRobots },
        'https://staging.highlanderroofingnc.com/': { body: goodHome },
      }),
    });
    assert.equal(report.production_domain, 'highlanderroofingnc.com');
    assert.equal(byId(report, 'sitemap').verdict, PASS);
  });
});

describe('renderTeamsCard', () => {
  test('lists only the non-passing checks', async () => {
    const report = await runQA(HOST, {
      fetchImpl: fakeFetch({ ...baseRoutes, [`${HOST}/robots.txt`]: { body: 'User-agent: *\nDisallow: /' } }),
    });
    const card = renderTeamsCard(report);
    assert.match(card, /robots\.txt/);
    assert.ok(!card.includes('Indexability'), 'passing checks should not clutter the card');
  });
});
