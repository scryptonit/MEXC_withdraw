# MEXC_withdraw — automated withdrawals of a **native coin** (MEXC)

> **Important:** these scripts work **only with the network’s native coin** (e.g., ETH/OP/ARB as native ETH). **Tokens (ERC‑20, etc.) are not supported.**

## Project layout
```
MEXC_withdraw/
├─ .env                   # environment variables
├─ addresses.txt          # recipient EVM addresses, one per line
├─ mexc_coinlist.py       # lists coins, networks, fees & minimums
├─ mexc_auto_withdraw.py  # main withdrawal loop + delivery checks
├─ requirements.txt       # dependencies
└─ withdraw_loop.log      # log file (created by the script)
```

## Setup
1) Python 3.10+  
2) Install deps:
```bash
pip install -r requirements.txt
```
3) Create `.env` and fill in:

```dotenv
# MEXC API
MEXC_API_KEY=
MEXC_SECRET_KEY=

# RPC endpoints (delivery & balance checks)
RPC_OP=
RPC_ARB=
RPC_BASE=

# Telegram (optional; error alerts)
TG_BOT_TOKEN=
TG_CHAT_ID=
```

> **Whitelist & IP binding:** on the exchange, enable address whitelist and bind your server IP to the API key.

## Quick start

### 1) Inspect supported networks and fees
```bash
python mexc_coinlist.py
```
- Prints a numbered list of coins.  
- Enter the number or the ticker to see networks, fees (in coin and ~$) and withdraw minimums.  
- Use exact network labels from `netWork` (e.g., `OP`, `ARB`, `BASE`).

### 2) Run automated native‑coin withdrawals
```bash
python mexc_auto_withdraw.py
```
Tune the **CONFIG** section in `mexc_auto_withdraw.py`:  
- `TOKEN_CODE` — native coin ticker (e.g., `ETH`).  
- `NETWORK_WEIGHTS` — weighted random choice among networks (weights need not sum to 1).  
- `FEE_CAPS_COIN` — per‑network fee caps (in coin); networks above cap are skipped.  
- `AMOUNT_RANGE` — withdrawal amount range.  
- `DELAY_RANGE_SEC` — random delay between addresses (applied even when an address is skipped).  
- `DEST_BALANCE_THRESHOLD` — skip an address if its total native balance across the monitored networks ≥ threshold.  
- `POLL_INTERVAL_SEC` / `POLL_TIMEOUT_SEC` — delivery polling cadence and timeout.

What the script does:
- verifies withdraw is enabled and fee ≤ cap;
- selects a network by weights; lifts amount to meet network minimum;
- **aborts with error and sends a Telegram alert** if exchange balance is insufficient or delivery didn’t arrive within timeout;
- confirms delivery by observing a native‑balance increase (≈95% of the sent amount).

## `addresses.txt` format
One EVM address per line, e.g.:
```
0xAbCdef1234567890abcdef1234567890ABCDef12
0x1234...5678
```
Invalid / duplicate addresses are skipped.

## Anti‑clustering tips
- **Balance‑driven logic:** top up only addresses below threshold.  
- **Large randomization** of amounts and delays.  
- **Fee caps:** never withdraw to a network if its fee exceeds your cap.

## Disclaimer
Use at your own risk. Test with minimal amounts first.
