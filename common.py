"""OKX 公开行情工具：只读，不下单，不需要 API 密钥。

2026-12-14 行情源由币安切到 OKX：币安合约公开接口从本机返回
451 地区受限 / 418 限流，模拟盘被迫冻结；OKX 公开 swap 行情本机可达。
内部符号仍用币安风格（如 BTCUSDT），映射为 OKX 的 BTC-USDT-SWAP。
注意：OKX 价格与币安会有小偏差；币安独有山寨在 OKX 可能无对应 swap，
这类品种拉不到行情会被跳过（klines/price 抛异常，批量行情里不存在）。
"""
import json, time, urllib.error, urllib.request

BASE = "https://www.okx.com/api/v5/market"

def _get(path, **params):
    """带重试的 GET：网络抖动/429/5xx 指数退避重试 3 次，业务错误直接抛。"""
    q = "&".join(f"{k}={v}" for k, v in params.items())
    url = f"{BASE}/{path}" + (f"?{q}" if q else "")
    last_err = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=15) as r:
                resp = json.loads(r.read())
            if resp.get("code") != "0":
                raise RuntimeError(f"OKX {path} {params} -> {resp.get('code')} {resp.get('msg')}")
            return resp["data"]
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code not in (429, 500, 502, 503, 504):
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last_err = e
        if attempt < 2:
            time.sleep(1.0 * (2 ** attempt))
    raise last_err

def to_inst_id(symbol):
    """BTCUSDT -> BTC-USDT-SWAP；已是 OKX 格式则原样返回。"""
    if symbol.endswith("-SWAP"):
        return symbol
    if symbol.endswith("USDT"):
        return f"{symbol[:-4]}-USDT-SWAP"
    return symbol

def to_symbol(inst_id):
    """BTC-USDT-SWAP -> BTCUSDT。"""
    return inst_id.replace("-USDT-SWAP", "USDT")

def price(symbol):
    data = _get("ticker", instId=to_inst_id(symbol))
    return float(data[0]["last"])

def all_prices():
    """一次请求拿全部 USDT 永续最新价，键为内部符号（如 BTCUSDT）。"""
    out = {}
    for t in _get("tickers", instType="SWAP"):
        if t["instId"].endswith("-USDT-SWAP"):
            out[to_symbol(t["instId"])] = float(t["last"])
    return out

def tickers_24hr():
    """全部 USDT 永续 24h 行情，字段对齐旧币安版用法。"""
    out = []
    for t in _get("tickers", instType="SWAP"):
        if not t["instId"].endswith("-USDT-SWAP"):
            continue
        last, open24 = float(t["last"]), float(t["open24h"])
        bid, ask = float(t.get("bidPx") or 0), float(t.get("askPx") or 0)
        out.append({
            "symbol": to_symbol(t["instId"]),
            "lastPrice": last,
            "priceChangePercent": (last - open24) / open24 * 100 if open24 else 0.0,
            # volCcy24h 为基础币数量，乘最新价近似 USDT 成交额
            "quoteVolume": float(t["volCcy24h"]) * last,
            # 买卖价差占比，入场过滤用（价差大=滑点大）
            "spread_pct": (ask - bid) / last if bid and ask and last else None,
        })
    return out

_BAR = {"1m": "1m", "3m": "3m", "5m": "5m", "15m": "15m", "30m": "30m",
        "1h": "1H", "2h": "2H", "4h": "4H", "6h": "6H", "12h": "12H",
        "1d": "1D", "1w": "1W"}

def klines(symbol, interval="1h", limit=1000):
    """K 线按时间升序返回 [{t,o,h,l,c,v}]，与旧币安版一致。
    OKX 单次最多 300 根，超过时用 history-candles 分页补齐。"""
    inst, bar = to_inst_id(symbol), _BAR.get(interval, interval)
    rows = _get("candles", instId=inst, bar=bar, limit=min(limit, 300))
    while len(rows) < limit:
        time.sleep(0.1)  # OKX 公开接口限流，分页别打太快
        older = _get("history-candles", instId=inst, bar=bar,
                     limit=min(limit - len(rows), 300), after=rows[-1][0])
        if not older:
            break
        rows += older
    rows = rows[:limit]
    rows.reverse()  # OKX 返回新到旧，翻成旧到新
    return [{"t": int(k[0]), "o": float(k[1]), "h": float(k[2]),
             "l": float(k[3]), "c": float(k[4]), "v": float(k[5])} for k in rows]

def sma(vals, n):
    if len(vals) < n:
        return None
    return sum(vals[-n:]) / n
