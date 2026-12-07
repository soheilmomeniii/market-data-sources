#!/usr/bin/env python3
"""Fetch on-demand spot or Hyperliquid perpetual quotes with no credentials."""

import argparse
import hashlib
import json
import math
import re
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote
from urllib.request import Request, urlopen


HYPERLIQUID = "https://api.hyperliquid.xyz/info"
BINANCE = "https://data-api.binance.vision/api/v3/ticker/bookTicker"
DEFILLAMA = "https://coins.llama.fi/prices/current/"
COINPAPRIKA = "https://api.coinpaprika.com/v1/tickers"
GECKOTERMINAL = "https://api.geckoterminal.com/api/v2/networks"
DEX_SCREENER = "https://api.dexscreener.com/token-pairs/v1"
CACHE = Path.home() / ".cache" / "market-data-sources"
CACHE_SECONDS = 20
SOLANA_MINT = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")
SOLANA_TOKENS = {"METADAO": "METAwkXcqyXKy1AtsSgJ8JiUHwGCafnZL38n3vYmeta"}

# Known aliases have exact provider IDs. Other tokens require a resolved
# provider ID, so ticker collisions cannot silently select another token.
ASSETS = {
    "BTC": ("bitcoin", "btc-bitcoin"),
    "ETH": ("ethereum", "eth-ethereum"),
    "SOL": ("solana", "sol-solana"),
    "HYPE": ("hyperliquid", "hype-hyperliquid"),
    "PUMP": ("pump-fun", "pump-pumpfun"),
    "DRV": ("derive", "drv7-derive"),
    "ZEC": ("zcash", "zec-zcash"),
    "USDC": ("usd-coin", "usdc-usd-coin"),
    "USDT": ("tether", "usdt-tether"),
}
HL_DEFAULT_SPOT = {"HYPE": "HYPE/USDC", "DRV": "DRV/USDC"}


def utc(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat(timespec="seconds")


def positive_number(value):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) and result > 0 else None


class QuoteClient:
    def __init__(self, refresh=False):
        self.refresh = refresh
        self.errors = []
        self.last_request = {}

    def fetch(self, source, url, body=None, *, credential=None):
        data = json.dumps(body, sort_keys=True).encode() if body is not None else None
        fingerprint = json.dumps(credential).encode() if credential else b""
        key = hashlib.sha256(url.encode() + (data or b"") + fingerprint).hexdigest()
        path = CACHE / (key + ".json")
        if not self.refresh:
            try:
                timestamp, payload = json.loads(path.read_text())
                if 0 <= time.time() - timestamp <= CACHE_SECONDS:
                    return timestamp, payload
            except (OSError, ValueError, TypeError):
                pass

        request = Request(url, data=data, headers={
            "Accept": "application/json", "Content-Type": "application/json",
            "User-Agent": "market-data-sources/1",
        })
        if credential:
            request.add_unredirected_header(*credential)
        # Back off on 429 and 5xx (2 s, then 5 s), then give up so the caller falls through.
        for backoff in (2, 5, None):
            delay = self.last_request.get(source, 0) + 1 - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            self.last_request[source] = time.monotonic()
            try:
                with urlopen(request, timeout=7) as response:
                    payload = json.load(response)
                break
            except (OSError, ValueError) as error:
                code = getattr(error, "code", None)
                if backoff and (code == 429 or (isinstance(code, int) and code >= 500)):
                    time.sleep(backoff)
                    continue
                label = f"HTTP {code}" if code else str(error)
                self.errors.append({"source": source, "error": label})
                return time.time(), None

        timestamp = time.time()
        try:
            CACHE.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(mode="w", dir=CACHE, delete=False) as file:
                json.dump([timestamp, payload], file)
                temporary = Path(file.name)
            temporary.replace(path)
        except OSError:
            pass
        return timestamp, payload


def quote_row(price, source, instrument, currency, kind, retrieved, as_of=None):
    price = positive_number(price)
    if price is None:
        return None
    return {
        "price": price,
        "source": source,
        "instrument": instrument,
        "quote_currency": currency,
        "price_type": kind,
        "market_timestamp": utc(as_of) if as_of is not None else None,
        "retrieved_at": utc(retrieved),
    }


def hyperliquid_spot(client, symbols):
    source = "Hyperliquid spot"
    fetched, payload = client.fetch(source, HYPERLIQUID, {"type": "spotMetaAndAssetCtxs"})
    if not isinstance(payload, list) or len(payload) != 2:
        return {}
    metadata, contexts = payload
    if not isinstance(metadata, dict) or not isinstance(contexts, list):
        return {}
    tokens = {token["index"]: token["name"] for token in metadata.get("tokens", [])}
    mids = {row["coin"]: row.get("midPx") for row in contexts}
    results = {}
    for market in metadata.get("universe", []):
        base, currency = (tokens.get(index) for index in market["tokens"])
        pair = f"{base}/{currency}"
        if pair in symbols:
            result = quote_row(mids.get(market["name"]), source, pair, currency,
                               "midpoint", fetched)
            if result:
                results[pair] = result
    return results


