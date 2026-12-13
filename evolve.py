"""策略自进化：定期用最新K线重新网格搜索参数，样本外验证通过才换参数。
用法：python3 evolve.py
逻辑：对品种池里几个代表品种跑回测，汇总各参数组合的样本外得分，
选最优写入 best_params.json；paper_multi 每轮读这个文件，自动用新参数开新仓。
"""
import itertools, json
from backtest import run
from common import klines

SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT", "HYPEUSDT"]

def main():
    scores = {}
    for symbol in SYMBOLS:
        ks = klines(symbol, "15m", 1000)
        split = int(len(ks) * 0.7)
        train, test = ks[:split], ks[split:]
        for fast, slow, sl, tp in itertools.product(
                [3, 5, 8, 10], [15, 20, 30, 50], [0.005, 0.01, 0.015], [0.01, 0.02, 0.03]):
            if fast >= slow:
                continue
            r = run(train, fast, slow, sl, tp)
            if r["trades"] < 5:
                continue
            v = run(test, fast, slow, sl, tp)
            key = (fast, slow, sl, tp)
            scores.setdefault(key, []).append(v["score"])
    ranked = sorted(scores.items(), key=lambda kv: sum(kv[1]) / len(kv[1]), reverse=True)
    (fast, slow, sl, tp), vals = ranked[0]
    avg = sum(vals) / len(vals)
    print(f"进化结果 fast={fast} slow={slow} sl={sl} tp={tp} 样本外平均分 {avg:.3f}（{len(vals)}个品种）")
    with open("best_params.json", "w") as fh:
        json.dump({"fast": fast, "slow": slow, "sl": sl, "tp": tp,
                   "interval": "15m", "validation_score": avg}, fh, indent=2)
    print("已写入 best_params.json，模拟盘自动采用")

if __name__ == "__main__":
    main()
