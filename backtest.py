"""回测进化：网格搜索均线趋势策略参数。
用法：python3 backtest.py BTCUSDT 1h 1000
策略：快线>慢线只做多、快线<慢线只做空；收盘价穿越快线进场；
固定百分比止损/止盈；单笔风险 1% 资金定仓位。按 收益-回撤 打分。
前 70% K 线训练选参，后 30% 样本外验证，防过拟合。
"""
import itertools, json, sys
from common import klines, sma

def run(ks, fast, slow, sl, tp, capital=10000.0, risk=0.03):
    closes = [k["c"] for k in ks]
    cash, peak, max_dd, trades, wins = capital, capital, 0.0, 0, 0
    pos = None  # (side, entry, qty, stop, take)
    for i in range(slow, len(ks)):
        f, s, c = sma(closes[:i+1], fast), sma(closes[:i+1], slow), closes[i]
        if pos:
            side, entry, qty, stop, take = pos
            hi, lo = ks[i]["h"], ks[i]["l"]
            exit_px = None
            if side == "long":
                if lo <= stop: exit_px = stop
                elif hi >= take: exit_px = take
            else:
                if hi >= stop: exit_px = stop
                elif lo <= take: exit_px = take
            if exit_px is not None:
                pnl = (exit_px - entry) * qty * (1 if side == "long" else -1)
                cash += pnl; trades += 1; wins += pnl > 0; pos = None
                peak = max(peak, cash)
                max_dd = max(max_dd, (peak - cash) / peak)
                continue
        if pos is None and f and s:
            prev_f = sma(closes[:i], fast)
            if prev_f is None:
                continue
            side = None
            if f > s and closes[i-1] <= prev_f < c: side = "long"
            elif f < s and closes[i-1] >= prev_f > c: side = "short"
            if side:
                stop = c * (1 - sl) if side == "long" else c * (1 + sl)
                take = c * (1 + tp) if side == "long" else c * (1 - tp)
                qty = (cash * risk) / abs(c - stop)
                pos = (side, c, qty, stop, take)
    ret = (cash - capital) / capital
    return {"ret": ret, "max_dd": max_dd, "trades": trades,
            "win_rate": wins / trades if trades else 0,
            "score": ret - max_dd}

def main():
    symbol = sys.argv[1] if len(sys.argv) > 1 else "BTCUSDT"
    interval = sys.argv[2] if len(sys.argv) > 2 else "1h"
    limit = int(sys.argv[3]) if len(sys.argv) > 3 else 1000
    ks = klines(symbol, interval, limit)
    split = int(len(ks) * 0.7)
    train, test = ks[:split], ks[split:]
    print(f"{symbol} {interval} 共 {len(ks)} 根K线，训练 {len(train)} / 验证 {len(test)}")
    best = None
    for fast, slow, sl, tp in itertools.product(
            [3, 5, 8, 10], [15, 20, 30, 50], [0.005, 0.01, 0.015], [0.01, 0.02, 0.03]):
        if fast >= slow:
            continue
        r = run(train, fast, slow, sl, tp)
        if r["trades"] >= 5 and (best is None or r["score"] > best[0]["score"]):
            best = (r, {"fast": fast, "slow": slow, "sl": sl, "tp": tp})
    if not best:
        print("没有参数组合产生足够交易，换周期或品种试试")
        return
    r, params = best
    v = run(test, **params)
    print(f"最优参数 {params}")
    print(f"训练：收益 {r['ret']:.2%} 最大回撤 {r['max_dd']:.2%} 交易 {r['trades']} 胜率 {r['win_rate']:.0%}")
    print(f"样本外验证：收益 {v['ret']:.2%} 最大回撤 {v['max_dd']:.2%} 交易 {v['trades']} 胜率 {v['win_rate']:.0%}")
    out = {"symbol": symbol, "interval": interval, **params,
           "train": r, "validation": v}
    with open("best_params.json", "w") as fh:
        json.dump(out, fh, indent=2)
    print("已存 best_params.json")

if __name__ == "__main__":
    main()