def hyperliquid_perp(client, symbols):
    results = {}
    namespaces = {}
    for symbol in symbols:
        namespace = symbol.partition(":")[0] if ":" in symbol else ""
        namespaces.setdefault(namespace, []).append(symbol)
    for dex, markets in namespaces.items():
        source = "Hyperliquid perpetual"
        fetched, payload = client.fetch(source, HYPERLIQUID, {"type": "allMids", "dex": dex})
        if not isinstance(payload, dict):
            continue
        for market in markets:
            result = quote_row(payload.get(market), source, market, None,
                               "perp midpoint or last trade", fetched)
            if result:
                results[market] = result
    return results


def binance_spot(client, pending):
    source = "Binance spot"
    markets = {}
    for token in pending:
        if token in ASSETS:
            markets[token] = (token + "USDC", "USDC")
        elif token.startswith("binance:"):
            pair = token.removeprefix("binance:")
            for currency in ("USDC", "USDT", "USD", "EUR", "BTC", "ETH"):
                if pair.endswith(currency) and len(pair) > len(currency):
                    markets[token] = (pair, currency)
                    break
    if not markets:
        return {}
    fetched, payload = client.fetch(source, BINANCE)
    books = {row["symbol"]: row for row in payload} if isinstance(payload, list) else {}
    results = {}
    for token, (pair, currency) in markets.items():
        row = books.get(pair, {})
        bid, ask = (positive_number(row.get(key)) for key in ("bidPrice", "askPrice"))
        if bid and ask and bid <= ask:
            midpoint = (Decimal(str(bid)) + Decimal(str(ask))) / 2
            results[token] = quote_row(midpoint, source, pair, currency,
                                       "midpoint", fetched)
    return results


def aggregated_spot(client, pending):
    results = {}
    ids = {}
    for token in pending:
        if token in ASSETS:
            ids[token] = "coingecko:" + ASSETS[token][0]
        elif token.startswith(("coingecko:", "llama:")):
            ids[token] = token.removeprefix("llama:")
        elif mint := solana_mint(token):
            ids[token] = f"solana:{mint}"
    if ids:
        url = DEFILLAMA + quote(",".join(sorted(set(ids.values()))), safe=",:")
        fetched, payload = client.fetch("DefiLlama", url)
        prices = (payload or {}).get("coins", {}) if isinstance(payload, dict) else {}
        for token, key in ids.items():
            value = prices.get(key, {})
            as_of = positive_number(value.get("timestamp"))
            confidence = positive_number(value.get("confidence"))
            if as_of and -10 <= time.time() - as_of <= 300 and confidence and confidence >= 0.9:
                result = quote_row(value.get("price"), "DefiLlama", key, "USD",
                                   "aggregated spot", fetched, as_of)
                if result:
                    results[token] = result

    ids = {token: ASSETS[token][1] if token in ASSETS else token.removeprefix("paprika:")
           for token in pending if token not in results and (token in ASSETS or token.startswith("paprika:"))}
    if not ids:
        return results
    fetched, payload = client.fetch("CoinPaprika", COINPAPRIKA)
    prices = {row["id"]: row for row in payload} if isinstance(payload, list) else {}
    for token, key in ids.items():
        row = prices.get(key, {})
        try:
            as_of = datetime.fromisoformat(row["last_updated"].replace("Z", "+00:00")).timestamp()
        except (KeyError, TypeError, ValueError):
            continue
        if -10 <= time.time() - as_of <= 900:
            usd = row.get("quotes", {}).get("USD", {})
            result = quote_row(usd.get("price"), "CoinPaprika", key, "USD",
                               "delayed aggregated spot", fetched, as_of)
            if result:
                results[token] = result
    return results


def solana_mint(token):
    mint = SOLANA_TOKENS.get(token, token.removeprefix("llama:").removeprefix("solana:"))
    return mint if SOLANA_MINT.fullmatch(mint) else None


def active_pool(period):
    return any(positive_number(period.get(side)) for side in ("buys", "sells"))


