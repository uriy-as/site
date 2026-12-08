---
title: "5 Web Scraping Mistakes That Get Your IP Blocked (And How I Fixed Each)"
published: true
description: "Scraping looks easy until you're rate-limited or banned. Five mistakes that cost me weeks — robots.txt, request pacing, backoff, state tracking and alerting — and the fixes I now run in production every day."
tags: python, webdev, webscraping, automation
---

# 5 Web Scraping Mistakes That Get Your IP Blocked (And How I Fixed Each)

Scraping looks easy: `requests.get(url)`, parse the HTML, done.

Then you run it in production, come back the next morning, and find zero rows — or worse, your IP is banned and every other tool you run from the same machine fails too.

I run a price-monitoring scraper that hits 6 public pricing pages once a day, extracts 48 price positions, compares them against the previous snapshot and sends a Telegram alert when something moves more than 5%. It has been running for weeks without a single ban.

None of that worked on the first try. Here are the five mistakes that cost me the most time, and what I changed.

## Mistake 1: Ignoring robots.txt

The first version fetched whatever URL I gave it. That works until you accidentally hammer a path that explicitly says `Disallow`.

Before writing a single request, fetch `/robots.txt` and honour it. It takes a couple of lines and it is the difference between "polite crawler" and "a script a site admin blocks on sight".

Our parser reads `robots.txt` for every domain, respects `Crawl-delay` when it is declared, and skips disallowed paths entirely. If a site says no, we don't scrape it — there are 5 other sources.

**The fix:** fetch and parse `robots.txt` first, cache it per domain, skip what is disallowed. It is the cheapest thing on this list and the one people skip most often.

## Mistake 2: No delay between requests

A tight loop firing 100 requests in 3 seconds is not "fast" — it is a signature. Any WAF with basic rate rules will flag you before you reach row 50.

We put a **2-second pause** between requests. Six pages means about 12 seconds of total runtime. Nobody notices the difference in the report, and the difference in ban risk is enormous.

**The fix:** sleep between requests, even when you are "just testing". Build the delay into the code, not into your intentions. If the site publishes a `Crawl-delay`, use it — it is a hint, not a suggestion.

## Mistake 3: No backoff when you get a 429

Rate limits happen to polite crawlers too. A shared IP, a burst from another job, a temporary limit — you will get a 429 or a 503 eventually.

The bad response to that is retrying immediately, with the same concurrency, until the server gives up on you permanently.

We retry with **exponential backoff**: wait, retry, wait longer, retry again. If it still fails after a few attempts, we log it and move to the next source instead of hammering the same endpoint.

**The fix:** catch 429/503, back off exponentially, cap the retries, and degrade gracefully — a partial run with 5 of 6 sources beats a full run that gets you banned.

## Mistake 4: Not storing the previous state

This one is subtle. You scrape successfully, you get a clean CSV, you're happy — and then someone asks "what changed since last week?" and you have nothing to compare against.

Without previous state you have two bad options: re-derive it from old files (if you kept them), or alert on every tiny difference, which trains you to ignore the alerts.

We keep a `state.json` with the last known values. Each run diffs against it and only reports changes above a **5% threshold**. Small formatting noise and currency rounding disappear; a real price move shows up.

**The fix:** persist the previous snapshot, diff against it, and set a threshold. The threshold matters more than the storage — it is what keeps your signal above the noise.

## Mistake 5: No alerting — data sits in a file nobody opens

A scraper that writes to a CSV and stops is a hobby, not a tool. If nobody looks at the file, the fact that you collected the data has no value.

Ours sends a **Telegram alert only when something real changed** — not on every run, because an alert on every run is an alert you eventually mute. When nothing changed, the run is silent. When a price moves 12%, my phone buzzes.

I also generate a simple HTML report after each run so the full picture is one click away, but the alert is what makes it actionable.

**The fix:** push changes to where you already look. Silence on a clean run is a feature; a notification on a real change is the whole point.

## What actually runs in production

- Fetch `robots.txt` per domain, honour `Disallow` and `Crawl-delay`
- 2-second delay between requests, one source at a time
- Exponential backoff on 429/503, capped retries, skip and continue
- `state.json` diff with a 5% threshold
- Telegram alert only on real changes, HTML report for the full picture
- Retries with logging, so a failed run tells you *which* source failed and why

Total runtime is under a minute a day. The engineering cost was a day; the alternative was a week of debugging bans I brought on myself.

## Wrap-up

Most scraping problems are not parsing problems. Parsing is the easy 10%. The other 90% is behaving like a good citizen: ask politely, wait your turn, remember what you saw last time, and tell someone when something changes.

If you're building your first scraper, fix these five before you write the selector logic. The selectors are the part you'll rewrite anyway.

**What bit you first — the ban, the rate limit, or the silent failure?** I'd like to hear which of these you've already hit.
