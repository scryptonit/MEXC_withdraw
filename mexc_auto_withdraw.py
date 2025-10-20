import os
import sys
import time
import random
from typing import Dict, List, Tuple, Optional

import ccxt
import requests
from dotenv import load_dotenv
from loguru import logger
from web3 import Web3

load_dotenv()

# =================== КОНФИГ ===================

TOKEN_CODE = "ETH"

# Вероятности выбора сети
NETWORK_WEIGHTS: Dict[str, float] = {
    "OP":   1,
    "ARB":  0.0,
    "BASE": 0.0,
}

# Верхний предел комиссии по сети (в монете). Если fee > cap, то сеть отбрасываем
FEE_CAPS_COIN: Dict[str, float] = {
    "OP":   0.00001,
    "ARB":  0.00008,
    "BASE": 0.000025,
}

AMOUNT_RANGE = (0.005, 0.015)   # Диапазон  min, max суммы вывода (в монете)
DELAY_RANGE_SEC = (3600, 7200)    # Пауза между отправками
DEST_BALANCE_THRESHOLD = 0.006    # Если у адреса суммарно по указанным сетям (рпц) >= порога — пропускаем

POLL_INTERVAL_SEC = 120           # Как часто проверять поступление
POLL_TIMEOUT_SEC  = 20 * 60       # Таймаут ожидания поступления, затем стоп

# RPC для проверки суммарного баланса
RPC_URLS = {
    "ETH":  os.getenv("RPC_ETH"),
    "OP":   os.getenv("RPC_OP"),
    "ARB":  os.getenv("RPC_ARB"),
    "BASE": os.getenv("RPC_BASE"),
}
 
ADDRESSES_FILE = "addresses.txt"  # Файл с адресами
LOG_FILE       = "withdraw_loop.log"  # Файл логов

# =============================================

API_KEY    = os.getenv("MEXC_API_KEY")
SECRET_KEY = os.getenv("MEXC_SECRET_KEY")


TG_TOKEN = os.getenv("TG_BOT_TOKEN") or ""
TG_CHAT  = os.getenv("TG_CHAT_ID") or ""

def setup_logging():
    logger.remove()
    logger.add(sys.stdout, level="INFO",
               format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <7}</level> | <cyan>{message}</cyan>")
    logger.add(LOG_FILE, level="DEBUG", rotation="5 MB", retention="14 days",
               format="{time:YYYY-MM-DD HH:mm:ss} | {level: <7} | {message}")

def send_telegram(text: str):
    if not TG_TOKEN or not TG_CHAT:
        logger.info("Telegram is not configured; logging to console/file only.")
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            json={"chat_id": TG_CHAT, "text": text},
            timeout=10
        )
    except Exception as e:
        logger.error(f"Failed to send Telegram alert: {e}")

def safe_float(x) -> Optional[float]:
    try:
        return float(x) if x is not None else None
    except Exception:
        return None

def get_ex() -> ccxt.mexc:
    ex = ccxt.mexc({
        'enableRateLimit': True,
        'apiKey': API_KEY or None,
        'secret': SECRET_KEY or None,
        'options': {'adjustForTimeDifference': True}
    })
    logger.info("Loading markets.")
    ex.load_markets()
    logger.info(f"Markets loaded: {len(ex.markets)}")
    return ex

def fetch_currencies_strict(ex: ccxt.mexc) -> dict:
    cur = {}
    try:
        logger.info("fetch_currencies().")
        cc = ex.fetch_currencies() or {}
        logger.info(f"fetch_currencies -> {len(cc)} currencies")
        if cc:
            cur = cc
    except Exception as e:
        logger.warning(f"fetch_currencies failed: {e}")

    if cur:
        return cur

    if not (API_KEY and SECRET_KEY):
        logger.error("Currencies are empty and API keys are missing; private fallback unavailable.")
        return {}

    try:
        logger.info("Fallback: v3PrivateGetCapitalConfigGetall().")
        raw = ex.v3PrivateGetCapitalConfigGetall()
        mapped = {}
        if isinstance(raw, list):
            for item in raw:
                if not isinstance(item, dict) or 'coin' not in item:
                    logger.debug("Skipping entry without 'coin'.")
                    continue
                code = str(item['coin']).upper()
                network_list = item.get('networkList')
                if not isinstance(network_list, list):
                    logger.debug(f"Skipping {code}: 'networkList' missing or not a list.")
                    continue
                mapped[code] = {
                    'code': code,
                    'info': {'networkList': network_list},
                    'networks': None,
                }
        logger.info(f"capital/config/getall mapped -> {len(mapped)} currencies")
        return mapped
    except Exception as e:
        logger.error(f"Private fallback failed: {e}")
        return {}

