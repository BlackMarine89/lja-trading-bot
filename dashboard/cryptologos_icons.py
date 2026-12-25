"""CryptoLogos.cc icon URLs for dashboard pair labels (no exchange CDN)."""

from __future__ import annotations

_CRYPTOLOGOS_BASE = "https://cryptologos.cc/logos"

# symbol (base) -> filename on cryptologos.cc/logos/
_SLUG_BY_BASE: dict[str, str] = {
    "AAVE": "aave-aave-logo.png",
    "ADA": "cardano-ada-logo.png",
    "ALGO": "algorand-algo-logo.png",
    "APE": "apecoin-ape-ape-logo.png",
    "APT": "aptos-apt-logo.png",
    "ARB": "arbitrum-arb-logo.png",
    "ATOM": "cosmos-atom-logo.png",
    "AVAX": "avalanche-avax-logo.png",
    "BCH": "bitcoin-cash-bch-logo.png",
    "BNB": "bnb-bnb-logo.png",
    "BONK": "bonk1-bonk-logo.png",
    "BTC": "bitcoin-btc-logo.png",
    "CRV": "curve-dao-token-crv-logo.png",
    "DOGE": "dogecoin-doge-logo.png",
    "DOT": "polkadot-new-dot-logo.png",
    "ENA": "ethena-ena-logo.png",
    "ENS": "ethereum-name-service-ens-logo.png",
    "ETC": "ethereum-classic-etc-logo.png",
    "ETH": "ethereum-eth-logo.png",
    "FET": "artificial-superintelligence-alliance-fet-logo.png",
    "FIL": "filecoin-fil-logo.png",
    "FLOKI": "floki-inu-floki-logo.png",
    "FTM": "fantom-ftm-logo.png",
    "GALA": "gala-gala-logo.png",
    "GRT": "the-graph-grt-logo.png",
    "HBAR": "hedera-hbar-logo.png",
    "ICP": "internet-computer-icp-logo.png",
    "IMX": "immutable-x-imx-logo.png",
    "INJ": "injective-inj-logo.png",
    "JUP": "jupiter-ag-jup-logo.png",
    "LDO": "lido-dao-ldo-logo.png",
    "LINK": "chainlink-link-logo.png",
    "LTC": "litecoin-ltc-logo.png",
    "MANA": "decentraland-mana-logo.png",
    "MATIC": "polygon-matic-logo.png",
    "POL": "polygon-matic-logo.png",
    "NEAR": "near-protocol-near-logo.png",
    "OP": "optimism-ethereum-op-logo.png",
    "ORDI": "ordi-ordi-logo.png",
    "PENDLE": "pendle-pendle-logo.png",
    "PEPE": "pepe-pepe-logo.png",
    "RENDER": "render-token-rndr-logo.png",
    "RNDR": "render-token-rndr-logo.png",
    "RUNE": "thorchain-rune-logo.png",
    "SAND": "the-sandbox-sand-logo.png",
    "SEI": "sei-sei-logo.png",
    "SHIB": "shiba-inu-shib-logo.png",
    "SNX": "synthetix-network-token-snx-logo.png",
    "SOL": "solana-sol-logo.png",
    "STX": "stacks-stx-logo.png",
    "SUI": "sui-sui-logo.png",
    "SUSHI": "sushi-sushi-logo.png",
    "TAO": "bittensor-tao-logo.png",
    "TIA": "celestia-tia-logo.png",
    "TON": "toncoin-ton-logo.png",
    "TRX": "tron-trx-logo.png",
    "UNI": "uniswap-uni-logo.png",
    "USDC": "usd-coin-usdc-logo.png",
    "USDT": "tether-usdt-logo.png",
    "WIF": "dogwifhat-wif-logo.png",
    "WLD": "worldcoin-wld-logo.png",
    "XLM": "stellar-xlm-logo.png",
    "XRP": "xrp-xrp-logo.png",
    "XTZ": "tezos-xtz-logo.png",
    "ZEC": "zcash-zec-logo.png",
}


def base_coin_from_symbol(symbol: str) -> str:
    sym = str(symbol or "").upper().strip()
    if not sym:
        return ""
    if "/" in sym:
        return sym.split("/", 1)[0].strip()
    if sym.endswith("USDT"):
        return sym[:-4]
    return sym


def cryptologos_icon_url(symbol: str) -> str:
    """Public CryptoLogos URL, or empty string when unknown (no icon)."""
    base = base_coin_from_symbol(symbol)
    if not base:
        return ""
    fn = _SLUG_BY_BASE.get(base)
    if not fn:
        return ""
    return f"{_CRYPTOLOGOS_BASE}/{fn}"
