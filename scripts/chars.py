"""Saved characters: fetch public profiles once an hour so the Builds tab can open them without asking GGG.

Accounts come from the Popular list in site/index.html (the POPULAR block) plus data/accounts.txt
(one Name#1234 per line, # comments allowed). For each account it saves the character list and, for
characters in the current league, the gear and passive tree in the same shape the import worker returns.
A character is only fetched again when its level or last login changed, or the saved copy is over a day old,
so most hours ask GGG for little more than the character lists.

Run hourly by .github/workflows/chars.yml; the output lives on the orphan `chars` branch and is served
at data/chars/ by the hourly deploy.

    python scripts/chars.py <out_dir>

Output (out_dir):
  index.json   {generatedAt, league, accounts: {acct: {at, chars: [{name, class, league, level, lastLoginTime}],
                                                       saved: {charName: {f: file, at}}}}}
  c/<f>.json   {character, items, passives}   (as the worker's /character)
"""
import hashlib, json, os, re, sys, time, urllib.error, urllib.parse, urllib.request

OUT = sys.argv[1] if len(sys.argv) > 1 else "chars"
LEAGUE = os.environ.get("LEAGUE", "Covens")
GGG = "https://www.pathofexile.com/character-window"
UA = "poe-market-trends/1.0 (+https://github.com/Strix-YT/poe-market-trends; contact: Strix-YT@users.noreply.github.com)"
PER_ACCOUNT = int(os.environ.get("PER_ACCOUNT", "3"))     # current-league characters saved per account
MAX_AGE = 86400                                            # refetch an unchanged character after a day
BUDGET_S = int(os.environ.get("BUDGET_S", "1500"))         # stop starting new work after this long
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def accounts():
    html = open(os.path.join(ROOT, "site", "index.html"), encoding="utf-8").read()
    m = re.search(r"const POPULAR = \[(.*?)\]\]\]\];", html, re.S)
    found = re.findall(r"'([^'\s#]{2,40}#\d{4})'", m.group(1)) if m else []
    extra = os.path.join(ROOT, "data", "accounts.txt")
    if os.path.exists(extra):
        for line in open(extra, encoding="utf-8"):
            line = line.split("#!")[0].strip()
            if re.fullmatch(r"[^\s#/?&]{2,40}#\d{4}", line):
                found.append(line)
    seen, out = set(), []
    for a in found:
        if a.lower() not in seen:
            seen.add(a.lower()); out.append(a)
    return out


class Pacer:
    """Spaces requests by GGG's X-Rate-Limit-Ip rules ("hits:period:penalty,...") and backs off on 429."""
    def __init__(self):
        self.gap, self.last, self.stopped = 2.0, 0.0, False

    def wait(self):
        d = self.last + self.gap - time.time()
        if d > 0:
            time.sleep(d)
        self.last = time.time()

    def learn(self, headers):
        rules, state = headers.get("X-Rate-Limit-Ip"), headers.get("X-Rate-Limit-Ip-State")
        if not rules:
            return
        gap = 1.0
        for r in rules.split(","):
            hits, period, _ = (int(x) for x in r.split(":"))
            gap = max(gap, period / max(1, hits - 1) * 1.15)   # stay a little under every rule
        self.gap = gap
        if state:   # already near a limit (e.g. the deploy or someone else on this runner): pause a bit
            for r, s in zip(rules.split(","), state.split(",")):
                hits, period, _ = (int(x) for x in r.split(":"))
                used = int(s.split(":")[0])
                if used >= hits - 2:
                    time.sleep(min(period, 60))


P = Pacer()


def ggg(path, **params):
    if P.stopped:
        return None, None
    params["realm"] = "pc"
    url = f"{GGG}/{path}?{urllib.parse.urlencode(params)}"
    for attempt in range(2):
        P.wait()
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                P.learn(r.headers)
                return 200, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            P.learn(e.headers)
            if e.code == 429:
                wait = int(e.headers.get("Retry-After") or 60)
                print(f"  429 from GGG, Retry-After {wait}s")
                if wait > 120 or attempt:
                    P.stopped = True   # a long lockout: keep last hour's copies and try again next run
                    return 429, None
                time.sleep(wait + 1)
                continue
            return e.code, None
        except Exception as e:
            print("  error:", e)
            return 0, None
    return 0, None


