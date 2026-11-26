import json
import os
import time
import requests
from datetime import datetime

BASE = "https://api.dexscreener.com"
WATCHLIST_FILE = "watchlist.json"
HISTORY_FILE = "liquidity_history.json"

SCAN_INTERVAL = 30
MAX_DISCOVERY = 30
TIMEOUT = 15

# Quality filters
EARLY_LIQUIDITY = 10000
EARLY_VOLUME = 5000
EARLY_TXNS = 30

EST_LIQUIDITY = 25000
EST_VOLUME = 15000
EST_TXNS = 100

MIN_5M_TXNS = 8
MIN_BUY_RATIO = 52
MAX_5M_PUMP = 35
MAX_1H_PUMP = 150
MAX_5M_DROP = -15
MAX_1H_DROP = -10

session = requests.Session()
session.headers.update({
    "User-Agent": "Mozilla/5.0 SolanaScanner/3.0"
})


def load_json(filename, default):
    try:
        with open(filename, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(filename, data):
    with open(filename, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def load_watchlist():
    data = load_json(WATCHLIST_FILE, [])
    if not isinstance(data, list):
        data = []

    data = list(dict.fromkeys(
        x.strip() for x in data
        if isinstance(x, str) and x.strip()
    ))

    save_json(WATCHLIST_FILE, data)
    return data


def api(url):
    try:
        response = session.get(url, timeout=TIMEOUT)
        response.raise_for_status()
        return response.json()
    except Exception as error:
        print("API ERROR:", error)
        return None


def discover_tokens():
    data = api(BASE + "/token-profiles/latest/v1")
    found = {}

    if not isinstance(data, list):
        return found

    for item in data:
        if not isinstance(item, dict):
            continue
        if item.get("chainId") != "solana":
            continue

        address = item.get("tokenAddress")
        if address:
            found[address] = True

        if len(found) >= MAX_DISCOVERY:
            break

    return found


def fetch_pairs(addresses):
    result = {}

    for start in range(0, len(addresses), 30):
        batch = addresses[start:start + 30]
        if not batch:
            continue

        url = BASE + "/tokens/v1/solana/" + ",".join(batch)
        data = api(url)

        if isinstance(data, list):
            for pair in data:
                if isinstance(pair, dict) and pair.get("pairAddress"):
                    result[pair["pairAddress"]] = pair

        time.sleep(0.3)

    return list(result.values())


def num(value):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def best_pair(pairs, address):
    matches = []

    for pair in pairs:
        base = pair.get("baseToken") or {}
        quote = pair.get("quoteToken") or {}

        addresses = [
            str(base.get("address", "")).lower(),
            str(quote.get("address", "")).lower()
        ]

        if address.lower() in addresses:
            matches.append(pair)

    if not matches:
        return None

    return max(
        matches,
        key=lambda p: num((p.get("liquidity") or {}).get("usd"))
    )


def age_minutes(pair):
    created = pair.get("pairCreatedAt")
    if not created:
        return None
    return max(0, (time.time() * 1000 - num(created)) / 60000)


def category(pair):
    age = age_minutes(pair)

    if age is None:
        return "UNVERIFIED"
    if age < 10:
        return "TOO NEW"
    if age <= 2880:
        return "EARLY"
    return "ESTABLISHED"


def transactions(pair, period):
    data = (pair.get("txns") or {}).get(period) or {}
    buys = num(data.get("buys"))
    sells = num(data.get("sells"))
    return buys, sells


def liquidity_drop(pair, history):
    address = pair.get("pairAddress")
    liquidity = num((pair.get("liquidity") or {}).get("usd"))

    if not address or liquidity <= 0:
        return 0

    previous = num(history.get(address))
    drop = 0

    if previous > 0:
        drop = max(0, (previous - liquidity) / previous * 100)

    history[address] = liquidity
    return drop


def analyze(pair, kind, drop):
    reasons = []

    liquidity = num((pair.get("liquidity") or {}).get("usd"))
    volume = num((pair.get("volume") or {}).get("h1"))

    changes = pair.get("priceChange") or {}
    change5 = num(changes.get("m5"))
    change1 = num(changes.get("h1"))

    buys5, sells5 = transactions(pair, "m5")
    buys1, sells1 = transactions(pair, "h1")

    tx5 = buys5 + sells5
    tx1 = buys1 + sells1
    ratio = buys5 / tx5 * 100 if tx5 else 0

    if kind == "EARLY":
        min_liq, min_vol, min_tx = (
            EARLY_LIQUIDITY, EARLY_VOLUME, EARLY_TXNS
        )
    else:
        min_liq, min_vol, min_tx = (
            EST_LIQUIDITY, EST_VOLUME, EST_TXNS
        )

    checks = [
        (liquidity < min_liq, "Low liquidity"),
        (volume < min_vol, "Low 1h volume"),
        (tx1 < min_tx, "Low 1h transactions"),
        (tx5 < MIN_5M_TXNS, "Low 5m transactions"),
        (ratio < MIN_BUY_RATIO, "Weak buying pressure"),
        (change5 <= 0, "No positive 5m momentum"),
        (change1 <= 0, "No positive 1h momentum"),
        (change5 <= MAX_5M_DROP, "5m price dump"),
        (change1 <= MAX_1H_DROP, "1h price dump"),
        (change5 > MAX_5M_PUMP, "Extreme 5m pump"),
        (change1 > MAX_1H_PUMP, "Extreme 1h pump"),
        (drop >= 30, "CRITICAL liquidity drop")
    ]

    for failed, message in checks:
        if failed:
            reasons.append(message)

    score = 100 - min(100, len(reasons) * 9)

    metrics = {
        "liquidity": liquidity,
        "volume": volume,
        "tx5": tx5,
        "tx1": tx1,
        "ratio": ratio,
        "change5": change5,
        "change1": change1,
        "drop": drop,
        "score": score
    }

    return not reasons, reasons, metrics


def display(name, pair, m, kind):
    token = pair.get("baseToken") or {}

    print("\n----------------------------------------")
    print("TOKEN:", name)
    print("SYMBOL:", token.get("symbol", "?"))
    print("ADDRESS:", token.get("address", "?"))
    print("PAIR:", pair.get("pairAddress", "?"))
    print("CATEGORY:", kind)
    print("QUALITY SCORE:", str(m["score"]) + "/100")
    print("LIQUIDITY: ${:,.0f}".format(m["liquidity"]))
    print("1H VOLUME: ${:,.0f}".format(m["volume"]))
    print("5M TRANSACTIONS:", int(m["tx5"]))
    print("1H TRANSACTIONS:", int(m["tx1"]))
    print("BUY RATIO:", round(m["ratio"], 1), "%")
    print("5M CHANGE:", round(m["change5"], 2), "%")
    print("1H CHANGE:", round(m["change1"], 2), "%")
    print("LIQUIDITY DROP:", round(m["drop"], 2), "%")


def run_scan():
    print("\n" + "=" * 55)
    print("       SOLANA AI SCANNER V3.0")
    print("       ", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    print("=" * 55)

    watchlist = load_watchlist()
    history = load_json(HISTORY_FILE, {})
    if not isinstance(history, dict):
        history = {}

    discovered = discover_tokens()

    print("Discovered:", len(discovered))
    print("Personal watchlist:", len(watchlist))

    addresses = list(dict.fromkeys(
        list(discovered.keys()) + watchlist
    ))

    if not addresses:
        print("No tokens discovered and watchlist is empty.")
        return

    pairs = fetch_pairs(addresses)
    print("Pairs received:", len(pairs))

    lookup = {
        address: best_pair(pairs, address)
        for address in addresses
    }

    print("\n========== PERSONAL WATCHLIST ==========")

    if not watchlist:
        print("Your watchlist is empty. Add token addresses to watchlist.json.")

    for address in watchlist:
        pair = lookup.get(address)

        if not pair:
            print(address, "- No pair data")
            continue

        kind = category(pair)
        drop = liquidity_drop(pair, history)
        passed, reasons, metrics = analyze(pair, kind, drop)

        token = pair.get("baseToken") or {}
        name = token.get("symbol") or address[:8]

        display(name, pair, metrics, kind)
        print("STATUS:", "FILTERS PASSED" if passed else "NOT PASSED")

        if reasons:
            print("REASONS:", ", ".join(reasons))

        if drop >= 15:
            print("WARNING: LIQUIDITY FALLING!")

    early = []
    established = []
    rejected = []

    for address in discovered:
        pair = lookup.get(address)
        if not pair:
            continue

        kind = category(pair)
        if kind not in ("EARLY", "ESTABLISHED"):
            continue

        drop = liquidity_drop(pair, history)
        passed, reasons, metrics = analyze(pair, kind, drop)

        token = pair.get("baseToken") or {}
        name = token.get("symbol") or address[:8]

        if passed:
            item = (name, pair, metrics, kind)
            if kind == "EARLY":
                early.append(item)
            else:
                established.append(item)
        elif len(rejected) < 10:
            rejected.append((name, reasons))

    print("\n========== EARLY OPPORTUNITIES ==========")
    for name, pair, metrics, kind in early:
        display(name, pair, metrics, kind)
    if not early:
        print("No early candidates passed all filters.")

    print("\n========== ESTABLISHED CANDIDATES ==========")
    for name, pair, metrics, kind in established:
        display(name, pair, metrics, kind)
    if not established:
        print("No established candidates passed all filters.")

    print("\n========== FILTER DIAGNOSTICS ==========")
    for name, reasons in rejected:
        print(name, "|", ", ".join(reasons))
    if not rejected:
        print("No rejected candidates to display.")

    print("\n========== SUMMARY ==========")
    print("Discovered:", len(discovered))
    print("Pairs:", len(pairs))
    print("Early passed:", len(early))
    print("Established passed:", len(established))

    save_json(HISTORY_FILE, history)
    print("Next scan in", SCAN_INTERVAL, "seconds.")


def main():
    print("Solana AI Scanner V3.0 started.")
    print("DexScreener discovery enabled.")
    print("Fresh personal watchlist enabled.")
    print("Scan interval:", SCAN_INTERVAL, "seconds.")
    print("Press Ctrl+C to stop.")

    while True:
        started = time.time()

        try:
            run_scan()
        except KeyboardInterrupt:
            print("\nScanner stopped.")
            break
        except Exception as error:
            print("Scanner error:", error)

        wait = max(1, SCAN_INTERVAL - (time.time() - started))

        try:
            time.sleep(wait)
        except KeyboardInterrupt:
            print("\nScanner stopped.")
            break


if __name__ == "__main__":
    main()
