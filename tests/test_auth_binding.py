# -*- coding: utf-8 -*-
# 身份绑定单测（D1）：认证关闭兼容旧行为、开启后忽略请求体 role、角色/通用/签名令牌校验
import base64
import time

import pytest

import auth

_ENV_KEYS = (
    'CHATBI_AUTH_ENABLED', 'CHATBI_AUTH_SECRET', 'CHATBI_ROLE_TOKENS',
    'CHATBI_TRUST_PROXY_AUTH', 'CHATBI_ACCESS_TOKEN', 'CHATBI_ACCESS_TOKEN_ROLE',
)


@pytest.fixture(autouse=True)
def clean_auth_env(monkeypatch):
    """每个用例从干净环境变量开始，避免本机 .env / 其它用例污染"""
    for k in _ENV_KEYS:
        monkeypatch.delenv(k, raising=False)
    yield


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


def test_auth_disabled_preserves_body_role_and_dept():
    assert auth.auth_enabled() is False
    assert auth.AuthConfig.from_env().enabled is False
    r = auth.resolve_identity({}, body_role='finance', body_dept='工程部')
    assert r == {'ok': True, 'user': 'anonymous', 'role': 'finance', 'dept': '工程部',
                 'tenant': 'default', 'method': 'dev', 'error': ''}


def test_auth_enabled_rejects_missing_and_invalid_token(monkeypatch):
    monkeypatch.setenv('CHATBI_AUTH_ENABLED', '1')
    monkeypatch.setenv('CHATBI_ROLE_TOKENS', 'admin=tokenA,finance=tokenB,auditor=tokenC')
    assert auth.auth_enabled() is True
    # 仅请求体带 role=admin 不放行（不信任 body）
    r = auth.resolve_identity({}, body_role='admin', body_dept='工程部')
    assert r['ok'] is False and r['role'] == '' and r['error']
    # 无效令牌 / 非 Bearer 头
    assert auth.resolve_identity({'Authorization': 'Bearer wrong'}, body_role='admin')['ok'] is False
    assert auth.resolve_identity({'Authorization': 'Basic xyz'}, body_role='admin')['ok'] is False


@pytest.mark.parametrize('role,token', [
    ('admin', 'tokenA'), ('finance', 'tokenB'), ('auditor', 'tokenC'),
])
def test_role_tokens_resolve_and_ignore_body(monkeypatch, role, token):
    monkeypatch.setenv('CHATBI_AUTH_ENABLED', '1')
    monkeypatch.setenv('CHATBI_ROLE_TOKENS', 'admin=tokenA,finance=tokenB,auditor=tokenC')
    # 请求体伪造 admin/dept 一律被忽略，身份只来自令牌
    r = auth.resolve_identity({'Authorization': f'Bearer {token}'},
                              body_role='admin', body_dept='工程部')
    assert r['ok'] is True
    assert (r['user'], r['role'], r['dept'], r['method'], r['error']) == (
        f'token:{role}', role, '', 'role_token', '')


def test_role_token_uses_constant_time_compare_for_all_roles(monkeypatch):
    monkeypatch.setenv('CHATBI_AUTH_ENABLED', '1')
    monkeypatch.setenv('CHATBI_ROLE_TOKENS', 'admin=tokenA,finance=tokenB,auditor=tokenC')
    calls = []
    orig = auth.hmac.compare_digest

    def spy(a, b):
        calls.append((a, b))
        return orig(a, b)

    monkeypatch.setattr(auth.hmac, 'compare_digest', spy)
    r = auth.resolve_identity({'Authorization': 'Bearer tokenA'})
    assert r['ok'] is True and r['role'] == 'admin'
    # 三个角色令牌全部参与比较（命中 admin 也不提前退出）
    assert len(calls) == 3


