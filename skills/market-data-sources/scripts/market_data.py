#!/usr/bin/env python3
"""Read free Solana swap quotes, DEX candles, and Coinalyze derivatives data."""

import argparse
import json
import os
import re
import sys
import time
from decimal import Decimal
from urllib.parse import urlencode

from live_price import GECKOTERMINAL, SOLANA_MINT, QuoteClient, positive_number, solana_mint, utc


JUPITER = "https://api.jup.ag/swap/v2/order"
COINALYZE = "https://api.coinalyze.net/v1"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
CANDLE_SECONDS = {"minute": 60, "hour": 3600, "day": 86400}


def mint_arg(value):
    mint = USDC if value.upper() == "USDC" else solana_mint(value)
    if not mint:
        raise argparse.ArgumentTypeError("use a verified Solana mint address, METADAO, or USDC")
    return mint


def bounded_int(low, high):
    def parse(value):
        number = int(value)
        if not low <= number <= high:
            raise argparse.ArgumentTypeError(f"use an integer between {low} and {high}")
        return number
    return parse


def market_symbol(value):
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,30}", value):
        raise argparse.ArgumentTypeError("use a Coinalyze market ID such as BTCUSDT_PERP.A")
    return value


def jupiter_quote(client, args):
    source = "Jupiter"
    query = urlencode({"inputMint": args.input_mint, "outputMint": args.output_mint,
                       "amount": args.amount})
    fetched, payload = client.fetch(source, f"{JUPITER}?{query}")
    if not isinstance(payload, dict):
        return None
    try:
        input_raw = int(payload["inAmount"])
        output_raw = int(payload["outAmount"])
    except (KeyError, TypeError, ValueError):
        return None
    if (payload.get("inputMint") != args.input_mint or payload.get("outputMint") != args.output_mint
            or input_raw != args.amount or output_raw <= 0):
        return None
    input_amount = Decimal(input_raw).scaleb(-args.input_decimals)
    output_amount = Decimal(output_raw).scaleb(-args.output_decimals)
    return {"source": source, "type": "indicative swap quote", "retrieved_at": utc(fetched),
            "input_mint": args.input_mint, "output_mint": args.output_mint,
            "input_amount_raw": input_raw, "output_amount_raw": output_raw,
            "input_amount": format(input_amount, "f"), "output_amount": format(output_amount, "f"),
            "output_per_input": format(output_amount / input_amount, ".12g"),
            "router": payload.get("router")}


def gecko_candles(client, args):
    if not SOLANA_MINT.fullmatch(args.pool):
        return None
    source = "GeckoTerminal"
    query = urlencode({"limit": args.limit + 1, "currency": "usd", "token": args.token})
    url = f"{GECKOTERMINAL}/solana/pools/{args.pool}/ohlcv/{args.timeframe}?{query}"
    fetched, payload = client.fetch(source, url)
    if not isinstance(payload, dict):
        return None
    data = payload.get("data", {}).get("attributes", {}).get("ohlcv_list", [])
    period = CANDLE_SECONDS[args.timeframe]
    candles = []
    for row in reversed(data):
        if len(row) != 6:
            continue
        started = positive_number(row[0])
        if started and started + period <= fetched:
            candles.append([utc(started), *row[1:]])
    if not candles:
        return None
    return {"source": source, "pool_address": args.pool,
            "source_url": f"https://www.geckoterminal.com/solana/pools/{args.pool}",
            "token_side": args.token, "tokens": payload.get("meta", {}),
            "timeframe": args.timeframe, "currency": "USD", "retrieved_at": utc(fetched),
            "columns": ["start_utc", "open", "high", "low", "close", "volume"],
            "candles": candles[-args.limit:]}


