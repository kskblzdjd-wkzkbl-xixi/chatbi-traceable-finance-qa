# -*- coding: utf-8 -*-
"""容器与部署加固离线校验：Dockerfile 非 root、compose 只读/降权、无 docker.sock 直挂。"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _active_lines(text: str) -> str:
    return '\n'.join(ln for ln in text.splitlines()
                     if ln.strip() and not ln.strip().startswith('#'))


def test_dockerfile_runs_as_non_root_and_has_writable_data_dir():
    dockerfile = (ROOT / 'Dockerfile').read_text(encoding='utf-8')
    active = _active_lines(dockerfile)
    assert re.search(r'^USER\s+10001:10001\s*$', active, re.M)
    assert 'useradd' in active and '--uid 10001' in active
    assert 'chown -R 10001:10001 /app/data' in active
    # 不再出现默认 root 运行（USER 之后没有切回 root）
    users = re.findall(r'^USER\s+(\S+)', active, re.M)
    assert users == ['10001:10001']


def test_compose_app_services_are_readonly_and_least_privilege():
    for name in ('docker-compose.yml', 'docker-compose.prod.yml'):
        text = (ROOT / name).read_text(encoding='utf-8')
        active = _active_lines(text)
        # 取 app 服务块（2 空格缩进）
        lines = text.splitlines()
        start = next(i for i, ln in enumerate(lines) if re.match(r'^  app:\s*$', ln))
        block = [lines[start]]
        for ln in lines[start + 1:]:
            if ln.strip() and not ln.startswith('    '):
                break
            block.append(ln)
        app = _active_lines('\n'.join(block))
        assert 'read_only: true' in app, name
        assert 'cap_drop:' in app and '- ALL' in app, name
        assert 'no-new-privileges:true' in app, name
        assert '/tmp' in app, name


def test_no_compose_mounts_docker_socket():
    candidates = [ROOT / 'docker-compose.yml', ROOT / 'docker-compose.prod.yml',
                  ROOT / 'deploy' / 'observability.compose.yml',
                  ROOT / 'deploy' / 'logging.compose.yml']
    for path in candidates:
        active = _active_lines(path.read_text(encoding='utf-8'))
        assert '/var/run/docker.sock' not in active, path.name
    promtail = _active_lines((ROOT / 'deploy' / 'promtail' / 'promtail-config.yml').read_text(encoding='utf-8'))
    assert 'docker_sd_configs' not in promtail
    assert 'unix:///var/run/docker.sock' not in promtail
    assert '/var/lib/docker/containers' in promtail
