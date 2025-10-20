import os
import ccxt
from dotenv import load_dotenv

load_dotenv()

API_KEY = os.getenv("MEXC_API_KEY")
SECRET_KEY = os.getenv("MEXC_SECRET_KEY")

def get_ex() -> ccxt.mexc:
    ex = ccxt.mexc({
        'enableRateLimit': True,
        'apiKey': API_KEY,
        'secret': SECRET_KEY,
        'options': {'adjustForTimeDifference': True},
    })
    ex.load_markets()
    return ex

def safe_float(x):
    try:
        return float(x) if x is not None else None
    except Exception:
        return None

def fetch_currencies_any(ex: ccxt.mexc) -> dict:
    try:
        cur = ex.fetch_currencies() or {}
        if cur:
            return cur
    except Exception:
        pass

    if not (API_KEY and SECRET_KEY):
        return {}

def extract_networks(cur: dict) -> dict:
    out = {}
    # print(cur)
    raw = (cur.get('info').get('networkList'))
    for it in raw:
        net = str(it.get('netWork'))
        out[net] = {
            'fee': safe_float(it.get('withdrawFee')),
            'withdraw': bool(it.get('withdrawEnable', True)),
            'min': safe_float(it.get('withdrawMin')),
        }
    return out

def find_usdt_symbol(ex: ccxt.mexc, code: str) -> str | None:
    direct = f"{code}/USDT"
    if direct in ex.markets:
        return direct
    for sym, m in ex.markets.items():
        if m.get('base') == code and m.get('quote') == 'USDT':
            return sym
    return None

def get_price_usd(ex: ccxt.mexc, code: str) -> float | None:
    if code in {"USDT", "USDC"}:
        return 1.0
    sym = find_usdt_symbol(ex, code)
    if not sym:
        return None
    try:
        t = ex.fetch_ticker(sym)
        p = t.get('last') or t.get('close')
        return float(p) if p is not None else None
    except Exception:
        return None

def codes_with_networks(currencies: dict) -> list[str]:
    out = []
    for code, cur in (currencies or {}).items():
        if extract_networks(cur):
            out.append(code)
    out.sort()
    return out

def print_enumerated(codes: list[str]):
    for i, code in enumerate(codes, 1):
        print(f"{i:4d}. {code}")

def show_networks_and_fees(ex: ccxt.mexc, currencies: dict, code: str):
    code = code.upper()
    cur = currencies.get(code)
    nets = extract_networks(cur)
    price = get_price_usd(ex, code)
    for net in sorted(nets.keys(), key=lambda s: s.upper()):
        e = nets[net]
        fee_coin = e.get('fee')
        fee_coin_s = "—" if fee_coin is None else f"{fee_coin:g} {code}"
        fee_usd_s = " $?" if (price is None or fee_coin is None) else f"≈ ${fee_coin * price:,.4f}"
        wd_flag = "ON " if e.get('withdraw', True) else "OFF"
        min_s = "-" if e.get('min') is None else f"min {e.get('min'):g} {code}"
        print(f"{net}: ({fee_coin_s}, {fee_usd_s})  [withdraw: {wd_flag}]  {min_s}")


def main():
    ex = get_ex()
    currencies = fetch_currencies_any(ex)
    codes = codes_with_networks(currencies)
    print_enumerated(codes)
    user = input("# or TICKER: ").strip()
    if user.isdigit():
        idx = int(user)
        code = codes[idx - 1]
    else:
        code = user.upper()
    show_networks_and_fees(ex, currencies, code)

if __name__ == "__main__":
    main()
