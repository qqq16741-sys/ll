"""价格监控：python3 monitor.py BTCUSDT 48600 above|below [间隔秒]"""
import sys, time
from common import price

def main():
    symbol, level, direction = sys.argv[1], float(sys.argv[2]), sys.argv[3]
    interval = int(sys.argv[4]) if len(sys.argv) > 4 else 30
    print(f"监控 {symbol} {direction} {level}，每 {interval}s 查一次")
    while True:
        p = price(symbol)
        hit = p >= level if direction == "above" else p <= level
        print(f"{symbol} {p}", flush=True)
        if hit:
            print(f"⚠️ 触发：{symbol} {p} 已{direction} {level}")
            break
        time.sleep(interval)

if __name__ == "__main__":
    main()
