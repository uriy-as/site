# -*- coding: utf-8 -*-
"""GSC URL Inspection: статус индексации указанных URL.

Использует сервис-аккаунт из секрета GA_SERVICE_KEY (тот же, что у gsc-report.yml).
Scope: webmasters.readonly; при отказе — повтор с полным scope webmasters.

Usage: python gsc_inspect.py /tmp/ga-key.json
URLs берутся из переменной GSC_URLS (через запятую или с новой строки).
"""
import io
import json
import os
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import jwt
import requests

KEY_FILE = sys.argv[1] if len(sys.argv) > 1 else "/tmp/ga-key.json"
SITE = os.environ.get("GSC_SITE", "sc-domain:uriy-as.org")
URLS_RAW = os.environ.get("GSC_URLS", "")
TOKEN_URL = "https://oauth2.googleapis.com/token"
INSPECT = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"
SCOPES = [
    "https://www.googleapis.com/auth/webmasters.readonly",
    "https://www.googleapis.com/auth/webmasters",
]


def token(sa, scope):
    now = int(time.time())
    signed = jwt.encode(
        {"iss": sa["client_email"], "scope": scope, "aud": TOKEN_URL,
         "iat": now, "exp": now + 3600},
        sa["private_key"], algorithm="RS256", headers={"typ": "JWT"},
    )
    r = requests.post(
        TOKEN_URL,
        data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
              "assertion": signed},
        timeout=20,
    )
    if r.status_code != 200:
        return None, "TOKEN_HTTP_%s %s" % (r.status_code, r.text[:200])
    return r.json().get("access_token"), None


sa = json.load(open(KEY_FILE, encoding="utf-8"))
print("SITE", SITE)
print("SA_EMAIL", sa.get("client_email"))

tok, err = token(sa, SCOPES[0])
if tok is None:
    print("scope readonly failed:", err)
    tok, err = token(sa, SCOPES[1])
    if tok is None:
        print("OAUTH_ERROR", err)
        raise SystemExit(1)
    print("using scope:", SCOPES[1])

DEFAULT_URLS = [
    # 4 приоритетных URL (проверка 22.11)
    "https://uriy-as.org/landing-page-pod-klyuch.html",
    "https://uriy-as.org/dorabotka-sayta.html",
    "https://uriy-as.org/telegram-mini-app.html",
    "https://uriy-as.org/en/blog/how-much-website-maintenance-cost.html",
    # отдельные проверки
    "https://uriy-as.org/en/privacy.html",
    "https://uriy-as.org/en/blog/5-signs-bad-website.html",
    # 9x "Discovered - not indexed" (GSC 24.11)
    "https://uriy-as.org/bot-prodazh-telegram-s-ii.html",
    "https://uriy-as.org/bot-prodazh-telegram.html",
    "https://uriy-as.org/cena-sayta-na-tilde.html",
    "https://uriy-as.org/cena-sayta-vizitki.html",
    "https://uriy-as.org/cena-telegram-bota.html",
    "https://uriy-as.org/integraciya-crm-telegram-bota.html",
    "https://uriy-as.org/services.html",
    "https://uriy-as.org/telegram-bot-pod-klyuch.html",
    "https://uriy-as.org/cena-sayta-pod-klyuch.html",
]

urls = [u.strip() for u in URLS_RAW.replace("\n", ",").split(",") if u.strip()]
if not urls:
    urls = DEFAULT_URLS
print("URLS", len(urls))

for u in urls:
    try:
        r = requests.post(
            INSPECT,
            json={"inspectionUrl": u, "siteUrl": SITE},
            headers={"Authorization": "Bearer " + tok},
            timeout=45,
        )
    except Exception as e:
        print("%s -> REQUEST_ERROR %s" % (u, type(e).__name__))
        continue

    if r.status_code != 200:
        print("%s -> HTTP %s %s" % (u, r.status_code, r.text[:220].replace("\n", " ")))
        continue

    st = ((r.json().get("inspectionResult") or {}).get("indexStatusResult") or {})
    print(
        "%s\n    verdict=%s | coverage=%s | indexingState=%s | robots=%s | fetch=%s\n"
        "    lastCrawl=%s | canonical=%s | sitemap=%s"
        % (
            u,
            st.get("verdict"),
            st.get("coverageState"),
            st.get("indexingState"),
            st.get("robotsTxtState"),
            st.get("pageFetchState"),
            st.get("lastCrawlTime"),
            st.get("googleSelectedCanonical") or st.get("canonical"),
            ",".join(st.get("sitemaps") or []) or "-",
        )
    )
