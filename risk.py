"""风控纯函数：自适应仓位、熔断、冷却、滑点、ATR。只模拟，不下单。

2026-12-14 加入。背景复盘：30 笔模拟成交胜率约 23%、净亏约 2929 USDT，
单笔计划风险 3% × 6 仓 = 18% 总风险太高，停机穿止损一笔亏 2031。
原则：越亏越小仓（回撤/连亏自动降风险），单日亏到线停开新仓，
同一品种反复亏冷却逐级拉长，止损距离按波动（ATR）放大而不是硬套固定百分比。
"""

def clamp(x, lo, hi):
    return max(lo, min(hi, x))

def adaptive_scale(drawdown, loss_streak):
    """回撤（0-1，从资金峰值算）与连亏笔数 -> 风险缩放系数 0.35-1.0。"""
    if drawdown < 0.10:
        scale = 1.0
    elif drawdown < 0.20:
        scale = 0.75
    elif drawdown < 0.30:
        scale = 0.5
    else:
        scale = 0.35
    if loss_streak >= 5:
        scale = min(scale, 0.35)
    elif loss_streak >= 3:
        scale = min(scale, 0.5)
    return scale

def daily_circuit_open(day_realized_pnl, day_start_cash, limit=0.03):
    """单日已实现亏损达到日初资金的 limit（默认 3%）-> 熔断，停开新仓。"""
    if day_start_cash <= 0:
        return True
    return day_realized_pnl <= -abs(limit) * day_start_cash

def cooldown_seconds(recent_losses):
    """同品种近 24h 已亏损次数（含刚平的这笔）-> 冷却秒数，逐级拉长。"""
    table = [1800, 7200, 28800, 86400]  # 0.5h / 2h / 8h / 24h
    idx = clamp(int(recent_losses) - 1, 0, len(table) - 1)
    return table[idx]

def slippage_pct(side, planned_exit, actual_exit):
    """止损/止盈计划价 vs 实际成交价的不利滑点（正数=比计划差）。
    long 实际价低于计划为不利；short 实际价高于计划为不利。"""
    if not planned_exit:
        return 0.0
    diff = (planned_exit - actual_exit) / planned_exit
    return diff if side == "long" else -diff

def atr_pct(klines, n=14):
    """最近 n 根 K 线的平均真实波幅 / 最新收盘价。数据不足返回 None。"""
    if len(klines) < n + 1:
        return None
    trs = []
    for prev, cur in zip(klines[-(n + 1):-1], klines[-n:]):
        tr = max(cur["h"] - cur["l"],
                 abs(cur["h"] - prev["c"]),
                 abs(cur["l"] - prev["c"]))
        trs.append(tr)
    last = klines[-1]["c"]
    if not last:
        return None
    return (sum(trs) / len(trs)) / last

def stop_distance_pct(base_sl, atr):
    """止损距离：至少 base_sl，波动大时按 1.0×ATR 放大，上限 3%。
    仓位按风险金额反算，止损越宽仓位越小，单笔计划亏损不变。"""
    if atr is None:
        return base_sl
    return clamp(max(base_sl, 1.0 * atr), base_sl, 0.03)

def percentile(vals, q):
    if not vals:
        return None
    s = sorted(vals)
    idx = clamp(int(round(q * (len(s) - 1))), 0, len(s) - 1)
    return s[idx]
