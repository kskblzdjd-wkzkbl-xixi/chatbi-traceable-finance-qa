# -*- coding: utf-8 -*-
# scheduler.py — 零依赖轻量定时器（threading.Thread + Event.wait）
# 用途：按固定间隔跑一次离线任务（如 spark_analytics.run 刷新离线指标表），默认不在请求链路里
# 设计取舍：
#   - 不引入 APScheduler/Celery：单机单进程演示，只需要「等间隔 + 可停止 + 失败不崩」；
#   - 用 Event.wait(interval) 而不是 time.sleep：停止信号能立刻打断等待，进程退出更干净；
#   - 任务异常只记日志并累加 failures，绝不让调度线程死掉（定时任务挂掉比跑慢更危险）。
import json
import threading
import time
from typing import Any, Callable

DEFAULT_INTERVAL_SECONDS = 3600      # 默认 1 小时
MIN_INTERVAL_SECONDS = 60            # 最小间隔：防止误配成 0/负数导致空转打爆机器


def _default_logger(level: str, msg: str, **fields) -> None:
    """默认日志：一行一条 JSON（与 server.py 的结构化日志风格一致）"""
    rec = {'ts': round(time.time(), 3), 'level': level, 'msg': msg, **fields}
    print(json.dumps(rec, ensure_ascii=False), flush=True)


def compute_interval(value: Any, default: float = DEFAULT_INTERVAL_SECONDS,
                     minimum: float = MIN_INTERVAL_SECONDS) -> float:
    """间隔计算：非法/空值退回默认值，并钳制不小于最小间隔（返回秒，float）"""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return float(default)
    if seconds <= 0:
        return float(default)
    return max(float(minimum), seconds)


class IntervalScheduler:
    """固定间隔调度器：start() 起后台线程，stop() 立即打断等待并退出"""

    def __init__(self, task: Callable[[], Any], interval_seconds: Any = DEFAULT_INTERVAL_SECONDS,
                 name: str = 'scheduler', logger: Callable[..., None] = None,
                 run_immediately: bool = False, minimum_interval: float = MIN_INTERVAL_SECONDS):
        self.task = task
        self.interval = compute_interval(interval_seconds, minimum=minimum_interval)
        self.name = name
        self.run_immediately = run_immediately
        self._log = logger or _default_logger
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.runs = 0          # 已执行轮次
        self.failures = 0      # 失败轮次
        self.last_error = ''

    # ---- 生命周期 ----
    def start(self) -> 'IntervalScheduler':
        """启动后台线程（重复调用幂等：已在跑就原样返回）"""
        if self._thread is not None and self._thread.is_alive():
            return self
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name=f'chatbi-{self.name}', daemon=True)
        self._thread.start()
        self._log('INFO', f'{self.name}_started', interval_s=self.interval)
        return self

    def stop(self, timeout: float = 5.0) -> None:
        """停止调度：置停止位打断 Event.wait 等待，再等线程退出（不等待任务本身）"""
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        self._log('INFO', f'{self.name}_stopped', runs=self.runs, failures=self.failures)

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ---- 内部 ----
    def _loop(self) -> None:
        if self.run_immediately:
            self._run_once()
        # Event.wait 兼作「等间隔」与「可立即响应停止」：被 stop() 置位时立刻返回 True 退出
        while not self._stop_event.wait(self.interval):
            self._run_once()

    def _run_once(self) -> None:
        """执行一轮任务：异常只记录不抛出（失败不崩是定时任务的硬要求）"""
        self.runs += 1
        t0 = time.time()
        try:
            self.task()
            self._log('INFO', f'{self.name}_run_done', run=self.runs,
                      ms=round((time.time() - t0) * 1000, 1))
        except Exception as e:                     # noqa: BLE001 — 兜底：任何异常都不能打死调度线程
            self.failures += 1
            self.last_error = str(e)[:200]
            self._log('ERROR', f'{self.name}_run_error', run=self.runs, err=self.last_error)


def start(task: Callable[[], Any], interval_seconds: Any = DEFAULT_INTERVAL_SECONDS,
          name: str = 'scheduler', logger: Callable[..., None] = None,
          run_immediately: bool = False) -> IntervalScheduler:
    """便捷入口：创建并启动一个 IntervalScheduler"""
    return IntervalScheduler(task, interval_seconds, name=name, logger=logger,
                             run_immediately=run_immediately).start()


if __name__ == '__main__':
    # 直接运行：立刻跑一次 Spark 离线分析（等价手动执行 spark_analytics.py）
    import spark_analytics

    _scheduler = IntervalScheduler(spark_analytics.run, name='spark', run_immediately=True)
    _scheduler.start()
    try:
        while _scheduler.is_running():
            time.sleep(1)
    except KeyboardInterrupt:
        _scheduler.stop()
