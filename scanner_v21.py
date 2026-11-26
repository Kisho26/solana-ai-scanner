import json
import time
import requests
from datetime import datetime

BASE = "https://api.dexscreener.com"

WATCHLIST_FILE = "watchlist.json"
LIQUIDITY_FILE = "liquidity_history.json"
SIGNAL_FILE = "signal_history.json"

SCAN_INTERVAL = 30
MAX_DISCOVERY = 60
TIMEOUT = 15
HISTORY_LIMIT = 12

session = requests.Session()
session.headers.update({
    "User-Agent": "Mozilla/5.0 SolanaScanner/3.1"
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


def num(value):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def api(url):
    try:
        response = session.get(url, timeout=TIMEOUT)
        response.raise_for_status()
        return response.json()
    except requests.RequestException as error:
        print("API ERROR:", error)
    except ValueError:
        print("API returned invalid JSON.")
    return None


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


# DISCOVERY: multiple DexScreener feeds

def discover_tokens():
    endpoints = [
        "/token-profiles/latest/v1",
        "/token-boosts/latest/v1",
        "/token-boosts/top/v1"
    ]

    found = {}

    for endpoint in endpoints:
        data = api(BASE + endpoint)

        if not isinstance(data, list):
            continue

        for item in data:
            if not isinstance(item, dict):
                continue

            if item.get("chainId") != "solana":
                continue

            address = item.get("tokenAddress")

            if address:
                found[address] = True

        time.sleep(0.2)

    return list(found.keys())[:MAX_DISCOVERY]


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


# Make the target token the base token.
# This prevents reversed buy/sell readings.

def orient_pair(pair, address):
    import copy

    result = copy.deepcopy(pair)

    base = result.get("baseToken") or {}
    quote = result.get("quoteToken") or {}

    if str(quote.get("address", "")).lower() == address.lower():
        result["baseToken"], result["quoteToken"] = quote, base

        changes = result.get("priceChange") or {}

        for period, value in list(changes.items()):
            value = num(value)
            if value > -100:
                changes[period] = (
                    (1 / (1 + value / 100) - 1) * 100
                )

        txns = result.get("txns") or {}

        for period, data in txns.items():
            if isinstance(data, dict):
                data["buys"], data["sells"] = (
                    data.get("sells", 0),
                    data.get("buys", 0)
                )

    return result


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

    if previous > 0 and liquidity < previous:
        drop = (previous - liquidity) / previous * 100

    history[address] = liquidity

    return drop


# Historical signal memory

def update_signal_history(pair, history):
    address = pair.get("pairAddress")

    if not address:
        return []

    volume = pair.get("volume") or {}
    buys, sells = transactions(pair, "m5")
    changes = pair.get("priceChange") or {}

    snapshot = {
        "time": time.time(),
        "liquidity": num((pair.get("liquidity") or {}).get("usd")),
        "volume5": num(volume.get("m5")),
        "buys5": buys,
        "sells5": sells,
        "change5": num(changes.get("m5"))
    }

    records = history.get(address, [])

    if not isinstance(records, list):
        records = []

    records.append(snapshot)
    records = records[-HISTORY_LIMIT:]

    history[address] = records

    return records


def points(value, levels, maximum):
    result = 0

    for threshold, score in levels:
        if value >= threshold:
            result = score

    return min(maximum, result)


# INTELLIGENT QUALITY SCORING

def analyze(pair, drop, records):
    liquidity = num((pair.get("liquidity") or {}).get("usd"))
    volume = pair.get("volume") or {}

    vol1 = num(volume.get("h1"))
    vol5 = num(volume.get("m5"))

    changes = pair.get("priceChange") or {}
    change5 = num(changes.get("m5"))
    change1 = num(changes.get("h1"))

    buys5, sells5 = transactions(pair, "m5")
    buys1, sells1 = transactions(pair, "h1")

    tx5 = buys5 + sells5
    tx1 = buys1 + sells1

    ratio = buys5 / tx5 * 100 if tx5 else 0

    # 1. Liquidity: 20 points
    liquidity_score = points(liquidity, [
        (5000, 3), (10000, 7), (25000, 12),
        (50000, 16), (100000, 20)
    ], 20)

    # 2. Trading volume: 15 points
    volume_score = points(vol1, [
        (2000, 3), (5000, 6), (15000, 10),
        (50000, 13), (100000, 15)
    ], 15)

    # 3. Transaction activity: 15 points
    transaction_score = points(tx1, [
        (10, 3), (30, 6), (100, 10),
        (250, 13), (500, 15)
    ], 15)

    # 4. Buying pressure: 15 points
    buy_score = points(ratio, [
        (40, 3), (50, 6), (55, 9),
        (60, 12), (70, 15)
    ], 15) if tx5 else 0

    # 5. Five-minute momentum: 10 points
    momentum5_score = points(change5, [
        (0, 3), (1, 5), (3, 7), (5, 10)
    ], 10)

    # 6. One-hour momentum: 10 points
    momentum1_score = points(change1, [
        (0, 3), (2, 5), (5, 7), (10, 10)
    ], 10)

    # 7. Liquidity stability: 10 points
    if drop < 5:
        stability_score = 10
    elif drop < 10:
        stability_score = 7
    elif drop < 20:
        stability_score = 3
    else:
        stability_score = 0

    # 8. Historical consistency: 5 points
    consistency_score = 0

    if len(records) >= 3:
        recent = records[-3:]

        positive = sum(
            1 for item in recent
            if num(item.get("change5")) > 0
        )

        consistency_score = min(5, positive * 2)

    score = (
        liquidity_score + volume_score +
        transaction_score + buy_score +
        momentum5_score + momentum1_score +
        stability_score + consistency_score
    )

    risks = []

    if liquidity < 5000:
        risks.append("Very low liquidity")

    if tx5 < 8:
        risks.append("Low 5m activity")

    if tx5 and ratio < 40:
        risks.append("Selling pressure")

    if change5 <= -15:
        risks.append("5m price dump")

    if change1 <= -10:
        risks.append("1h price dump")

    if change5 > 35:
        risks.append("Extreme 5m pump")

    if change1 > 150:
        risks.append("Extreme 1h pump")

    if drop >= 30:
        risks.append("CRITICAL liquidity drop")
    elif drop >= 15:
        risks.append("Liquidity falling")

    missing = []

    if tx5 == 0:
        missing.append("No 5m transaction data")

    if vol1 == 0:
        missing.append("No 1h volume data")

    critical = any(
        item in risks for item in [
            "CRITICAL liquidity drop",
            "5m price dump",
            "1h price dump"
        ]
    )

    if critical:
        grade = "C - HIGH RISK"
    elif score >= 75:
        grade = "A - STRONG"
    elif score >= 55:
        grade = "B - WATCH"
    else:
        grade = "C - WEAK"

    passed = (
        score >= 75
        and not critical
        and liquidity >= 10000
        and tx5 >= 8
    )

    metrics = {
        "score": score,
        "grade": grade,
        "passed": passed,
        "liquidity": liquidity,
        "vol1": vol1,
        "vol5": vol5,
        "tx5": tx5,
        "tx1": tx1,
        "ratio": ratio,
        "change5": change5,
        "change1": change1,
        "drop": drop,
        "risks": risks,
        "missing": missing,
        "consistency": consistency_score
    }

    return metrics


def display(name, pair, m, kind):
    token = pair.get("baseToken") or {}

    print("\n----------------------------------------")
    print("TOKEN:", name)
    print("SYMBOL:", token.get("symbol", "?"))
    print("ADDRESS:", token.get("address", "?"))
    print("PAIR:", pair.get("pairAddress", "?"))
    print("CATEGORY:", kind)
    print("GRADE:", m["grade"])
    print("QUALITY SCORE:", str(m["score"]) + "/100")

    print("LIQUIDITY: ${:,.0f}".format(m["liquidity"]))
    print("1H VOLUME: ${:,.0f}".format(m["vol1"]))
    print("5M VOLUME: ${:,.0f}".format(m["vol5"]))

    print("5M TRANSACTIONS:", int(m["tx5"]))
    print("1H TRANSACTIONS:", int(m["tx1"]))
    print("BUY RATIO:", round(m["ratio"], 1), "%")

    print("5M CHANGE:", round(m["change5"], 2), "%")
    print("1H CHANGE:", round(m["change1"], 2), "%")
    print("LIQUIDITY DROP:", round(m["drop"], 2), "%")
    print("HISTORICAL CONSISTENCY:", m["consistency"], "/5")

    print("STATUS:", "STRICT PASS" if m["passed"] else "WATCH ONLY")

    if m["risks"]:
        print("RISKS:", ", ".join(m["risks"]))

    if m["missing"]:
        print("MISSING DATA:", ", ".join(m["missing"]))


def run_scan():
    print("\n" + "=" * 60)
    print("          SOLANA AI SCANNER V3.1")
    print("          ", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    print("=" * 60)

    watchlist = load_watchlist()

    liquidity_history = load_json(LIQUIDITY_FILE, {})
    signal_history = load_json(SIGNAL_FILE, {})

    if not isinstance(liquidity_history, dict):
        liquidity_history = {}

    if not isinstance(signal_history, dict):
        signal_history = {}

    discovered = discover_tokens()

    print("Discovered:", len(discovered))
    print("Personal watchlist:", len(watchlist))

    addresses = list(dict.fromkeys(discovered + watchlist))

    if not addresses:
        print("No tokens discovered.")
        return

    pairs = fetch_pairs(addresses)

    print("Pairs received:", len(pairs))

    lookup = {}

    for address in addresses:
        pair = best_pair(pairs, address)

        if pair:
            lookup[address] = orient_pair(pair, address)

    candidates = []

    for address, pair in lookup.items():
        kind = category(pair)

        if kind not in ("EARLY", "ESTABLISHED"):
            continue

        drop = liquidity_drop(pair, liquidity_history)
        records = update_signal_history(pair, signal_history)

        metrics = analyze(pair, drop, records)

        token = pair.get("baseToken") or {}
        name = token.get("symbol") or address[:8]

        source = "WATCHLIST" if address in watchlist else "DISCOVERY"

        candidates.append({
            "name": name,
            "pair": pair,
            "metrics": metrics,
            "kind": kind,
            "source": source
        })

    candidates.sort(
        key=lambda item: item["metrics"]["score"],
        reverse=True
    )

    print("\n========== TOP 10 CANDIDATES ==========")

    if not candidates:
        print("No candidates with verified pair age.")
    
    for item in candidates[:10]:
        print("\n", item["source"])
        display(
            item["name"],
            item["pair"],
            item["metrics"],
            item["kind"]
        )

    strong = [
        x for x in candidates
        if x["metrics"]["passed"]
    ]

    watch = [
        x for x in candidates
        if x["metrics"]["grade"] == "B - WATCH"
    ]

    risky = [
        x for x in candidates
        if x["metrics"]["grade"] in (
            "C - HIGH RISK", "C - WEAK"
        )
    ]

    print("\n========== CLASSIFICATION ==========")
    print("Strong candidates:", len(strong))
    print("Watch candidates:", len(watch))
    print("Weak / high-risk:", len(risky))

    print("\n========== PERSONAL WATCHLIST ==========")

    watch_addresses = set(watchlist)
    personal = [
        x for x in candidates
        if x["source"] == "WATCHLIST"
    ]

    if not personal:
        print("No watchlist tokens with current pair data.")

    for item in personal:
        display(
            item["name"],
            item["pair"],
            item["metrics"],
            item["kind"]
        )

    print("\n========== SUMMARY ==========")
    print("Discovered:", len(discovered))
    print("Pairs received:", len(pairs))
    print("Analyzed:", len(candidates))
    print("Strong:", len(strong))
    print("Watch:", len(watch))
    print("Weak / high-risk:", len(risky))

    save_json(LIQUIDITY_FILE, liquidity_history)
    save_json(SIGNAL_FILE, signal_history)

    print("\nHistorical signal memory saved.")
    print("Next scan in", SCAN_INTERVAL, "seconds.")


def main():
    print("SOLANA AI SCANNER V3.1 STARTED")
    print("Multi-feed discovery enabled.")
    print("Smart quality scoring enabled.")
    print("Historical momentum tracking enabled.")
    print("Personal watchlist enabled.")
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
            print("SCANNER ERROR:", error)

        wait = max(1, SCAN_INTERVAL - (time.time() - started))

        try:
            time.sleep(wait)
        except KeyboardInterrupt:
            print("\nScanner stopped.")
            break


if __name__ == "__main__":
    main()