def geckoterminal_spot(client, symbols):
    source = "GeckoTerminal"
    mints = {token: mint for token in symbols if (mint := solana_mint(token))}
    best = {}
    for mint in dict.fromkeys(mints.values()):
        fetched, payload = client.fetch(source, f"{GECKOTERMINAL}/solana/tokens/{mint}/pools")
        if not isinstance(payload, dict):
            break
        pools = []
        for item in payload.get("data", []):
            attrs = item.get("attributes", {})
            relationships = item.get("relationships", {})
            sides = [
                side for side in ("base", "quote")
                if relationships.get(side + "_token", {}).get("data", {}).get("id") == f"solana_{mint}"
            ]
            liquidity = positive_number(attrs.get("reserve_in_usd"))
            activity = (attrs.get("transactions") or {}).get("h1") or {}
            if len(sides) != 1 or not liquidity or not active_pool(activity):
                continue
            pool = attrs.get("address", "")
            if not SOLANA_MINT.fullmatch(pool):
                continue
            row = quote_row(attrs.get(sides[0] + "_token_price_usd"), source,
                            f"solana:{mint}", "USD", "DEX pool spot", fetched)
            if row:
                row.update(pool_address=pool, pool_liquidity_usd=liquidity,
                           source_url=f"https://www.geckoterminal.com/solana/pools/{pool}")
                pools.append(row)
        if pools:
            best[mint] = max(pools, key=lambda row: row["pool_liquidity_usd"])
    return {token: best[mint] for token, mint in mints.items() if mint in best}


def dex_screener_spot(client, symbols):
    source = "DEX Screener"
    mints = {token: mint for token in symbols if (mint := solana_mint(token))}
    unique = list(dict.fromkeys(mints.values()))
    best = {}
    # token-pairs lists every pool of one mint; tokens/v1 returns only one pair per token.
    for target in unique:
        batch = {target}
        fetched, payload = client.fetch(source, f"{DEX_SCREENER}/solana/{target}")
        if not isinstance(payload, list):
            continue
        for pool in payload:
            mint = pool.get("baseToken", {}).get("address")
            address = pool.get("pairAddress", "")
            liquidity = positive_number((pool.get("liquidity") or {}).get("usd"))
            activity = (pool.get("txns") or {}).get("h1") or {}
            if (pool.get("chainId") != "solana" or mint not in batch or not liquidity
                    or not SOLANA_MINT.fullmatch(address)
                    or not active_pool(activity)):
                continue
            row = quote_row(pool.get("priceUsd"), source, f"solana:{mint}", "USD",
                            "DEX pool spot", fetched)
            if row and (mint not in best or liquidity > best[mint]["pool_liquidity_usd"]):
                row.update(pool_address=address, pool_liquidity_usd=liquidity,
                           source_url=f"https://dexscreener.com/solana/{address}")
                best[mint] = row
    return {token: best[mint] for token, mint in mints.items() if mint in best}


def market_spot(client, symbols):
    results = {}
    pairs = {token: HL_DEFAULT_SPOT[token] for token in symbols if token in HL_DEFAULT_SPOT}
    if pairs:
        direct = hyperliquid_spot(client, pairs.values())
        results.update({token: direct[pair] for token, pair in pairs.items() if pair in direct})
    results.update(binance_spot(client, [token for token in symbols if token not in results]))
    results.update(geckoterminal_spot(client, [token for token in symbols if token not in results]))
    results.update(dex_screener_spot(client, [token for token in symbols if token not in results]))
    results.update(aggregated_spot(client, [token for token in symbols if token not in results]))
    return results


def normalize(symbol):
    prefix, colon, value = symbol.partition(":")
    if not colon:
        if SOLANA_MINT.fullmatch(symbol):
            return f"solana:{symbol}"
        return symbol.upper()
    prefix = prefix.lower()
    if prefix in ("coingecko", "paprika"):
        value = value.lower()
    elif prefix not in ("llama", "solana"):
        value = value.upper()
    return f"{prefix}:{value}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assets", nargs="+", help="Symbols separated by spaces or commas")
    lookup = {"spot": market_spot, "hl-spot": hyperliquid_spot, "hl-perp": hyperliquid_perp,
              "geckoterminal": geckoterminal_spot, "dex-screener": dex_screener_spot}
    parser.add_argument("--market", choices=lookup, default="spot")
    parser.add_argument("--refresh", action="store_true", help="Request fresh provider responses")
    args = parser.parse_args()
    symbols = list(dict.fromkeys(normalize(symbol) for symbol in re.split(r"[,\s]+", " ".join(args.assets))
                                 if symbol))
    invalid = [name for name in symbols if not re.fullmatch(r"[A-Za-z0-9@/:._-]{1,100}", name)]
    if not symbols or invalid or len(symbols) > 50:
        parser.error("supply 1–50 valid symbols, exact pairs, or asset IDs")

    client = QuoteClient(args.refresh)
    if args.market == "hl-spot":
        if any("/" not in symbol for symbol in symbols):
            parser.error("Hyperliquid spot takes exact pairs such as HYPE/USDC or UBTC/USDC")
    elif args.market == "hl-perp":
        if any("@" in symbol or "/" in symbol for symbol in symbols):
            parser.error("Hyperliquid perps take symbols such as BTC or xyz:GOLD")
    rows = lookup[args.market](client, symbols)
    missing = [symbol for symbol in symbols if symbol not in rows]
    print(json.dumps({"quotes": {symbol: rows[symbol] for symbol in symbols if symbol in rows},
                      "unavailable": missing, "source_errors": client.errors}, indent=2))
    return 2 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
