# -*- coding: utf-8 -*-
"""可观测性部署资产离线校验（不依赖 Docker / 网络 / MySQL）。

覆盖：
- deploy/prometheus/prometheus.yml 抓取配置与告警规则文件指向
- deploy/prometheus/alerts.yml PromQL 指标名均来自 server.py 导出指标（或 Prometheus 内置 up）
- 阈值与 alerting.py THRESHOLDS 一致
- Grafana provisioning 与 dashboard JSON 合法性、关键指标、数据源 UID 一致性
- deploy/observability.compose.yml 只绑 127.0.0.1、网络与 docker-compose.prod.yml 对齐、无真实密钥
"""
import json
import re
from pathlib import Path

import pytest
import yaml

import alerting

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / 'deploy'
PROM_DIR = DEPLOY / 'prometheus'
GRAFANA_DIR = DEPLOY / 'grafana'
PROM_CFG = PROM_DIR / 'prometheus.yml'
ALERTS_CFG = PROM_DIR / 'alerts.yml'
DATASOURCE_CFG = GRAFANA_DIR / 'provisioning' / 'datasources' / 'prometheus.yml'
DASH_PROV_CFG = GRAFANA_DIR / 'provisioning' / 'dashboards' / 'dashboards.yml'
DASHBOARD_JSON = GRAFANA_DIR / 'dashboards' / 'chatbi-overview.json'
OBS_COMPOSE = DEPLOY / 'observability.compose.yml'
PROD_COMPOSE = ROOT / 'docker-compose.prod.yml'

BUILTIN_METRICS = {'up'}
PROMQL_FUNCTIONS = {
    'sum', 'min', 'max', 'avg', 'count', 'rate', 'irate', 'increase', 'delta',
    'clamp_min', 'clamp_max', 'clamp', 'abs', 'ceil', 'floor', 'round',
    'avg_over_time', 'max_over_time', 'min_over_time', 'sum_over_time',
    'and', 'or', 'unless', 'by', 'without', 'on', 'ignoring', 'group_left',
    'group_right', 'bool', 'offset', 'histogram_quantile', 'label_replace',
    'scalar', 'vector', 'time', 'absent', 'absent_over_time', 'changes',
    'resets', 'deriv', 'predict_linear', 'quantile', 'topk', 'bottomk',
}


def _exported_metrics() -> set:
    """从 server.py 的 _render_prometheus 代码块提取当前真实导出的指标名。"""
    src = (ROOT / 'server.py').read_text(encoding='utf-8')
    block = src.split('def _render_prometheus', 1)[1].split("@app.get('/metrics')", 1)[0]
    return set(re.findall(r'\bchatbi_[a-z_]+\b', block))


def _expr_metrics(expr: str) -> set:
    """抽取 PromQL 表达式里引用的指标名（剔除时间窗口、标签、数字、函数/关键字）。"""
    s = re.sub(r'\{[^}]*\}', ' ', expr)          # 标签匹配器
    s = re.sub(r'\[[^\]]*\]', ' ', s)             # [5m] 时间窗口
    s = re.sub(r'"[^"]*"', ' ', s)                # 字符串字面量
    s = re.sub(r'(?i)\b\d+(?:\.\d+)?(?:e[+-]?\d+)?\b', ' ', s)  # 数字 / 1e-9
    tokens = re.findall(r'[A-Za-z_:][A-Za-z0-9_:]*', s)
    return {t for t in tokens if t.lower() not in PROMQL_FUNCTIONS}


def _all_promql_metrics() -> set:
    alerts = yaml.safe_load(ALERTS_CFG.read_text(encoding='utf-8'))
    found = set()
    for group in alerts['groups']:
        for rule in group['rules']:
            found |= _expr_metrics(rule['expr'])
    dash = json.loads(DASHBOARD_JSON.read_text(encoding='utf-8'))
    for panel in dash['panels']:
        for target in panel.get('targets', []):
            found |= _expr_metrics(target['expr'])
    return found


def test_exported_metrics_extracted_from_server():
    exported = _exported_metrics()
    for name in ('chatbi_jobs_total', 'chatbi_jobs_failed_total', 'chatbi_queue_depth',
                 'chatbi_request_duration_seconds_count', 'chatbi_request_duration_seconds_sum',
                 'chatbi_llm_calls_total', 'chatbi_sql_rejected_total',
                 'chatbi_uptime_seconds', 'chatbi_alerts_active'):
        assert name in exported, f'server.py 未导出预期指标 {name}'


def test_promql_metrics_all_real_or_builtin():
    exported = _exported_metrics()
    used = _all_promql_metrics()
    unknown = used - exported - BUILTIN_METRICS
    assert not unknown, f'PromQL 引用了 server.py 未导出的指标: {sorted(unknown)}'
    # 确认关键指标确实被规则/看板消费
    for name in ('chatbi_queue_depth', 'chatbi_jobs_total', 'chatbi_jobs_failed_total',
                 'chatbi_request_duration_seconds_sum', 'chatbi_request_duration_seconds_count',
                 'chatbi_sql_rejected_total', 'chatbi_llm_calls_total', 'chatbi_alerts_active'):
        assert name in used