def coinalyze_data(client, args):
    source = "Coinalyze"
    key = os.environ.get("COINALYZE_API_KEY", "").strip()
    if not key:
        client.errors.append({"source": source, "error": "COINALYZE_API_KEY is unavailable"})
        return None
    if args.metric == "markets":
        url = f"{COINALYZE}/future-markets"
        asset = args.symbols[0].upper()
        params = {}
    else:
        url = f"{COINALYZE}/{args.metric}"
        params = {"symbols": ",".join(args.symbols)}
    if args.metric in ("open-interest", "liquidation-history"):
        params["convert_to_usd"] = "true"
    if args.metric == "liquidation-history":
        end = int(time.time()) // 3600 * 3600
        params.update(interval="1hour", **{"from": end - args.hours * 3600, "to": end - 1})
    fetched, payload = client.fetch(source, url + ("?" + urlencode(params) if params else ""),
                                    credential=("api_key", key))
    if not isinstance(payload, list):
        return None
    if args.metric == "markets":
        rows = [row for row in payload if row.get("base_asset") == asset and row.get("is_perpetual")]
        if not rows:
            return None
        return {"source": source, "base_asset": asset, "retrieved_at": utc(fetched), "data": rows}
    requested = set(args.symbols)
    rows = [row for row in payload if row.get("symbol") in requested]
    if args.metric == "liquidation-history":
        rows = [row for row in rows if row.get("history")]
    by_market = {row["symbol"]: row for row in rows}
    return {"source": source, "metric": args.metric, "retrieved_at": utc(fetched),
            "currency": "USD" if params.get("convert_to_usd") else None,
            "query": params, "data": list(by_market.values()),
            "unavailable_markets": sorted(requested - by_market.keys())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh", action="store_true", help="Bypass the 20-second cache")
    modes = parser.add_subparsers(dest="mode", required=True)

    swaps = modes.add_parser("jupiter", help="Get an exact-input swap quote without a wallet")
    swaps.add_argument("input_mint", type=mint_arg)
    swaps.add_argument("output_mint", type=mint_arg)
    swaps.add_argument("amount", type=bounded_int(1, 2**64 - 1), help="Input in smallest units")
    swaps.add_argument("--input-decimals", type=bounded_int(0, 255), required=True)
    swaps.add_argument("--output-decimals", type=bounded_int(0, 255), required=True)
    swaps.set_defaults(run=jupiter_quote)

    candles = modes.add_parser("candles", help="Get completed GeckoTerminal pool candles")
    candles.add_argument("pool", help="Exact Solana pool address")
    candles.add_argument("timeframe", choices=CANDLE_SECONDS)
    candles.add_argument("--token", choices=("base", "quote"), default="base")
    candles.add_argument("--limit", type=bounded_int(1, 999), default=30)
    candles.set_defaults(run=gecko_candles)

    derivatives = modes.add_parser("coinalyze", help="Get free per-market derivatives data")
    derivatives.add_argument("metric", choices=("markets", "funding-rate", "open-interest",
                                                "liquidation-history"))
    derivatives.add_argument("symbols", type=market_symbol, nargs="+")
    derivatives.add_argument("--hours", type=bounded_int(1, 168), default=24,
                             help="Completed hourly bars for liquidation history")
    derivatives.set_defaults(run=coinalyze_data)

    args = parser.parse_args()
    if args.mode == "jupiter" and args.input_mint == args.output_mint:
        parser.error("use different input and output mints")
    if args.mode == "coinalyze":
        args.symbols = list(dict.fromkeys(args.symbols))
        if args.metric == "markets" and len(args.symbols) != 1:
            parser.error("markets takes one base asset, such as BTC")
        if len(args.symbols) > 20:
            parser.error("Coinalyze accepts at most 20 market IDs per request")
    client = QuoteClient(args.refresh)
    result = args.run(client, args)
    if result is None:
        print(json.dumps({"unavailable": args.mode, "source_errors": client.errors}, indent=2))
        return 2
    print(json.dumps(result, indent=2))
    return 2 if result.get("unavailable_markets") else 0


if __name__ == "__main__":
    sys.exit(main())
