"""币安公开行情工具：只读，不下单。"""
import json, urllib.request

BASE = "https://www.binance.com/fapi/v1"

def get(path, **params):
    q = "&".join(f"{k}={v}" for k, v in params.items())
    url = f"{BASE}/{path}" + (f"?{q}" if q else "")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())

def price(symbol):
    return float(get("ticker/price", symbol=symbol)["price"])

def klines(symbol, interval="1h", limit=1000):
    raw = get("klines", symbol=symbol, interval=interval, limit=limit)
    return [{"t": k[0], "o": float(k[1]), "h": float(k[2]),
             "l": float(k[3]), "c": float(k[4]), "v": float(k[5])} for k in raw]

def sma(vals, n):
    if len(vals) < n:
        return None
    return sum(vals[-n:]) / n
