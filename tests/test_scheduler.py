# -*- coding: utf-8 -*-
# 轻量定时调度单测：间隔计算 / 异常不崩 / 可启动可停止（不依赖 MySQL / Spark）
import time

import scheduler


def _wait_until(cond, timeout=2.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_compute_interval_defaults_and_clamp():
    assert scheduler.compute_interval(3600) == 3600
    assert scheduler.compute_interval('120') == 120
    # 非法/空值退回默认间隔
    assert scheduler.compute_interval(None) == scheduler.DEFAULT_INTERVAL_SECONDS
    assert scheduler.compute_interval('abc') == scheduler.DEFAULT_INTERVAL_SECONDS
    assert scheduler.compute_interval(0) == scheduler.DEFAULT_INTERVAL_SECONDS
    # 过小间隔被钳到最小间隔，防误配空转
    assert scheduler.compute_interval(5) == scheduler.MIN_INTERVAL_SECONDS
    assert scheduler.compute_interval(5, minimum=1) == 5


def test_run_once_swallows_exception():
    logs = []

    def boom():
        raise RuntimeError('spark 挂了')

    sch = scheduler.IntervalScheduler(boom, 3600, name='t-boom',
                                      logger=lambda level, msg, **f: logs.append((level, msg)))
    sch._run_once()
    sch._run_once()
    assert sch.runs == 2 and sch.failures == 2          # 失败只累加，不抛出
    assert 'spark 挂了' in sch.last_error
    assert any(level == 'ERROR' for level, _ in logs)


def test_start_runs_repeatedly_and_stops_cleanly():
    hits = []

    def task():
        hits.append(time.time())

    sch = scheduler.IntervalScheduler(task, 0.02, name='t-loop', minimum_interval=0.01,
                                      logger=lambda *a, **k: None)
    sch.start()
    assert sch.is_running()
    assert _wait_until(lambda: len(hits) >= 3), '定时任务未按间隔重复执行'
    t0 = time.time()
    sch.stop()
    assert not sch.is_running()
    assert time.time() - t0 < 1.0                       # stop 能立即打断 Event.wait 等待
    assert sch.runs >= 3 and sch.failures == 0


def test_run_immediately_executes_first_round():
    hits = []
    sch = scheduler.IntervalScheduler(lambda: hits.append(1), 3600, name='t-now',
                                      logger=lambda *a, **k: None, run_immediately=True)
    sch.start()
    try:
        assert _wait_until(lambda: len(hits) == 1)
    finally:
        sch.stop()
    assert sch.runs == 1


def test_start_is_idempotent():
    sch = scheduler.IntervalScheduler(lambda: None, 0.02, name='t-idem', minimum_interval=0.01,
                                      logger=lambda *a, **k: None)
    sch.start()
    thread = sch._thread
    sch.start()
    assert sch._thread is thread                         # 重复 start 不会起第二个线程
    sch.stop()
