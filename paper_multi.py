"""多品种模拟实盘：BTC/ETH/主流+山寨一起跑，只记录不下单。
用法：python3 paper_multi.py [轮询秒，默认30]
激进版参数：15m，快线8慢线15，止损0.5%止盈3%，单笔风险3%。
模拟资金 10000 USDT 全品种共用，每笔写 paper_trades.jsonl。
"""
import json, sys, time
from common import klines, price, sma

SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT", "HYPEUSDT",
           "XRPUSDT", "BNBUSDT", "ADAUSDT", "LINKUSDT", "AVAXUSDT",
           "EVAAUSDT", "MINIMAXUSDT", "BARDUSDT"]
FAST, SLOW, SL, TP, RISK = 8, 15, 0.005, 0.03, 0.03

def main():
    interval_s = int(sys.argv[1]) if len(sys.argv) > 1 else 30
    cash, positions = 10000.0, {}
    print(f"多品种模拟 {SYMBOLS} 资金 {cash} 单笔风险 {RISK:.0%}", flush=True)
    while True:
        for symbol in SYMBOLS:
            try:
                cur = price(symbol)
                if symbol in positions:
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
                    continue
                ks = klines(symbol, "15m", SLOW + 5)
                closes = [k["c"] for k in ks]
                f, s = sma(closes, FAST), sma(closes, SLOW)
                prev_f = sma(closes[:-1], FAST)
                side = None
                if f and s and prev_f:
                    if f > s and closes[-2] <= prev_f < closes[-1]: side = "long"
                    elif f < s and closes[-2] >= prev_f > closes[-1]: side = "short"
                if side:
                    stop = cur * (1 - SL) if side == "long" else cur * (1 + SL)
                    take = cur * (1 + TP) if side == "long" else cur * (1 - TP)
                    qty = (cash * RISK) / abs(cur - stop)
                    positions[symbol] = (side, cur, qty, stop, take)
                    print(f"开仓 {symbol} {side} {cur} 止损 {stop:.4f} 止盈 {take:.4f} 持仓 {len(positions)}", flush=True)
            except Exception as e:
                print(f"{symbol} 出错 {e}", flush=True)
        print(f"资金 {cash:.2f} 持仓 {list(positions)}", flush=True)
        time.sleep(interval_s)

if __name__ == "__main__":
    main()
