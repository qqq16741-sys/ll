"""策略自进化 v2：走步样本外验证 + 模拟实盘成交反馈。用法：python3 evolve.py [--dry-run]

2026-12-14 升级（旧版问题：单次 70/30 切分选参、验证分为负也照样写参数、
成本模型写死、换参无记录）：
1. 走步验证：1000 根 15m K 线切 3 个连续样本外窗口（500-667/667-834/834-1000），
   每组参数在每个窗口独立回测，得分 = 各窗口平均分 - 0.5×窗口间标准差，
   惩罚只在某一段行情成立的参数；总验证交易 <20 笔的参数直接淘汰。
2. 实盘反馈：读 paper_trades.jsonl 算真实胜率/盈亏比/期望/止损滑点分布，
   止损滑点 75 分位（钳制 0.1%-1%）喂回回测成本模型；样本不足用默认 0.25%。
3. 换参门槛：新参数走步得分必须 >0 且比现参数高至少 0.01 才换，
   否则保留现参数并记录原因——进化不等于每次都换。
4. 风险自适应：按实盘期望/胜率给出 risk_per_trade（0.5%/0.8%/1.2%），
   期望为负就降仓，先活下来再谈收益；paper_multi 再叠回撤/连亏缩放。
5. 每次决策追加 evolve_history.jsonl（旧/新参数、得分、实盘反馈、理由），
   best_params.json 原子写。只模拟，不下真单。
"""
import itertools, json, os, statistics, sys, time
from backtest import run
from common import klines
from risk import clamp, percentile

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE_DIR)
MAJORS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT", "HYPEUSDT"]
GRID = [(f, s, sl, tp)
        for f, s, sl, tp in itertools.product(
            [5, 8, 10], [20, 30, 50], [0.01, 0.015, 0.02], [0.02, 0.03, 0.04])
        if f < s and tp / sl >= 1.5]
FOLDS = [(500, 667), (667, 834), (834, 1000)]
MIN_TEST_TRADES = 20
ADOPT_MARGIN = 0.01

def load_trades():
    rows = []
    try:
        with open("paper_trades.jsonl") as fh:
            for line in fh:
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
    except FileNotFoundError:
        pass
    return rows

def live_feedback(rows):
    pnls = [r["pnl"] for r in rows]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    stop_slips = [r["slippage_pct"] for r in rows
                  if "stop" in str(r.get("reason", ""))
                  and isinstance(r.get("slippage_pct"), (int, float))]
    p75 = percentile(stop_slips, 0.75)
    stop_slip = clamp(p75, 0.001, 0.01) if len(stop_slips) >= 5 else 0.0025
    return {
        "trades": len(rows),
        "win_rate": len(wins) / len(rows) if rows else 0.0,
        "expectancy": sum(pnls) / len(rows) if rows else 0.0,
        "avg_win": sum(wins) / len(wins) if wins else 0.0,
        "avg_loss": sum(losses) / len(losses) if losses else 0.0,
        "profit_factor": sum(wins) / -sum(losses) if losses else None,
        "stop_slip_samples": len(stop_slips),
        "stop_slip_used": stop_slip,
        "gap_stop_losses": sum(1 for r in rows
                               if r.get("reason") == "restart_gap_stop"),
    }

def symbols(rows):
    out = list(MAJORS)
    for r in reversed(rows):  # 最近真开过的山寨优先
        if r["symbol"] not in out:
            out.append(r["symbol"])
    return out[:10]

def evaluate(params, data, stop_slip, allow_short=True):
    """走步验证一组参数：返回 (得分, 总交易数, 各窗口平均分列表)。"""
    fold_scores, total_trades = [], 0
    for lo, hi in FOLDS:
        scores = []
        for ks in data.values():
            if len(ks) < hi:
                continue
            r = run(ks[lo:hi], *params, stop_slip=stop_slip, allow_short=allow_short)
            total_trades += r["trades"]
            if r["trades"] >= 2:
                scores.append(r["score"])
        if scores:
            fold_scores.append(sum(scores) / len(scores))
    if not fold_scores:
        return None, 0, []
    mean = sum(fold_scores) / len(fold_scores)
    sd = statistics.pstdev(fold_scores) if len(fold_scores) > 1 else 0.0
    return mean - 0.5 * sd, total_trades, fold_scores

def suggested_risk(fb, validation_score):
    if fb["trades"] >= 10 and (fb["expectancy"] <= 0 or validation_score <= 0):
        return 0.005   # 实盘期望为负或验证不通过：降到 0.5% 先活下来
    if fb["expectancy"] > 0 and fb["win_rate"] >= 0.35 and validation_score > 0.02:
        return 0.012
    return 0.008

def atomic_write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(obj, fh, indent=2)
        fh.flush(); os.fsync(fh.fileno())
    os.replace(tmp, path)