def test_no_privilege_escalation_via_body_role(monkeypatch):
    monkeypatch.setenv('CHATBI_AUTH_ENABLED', '1')
    monkeypatch.setenv('CHATBI_ROLE_TOKENS', 'finance=tokenB')
    monkeypatch.setenv('CHATBI_ACCESS_TOKEN', 'read-token')
    # finance 令牌 + 请求体 role=admin → 仍是 finance
    r = auth.resolve_identity({'Authorization': 'Bearer tokenB'}, body_role='admin')
    assert r['ok'] is True and r['role'] == 'finance'
    # 通用只读令牌 + 请求体 role=admin → 仍是 user
    r2 = auth.resolve_identity({'Authorization': 'Bearer read-token'}, body_role='admin')
    assert r2['ok'] is True and r2['role'] == 'user'
    # 无凭证 + 请求体 role=admin → 拒绝
    r3 = auth.resolve_identity({}, body_role='admin', body_dept='工程部')
    assert r3['ok'] is False and r3['role'] == ''


def test_proxy_headers_only_trusted_when_flag_enabled(monkeypatch):
    monkeypatch.setenv('CHATBI_AUTH_ENABLED', '1')
    monkeypatch.setenv('CHATBI_TRUST_PROXY_AUTH', '0')
    monkeypatch.setenv('CHATBI_ROLE_TOKENS', 'finance=tokenB')
    proxy_headers = {'X-Auth-User': 'alice', 'X-Auth-Role': 'admin', 'X-Auth-Dept': '工程部'}
    # 不信任反代头：单带伪造头被拒
    assert auth.resolve_identity(proxy_headers, body_role='admin')['ok'] is False
    # 同时带低权限令牌时，身份来自令牌而非伪造头
    r = auth.resolve_identity({**proxy_headers, 'Authorization': 'Bearer tokenB'},
                              body_role='admin')
    assert r['ok'] is True and r['role'] == 'finance' and r['method'] == 'role_token'

    # 打开信任开关：反代头生效，请求体 role/dept 被忽略
    monkeypatch.setenv('CHATBI_TRUST_PROXY_AUTH', '1')
    r2 = auth.resolve_identity(proxy_headers, body_role='auditor', body_dept='伪造部')
    assert r2['ok'] is True
    assert (r2['user'], r2['role'], r2['dept'], r2['method']) == (
        'alice', 'admin', '工程部', 'proxy')
    # 信任开关打开但请求既无反代头也无令牌 → 拒绝
    assert auth.resolve_identity({}, body_role='admin')['ok'] is False


def test_proxy_header_role_validated(monkeypatch):
    monkeypatch.setenv('CHATBI_AUTH_ENABLED', '1')
    monkeypatch.setenv('CHATBI_TRUST_PROXY_AUTH', '1')
    bad = auth.resolve_identity({'X-Auth-User': 'mallory', 'X-Auth-Role': 'superadmin'})
    assert bad['ok'] is False and bad['role'] == ''
    missing = auth.resolve_identity({'X-Auth-User': 'alice'})
    assert missing['ok'] is False
    # 只有角色（无用户）时用 proxy:<role> 兜底
    ok = auth.resolve_identity({'X-Auth-Role': 'finance', 'X-Auth-Dept': '采购部'})
    assert ok['ok'] is True
    assert (ok['user'], ok['role'], ok['dept'], ok['method']) == (
        'proxy:finance', 'finance', '采购部', 'proxy')


def test_sign_and_verify_identity_roundtrip_and_tamper(monkeypatch):
    monkeypatch.setenv('CHATBI_AUTH_SECRET', 's3cret')
    token = auth.sign_identity({'sub': 'u1', 'user': 'alice', 'role': 'finance',
                                'dept': '工程部', 'exp': time.time() + 60})
    payload = auth.verify_identity(token)
    assert payload['user'] == 'alice' and payload['role'] == 'finance'
    # 秘密不对 → 拒绝
    assert auth.verify_identity(token, secret='other') is None
    # 篡改载荷 / 篡改签名 / 格式非法 → 拒绝
    body, sig = token.split('.')
    tampered = _b64(b'{"role":"admin"}') + '.' + sig
    assert auth.verify_identity(tampered) is None
    tampered_sig = body + '.' + ('A' if sig[0] != 'A' else 'B') + sig[1:]
    assert auth.verify_identity(tampered_sig) is None
    assert auth.verify_identity('not-a-token') is None