def cluster_nodes(jd):   # same as clusterNodes() in worker/index.js
    out = {}
    for j in (jd or {}).values():
        for nid, n in (((j or {}).get("subgraph") or {}).get("nodes") or {}).items():
            if n and isinstance(n.get("stats"), list) and n["stats"]:
                out[nid] = [n.get("name") or "", n["stats"]]
    return out


def fetch_char(acct, name):
    s, items = ggg("get-items", accountName=acct, character=name)
    if s != 200 or not items or not items.get("character"):
        return None
    s, p = ggg("get-passive-skills", accountName=acct, character=name)
    pas = None
    if s == 200 and p:
        pas = {"hashes": p.get("hashes") or [], "hashes_ex": p.get("hashes_ex") or [], "items": p.get("items") or [],
               "character": p.get("character"), "ascendancy": p.get("ascendancy"), "alternate_ascendancy": p.get("alternate_ascendancy"),
               "mastery_effects": p.get("mastery_effects") or {}, "clusterNodes": cluster_nodes(p.get("jewel_data"))}
    return {"character": items["character"], "items": items.get("items") or [], "passives": pas}


def fname(acct, name):
    return hashlib.sha1(f"{acct.lower()}/{name}".encode("utf-8")).hexdigest()[:16]


def main():
    t0, now = time.time(), int(time.time())
    os.makedirs(f"{OUT}/c", exist_ok=True)
    try:
        prev = json.load(open(f"{OUT}/index.json", encoding="utf-8")).get("accounts", {})
    except Exception:
        prev = {}
    accs = accounts()
    print(f"{len(accs)} accounts, league {LEAGUE}")
    index, fetched = {}, 0
    for acct in accs:
        old = prev.get(acct) or {}
        if P.stopped or time.time() - t0 > BUDGET_S:
            if old: index[acct] = old            # out of time or locked out: keep the last copy
            continue
        s, chars = ggg("get-characters", accountName=acct)
        if s != 200 or not isinstance(chars, list):
            print(f"{acct}: list failed ({s})")
            if old and s != 404 and s != 403: index[acct] = old   # private/renamed accounts are dropped
            continue
        chars = [{k: c.get(k) for k in ("name", "class", "league", "level", "lastLoginTime")} for c in chars]
        oldc = {c["name"]: c for c in old.get("chars", [])}
        cur = sorted((c for c in chars if c["league"] == LEAGUE), key=lambda c: (-(c["level"] or 0), -(c["lastLoginTime"] or 0)))
        pick = cur[:PER_ACCOUNT]
        recent = max(cur, key=lambda c: c["lastLoginTime"] or 0, default=None)
        if recent and recent not in pick:
            pick.append(recent)
        saved = {}
        for c in pick:
            f, o, osaved = fname(acct, c["name"]), oldc.get(c["name"]), (old.get("saved") or {}).get(c["name"])
            same = o and o.get("level") == c["level"] and o.get("lastLoginTime") == c["lastLoginTime"]
            if osaved and same and now - osaved["at"] < MAX_AGE and os.path.exists(f"{OUT}/c/{f}.json"):
                saved[c["name"]] = osaved; continue
            if P.stopped or time.time() - t0 > BUDGET_S:
                if osaved and os.path.exists(f"{OUT}/c/{f}.json"): saved[c["name"]] = osaved
                continue
            d = fetch_char(acct, c["name"])
            if d:
                json.dump(d, open(f"{OUT}/c/{f}.json", "w", encoding="utf-8"), separators=(",", ":"), ensure_ascii=False)
                saved[c["name"]] = {"f": f, "at": int(time.time())}; fetched += 1
            elif osaved and os.path.exists(f"{OUT}/c/{f}.json"):
                saved[c["name"]] = osaved
        index[acct] = {"at": now, "chars": chars, "saved": saved}
        print(f"{acct}: {len(chars)} characters, {len(saved)} saved")
    # drop files no longer referenced
    keep = {v["f"] for a in index.values() for v in (a.get("saved") or {}).values()}
    for fn in os.listdir(f"{OUT}/c"):
        if fn[:-5] not in keep:
            os.remove(f"{OUT}/c/{fn}")
    json.dump({"generatedAt": now, "league": LEAGUE, "accounts": index}, open(f"{OUT}/index.json", "w", encoding="utf-8"),
              separators=(",", ":"), ensure_ascii=False)
    print(f"saved {len(index)} accounts, fetched {fetched} characters in {int(time.time() - t0)}s"
          + (" (stopped early: GGG lockout)" if P.stopped else ""))


if __name__ == "__main__":
    main()
