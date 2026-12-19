"""回测：网格搜索均线趋势策略参数。用法：python3 backtest.py BTCUSDT 1h 1000

策略：快线>慢线只做多、快线<慢线只做空；收盘价穿越快线进场；
固定百分比止损/止盈；按单笔风险定仓位。按 收益-回撤 打分。
成本模型：止损滑点默认 0.25%、止盈滑点 0.05%、双边手续费各 0.05% 名义额；
evolve.py 会用模拟实盘真实滑点（paper_trades.jsonl 的 slippage_pct 分位数）
覆盖 stop_slip，让回测成本贴近实盘模拟的真实成交。
2026-12-14：均线改为预计算数组（原逐根切片求和是 O(n^2)，走步验证跑不动）；
新增 profit_factor / expectancy / avg_win / avg_loss 指标。
注意：本模块 main() 会写 best_params.json，日常进化请用 evolve.py
（走步样本外验证+实盘反馈+不达标不换参），不要直接跑这里覆盖参数。
"""
import itertools, json, sys
from common import klines

def _sma_series(closes, n):
    out = [None] * len(closes)
    window = 0.0
    for i, c in enumerate(closes):
        window += c
        if i >= n:
            window -= closes[i - n]
        if i >= n - 1:
            out[i] = window / n
    return out

def run(ks, fast, slow, sl, tp, capital=10000.0, risk=0.01,
        stop_slip=0.0025, tp_slip=0.0005, fee_rate=0.0005, allow_short=True):
    closes = [k["c"] for k in ks]
    fast_ma = _sma_series(closes, fast)
    slow_ma = _sma_series(closes, slow)
    cash, peak, max_dd, trades, wins = capital, capital, 0.0, 0, 0
    gross_win = gross_loss = 0.0
    pos = None
    for i in range(slow, len(ks)):
        f, s, c = fast_ma[i], slow_ma[i], closes[i]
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
                is_stop = exit_px == stop
                slip = stop_slip if is_stop else tp_slip
                exit_px *= (1 - slip) if side == "long" else (1 + slip)
                pnl = (exit_px - entry) * qty * (1 if side == "long" else -1)
                pnl -= qty * (entry + exit_px) * fee_rate
                cash += pnl; trades += 1; wins += pnl > 0; pos = None
                if pnl > 0: gross_win += pnl
                else: gross_loss += -pnl
                peak = max(peak, cash)
                max_dd = max(max_dd, (peak - cash) / peak if peak else 0.0)
                continue
        if pos is None and f and s:
            prev_f = fast_ma[i - 1]
            if prev_f is None:
                continue
            side = None
            if f > s and closes[i - 1] <= prev_f < c: side = "long"
            elif allow_short and f < s and closes[i - 1] >= prev_f > c: side = "short"
            if side:
                stop = c * (1 - sl) if side == "long" else c * (1 + sl)
                take = c * (1 + tp) if side == "long" else c * (1 - tp)
                qty = (cash * risk) / abs(c - stop)
                pos = (side, c, qty, stop, take)
    ret = (cash - capital) / capital
    losses = trades - wins
    return {"ret": ret, "max_dd": max_dd, "trades": trades,
            "win_rate": wins / trades if trades else 0,
            "profit_factor": gross_win / gross_loss if gross_loss else None,
            "expectancy": (gross_win - gross_loss) / trades if trades else 0.0,
            "avg_win": gross_win / wins if wins else 0.0,
            "avg_loss": -gross_loss / losses if losses else 0.0,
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
        if fast >= slow or tp / sl < 1.5:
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
    print("注意：未写 best_params.json，参数进化请跑 evolve.py（走步验证+实盘反馈）")

if __name__ == "__main__":
    main()