def test_prometheus_scrape_config():
    cfg = yaml.safe_load(PROM_CFG.read_text(encoding='utf-8'))
    assert cfg['global']['scrape_interval'] == '15s'
    assert cfg['global']['evaluation_interval'] == '15s'
    assert '/etc/prometheus/alerts.yml' in cfg['rule_files']

    jobs = [j for j in cfg['scrape_configs'] if j['job_name'] == 'chatbi-app']
    assert len(jobs) == 1
    job = jobs[0]
    assert job['metrics_path'] == '/metrics'
    assert job['scheme'] == 'http'
    targets = [t for sc in job['static_configs'] for t in sc['targets']]
    assert targets == ['app:8000']


def test_prometheus_token_documented_without_real_secret():
    text = PROM_CFG.read_text(encoding='utf-8')
    assert 'X-Access-Token' in text
    assert 'files:' in text and '/etc/prometheus/secrets/chatbi_token' in text
    assert 'authorization' in text.lower()  # 说明 authorization 与当前服务鉴权差异
    # 配置里不应真的启用无文件凭证或写入密钥
    cfg = yaml.safe_load(text)
    job = [j for j in cfg['scrape_configs'] if j['job_name'] == 'chatbi-app'][0]
    assert 'http_headers' not in job and 'authorization' not in job


def test_alert_rules_structure_and_severity():
    cfg = yaml.safe_load(ALERTS_CFG.read_text(encoding='utf-8'))
    assert cfg['groups']
    rules = {r['alert']: r for g in cfg['groups'] for r in g['rules']}
    required = {
        'ChatbiQueueDepthHigh': 'warning',
        'ChatbiTaskFailureRateHigh': 'critical',
        'ChatbiSlowRequestAverageHigh': 'warning',
        'ChatbiTargetDown': 'critical',
        'ChatbiInternalAlertsActive': 'warning',
        'ChatbiJobVolumeSpike': 'warning',
    }
    assert set(required) <= set(rules)
    for name, severity in required.items():
        r = rules[name]
        assert r['expr'].strip()
        assert r['labels']['severity'] == severity
        assert r['annotations']['summary'].strip()
        assert r['annotations']['description'].strip()
        assert r.get('for')  # 持续时长，避免瞬时抖动

    # 目标不可达使用 Prometheus 内置 up 指标
    assert 'up{job="chatbi-app"}' in rules['ChatbiTargetDown']['expr']
    assert '== 0' in rules['ChatbiTargetDown']['expr']


def test_alert_thresholds_match_alerting_module():
    cfg = yaml.safe_load(ALERTS_CFG.read_text(encoding='utf-8'))
    rules = {r['alert']: r for g in cfg['groups'] for r in g['rules']}
    q = alerting.THRESHOLDS['queue_depth']
    f = alerting.THRESHOLDS['failure_rate']
    m = alerting.THRESHOLDS['min_jobs_for_rate']
    s = alerting.THRESHOLDS['request_seconds']

    queue_expr = ' '.join(rules['ChatbiQueueDepthHigh']['expr'].split())
    assert f'chatbi_queue_depth > {q}' in queue_expr

    fail_expr = ' '.join(rules['ChatbiTaskFailureRateHigh']['expr'].split())
    assert f'> {f:.2f}' in fail_expr
    assert f'>= {m}' in fail_expr
    assert 'chatbi_jobs_failed_total' in fail_expr and 'chatbi_jobs_total' in fail_expr

    slow_expr = ' '.join(rules['ChatbiSlowRequestAverageHigh']['expr'].split())
    assert f'> {int(s)}' in slow_expr
    assert 'chatbi_request_duration_seconds_sum' in slow_expr
    assert 'chatbi_request_duration_seconds_count' in slow_expr


def test_grafana_provisioning_configs():
    ds = yaml.safe_load(DATASOURCE_CFG.read_text(encoding='utf-8'))
    assert ds['apiVersion'] == 1
    datasources = ds['datasources']
    assert len(datasources) == 1
    p = datasources[0]
    assert p['type'] == 'prometheus'
    assert p['url'] == 'http://prometheus:9090'
    assert p['uid'] == 'chatbi-prometheus'
    assert p['isDefault'] is True
    assert 'password' not in json.dumps(p).lower()

    prov = yaml.safe_load(DASH_PROV_CFG.read_text(encoding='utf-8'))
    assert prov['apiVersion'] == 1
    providers = prov['providers']
    assert len(providers) == 1
    assert providers[0]['type'] == 'file'
    assert providers[0]['options']['path'] == '/var/lib/grafana/dashboards'
    assert providers[0]['disableDeletion'] is True


