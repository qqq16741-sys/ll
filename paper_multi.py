"""多品种模拟实盘：自动拉 OKX 合约 24h 涨幅榜前 40 山寨+主流，只记录不下单。
2026-12-14 行情源由币安切 OKX 公开行情（币安接口本机 451 受限/418 限流）；
OKX 价格与币安有小偏差，币安独有山寨在 OKX 无 swap 的会被跳过。
用法：python3 paper_multi.py [轮询秒，默认30]
激进版参数：15m，快线8慢线15，止损0.5%止盈3%，单笔风险3%。
最多同时持仓 6 笔，总止损风险上限约 18%，避免无限堆仓把模拟盘打爆。
2026-12-13 复盘修复：计划止损 0.5% 实际平均亏 0.87% 才平（轮询太慢+逐个请求），
且同一品种止损后立刻重开连亏（MOG 四笔）。改为批量行情每 5 秒先查平仓、
开仓扫描降为每 60 秒，亏损平仓的品种冷却 30 分钟不再重开。
模拟资金 10000 USDT 全品种共用，每笔写 paper_trades.jsonl。
资金与持仓存 paper_state.json，重启后接着跑，不清零。
每轮刷新品种池：涨幅绝对值最大的 40 个 USDT 永续（排除稳定币/杠杆代币）。
"""
import json, os, sys, time
from common import all_prices, klines, price, sma, tickers_24hr

FAST, SLOW, SL, TP, RISK = 8, 15, 0.005, 0.03, 0.03
MAX_POSITIONS = 6
COOLDOWN_S = 1800  # 亏损平仓后同品种冷却秒数，防止损后立刻重开连亏
STATE_FILE = "paper_state.json"

def load_params():
    """读 evolve.py 进化出的参数，没有就用默认值。"""
    global FAST, SLOW, SL, TP
    try:
        with open("best_params.json") as fh:
            p = json.load(fh)
        FAST, SLOW, SL, TP = p["fast"], p["slow"], p["sl"], p["tp"]
    except Exception:
        pass

def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as fh:
            st = json.load(fh)
        return (float(st["cash"]),
                {k: tuple(v) for k, v in st["positions"].items()},
                {k: float(v) for k, v in st.get("cooldowns", {}).items()})
    return 10000.0, {}, {}

def save_state(cash, positions, cooldowns=None):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as fh:
        json.dump({"cash": cash, "positions": positions,
                   "cooldowns": cooldowns or {}}, fh)
    os.replace(tmp, STATE_FILE)

EXCLUDE = ("USDC", "BUSD", "FDUSD", "TUSD", "UPUSDT", "DOWNUSDT")

def universe(n=40):
    tickers = tickers_24hr()
    cands = [t for t in tickers
             if t["symbol"].endswith("USDT")
             and not any(x in t["symbol"] for x in EXCLUDE)
             and float(t["quoteVolume"]) > 5_000_000]
    cands.sort(key=lambda t: abs(float(t["priceChangePercent"])), reverse=True)
    return [t["symbol"] for t in cands[:n]]

def main():
    exit_interval_s = 5  # 平仓检查间隔：止损靠这个，越短滑点越小
    load_params()
    cash, positions, cooldowns = load_state()
    symbols = list(dict.fromkeys(universe() + list(positions)))
    print(f"多品种模拟 品种池{len(symbols)}个 {symbols[:10]}... 资金 {cash} 单笔风险 {RISK:.0%} 最多持仓 {MAX_POSITIONS} 现有持仓 {list(positions)}", flush=True)
    try:  # 持仓品种在 OKX 无行情就没法盯止损，启动时明确报出来
        _prices = all_prices()
        for symbol in positions:
            if symbol not in _prices:
                print(f"警告 {symbol} 在 OKX 无对应 swap 行情，止损止盈无法监控", flush=True)
            else:
                print(f"持仓 {symbol} {positions[symbol][0]} 入场 {positions[symbol][1]} 现价 {_prices[symbol]} 止损 {positions[symbol][3]} 止盈 {positions[symbol][4]}", flush=True)
    except Exception as e:
        print(f"启动持仓行情检查出错 {e}", flush=True)
    last_scan = last_refresh = 0.0
    while True:
        now = time.time()
        if now - last_refresh >= 600:  # 10分钟刷新品种池+进化参数，持仓品种保留
            last_refresh = now
            try:
                symbols = list(dict.fromkeys(universe() + list(positions)))
                load_params()
                print(f"刷新品种池 {len(symbols)} 个 参数 fast={FAST} slow={SLOW} sl={SL} tp={TP}", flush=True)
            except Exception as e:
                print(f"刷新品种池出错 {e}", flush=True)
        # 先查平仓（批量行情，一次请求），再考虑开仓
        try:
            prices = all_prices()
        except Exception as e:
            print(f"批量行情出错 {e}", flush=True)
            time.sleep(exit_interval_s)
            continue
        for symbol in list(positions):
            cur = prices.get(symbol)
            if cur is None:
                continue
            side, entry, qty, stop, take = positions[symbol]
            hit = (cur <= stop or cur >= take) if side == "long" else (cur >= stop or cur <= take)
            if hit:
                pnl = (cur - entry) * qty * (1 if side == "long" else -1)
                cash += pnl
                rec = {"t": int(time.time()), "symbol": symbol, "side": side,
                       "entry": entry, "exit": cur, "pnl": round(pnl, 2),
                       "cash": round(cash, 2)}
                with open("paper_trades.jsonl", "a") as fh:
                    fh.write(json.dumps(rec) + "\n")
                print(f"平仓 {symbol} {side} {entry}→{cur} PnL {pnl:.2f} 资金 {cash:.2f}", flush=True)
                del positions[symbol]
                if pnl < 0:
                    cooldowns[symbol] = time.time() + COOLDOWN_S
                save_state(cash, positions, cooldowns)
        # 开仓扫描每 60 秒一次，逐个拉 K 线慢，不能挡住平仓检查
        if now - last_scan >= 60 and len(positions) < MAX_POSITIONS:
            last_scan = now
            for symbol in symbols:
                if len(positions) >= MAX_POSITIONS or symbol in positions:
                    continue
                if cooldowns.get(symbol, 0) > time.time():
                    continue
                try:
                    ks = klines(symbol, "15m", SLOW + 5)
                    closes = [k["c"] for k in ks]
                    f, s_ = sma(closes, FAST), sma(closes, SLOW)
                    prev_f = sma(closes[:-1], FAST)
                    side = None
                    if f and s_ and prev_f:
                        if f > s_ and closes[-2] <= prev_f < closes[-1]: side = "long"
                        elif f < s_ and closes[-2] >= prev_f > closes[-1]: side = "short"
                    if side:
                        cur = price(symbol)
                        stop = cur * (1 - SL) if side == "long" else cur * (1 + SL)
                        take = cur * (1 + TP) if side == "long" else cur * (1 - TP)
                        qty = (cash * RISK) / abs(cur - stop)
                        positions[symbol] = (side, cur, qty, stop, take)
                        save_state(cash, positions, cooldowns)
                        print(f"开仓 {symbol} {side} {cur} 止损 {stop:.6f} 止盈 {take:.6f} 持仓 {len(positions)}", flush=True)
                except Exception as e:
                    print(f"{symbol} 出错 {e}", flush=True)
            print(f"资金 {cash:.2f} 持仓 {list(positions)}", flush=True)
        time.sleep(exit_interval_s)

if __name__ == "__main__":
    main()