def extract_networks_strict(cur: dict) -> Dict[str, dict]:
    out: Dict[str, dict] = {}

    nets = cur.get('networks')
    if isinstance(nets, dict):
        for label, ni in nets.items():
            if not isinstance(ni, dict):
                logger.debug(f"Skipping normalized network '{label}': invalid structure.")
                continue
            fee = safe_float(ni.get('fee'))
            wd  = ni.get('withdraw')
            wd_min = None
            limits = ni.get('limits')
            if isinstance(limits, dict):
                wdl = limits.get('withdraw')
                if isinstance(wdl, dict):
                    wd_min = safe_float(wdl.get('min'))
            if fee is None or wd is None or wd_min is None:
                logger.debug(f"Skipping normalized '{label}': missing fee/withdraw/min.")
                continue
            out[str(label)] = {'fee': fee, 'withdraw': bool(wd), 'min': wd_min}

    info = cur.get('info')
    if isinstance(info, dict):
        network_list = info.get('networkList')
        if isinstance(network_list, list):
            for it in network_list:
                if not isinstance(it, dict):
                    logger.debug("Skipping raw entry: not a dict.")
                    continue
                if 'netWork' not in it or 'withdrawFee' not in it or 'withdrawEnable' not in it or 'withdrawMin' not in it:
                    logger.debug("Skipping raw entry: required field missing.")
                    continue
                label = str(it['netWork']).strip()
                fee   = safe_float(it['withdrawFee'])
                wd    = bool(it['withdrawEnable'])
                wdmin = safe_float(it['withdrawMin'])
                if not label or fee is None or wdmin is None:
                    logger.debug("Skipping raw entry: empty label or invalid fee/min.")
                    continue
                out[label] = {'fee': fee, 'withdraw': wd, 'min': wdmin}

    return out

def get_price_usd(ex: ccxt.mexc, code: str) -> Optional[float]:
    if code in {"USDT", "USDC"}:
        return 1.0
    symbol = f"{code}/USDT"
    if symbol not in ex.markets:
        logger.info(f"{code}/USDT market not found; USD hints will be omitted.")
        return None
    try:
        t = ex.fetch_ticker(symbol)
        p = t.get('last') if isinstance(t, dict) else None
        return float(p) if p is not None else None
    except Exception as e:
        logger.info(f"fetch_ticker({symbol}) failed: {e}")
        return None

def w3_for(net_label: str) -> Web3:
    key = "ETH" if net_label == "ERC20" else net_label
    url = RPC_URLS.get(key)
    if not url:
        raise RuntimeError(f"Missing RPC for network '{net_label}' (env RPC_{key}).")
    return Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": 15}))

def get_native_balance(net_label: str, address: str) -> float:
    w3 = w3_for(net_label)
    wei = w3.eth.get_balance(Web3.to_checksum_address(address))
    return wei / 10**18

def sum_balances(address: str, net_labels: List[str]) -> float:
    total = 0.0
    for n in net_labels:
        try:
            b = get_native_balance(n, address)
            logger.debug(f"[{address}] {n} balance: {b:.10f}")
            total += b
        except Exception as e:
            logger.debug(f"[{address}] failed to read {n} balance: {e}")
    return total

def weighted_choice(weights: Dict[str, float]) -> str:
    nets, probs = zip(*weights.items())
    return random.choices(nets, probs)[0]

def sleep_jitter():
    s = random.randint(*DELAY_RANGE_SEC)
    logger.info(f"Sleeping {s} seconds.")
    time.sleep(s)