def main():
    dry_run = "--dry-run" in sys.argv
    rows = load_trades()
    fb = live_feedback(rows)
    print(f"实盘模拟反馈：{fb['trades']} 笔 胜率 {fb['win_rate']:.0%} "
          f"期望 {fb['expectancy']:.2f}/笔 均盈 {fb['avg_win']:.0f} "
          f"均亏 {fb['avg_loss']:.0f} 盈亏因子 {fb['profit_factor']} "
          f"止损滑点样本 {fb['stop_slip_samples']} 采用 {fb['stop_slip_used']:.3%} "
          f"停机穿损 {fb['gap_stop_losses']} 次")
    try:
        with open("best_params.json") as fh:
            current = json.load(fh)
    except Exception:
        current = {"fast": 10, "slow": 50, "sl": 0.015, "tp": 0.03}
    cur_params = (current["fast"], current["slow"], current["sl"], current["tp"])
    # 2026-12-19 数据结论：空单 25 笔亏 4933（胜率12%），多单赚 1560；
    # 走步验证只做多 -0.0011 vs 双向 -0.0392。allow_short 由 best_params 控制，
    # 进化只调参数、不擅自重开空单；评估口径与实盘模拟一致。
    allow_short = bool(current.get("allow_short", True))

    data = {}
    for symbol in symbols(rows):
        try:
            ks = klines(symbol, "15m", 1000)
            if len(ks) >= 900:
                data[symbol] = ks
            else:
                print(f"{symbol} K线只有 {len(ks)} 根，跳过")
        except Exception as e:
            print(f"{symbol} K线拉取失败，跳过 {e}")
    if len(data) < 4:
        print(f"可用品种只有 {len(data)} 个，不足 4 个，本轮不进化，保留现参数")
        return
    print(f"走步验证品种 {list(data)}，网格 {len(GRID)} 组参数 × {len(FOLDS)} 窗口")

    cur_score, cur_trades, cur_folds = evaluate(cur_params, data, fb["stop_slip_used"], allow_short)
    print(f"现参数 {cur_params} 走步得分 {cur_score:.4f} "
          f"窗口 {[round(x, 4) for x in cur_folds]} 验证交易 {cur_trades}")
    ranked = []
    for params in GRID:
        score, trades, folds = evaluate(params, data, fb["stop_slip_used"], allow_short)
        if score is not None and trades >= MIN_TEST_TRADES:
            ranked.append((score, trades, params, folds))
    ranked.sort(reverse=True)
    if not ranked:
        print("没有参数通过最低验证交易数门槛，保留现参数")
        return
    best_score, best_trades, best_params, best_folds = ranked[0]
    print(f"最优候选 {best_params} 走步得分 {best_score:.4f} "
          f"窗口 {[round(x, 4) for x in best_folds]} 验证交易 {best_trades}")
    for score, trades, params, _ in ranked[1:4]:
        print(f"  次选 {params} 得分 {score:.4f} 交易 {trades}")

    adopt = best_params != cur_params and best_score > 0 \
        and (cur_score is None or best_score > cur_score + ADOPT_MARGIN)
    if adopt:
        reason = f"新参数走步得分 {best_score:.4f} > 现参数 {cur_score:.4f}+{ADOPT_MARGIN}"
        chosen, chosen_score = best_params, best_score
    elif best_params == cur_params:
        reason = "现参数就是走步最优，保留"
        chosen, chosen_score = cur_params, cur_score
    elif best_score <= 0:
        reason = f"最优候选得分 {best_score:.4f}<=0，不换参（换了也是亏）"
        chosen, chosen_score = cur_params, cur_score
    else:
        reason = f"新参数优势不足 {ADOPT_MARGIN}（{best_score:.4f} vs {cur_score:.4f}），防频繁换参过拟合"
        chosen, chosen_score = cur_params, cur_score
    risk = suggested_risk(fb, chosen_score if chosen_score is not None else 0.0)
    print(f"决策：{'换参' if adopt else '保留'} {chosen}，{reason}；"
          f"单笔风险建议 {risk:.2%}")
    if dry_run:
        print("--dry-run，不写文件")
        return
    out = {"fast": chosen[0], "slow": chosen[1], "sl": chosen[2], "tp": chosen[3],
           "interval": "15m", "validation_score": chosen_score,
           "risk_per_trade": risk, "allow_short": allow_short,
           "evolved_at": int(time.time()),
           "live_feedback": {k: (round(v, 4) if isinstance(v, float) else v)
                             for k, v in fb.items()}}
    atomic_write_json("best_params.json", out)
    with open("evolve_history.jsonl", "a") as fh:
        fh.write(json.dumps({"t": int(time.time()), "adopt": adopt,
                             "old": cur_params, "new": chosen,
                             "old_score": cur_score, "best_score": best_score,
                             "best_params": best_params, "reason": reason,
                             "risk_per_trade": risk, "feedback": fb,
                             "symbols": list(data)}) + "\n")
    print("已写 best_params.json 并记录 evolve_history.jsonl，模拟盘自动采用")

if __name__ == "__main__":
    main()
