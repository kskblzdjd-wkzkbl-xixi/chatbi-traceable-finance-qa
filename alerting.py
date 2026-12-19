# -*- coding: utf-8 -*-
# alerting.py — 监控告警规则（纯函数，零依赖，可单测）
# 设计：server 只负责采集状态快照（dict），本模块只做「快照 → 命中告警列表」的纯计算，
#       不碰网络/全局状态，所以能在无 MySQL / 无 Ollama 的环境里直接单测阈值语义。
from typing import Any

# 告警阈值（集中定义，测试与运维都引用这一份，避免魔法数字散落在 server.py）
THRESHOLDS = {
    'queue_depth': 20,          # 规则 1：队列深度 > 20 → 排队积压告警
    'request_seconds': 60.0,    # 规则 2：单请求耗时 > 60s → 慢请求告警
    'failure_rate': 0.20,       # 规则 3：失败率 > 20% → 可用性告警
    'min_jobs_for_rate': 5,     # 规则 3 的样本下限：任务总数 < 5 不判失败率（冷启动噪声）
}


def _as_float(v: Any, default: float = 0.0) -> float:
    """容错取数：None/非法值退回默认值（监控数据不该因为脏值抛异常）"""
    try:
        if v is None:
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def max_request_seconds(state: dict) -> float:
    """从状态快照取单请求最慢耗时：优先 max_request_seconds，其次 request_durations 列表取最大"""
    if state.get('max_request_seconds') is not None:
        return _as_float(state.get('max_request_seconds'))
    durations = state.get('request_durations') or []
    return max([_as_float(d) for d in durations], default=0.0)


def failure_rate(state: dict) -> float:
    """失败率 = 失败任务数 / 任务总数；总数为 0 时返回 0（不产生假告警）"""
    total = _as_float(state.get('jobs_total'))
    failed = _as_float(state.get('jobs_failed'))
    if total <= 0:
        return 0.0
    return failed / total


def check_alerts(state: dict) -> list[dict]:
    """检查 3 条阈值规则，返回命中告警列表（无命中返回空列表）

    入参 state（都缺省即视为健康）：
      queue_depth          : 当前等待队列长度
      max_request_seconds  : 最近最慢单请求耗时（秒）；或传 request_durations 列表
      jobs_total / jobs_failed : 累计提交/失败任务数
    返回每条告警：{rule, severity, message, value, threshold}
    """
    state = state or {}
    alerts: list[dict] = []

    # 规则 1：队列深度（积压 → 用户等待时间失控）
    depth = _as_float(state.get('queue_depth'))
    if depth > THRESHOLDS['queue_depth']:
        alerts.append({
            'rule': 'queue_depth',
            'severity': 'warning',
            'message': f'等待队列积压：{int(depth)} 个任务在排队（阈值 {THRESHOLDS["queue_depth"]}）',
            'value': depth,
            'threshold': float(THRESHOLDS['queue_depth']),
        })

    # 规则 2：慢请求（本地 Ollama 常见瓶颈，超过 60s 已接近网关超时）
    slow = max_request_seconds(state)
    if slow > THRESHOLDS['request_seconds']:
        alerts.append({
            'rule': 'slow_request',
            'severity': 'warning',
            'message': f'单请求耗时过长：{slow:.1f}s（阈值 {THRESHOLDS["request_seconds"]:.0f}s）',
            'value': round(slow, 3),
            'threshold': float(THRESHOLDS['request_seconds']),
        })

    # 规则 3：失败率（样本足够才判，避免刚开始跑就报 100% 失败）
    total = _as_float(state.get('jobs_total'))
    rate = failure_rate(state)
    if total >= THRESHOLDS['min_jobs_for_rate'] and rate > THRESHOLDS['failure_rate']:
        alerts.append({
            'rule': 'failure_rate',
            'severity': 'critical',
            'message': (f'任务失败率偏高：{rate * 100:.1f}%'
                        f'（{int(_as_float(state.get("jobs_failed")))}/{int(total)}，'
                        f'阈值 {THRESHOLDS["failure_rate"] * 100:.0f}%）'),
            'value': round(rate, 4),
            'threshold': float(THRESHOLDS['failure_rate']),
        })

    return alerts
