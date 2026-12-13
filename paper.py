"""模拟实盘：按 best_params.json 的策略实时跑模拟仓，只记录不下单。
用法：python3 paper.py BTCUSDT [轮询秒，默认60]
模拟资金 10000 USDT，单笔风险 1%。每笔成交写 paper_trades.jsonl。
"""
import json, sys, time
from common import klines, price, sma

def main():
    symbol = sys.argv[1] if len(sys.argv) > 1 else "BTCUSDT"
    interval_s = int(sys.argv[2]) if len(sys.argv) > 2 else 60
    with open("best_params.json") as fh:
        p = json.load(fh)
    fast, slow, sl, tp, k_interval = p["fast"], p["slow"], p["sl"], p["tp"], p["interval"]
    cash, pos = 10000.0, None
    print(f"模拟实盘 {symbol} 参数 fast={fast} slow={slow} sl={sl} tp={tp} 资金 {cash}")
    while True:
        try:
            cur = price(symbol)
            if pos:
                side, entry, qty, stop, take = pos
                hit = (cur <= stop or cur >= take) if side == "long" else (cur >= stop or cur <= take)
                if hit:
                    pnl = (cur - entry) * qty * (1 if side == "long" else -1)
                    cash += pnl
                    rec = {"t": int(time.time()), "symbol": symbol, "side": side,
                           "entry": entry, "exit": cur, "pnl": round(pnl, 2),
                           "cash": round(cash, 2)}
                    with open("paper_trades.jsonl", "a") as fh:
                        fh.write(json.dumps(rec) + "\n")
                    print(f"平仓 {side} {entry}→{cur} PnL {pnl:.2f} 资金 {cash:.2f}", flush=True)
                    pos = None
            else:
                ks = klines(symbol, k_interval, slow + 5)
                closes = [k["c"] for k in ks]
                f, s = sma(closes, fast), sma(closes, slow)
                prev_f = sma(closes[:-1], fast)
                side = None
                if f and s and prev_f:
                    if f > s and closes[-2] <= prev_f < closes[-1]: side = "long"
                    elif f < s and closes[-2] >= prev_f > closes[-1]: side = "short"
                if side:
                    stop = cur * (1 - sl) if side == "long" else cur * (1 + sl)
                    take = cur * (1 + tp) if side == "long" else cur * (1 - tp)
                    qty = (cash * 0.03) / abs(cur - stop)
                    pos = (side, cur, qty, stop, take)
                    print(f"开仓 {side} {cur} 止损 {stop:.2f} 止盈 {take:.2f}", flush=True)
                else:
                    print(f"{symbol} {cur} 无信号 资金 {cash:.2f}", flush=True)
        except Exception as e:
            print(f"出错 {e}，继续", flush=True)
        time.sleep(interval_s)

if __name__ == "__main__":
    main()
