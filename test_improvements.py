"""自学习升级的单元测试：python3 test_improvements.py（无网络依赖部分）。"""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from risk import (adaptive_scale, atr_pct, cooldown_seconds,
                  daily_circuit_open, slippage_pct, stop_distance_pct)
from backtest import run, _sma_series
import evolve

def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name

# 自适应缩放：回撤越深/连亏越多，仓位越小
check("无回撤满仓系数", adaptive_scale(0.0, 0) == 1.0)
check("回撤39%缩放0.35", adaptive_scale(0.39, 0) == 0.35)
check("连亏3笔缩放<=0.5", adaptive_scale(0.0, 3) <= 0.5)
check("连亏5笔缩放0.35", adaptive_scale(0.0, 5) == 0.35)
# 熔断
check("单日亏3%熔断", daily_circuit_open(-300, 10000))
check("单日亏2%不熔断", not daily_circuit_open(-200, 10000))
check("单日盈利不熔断", not daily_circuit_open(500, 10000))
# 冷却逐级拉长
check("冷却递增", cooldown_seconds(1) < cooldown_seconds(2)
      < cooldown_seconds(3) < cooldown_seconds(4))
check("冷却封顶24h", cooldown_seconds(99) == 86400)
# 滑点方向
check("多单止损滑点为正", abs(slippage_pct("long", 100, 98) - 0.02) < 1e-9)
check("空单止损滑点为正", abs(slippage_pct("short", 100, 102) - 0.02) < 1e-9)
check("止盈超额滑点为负", slippage_pct("long", 100, 101) < 0)
# ATR 与止损距离
ks = [{"o": 100, "h": 101, "l": 99, "c": 100, "v": 1} for _ in range(20)]
check("ATR约2%", abs(atr_pct(ks) - 0.02) < 1e-9)
check("止损按ATR放大", stop_distance_pct(0.015, 0.02) == 0.02)
check("止损上限3%", stop_distance_pct(0.015, 0.09) == 0.03)
check("无ATR用基础止损", stop_distance_pct(0.015, None) == 0.015)
# SMA 预计算正确性
check("SMA序列", _sma_series([1, 2, 3, 4], 2) == [None, 1.5, 2.5, 3.5])
# 回测可跑且指标齐全（合成趋势数据）
trend = [{"o": 100 + i, "h": 101 + i, "l": 99 + i, "c": 100.5 + i, "v": 1}
         for i in range(300)]
r = run(trend, 5, 20, 0.015, 0.03)
check("回测指标齐全", all(k in r for k in
      ("ret", "max_dd", "trades", "win_rate", "profit_factor", "expectancy")))
# 实盘反馈：期望为负 -> 降风险
fb = evolve.live_feedback([{"pnl": -300, "reason": "stop",
                            "slippage_pct": 0.004}] * 10)
check("反馈胜率0", fb["win_rate"] == 0.0)
check("滑点样本够用真实值", abs(fb["stop_slip_used"] - 0.004) < 1e-9)
check("期望为负降风险0.5%", evolve.suggested_risk(fb, 0.05) == 0.005)
fb2 = evolve.live_feedback([{"pnl": 200}] * 6 + [{"pnl": -100}] * 4)
check("期望为正且胜率达标可加风险", evolve.suggested_risk(fb2, 0.05) == 0.012)
# 状态迁移：旧版 tuple 持仓
import paper_multi
pos = paper_multi._migrate_position(("long", 100.0, 2.0, 98.5, 103.0))
check("旧持仓迁移", pos["side"] == "long" and abs(pos["risk_usd"] - 3.0) < 1e-9)
print("全部通过")
