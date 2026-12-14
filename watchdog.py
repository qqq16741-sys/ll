"""模拟盘进程守护：paper_multi 死了/心跳停了自动拉起。只模拟，不下单。

用法：nohup setsid python3 -u watchdog.py >> watchdog.log 2>&1 &
- 子进程输出追加写 paper.log（不覆盖）；watchdog 自身日志走 stdout。
- 子进程退出：指数退避重启（5s 起，上限 60s），稳定运行 10 分钟后退避清零。
- 心跳 paper_heartbeat.json 超过 180s 没更新且子进程还活着：判定卡死，
  先 SIGTERM 给它保存状态的机会，10s 不退再 SIGKILL，然后重启。
- 单实例文件锁防双守护；收到 SIGTERM 时转发给子进程再退出。
- 维护 paper.pid（子进程 pid）与 watchdog.pid。
"""
import fcntl, json, os, signal, subprocess, sys, time
from datetime import datetime
from zoneinfo import ZoneInfo

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE_DIR)
TZ = ZoneInfo("Asia/Shanghai")
HEARTBEAT_STALE_S = 180

def log(msg):
    print(f"[{datetime.now(TZ):%Y-%m-%d %H:%M:%S}] watchdog: {msg}", flush=True)

def heartbeat_age():
    try:
        with open("paper_heartbeat.json") as fh:
            return time.time() - float(json.load(fh)["t"])
    except Exception:
        return None

def main():
    lock_fh = open("watchdog.lock", "w")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("已有 watchdog 在跑，本进程退出")
        return
    with open("watchdog.pid", "w") as fh:
        fh.write(str(os.getpid()))
    child = None
    stopping = False

    def _stop(signum, _frame):
        nonlocal stopping
        stopping = True
        log(f"收到信号 {signum}，转发给子进程后退出")
        if child and child.poll() is None:
            child.terminate()
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    backoff = 5
    while not stopping:
        log_file = open("paper.log", "a")
        child = subprocess.Popen([sys.executable, "-u", "paper_multi.py"],
                                 stdout=log_file, stderr=subprocess.STDOUT,
                                 cwd=BASE_DIR)
        with open("paper.pid", "w") as fh:
            fh.write(str(child.pid))
        started = time.time()
        log(f"已拉起 paper_multi pid={child.pid}")
        killed_for_stale = False
        while not stopping:
            rc = child.poll()
            if rc is not None:
                log(f"paper_multi pid={child.pid} 退出 rc={rc}，"
                    f"运行 {int(time.time() - started)}s")
                break
            age = heartbeat_age()
            if age is not None and age > HEARTBEAT_STALE_S \
                    and time.time() - started > HEARTBEAT_STALE_S:
                log(f"心跳 {int(age)}s 未更新，判定卡死，终止子进程重启")
                killed_for_stale = True
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
                break
            time.sleep(5)
        log_file.close()
        if stopping:
            break
        if time.time() - started > 600 and not killed_for_stale:
            backoff = 5
        log(f"{backoff}s 后重启 paper_multi")
        time.sleep(backoff)
        backoff = min(60, backoff * 2)
    if child and child.poll() is None:
        try:
            child.wait(timeout=15)
        except subprocess.TimeoutExpired:
            child.kill()
    log("watchdog 退出")

if __name__ == "__main__":
    main()
