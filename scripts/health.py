"""Check that the live site's price data is fresh and sane, for PoE 1 and PoE 2.

Usage: python scripts/health.py [site_url]      (default: the GitHub Pages site)
Prints a Markdown report to stdout and to $GITHUB_STEP_SUMMARY if set.
Exit code: 0 = healthy, 1 = a problem was found.

Checks per game:
  * market.json loads, is under MAX_AGE_H hours old, has a Divine price and at least MIN_ITEMS items
  * hourly.json's last GGG exchange hour is under MAX_FX_AGE_H hours old (warning only: GGG publishes with a delay)
  * the Divine price did not jump more than DIV_JUMP between its last two hourly points (warning only)
The tier list file must load too.
"""
import datetime
import json
import os
import sys
import time
import urllib.request

SITE = (sys.argv[1] if len(sys.argv) > 1 else "https://strix-yt.github.io/poe-market-trends/").rstrip("/") + "/"
MAX_AGE_H = 3
MAX_FX_AGE_H = 6
DIV_JUMP = 0.5
GAMES = {"PoE 1": ("", 200), "PoE 2": ("poe2/", 20)}   # path, minimum item count
UA = "poe-market-trends health check (github.com/Strix-YT/poe-market-trends)"


def get(url):
    req = urllib.request.Request(f"{url}?t={int(time.time())}", headers={"User-Agent": UA, "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.load(r)


def age_h(ts, now):
    t = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if t.tzinfo is None:
        t = t.replace(tzinfo=datetime.timezone.utc)
    return (now - t).total_seconds() / 3600


def check():
    now = datetime.datetime.now(datetime.timezone.utc)
    errors, warns, rows = [], [], []
    for game, (path, min_items) in GAMES.items():
        try:
            m = get(SITE + path + "data/market.json")
        except Exception as e:
            errors.append(f"{game}: market.json did not load ({e})")
            rows.append([game, "—", "—", "—", "—", "load failed"])
            continue
        a = age_h(m["generatedAt"], now)
        n = len(m.get("items") or [])
        div = [x for x in (m.get("divine") or {}).get("h") or [] if x is not None]
        unit = m.get("unit") or "Chaos Orb"
        if a > MAX_AGE_H:
            errors.append(f"{game}: prices are {a:.1f} h old (limit {MAX_AGE_H} h)")
        if n < min_items:
            errors.append(f"{game}: only {n} items (expected at least {min_items})")
        if not div:
            errors.append(f"{game}: no Divine Orb price")
        fx_age = None
        try:
            h = get(SITE + path + "data/hourly.json")
            ft = (h.get("fx") or {}).get("t") or []
            if ft:
                fx_age = age_h(ft[-1], now)
                if fx_age > MAX_FX_AGE_H:
                    warns.append(f"{game}: newest GGG exchange hour is {fx_age:.1f} h old")
            else:
                warns.append(f"{game}: no GGG exchange hours yet")
            ds = [x for x in ((h.get("nj") or {}).get("s") or {}).get("Divine Orb") or [] if x is not None]
            if len(ds) >= 2 and ds[-2] and abs(ds[-1] / ds[-2] - 1) > DIV_JUMP:
                warns.append(f"{game}: Divine Orb moved {ds[-1] / ds[-2] - 1:+.0%} in one hour ({ds[-2]} → {ds[-1]})")
        except Exception as e:
            warns.append(f"{game}: hourly.json did not load ({e})")
        rows.append([game, m.get("league") or "?", f"{a:.1f} h", str(n),
                     f"{div[-1]:,.0f} {unit.split()[0].lower()}" if div else "—",
                     "—" if fx_age is None else f"{fx_age:.1f} h"])
    try:
        tl = get(SITE + "tierlist.json")
        if not tl.get("builds"):
            errors.append("Tier list: no builds in tierlist.json")
    except Exception as e:
        errors.append(f"Tier list: tierlist.json did not load ({e})")
    return errors, warns, rows


def report(errors, warns, rows):
    out = [f"## Exile Market data health · {datetime.datetime.now(datetime.timezone.utc):%Y-%m-%d %H:%M} UTC", "",
           "| Game | League | Prices age | Items | Divine | GGG exchange age |", "| --- | --- | --- | --- | --- | --- |"]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    out.append("")
    out.append("**Status: " + ("problem found" if errors else "healthy") + "**")
    out += [f"- ❌ {e}" for e in errors] + [f"- ⚠️ {w}" for w in warns]
    return "\n".join(out)


if __name__ == "__main__":
    errors, warns, rows = check()
    text = report(errors, warns, rows)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
            fh.write(text + "\n")
    with open(os.environ.get("HEALTH_REPORT", "health-report.md"), "w") as fh:
        fh.write(text + "\n")
    sys.exit(1 if errors else 0)