def test_grafana_dashboard_json_valid_and_uses_real_metrics():
    raw = DASHBOARD_JSON.read_text(encoding='utf-8')
    dash = json.loads(raw)
    assert dash['uid'] == 'chatbi-overview'
    assert dash['title']
    panels = dash['panels']
    assert len(panels) >= 8

    ds_uid = yaml.safe_load(DATASOURCE_CFG.read_text(encoding='utf-8'))['datasources'][0]['uid']
    exprs = []
    for panel in panels:
        assert panel['id'] and panel['title'] and panel['type']
        assert panel['datasource']['uid'] == ds_uid
        assert panel['targets'], f'面板 {panel["title"]} 无查询目标'
        for t in panel['targets']:
            assert t['expr'].strip()
            assert t['datasource']['uid'] == ds_uid
            exprs.append(t['expr'])

    joined = '\n'.join(exprs)
    for metric in ('chatbi_queue_depth', 'chatbi_jobs_total', 'chatbi_jobs_failed_total',
                   'chatbi_request_duration_seconds_sum', 'chatbi_request_duration_seconds_count',
                   'chatbi_sql_rejected_total', 'chatbi_llm_calls_total',
                   'chatbi_alerts_active', 'chatbi_uptime_seconds', 'up{job="chatbi-app"}'):
        assert metric in joined, f'看板缺少指标 {metric}'

    # 无硬编码真实密钥/占位口令
    low = raw.lower()
    for marker in ('change_me', 'password', 'bearer ', 'sk-'):
        assert marker not in low


def _assert_no_secrets(text: str, path: Path):
    # 真实密钥常见前缀/高熵占位不应出现在配置资产中
    assert not re.search(r'sk-[A-Za-z0-9]{16,}', text), f'{path} 疑似含真实 API Key'
    assert not re.search(r'ghp_[A-Za-z0-9]{20,}', text), f'{path} 疑似含真实 GitHub Token'
    assert 'CHATBI_ACCESS_TOKEN=' not in text


def test_observability_compose_overlay_safety_and_network():
    overlay = yaml.safe_load(OBS_COMPOSE.read_text(encoding='utf-8'))
    base = yaml.safe_load(PROD_COMPOSE.read_text(encoding='utf-8'))
    base_networks = set(base.get('networks', {}).keys())
    assert 'chatbi_backend' in base_networks

    services = overlay['services']
    assert set(services) == {'prometheus', 'grafana'}

    for name, svc in services.items():
        # 端口必须只绑 127.0.0.1，禁止公网/0.0.0.0 暴露
        assert svc.get('ports'), f'{name} 缺少 ports'
        for port in svc['ports']:
            assert isinstance(port, str), f'{name} 端口应使用字符串短语法'
            assert port.startswith('127.0.0.1:'), f'{name} 端口未限制回环: {port}'
            assert '0.0.0.0' not in port
        assert svc.get('networks') == ['chatbi_backend'], f'{name} 应只加入 chatbi_backend 内网'
        assert set(svc['networks']) <= base_networks
        tag = svc['image'].rsplit(':', 1)[-1]
        assert tag and tag != 'latest', f'{name} 镜像应固定版本 tag'
        assert svc['restart'] == 'unless-stopped'
        assert svc.get('privileged') is not True
        for vol in svc.get('volumes', []):
            assert '/var/run/docker.sock' not in str(vol)

    # Prometheus：端口默认 19090，配置与规则只读挂载
    prom = services['prometheus']
    assert prom['image'].startswith('prom/prometheus:')
    assert '127.0.0.1:${PROMETHEUS_HOST_PORT:-19090}:9090' in prom['ports']
    prom_vols = prom['volumes']
    assert './deploy/prometheus/prometheus.yml:/etc/prometheus/prometheus.yml:ro' in prom_vols
    assert './deploy/prometheus/alerts.yml:/etc/prometheus/alerts.yml:ro' in prom_vols

    # Grafana：端口默认 13000，admin 口令来自环境变量占位，不硬编码
    graf = services['grafana']
    assert graf['image'].startswith('grafana/grafana:')
    assert '127.0.0.1:${GRAFANA_HOST_PORT:-13000}:3000' in graf['ports']
    pw = graf['environment']['GF_SECURITY_ADMIN_PASSWORD']
    assert pw == '${GRAFANA_ADMIN_PASSWORD:-CHANGE_ME_GRAFANA_ADMIN_PASSWORD}'
    assert '${GRAFANA_ADMIN_PASSWORD' in pw and 'CHANGE_ME' in pw
    assert graf['environment']['GF_AUTH_ANONYMOUS_ENABLED'] == 'false'
    assert './deploy/grafana/provisioning:/etc/grafana/provisioning:ro' in graf['volumes']
    assert './deploy/grafana/dashboards:/var/lib/grafana/dashboards:ro' in graf['volumes']


def test_observability_assets_contain_no_real_secrets():
    for path in (PROM_CFG, ALERTS_CFG, DATASOURCE_CFG, DASH_PROV_CFG,
                 DASHBOARD_JSON, OBS_COMPOSE):
        _assert_no_secrets(path.read_text(encoding='utf-8'), path)
