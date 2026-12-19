"""多品种模拟实盘：OKX 公开行情，只记录不下单，无 API key。

2026-12-14 自学习/自愈升级（用户要求"让他自己进步提升"）：
- 风控：单笔基础风险由 3% 降到 best_params.risk_per_trade（默认 1%，
  evolve 按实盘模拟反馈调整，钳制 0.3%-1.5%）；回撤/连亏自动再缩放；
  总计划风险上限 6% 资金；单日已实现亏损达日初资金 3% 熔断停开新仓；
  同方向最多 4 仓，避免全是同向 beta。
- 入场过滤：流动性（24h 成交额>2000万）、价差<=0.3%、24h 涨跌绝对值
  1%-30%（不追抛物线）、ATR 过大（>2.5%）跳过、均线分离度与乖离过滤；
  止损距离按 ATR 放大（上限 3%），止盈保持盈亏比；浮盈达 1R 移保本损；
  持仓超 48 小时时间止损；同品种连亏冷却 0.5h->2h->8h->24h 逐级拉长；
  历史累计大亏且低胜率品种冷却 24h。
- 停机保护：状态文件原子写+fsync+备份（.bak），损坏自动回退备份；
  心跳文件供 watchdog 判活；重启先查平仓再扫描，记录停机时长、
  计划价/实际价/滑点/退出原因/R 倍数/手续费，喂给 evolve 成本模型；
  单实例文件锁防双开；行情接口失败指数退避。
- 扫描改为每分钟轮转 15 个品种，避免逐个拉 K 线挡住 5 秒平仓检查。
资金与持仓存 paper_state.json（v2，兼容旧版 tuple 持仓自动迁移），
重启接着跑，不清零、不丢持仓。每笔平仓写 paper_trades.jsonl（只追加）。
"""
import fcntl, json, os, signal, sys, time
from datetime import datetime
from zoneinfo import ZoneInfo

from common import all_prices, klines, sma, tickers_24hr
from risk import (adaptive_scale, atr_pct, clamp, cooldown_seconds,
                  daily_circuit_open, slippage_pct, stop_distance_pct)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE_DIR)

FAST, SLOW, SL, TP = 10, 50, 0.015, 0.03
ALLOW_SHORT = True  # best_params.allow_short 控制；2026-12-19 起停开新空单（已有空仓照常盯平仓）
RISK_BASE = 0.01
MAX_POSITIONS = 6
MAX_TOTAL_RISK = 0.06
MAX_SAME_SIDE = 4
DAILY_LOSS_LIMIT = 0.03
FEE_RATE = 0.0005
TIME_STOP_S = 48 * 3600
STATE_FILE = "paper_state.json"
HEARTBEAT_FILE = "paper_heartbeat.json"
TZ = ZoneInfo("Asia/Shanghai")

def log(msg):
    print(f"[{datetime.now(TZ):%Y-%m-%d %H:%M:%S}] {msg}", flush=True)

def atomic_write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(obj, fh)
        fh.flush(); os.fsync(fh.fileno())
    if os.path.exists(path):
        try:
            with open(path, "rb") as src, open(path + ".bak.tmp", "wb") as dst:
                dst.write(src.read()); dst.flush(); os.fsync(dst.fileno())
            os.replace(path + ".bak.tmp", path + ".bak")
        except Exception:
            pass
    os.replace(tmp, path)

def load_params():
    global FAST, SLOW, SL, TP, RISK_BASE, ALLOW_SHORT
    try:
        with open("best_params.json") as fh:
            p = json.load(fh)
        fast, slow = int(p["fast"]), int(p["slow"])
        sl, tp = float(p["sl"]), float(p["tp"])
        if not (2 <= fast < slow <= 200 and 0.002 <= sl <= 0.05 and 0.005 <= tp <= 0.10):
            log(f"best_params 参数越界，忽略 {p}"); return
        FAST, SLOW, SL, TP = fast, slow, sl, tp
        RISK_BASE = clamp(float(p.get("risk_per_trade", 0.01)), 0.003, 0.015)
        ALLOW_SHORT = bool(p.get("allow_short", True))
    except Exception as e:
        log(f"读 best_params 失败，用现参数 {e}")