def ensure_min_amount_strict(cur: dict, net_label: str, amount: float) -> float:
    wd_min = None
    nets = cur.get('networks')
    if isinstance(nets, dict) and net_label in nets:
        ni = nets[net_label]
        limits = ni.get('limits')
        if isinstance(limits, dict):
            wdl = limits.get('withdraw')
            if isinstance(wdl, dict) and 'min' in wdl:
                wd_min = safe_float(wdl['min'])

    if wd_min is None:
        info = cur.get('info')
        if isinstance(info, dict):
            network_list = info.get('networkList')
            if isinstance(network_list, list):
                for it in network_list:
                    if isinstance(it, dict) and it.get('netWork') == net_label and 'withdrawMin' in it:
                        wd_min = safe_float(it['withdrawMin'])
                        break

    a = amount
    if wd_min is not None and a < wd_min:
        lift = wd_min * 1.05
        logger.info(f"Amount {a:.8f} < network min {wd_min}, lifting to {lift:.8f}.")
        a = lift
    return float(f"{a:.8f}")

def get_free_balance(ex: ccxt.mexc, code: str) -> float:
    try:
        bal = ex.fetch_balance()
        entry = bal.get(code) or {}
        free = entry.get('free')
        if free is None:
            free = (bal.get('free') or {}).get(code)
        return float(free) if free is not None else 0.0
    except Exception as e:
        logger.error(f"Failed to fetch balance: {e}")
        return 0.0

def ensure_enough_balance_or_die(ex: ccxt.mexc, code: str, required: float):
    free = get_free_balance(ex, code)
    logger.info(f"Exchange free balance: {free:.8f} {code} (required: {required:.8f})")
    if free + 1e-12 < required:
        msg = f"Insufficient exchange balance: free={free:.8f} {code}, required={required:.8f} {code}. Stopping."
        logger.error(msg)
        send_telegram(msg)
        sys.exit(1)

def pick_eligible_network_strict(cur: dict,
                                 weights: Dict[str, float],
                                 fee_caps: Dict[str, float]) -> Tuple[str, Optional[float]]:

    nets = extract_networks_strict(cur)
    eligible: Dict[str, float] = {}

    for label, info in nets.items():
        if label not in weights:
            continue
        if not info.get('withdraw', False):
            logger.info(f"Network {label} excluded: withdraw disabled.")
            continue
        fee = info.get('fee')
        if fee is None:
            logger.info(f"Network {label} excluded: fee missing.")
            continue
        cap = fee_caps.get(label)
        if cap is not None and fee > cap:
            logger.info(f"Network {label} excluded: fee {fee} > cap {cap}.")
            continue
        eligible[label] = weights[label]

    if not eligible:
        logger.warning("No eligible networks after strict checks.")
        return "", None

    total_w = sum(eligible.values())
    if total_w <= 0:
        logger.warning("Eligible networks have zero total weight.")
        return "", None

    norm = {k: v / total_w for k, v in eligible.items()}
    choice = weighted_choice(norm)
    fee_coin = nets[choice]['fee']
    logger.info(f"Chosen network: {choice} (fee={fee_coin})")
    return choice, fee_coin

def withdraw_native(ex: ccxt.mexc, code: str, net_label: str, to_addr: str, amount: float) -> dict:
    params = {'network': net_label, 'netWork': net_label}
    logger.info(f"Submitting: {amount:.8f} {code} -> {to_addr} on {net_label}")
    resp = ex.withdraw(code=code, amount=amount, address=to_addr, tag=None, params=params)
    logger.debug(f"Exchange response: {resp}")
    return resp

def wait_arrival(address: str, expect_delta: float, nets_sum: List[str]) -> bool:
    baseline = sum_balances(address, nets_sum)
    logger.info(f"[{address}] baseline across {nets_sum}: {baseline:.8f}")
    t0 = time.time()
    while True:
        cur = sum_balances(address, nets_sum)
        delta = cur - baseline
        elapsed = int(time.time() - t0)
        logger.debug(f"[{address}] elapsed={elapsed}s delta={delta:.8f} target>={expect_delta*0.95:.8f}")
        if delta >= expect_delta * 0.95:
            logger.info(f"[{address}] arrival confirmed: +{delta:.8f}")
            return True
        if time.time() - t0 > POLL_TIMEOUT_SEC:
            logger.error(f"[{address}] arrival timeout after {POLL_TIMEOUT_SEC}s.")
            return False
        time.sleep(POLL_INTERVAL_SEC)

