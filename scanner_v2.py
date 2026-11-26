import requests
import time
from datetime import datetime, timezone

BASE = "https://api.dexscreener.com"

# Configuration
MAX_TOKENS = 30
MIN_LIQUIDITY = 3000
MIN_VOLUME_5M = 500
MIN_TRANSACTIONS_5M = 5

session = requests.Session()
session.headers.update({"User-Agent": "Solana-AI-Scanner/2.0"})



def get_json(url):
    try:
        response = session.get(url, timeout=20)
        response.raise_for_status()
        return response.json()

    except requests.RequestException as error:
        print("API error:", error)
        return None

    except ValueError as error:
        print("Invalid API response:", error)
        return None



def get_profiles():
    data = get_json(BASE + "/token-profiles/latest/v1")

    if not isinstance(data, list):
        return []

    seen = set()
    tokens = []

    for item in data:
        if item.get("chainId") != "solana":
            continue

        address = item.get("tokenAddress")

        if address and address not in seen:
            seen.add(address)
            tokens.append(item)

    return tokens[:MAX_TOKENS]


def get_token_pairs(addresses):
    if not addresses:
        return []

    url = (
        BASE
        + "/tokens/v1/solana/"
        + ",".join(addresses)
    )

    data = get_json(url)
    return data if isinstance(data, list) else []


def analyze(pair):
    liquidity = (pair.get("liquidity") or {}).get("usd") or 0
    volume = pair.get("volume") or {}
    changes = pair.get("priceChange") or {}
    txns = pair.get("txns") or {}

    vol_5m = volume.get("m5") or 0
    vol_1h = volume.get("h1") or 0
    vol_24h = volume.get("h24") or 0

    change_5m = changes.get("m5") or 0
    change_1h = changes.get("h1") or 0

    tx_5m = txns.get("m5") or {}
    buys = tx_5m.get("buys") or 0
    sells = tx_5m.get("sells") or 0

    total_tx = buys + sells
    buy_ratio = buys / total_tx if total_tx else 0

    age = None
    created = pair.get("pairCreatedAt")

    if created:
        age = (
            datetime.now(timezone.utc).timestamp()
            - created / 1000
        ) / 3600

    score = 0
    warnings = []

    # Liquidity
    if liquidity >= 20000:
        score += 20
    elif liquidity >= 8000:
        score += 15
    elif liquidity >= MIN_LIQUIDITY:
        score += 8
    else:
        warnings.append("LOW LIQUIDITY")

    # Trading volume
    if vol_5m >= 5000:
        score += 20
    elif vol_5m >= MIN_VOLUME_5M:
        score += 12
    else:
        warnings.append("LOW 5M VOLUME")

    # Buy pressure
    if total_tx >= MIN_TRANSACTIONS_5M:
        if buy_ratio >= 0.65:
            score += 20
        elif buy_ratio >= 0.50:
            score += 12
        else:
            warnings.append("SELL PRESSURE")
    else:
        warnings.append("LOW TRANSACTION COUNT")

    # Momentum
    if change_5m > 0 and change_1h > 0:
        score += 20
    elif change_5m > 0 or change_1h > 0:
        score += 10
    else:
        warnings.append("NEGATIVE MOMENTUM")

    # Age
    if age is not None:
        if age < 1:
            score += 10
        elif age < 24:
            score += 15
        else:
            score += 5

    # Risk checks
    if liquidity < MIN_LIQUIDITY:
        warnings.append("LIQUIDITY RISK")

    if sells > buys and total_tx >= 10:
        warnings.append("SELLERS DOMINATING")

    if change_5m <= -20:
        warnings.append("POSSIBLE DUMP")

    if vol_1h > 0 and vol_5m > vol_1h:
        warnings.append("UNUSUAL VOLUME SPIKE")

    return {
        "score": min(score, 100),
        "liquidity": liquidity,
        "volume_5m": vol_5m,
        "volume_1h": vol_1h,
        "volume_24h": vol_24h,
        "change_5m": change_5m,
        "change_1h": change_1h,
        "buys": buys,
        "sells": sells,
        "buy_ratio": buy_ratio * 100,
        "age": age,
        "warnings": list(dict.fromkeys(warnings))
    }


def scan():
    print("\n" + "=" * 55)
    print("       SOLANA AI SCANNER V2")
    print("=" * 55)

    profiles = get_profiles()

    if not profiles:
        print("No Solana token profiles found.")
        return

    addresses = [
        item["tokenAddress"] for item in profiles
    ]

    pairs = get_token_pairs(addresses)

    if not pairs:
        print("No trading pairs returned.")
        return

    profile_map = {
        item["tokenAddress"]: item
        for item in profiles
    }

    best_pairs = {}

    for pair in pairs:
        token = pair.get("baseToken") or {}
        address = token.get("address")

        if address not in profile_map:
            continue

        liquidity = (
            pair.get("liquidity") or {}
        ).get("usd") or 0

        if (
            address not in best_pairs
            or liquidity > (
                best_pairs[address].get("liquidity") or {}
            ).get("usd", 0)
        ):
            best_pairs[address] = pair

    results = []

    for address, pair in best_pairs.items():
        data = analyze(pair)

        results.append({
            "pair": pair,
            "data": data,
            "address": address
        })

    results.sort(
        key=lambda item: item["data"]["score"],
        reverse=True
    )

    print("\nTokens analyzed:", len(results))

    for item in results:
        pair = item["pair"]
        data = item["data"]

        token = pair.get("baseToken") or {}
        name = token.get("name", "Unknown")
        symbol = token.get("symbol", "?")

        print("\n" + "-" * 55)
        print(f"{name} ({symbol})")
        print("SCORE:", data["score"], "/ 100")
        print("Liquidity: $", round(data["liquidity"], 2))
        print("5m Volume: $", round(data["volume_5m"], 2))
        print("1h Volume: $", round(data["volume_1h"], 2))
        print("24h Volume: $", round(data["volume_24h"], 2))
        print("5m Change:", data["change_5m"], "%")
        print("1h Change:", data["change_1h"], "%")
        print("Buys:", data["buys"])
        print("Sells:", data["sells"])
        print("Buy ratio:", round(data["buy_ratio"], 1), "%")

        if data["age"] is not None:
            print("Pair age:", round(data["age"], 1), "hours")

        print("Address:", item["address"])
        print("Chart:", pair.get("url", ""))

        if data["warnings"]:
            print("WARNINGS:", ", ".join(data["warnings"]))
        else:
            print("WARNINGS: None detected by basic checks")

        if data["score"] >= 70:
            print("SIGNAL: HIGHER MOMENTUM")
        elif data["score"] >= 45:
            print("SIGNAL: WATCH")
        else:
            print("SIGNAL: WEAK")

    print("\n" + "=" * 55)
    print("SCAN COMPLETE - SIGNALS ARE NOT BUY RECOMMENDATIONS")
    print("=" * 55)



if __name__ == "__main__":
    print("SOLANA AI SCANNER V2 STARTED")
    print("Automatic scanning: Every 30 seconds")
    print("Press CTRL+C to stop.")

    try:
        while True:
            scan()
            print("\nNext scan in 30 seconds...")
            time.sleep(30)

    except KeyboardInterrupt:
        print("\nScanner stopped.")