def _migrate_position(v):
    if isinstance(v, dict):
        return v
    side, entry, qty, stop, take = v
    return {"side": side, "entry": entry, "qty": qty, "stop": stop,
            "take": take, "opened_at": None, "initial_stop": stop,
            "initial_take": take, "risk_usd": abs(entry - stop) * qty,
            "breakeven": False}

def load_state():
    for path in (STATE_FILE, STATE_FILE + ".bak"):
        try:
            with open(path) as fh:
                st = json.load(fh)
            positions = {k: _migrate_position(v) for k, v in st["positions"].items()}
            if path != STATE_FILE:
                log(f"主状态文件损坏，已回退备份 {path}")
            return float(st["cash"]), positions, \
                {k: float(v) for k, v in st.get("cooldowns", {}).items()}, \
                st.get("meta", {})
        except Exception as e:
            log(f"读状态 {path} 失败 {e}")
    log("无可用状态文件，从 10000 模拟资金开始")
    return 10000.0, {}, {}, {}

def save_state(cash, positions, cooldowns, meta):
    meta["last_heartbeat"] = time.time()
    atomic_write_json(STATE_FILE, {"version": 2, "cash": cash,
                                   "positions": positions,
                                   "cooldowns": cooldowns, "meta": meta})

def write_heartbeat(cash, positions):
    try:
        atomic_write_json(HEARTBEAT_FILE, {"t": time.time(), "pid": os.getpid(),
                                           "cash": round(cash, 2),
                                           "positions": sorted(positions)})
    except Exception:
        pass

EXCLUDE = ("USDC", "BUSD", "FDUSD", "TUSD", "UPUSDT", "DOWNUSDT")

def universe(n=40):
    cands = []
    for t in tickers_24hr():
        sym = t["symbol"]
        if not sym.endswith("USDT") or any(x in sym for x in EXCLUDE):
            continue
        if float(t["quoteVolume"]) < 20_000_000:
            continue
        chg = abs(float(t["priceChangePercent"]))
        if not (1.0 <= chg <= 30.0):
            continue
        spread = t.get("spread_pct")
        if spread is not None and spread > 0.003:
            continue
        cands.append(t)
    cands.sort(key=lambda t: abs(float(t["priceChangePercent"])), reverse=True)
    return [t["symbol"] for t in cands[:n]]

def trade_history_stats():
    per_symbol, recent_losses = {}, {}
    now = time.time()
    try:
        with open("paper_trades.jsonl") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                s = per_symbol.setdefault(r["symbol"],
                                          {"trades": 0, "wins": 0, "pnl": 0.0})
                s["trades"] += 1; s["wins"] += r["pnl"] > 0; s["pnl"] += r["pnl"]
                if r["pnl"] < 0 and now - r.get("t", 0) < 86400:
                    recent_losses[r["symbol"]] = recent_losses.get(r["symbol"], 0) + 1
    except FileNotFoundError:
        pass
    return per_symbol, recent_losses