def test_verify_identity_rejects_expired(monkeypatch):
    monkeypatch.setenv('CHATBI_AUTH_SECRET', 's3cret')
    expired = auth.sign_identity({'user': 'alice', 'role': 'finance',
                                  'exp': time.time() - 1})
    assert auth.verify_identity(expired) is None
    # 不带 exp 的令牌仍可校验（适用于短期内部签发）
    no_exp = auth.sign_identity({'user': 'alice', 'role': 'finance'})
    assert auth.verify_identity(no_exp)['role'] == 'finance'


def test_sign_identity_requires_secret():
    with pytest.raises(ValueError):
        auth.sign_identity({'role': 'finance'})


def test_resolve_identity_accepts_signed_token_and_validates_role(monkeypatch):
    monkeypatch.setenv('CHATBI_AUTH_ENABLED', '1')
    monkeypatch.setenv('CHATBI_AUTH_SECRET', 's3cret')
    token = auth.sign_identity({'user': 'alice', 'role': 'auditor', 'dept': '审计部',
                                'exp': time.time() + 60})
    r = auth.resolve_identity({'Authorization': f'Bearer {token}'}, body_role='admin')
    assert r['ok'] is True
    assert (r['user'], r['role'], r['dept'], r['method']) == (
        'alice', 'auditor', '审计部', 'signed')
    # 签名合法但角色不在允许集合 → 拒绝
    bad = auth.sign_identity({'user': 'x', 'role': 'root', 'exp': time.time() + 60})
    r2 = auth.resolve_identity({'Authorization': f'Bearer {bad}'})
    assert r2['ok'] is False and r2['role'] == ''
    # 过期签名令牌 → 拒绝
    old = auth.sign_identity({'user': 'x', 'role': 'finance', 'exp': time.time() - 1})
    assert auth.resolve_identity({'Authorization': f'Bearer {old}'})['ok'] is False


def test_generic_access_token_behavior(monkeypatch):
    monkeypatch.setenv('CHATBI_AUTH_ENABLED', '1')
    monkeypatch.setenv('CHATBI_ACCESS_TOKEN', 'read-token')
    r = auth.resolve_identity({'Authorization': 'Bearer read-token'},
                              body_role='admin', body_dept='工程部')
    assert r['ok'] is True
    assert (r['user'], r['role'], r['dept'], r['method']) == (
        'token:access', 'user', '', 'access_token')
    # 兼容旧前端 X-Access-Token 头
    r2 = auth.resolve_identity({'X-Access-Token': 'read-token'})
    assert r2['ok'] is True and r2['role'] == 'user'
    # 配置指定角色时生效（仍忽略请求体 admin）
    monkeypatch.setenv('CHATBI_ACCESS_TOKEN_ROLE', 'auditor')
    r3 = auth.resolve_identity({'X-Access-Token': 'read-token'}, body_role='admin')
    assert r3['ok'] is True and r3['role'] == 'auditor'
    # 配了非法角色 → fail-closed
    monkeypatch.setenv('CHATBI_ACCESS_TOKEN_ROLE', 'root')
    assert auth.resolve_identity({'X-Access-Token': 'read-token'})['ok'] is False


def test_auth_enabled_without_any_source_fails_closed(monkeypatch):
    monkeypatch.setenv('CHATBI_AUTH_ENABLED', '1')
    r = auth.resolve_identity({'Authorization': 'Bearer whatever'}, body_role='admin')
    assert r['ok'] is False and r['role'] == ''
    r2 = auth.resolve_identity({}, body_role='admin')
    assert r2['ok'] is False and '未配置' in r2['error']


def test_role_tokens_config_parse_skips_invalid_and_unknown():
    cfg = auth.AuthConfig.from_env({
        'CHATBI_AUTH_ENABLED': '1',
        'CHATBI_ROLE_TOKENS': ' admin = tokenA , finance=tokenB, guest=tokenC, badpart, =x, auditor=',
    })
    assert cfg.enabled is True
    assert cfg.role_tokens == {'admin': 'tokenA', 'finance': 'tokenB'}


def test_require_role():
    assert auth.require_role('admin', {'admin', 'finance'}) is True
    assert auth.require_role('Admin', ['admin']) is True
    assert auth.require_role('auditor', ('admin', 'finance')) is False
    assert auth.require_role('', ['admin']) is False
    assert auth.require_role(None, ['admin']) is False
    assert auth.require_role('finance', 'finance') is True