def read_addresses(path: str) -> List[str]:
    if not os.path.exists(path):
        logger.error(f"Addresses file not found: {path}")
        return []
    raws = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            raws.append(s)
    valid = []
    for a in raws:
        try:
            ca = Web3.to_checksum_address(a)
            valid.append(ca)
        except Exception:
            logger.warning(f"Skipping invalid EVM address: {a}")
    seen = set()
    out = []
    for a in valid:
        k = a.lower()
        if k in seen:
            logger.info(f"Skipping duplicate address: {a}")
            continue
        seen.add(k)
        out.append(a)
    logger.info(f"Loaded {len(out)} addresses from {path}.")
    return out

def main():
    setup_logging()
    logger.info("Starting strict MEXC withdraw loop.")

    for n in NETWORK_WEIGHTS.keys():
        key = "ETH" if n == "ERC20" else n
        if not RPC_URLS.get(key):
            logger.error(f"Missing RPC for {n}. Set RPC_{key} in .env.")
            sys.exit(1)

    ex = get_ex()
    currencies = fetch_currencies_strict(ex)
    if not currencies or TOKEN_CODE not in currencies:
        logger.error("Failed to load currencies or TOKEN_CODE not present.")
        sys.exit(1)

    price_usd = get_price_usd(ex, TOKEN_CODE)
    if price_usd is not None:
        logger.info(f"{TOKEN_CODE}/USDT ≈ ${price_usd:,.6f}")
    else:
        logger.info(f"{TOKEN_CODE}/USDT price not available; USD hints will be omitted.")

    wallets = read_addresses(ADDRESSES_FILE)
    if not wallets:
        logger.error("No valid addresses; exiting.")
        sys.exit(1)

    nets_sum = list(NETWORK_WEIGHTS.keys())
    logger.info(f"Networks for total-sum check: {nets_sum}")

    while True:
        for addr in wallets:
            total = sum_balances(addr, nets_sum)
            logger.info(f"[{addr}] total native balance across {nets_sum}: {total:.8f} {TOKEN_CODE}")
            if total >= DEST_BALANCE_THRESHOLD:
                logger.info(f"[{addr}] threshold reached (≥ {DEST_BALANCE_THRESHOLD}); skipping.")
                s = random.randint(*DELAY_RANGE_SEC)
                logger.info(f"Sleeping {s} seconds.")
                time.sleep(s)
                continue

            cur = currencies[TOKEN_CODE]
            net_label, fee_coin = pick_eligible_network_strict(cur, NETWORK_WEIGHTS, FEE_CAPS_COIN)
            if not net_label:
                logger.warning("No eligible network after strict filtering; skipping this address.")
                continue

            amt = random.uniform(*AMOUNT_RANGE)
            amt_before = amt
            amt = ensure_min_amount_strict(cur, net_label, amt)
            if amt != amt_before:
                logger.info(f"Amount adjusted from {amt_before:.8f} to {amt:.8f} due to withdrawMin.")

            ensure_enough_balance_or_die(ex, TOKEN_CODE, amt)

            fee_str = "unknown" if fee_coin is None else f"{fee_coin:g} {TOKEN_CODE}"
            if price_usd is not None and fee_coin is not None:
                logger.info(f"Selected network {net_label}: fee {fee_str} (~${fee_coin*price_usd:,.4f})")
            else:
                logger.info(f"Selected network {net_label}: fee {fee_str}")

            try:
                resp = withdraw_native(ex, TOKEN_CODE, net_label, addr, amt)
                msg_id = resp.get('id') if isinstance(resp, dict) else None
                logger.info(f"Submitted. Exchange id: {msg_id}")
            except ccxt.BaseError as e:
                logger.error(f"Withdraw error: {e}")
                continue
            except Exception as e:
                logger.error(f"Unexpected submit error: {e}")
                continue

            ok = wait_arrival(addr, amt, nets_sum)
            if not ok:
                msg = f"Delivery timeout: {amt} {TOKEN_CODE} on {net_label} -> {addr}"
                logger.error(msg)
                send_telegram(msg)  
                sys.exit("Stopping due to delivery timeout.")

            sleep_jitter()

        logger.info("One full round completed. Restarting")

if __name__ == "__main__":
    main()