class PaperBot:
    def __init__(self):
        load_params()
        self.cash, self.positions, self.cooldowns, self.meta = load_state()
        last_hb = self.meta.get("last_heartbeat")
        self.downtime_s = int(time.time() - last_hb) if last_hb else 0
        if "peak_cash" not in self.meta:
            # 旧状态无峰值记录：从成交记录的资金曲线恢复真实峰值算回撤
            peak = max(self.cash, 10000.0)
            try:
                with open("paper_trades.jsonl") as fh:
                    for line in fh:
                        try:
                            peak = max(peak, float(json.loads(line)["cash"]))
                        except Exception:
                            continue
            except FileNotFoundError:
                pass
            self.meta["peak_cash"] = peak
        self.circuit_logged = False
        if "day_key" not in self.meta:
            # 旧状态无日内记录：从成交记录恢复今日已实现盈亏，熔断不从零算
            today = datetime.now(TZ).strftime("%Y-%m-%d")
            day_pnl = 0.0
            try:
                with open("paper_trades.jsonl") as fh:
                    for line in fh:
                        try:
                            r = json.loads(line)
                        except Exception:
                            continue
                        if datetime.fromtimestamp(r["t"], TZ).strftime("%Y-%m-%d") == today:
                            day_pnl += r["pnl"]
            except FileNotFoundError:
                pass
            self.meta["day_key"] = today
            self.meta["day_realized_pnl"] = day_pnl
            self.meta["day_start_cash"] = self.cash - day_pnl
        self._roll_day()
        self.meta.setdefault("loss_streak", 0)
        self.symbols = list(self.positions)
        self.scan_cursor = 0
        self.price_failures = 0
        self.per_symbol, self.recent_losses = trade_history_stats()
        write_heartbeat(self.cash, self.positions)
        log(f"多品种模拟启动 pid={os.getpid()} 资金 {self.cash:.2f} "
            f"持仓 {list(self.positions)} 参数 fast={FAST} slow={SLOW} "
            f"sl={SL} tp={TP} 单笔基础风险 {RISK_BASE:.2%} allow_short={ALLOW_SHORT} "
            f"停机间隔约 {self.downtime_s}s")

    def _roll_day(self):
        today = datetime.now(TZ).strftime("%Y-%m-%d")
        if self.meta.get("day_key") != today:
            self.meta["day_key"] = today
            self.meta["day_start_cash"] = self.cash
            self.meta["day_realized_pnl"] = 0.0
            self.circuit_logged = False

    def current_risk(self):
        peak = max(self.meta.get("peak_cash", self.cash), self.cash)
        drawdown = (peak - self.cash) / peak if peak > 0 else 0.0
        scale = adaptive_scale(drawdown, self.meta.get("loss_streak", 0))
        return RISK_BASE * scale, drawdown, scale

    def save(self):
        save_state(self.cash, self.positions, self.cooldowns, self.meta)

    def close_position(self, symbol, cur, reason):
        pos = self.positions.pop(symbol)
        side, entry, qty = pos["side"], pos["entry"], pos["qty"]
        gross = (cur - entry) * qty * (1 if side == "long" else -1)
        fee = qty * (entry + cur) * FEE_RATE
        pnl = gross - fee
        self.cash += pnl
        planned = pos["stop"] if "stop" in reason else \
            pos["take"] if "take" in reason else cur
        risk_usd = pos.get("risk_usd") or abs(entry - pos["initial_stop"]) * qty
        rec = {"t": int(time.time()), "symbol": symbol, "side": side,
               "entry": entry, "exit": cur, "pnl": round(pnl, 2),
               "cash": round(self.cash, 2), "reason": reason,
               "planned_exit": planned,
               "slippage_pct": round(slippage_pct(side, planned, cur), 6),
               "fee": round(fee, 2),
               "r_multiple": round(pnl / risk_usd, 3) if risk_usd else None,
               "hold_s": int(time.time() - pos["opened_at"])
                         if pos.get("opened_at") else None,
               "downtime_s": self.downtime_s if reason.startswith("restart") else 0}
        with open("paper_trades.jsonl", "a") as fh:
            fh.write(json.dumps(rec) + "\n"); fh.flush(); os.fsync(fh.fileno())
        self._roll_day()
        self.meta["day_realized_pnl"] = self.meta.get("day_realized_pnl", 0.0) + pnl
        self.meta["peak_cash"] = max(self.meta.get("peak_cash", self.cash), self.cash)
        if pnl < 0:
            self.meta["loss_streak"] = self.meta.get("loss_streak", 0) + 1
            losses = self.recent_losses.get(symbol, 0) + 1
            self.recent_losses[symbol] = losses
            cd = cooldown_seconds(losses)
            self.cooldowns[symbol] = time.time() + cd
            log(f"平仓 {symbol} {side} {entry}→{cur} PnL {pnl:.2f} 原因 {reason} "
                f"滑点 {rec['slippage_pct']:.3%} 资金 {self.cash:.2f} "
                f"冷却 {cd // 3600}h{cd % 3600 // 60}m")
        else:
            self.meta["loss_streak"] = 0
            log(f"平仓 {symbol} {side} {entry}→{cur} PnL {pnl:.2f} 原因 {reason} "
                f"滑点 {rec['slippage_pct']:.3%} 资金 {self.cash:.2f}")
        self.per_symbol, _ = trade_history_stats()
        self.save()

    def check_exits(self, prices, restart=False):
        for symbol in list(self.positions):
            cur = prices.get(symbol)
            if cur is None:
                continue
            pos = self.positions[symbol]
            side, entry = pos["side"], pos["entry"]
            r_dist = abs(entry - pos["initial_stop"])
            fav = (cur - entry) if side == "long" else (entry - cur)
            if not pos.get("breakeven") and r_dist > 0 and fav >= r_dist:
                pos["stop"] = entry * (1.0005 if side == "long" else 0.9995)
                pos["breakeven"] = True
                log(f"{symbol} 浮盈达1R，止损移保本 {pos['stop']:.6f}")
                self.save()
            hit_stop = cur <= pos["stop"] if side == "long" else cur >= pos["stop"]
            hit_take = cur >= pos["take"] if side == "long" else cur <= pos["take"]
            timed_out = pos.get("opened_at") and \
                time.time() - pos["opened_at"] > TIME_STOP_S
            if hit_stop:
                self.close_position(symbol, cur,
                                    "restart_gap_stop" if restart else "stop")
            elif hit_take:
                self.close_position(symbol, cur,
                                    "restart_gap_take" if restart else "take")
            elif timed_out:
                self.close_position(symbol, cur, "time_stop")

    def try_open(self, symbol, prices):
        if symbol in self.positions or len(self.positions) >= MAX_POSITIONS:
            return
        if self.cooldowns.get(symbol, 0) > time.time():
            return
        hist = self.per_symbol.get(symbol)
        if hist and hist["trades"] >= 3 and hist["pnl"] < -600 \
                and hist["wins"] / hist["trades"] < 0.3:
            self.cooldowns[symbol] = time.time() + 86400
            log(f"{symbol} 历史 {hist['trades']} 笔累计亏 {-hist['pnl']:.0f} "
                f"胜率低，冷却24h")
            self.save(); return
        ks = klines(symbol, "15m", SLOW + 20)
        closes = [k["c"] for k in ks]
        f, s_ = sma(closes, FAST), sma(closes, SLOW)
        prev_f = sma(closes[:-1], FAST)
        if not (f and s_ and prev_f):
            return
        cur = prices.get(symbol) or closes[-1]
        if abs(f - s_) / cur < 0.0005:
            return
        atr = atr_pct(ks)
        if atr is not None and atr > 0.025:
            return
        if atr and abs(cur - f) / cur > 2 * atr:
            return
        side = None
        if f > s_ and closes[-2] <= prev_f < closes[-1]:
            side = "long"
        elif ALLOW_SHORT and f < s_ and closes[-2] >= prev_f > closes[-1]:
            side = "short"
        if not side:
            return
        if sum(1 for p in self.positions.values()
               if p["side"] == side) >= MAX_SAME_SIDE:
            return
        risk_frac, drawdown, scale = self.current_risk()
        risk_usd = self.cash * risk_frac
        open_risk = sum(p.get("risk_usd", 0) for p in self.positions.values())
        if open_risk + risk_usd > self.cash * MAX_TOTAL_RISK:
            log(f"总计划风险 {(open_risk + risk_usd) / self.cash:.1%} 超上限 "
                f"{MAX_TOTAL_RISK:.0%}，跳过 {symbol}")
            return
        stop_dist = stop_distance_pct(SL, atr)
        rr = clamp(TP / SL, 1.8, 2.5)
        take_dist = stop_dist * rr
        stop = cur * (1 - stop_dist) if side == "long" else cur * (1 + stop_dist)
        take = cur * (1 + take_dist) if side == "long" else cur * (1 - take_dist)
        qty = risk_usd / abs(cur - stop)
        self.positions[symbol] = {
            "side": side, "entry": cur, "qty": qty, "stop": stop, "take": take,
            "opened_at": time.time(), "initial_stop": stop,
            "initial_take": take, "risk_usd": risk_usd, "breakeven": False,
            "params": {"fast": FAST, "slow": SLOW, "sl": SL, "tp": TP,
                       "atr_pct": atr, "risk_frac": risk_frac}}
        self.save()
        log(f"开仓 {symbol} {side} {cur} 止损 {stop:.6f} 止盈 {take:.6f} "
            f"风险 {risk_usd:.0f}USDT({risk_frac:.2%},回撤{drawdown:.0%}缩放{scale}) "
            f"持仓 {len(self.positions)}")

    def run(self):
        try:
            prices = all_prices()
            for symbol, pos in self.positions.items():
                cur = prices.get(symbol)
                if cur is None:
                    log(f"警告 {symbol} 在 OKX 无行情，止损止盈无法监控")
                else:
                    log(f"持仓 {symbol} {pos['side']} 入场 {pos['entry']} "
                        f"现价 {cur} 止损 {pos['stop']} 止盈 {pos['take']}")
            self.check_exits(prices, restart=self.downtime_s > 60)
        except Exception as e:
            log(f"启动平仓检查出错 {e}")
        last_scan = last_refresh = last_hb = 0.0
        while True:
            now = time.time()
            self._roll_day()
            if now - last_hb >= 15:
                last_hb = now
                write_heartbeat(self.cash, self.positions)
                self.save()
            if now - last_refresh >= 600:
                last_refresh = now
                try:
                    self.symbols = list(dict.fromkeys(
                        universe() + list(self.positions)))
                    load_params()
                    self.per_symbol, self.recent_losses = trade_history_stats()
                    risk_frac, dd, scale = self.current_risk()
                    log(f"刷新品种池 {len(self.symbols)} 个 参数 fast={FAST} "
                        f"slow={SLOW} sl={SL} tp={TP} 单笔风险 {risk_frac:.2%} "
                        f"(回撤{dd:.0%}缩放{scale}) 资金 {self.cash:.2f} "
                        f"持仓 {list(self.positions)}")
                except Exception as e:
                    log(f"刷新品种池出错 {e}")
            try:
                prices = all_prices()
                self.price_failures = 0
            except Exception as e:
                self.price_failures += 1
                wait = min(60, 5 * 2 ** min(self.price_failures, 4))
                log(f"批量行情出错({self.price_failures}) {e}，退避 {wait}s")
                time.sleep(wait); continue
            self.check_exits(prices)
            circuit = daily_circuit_open(
                self.meta.get("day_realized_pnl", 0.0),
                self.meta.get("day_start_cash", self.cash), DAILY_LOSS_LIMIT)
            if circuit and not self.circuit_logged:
                self.circuit_logged = True
                log(f"单日熔断：今日已实现 {self.meta['day_realized_pnl']:.2f} "
                    f"达日初资金 {DAILY_LOSS_LIMIT:.0%}，今日停开新仓，只盯平仓")
            if now - last_scan >= 60 and len(self.positions) < MAX_POSITIONS \
                    and not circuit and self.symbols:
                last_scan = now
                batch = [self.symbols[(self.scan_cursor + i) % len(self.symbols)]
                         for i in range(min(15, len(self.symbols)))]
                self.scan_cursor = (self.scan_cursor + 15) % len(self.symbols)
                for symbol in batch:
                    if len(self.positions) >= MAX_POSITIONS:
                        break
                    try:
                        self.try_open(symbol, prices)
                    except Exception as e:
                        log(f"{symbol} 扫描出错 {e}")
                    time.sleep(0.05)
            time.sleep(5)

def main():
    lock_fh = open("paper.lock", "w")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("已有 paper_multi 实例在跑（文件锁被占），本进程退出防双开")
        return
    bot = PaperBot()
    def _stop(signum, _frame):
        log(f"收到信号 {signum}，保存状态后退出")
        bot.save(); write_heartbeat(bot.cash, bot.positions)
        sys.exit(0)
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    bot.run()

if __name__ == "__main__":
    main()
