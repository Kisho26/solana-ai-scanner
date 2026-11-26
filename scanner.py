import requests

BASE = "https://api.dexscreener.com"

def scan():
    print("SOLANA MEME COIN SCANNER")
    print("=======================")

    try:
        url = BASE + "/token-profiles/latest/v1"
        response = requests.get(url, timeout=20)
        response.raise_for_status()

        profiles = response.json()

        tokens = [
            item for item in profiles
            if item.get("chainId") == "solana"
        ]

        print("Solana tokens found:", len(tokens))

        for token in tokens[:10]:
            address = token.get("tokenAddress")

            if not address:
                continue

            pair_url = (
                BASE + "/token-pairs/v1/solana/" + address
            )

            result = requests.get(pair_url, timeout=20)
            result.raise_for_status()
            pairs = result.json()

            if not pairs:
                continue

            pair = max(
                pairs,
                key=lambda p: (
                    (p.get("liquidity") or {}).get("usd") or 0
                )
            )

            name = pair.get("baseToken", {}).get("name", "Unknown")
            symbol = pair.get("baseToken", {}).get("symbol", "?")
            liquidity = (pair.get("liquidity") or {}).get("usd", 0)
            volume = (pair.get("volume") or {}).get("h24", 0)

            print("\n-----------------------")
            print("Name:", name)
            print("Symbol:", symbol)
            print("Liquidity:", liquidity)
            print("24h Volume:", volume)
            print("Address:", address)
            print("Chart:", pair.get("url", ""))

    except requests.RequestException as error:
        print("API error:", error)

if __name__ == "__main__":
    scan()