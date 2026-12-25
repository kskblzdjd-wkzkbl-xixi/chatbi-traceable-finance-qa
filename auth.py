# -*- coding: utf-8 -*-
# 身份认证与绑定（D1 生产化最小实现，仅依赖标准库）：
#   - CHATBI_AUTH_ENABLED=0（默认）：沿用旧行为，直接信任请求体 role/dept（本地开发/测试）
#   - CHATBI_AUTH_ENABLED=1：只从可信身份源解析身份，一律忽略请求体 role/dept，防越权
#       1) 可信反代头 X-Auth-User / X-Auth-Role / X-Auth-Dept（仅 CHATBI_TRUST_PROXY_AUTH=1 生效）
#       2) 角色令牌：Authorization: Bearer <token>（或 X-Access-Token），按 CHATBI_ROLE_TOKENS 映射角色
#       3) 通用访问令牌 CHATBI_ACCESS_TOKEN，角色取 CHATBI_ACCESS_TOKEN_ROLE（默认 user）
#       4) HMAC-SHA256 签名身份令牌（sign_identity/verify_identity，供后续登录态/会话使用）
#   - 认证开启但缺少身份来源/凭证时 fail-closed（ok=False），绝不回退到请求体 role
import base64
import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass, field

# 允许的角色集合：与 security.ROLE_DEFS 对齐，额外保留普通只读角色 user
ALLOWED_ROLES = frozenset({'admin', 'finance', 'auditor', 'user'})


def parse_role_tokens(raw: str) -> dict:
    """解析 CHATBI_ROLE_TOKENS 配置：'admin=tokenA,finance=tokenB,auditor=tokenC'

    格式非法的片段、空令牌、未知角色一律忽略（避免配错角色意外授权）。
    """
    out: dict = {}
    for part in (raw or '').split(','):
        part = part.strip()
        if not part or '=' not in part:
            continue
        role, _, token = part.partition('=')
        role = role.strip().lower()
        token = token.strip()
        if not role or not token or role not in ALLOWED_ROLES:
            continue
        out[role] = token
    return out


@dataclass(frozen=True)
class AuthConfig:
    """认证配置快照；每次从环境变量读取，避免 import 时冻结导致测试/热更新不便"""
    enabled: bool = False
    secret: str = ''
    role_tokens: dict = field(default_factory=dict)
    trust_proxy_auth: bool = False
    access_token: str = ''
    access_token_role: str = 'user'

    @classmethod
    def from_env(cls, environ=None) -> 'AuthConfig':
        env = os.environ if environ is None else environ
        def _get(key: str, default: str = '') -> str:
            val = env.get(key, default)
            return (val if val is not None else default).strip()
        role = (_get('CHATBI_ACCESS_TOKEN_ROLE', 'user') or 'user').lower()
        return cls(
            enabled=_get('CHATBI_AUTH_ENABLED', '0') == '1',
            secret=_get('CHATBI_AUTH_SECRET'),
            role_tokens=parse_role_tokens(_get('CHATBI_ROLE_TOKENS')),
            trust_proxy_auth=_get('CHATBI_TRUST_PROXY_AUTH', '0') == '1',
            access_token=_get('CHATBI_ACCESS_TOKEN'),
            access_token_role=role,
        )

    @property
    def has_credential_source(self) -> bool:
        """是否配置了至少一种身份来源（用于认证开启时的 fail-closed 提示）"""
        return bool(self.secret or self.role_tokens or self.access_token or self.trust_proxy_auth)


def auth_enabled(environ=None) -> bool:
    """认证总开关：CHATBI_AUTH_ENABLED=1 开启，默认 0（本地开发/测试兼容旧行为）"""
    return AuthConfig.from_env(environ).enabled


def _normalize_headers(headers) -> dict:
    """把任意 headers 映射（dict / Starlette Headers）统一成小写 key 的普通 dict"""
    out: dict = {}
    if not headers:
        return out
    items = headers.items() if hasattr(headers, 'items') else []
    for k, v in items:
        out[str(k).strip().lower()] = '' if v is None else str(v)
    return out


def _ok(user: str, role: str, dept: str, method: str, tenant: str = 'default') -> dict:
    return {'ok': True, 'user': user, 'role': role, 'dept': dept,
            'tenant': (tenant or 'default').strip() or 'default',
            'method': method, 'error': ''}


def _fail(error: str) -> dict:
    return {'ok': False, 'user': '', 'role': '', 'dept': '', 'tenant': '',
            'method': '', 'error': error}


def _extract_token(headers: dict) -> str:
    """取请求令牌：优先 Authorization: Bearer，兼容旧前端 X-Access-Token / X-Auth-Token"""
    auth = (headers.get('authorization') or '').strip()
    if auth.lower().startswith('bearer '):
        return auth[7:].strip()
    for name in ('x-access-token', 'x-auth-token'):
        t = (headers.get(name) or '').strip()
        if t:
            return t
    return ''


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _b64url_decode(text: str) -> bytes:
    pad = '=' * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _signing_secret(secret: str | None = None) -> str:
    sec = secret if secret is not None else os.getenv('CHATBI_AUTH_SECRET', '')
    return (sec or '').strip()


def sign_identity(payload: dict, secret: str | None = None) -> str:
    """签发紧凑身份令牌：base64url(JSON) + '.' + base64url(HMAC-SHA256(secret, body))

    payload 可包含 user/sub/role/dept/exp（Unix 秒）等；未传 secret 时取 CHATBI_AUTH_SECRET。
    """
    sec = _signing_secret(secret)
    if not sec:
        raise ValueError('缺少 CHATBI_AUTH_SECRET，无法签发身份令牌')
    body = json.dumps(payload or {}, ensure_ascii=False, separators=(',', ':'),
                      sort_keys=True).encode('utf-8')
    body_b64 = _b64url_encode(body)
    sig = hmac.new(sec.encode('utf-8'), body_b64.encode('ascii'), hashlib.sha256).digest()
    return f'{body_b64}.{_b64url_encode(sig)}'


def verify_identity(token: str, secret: str | None = None) -> dict | None:
    """校验身份令牌：签名不对/格式非法/已过期（exp <= 当前时间）一律返回 None"""
    sec = _signing_secret(secret)
    if not sec or not token or not isinstance(token, str):
        return None
    parts = token.strip().split('.')
    if len(parts) != 2:
        return None
    body_b64, sig_b64 = parts
    expected = hmac.new(sec.encode('utf-8'), body_b64.encode('ascii'),
                        hashlib.sha256).digest()
    try:
        given = _b64url_decode(sig_b64)
    except Exception:
        return None
    if not hmac.compare_digest(given, expected):
        return None
    try:
        payload = json.loads(_b64url_decode(body_b64).decode('utf-8'))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    exp = payload.get('exp')
    if exp is not None:
        try:
            if time.time() >= float(exp):
                return None
        except (TypeError, ValueError):
            return None
    return payload


def require_role(role: str, allowed) -> bool:
    """角色是否在允许集合内（大小写不敏感；空角色一律 False）"""
    r = (role or '').strip().lower()
    if not r:
        return False
    if isinstance(allowed, str):
        allowed_set = {allowed.strip().lower()}
    else:
        allowed_set = {(a or '').strip().lower() for a in (allowed or ())}
    return r in allowed_set


def resolve_identity(headers=None, body_role: str = '', body_dept: str = '',
                     config: AuthConfig | None = None, environ=None) -> dict:
    """解析请求身份，返回 {ok, user, role, dept, method, error}

    认证关闭：沿用旧行为（role/dept 取请求体，user='anonymous'，method='dev'）
    认证开启：
      - 一律忽略 body_role/body_dept（绝不因请求体 role=admin 提权）
      - CHATBI_TRUST_PROXY_AUTH=1 且带 X-Auth-* 头：按反代身份解析（method='proxy'）
      - 否则校验 Bearer/访问令牌，依次匹配：角色令牌 → 通用访问令牌 → 签名身份令牌
      - 无凭证/令牌无效/角色非法/未配置任何身份来源 → ok=False, error 说明原因
    """
    cfg = config or AuthConfig.from_env(environ)
    h = _normalize_headers(headers)

    # 1) 认证关闭：保留旧的请求体 role/dept 行为（本地开发/测试）
    if not cfg.enabled:
        return _ok('anonymous', (body_role or '').strip(), (body_dept or '').strip(), 'dev')

    # 2) 可信反代身份：仅在显式信任开关打开且请求带反代头时生效
    if cfg.trust_proxy_auth and any(h.get(k) for k in ('x-auth-user', 'x-auth-role', 'x-auth-dept', 'x-auth-tenant')):
        role = (h.get('x-auth-role') or '').strip().lower()
        if not role:
            return _fail('反代身份缺少角色（X-Auth-Role）')
        if role not in ALLOWED_ROLES:
            return _fail(f'反代身份角色不在允许范围: {role}')
        user = (h.get('x-auth-user') or '').strip() or f'proxy:{role}'
        dept = (h.get('x-auth-dept') or '').strip()
        tenant = (h.get('x-auth-tenant') or 'default').strip() or 'default'
        return _ok(user, role, dept, 'proxy', tenant)

    # 3) 令牌身份
    token = _extract_token(h)
    if token:
        token_bytes = token.encode('utf-8')
        # 3.1 角色令牌：逐个常量时间比较，命中后不提前 break（避免按角色顺序泄漏时序）
        matched_role = ''
        for role, expected in cfg.role_tokens.items():
            if hmac.compare_digest(token_bytes, expected.encode('utf-8')):
                matched_role = role
        if matched_role:
            return _ok(f'token:{matched_role}', matched_role, '', 'role_token')

        # 3.2 通用访问令牌（旧 CHATBI_ACCESS_TOKEN 升级为身份源，角色可配置，默认 user）
        if cfg.access_token and hmac.compare_digest(token_bytes, cfg.access_token.encode('utf-8')):
            role = (cfg.access_token_role or 'user').strip().lower()
            if role not in ALLOWED_ROLES:
                return _fail(f'CHATBI_ACCESS_TOKEN_ROLE 不在允许范围: {role}')
            return _ok('token:access', role, '', 'access_token')

        # 3.3 签名身份令牌（HMAC-SHA256，含 exp 过期校验）
        if cfg.secret:
            payload = verify_identity(token, cfg.secret)
            if payload is not None:
                role = str(payload.get('role') or '').strip().lower()
                if role not in ALLOWED_ROLES:
                    return _fail(f'签名身份角色不在允许范围: {role or "空"}')
                user = str(payload.get('user') or payload.get('sub') or f'signed:{role}').strip()
                dept = str(payload.get('dept') or '').strip()
                tenant = str(payload.get('tenant') or 'default').strip() or 'default'
                return _ok(user, role, dept, 'signed', tenant)

        return _fail('身份令牌无效')

    # 4) 无任何凭证：fail-closed，并区分「没配置身份源」与「请求没带凭证」
    if not cfg.has_credential_source:
        return _fail('认证已开启但未配置任何身份来源'
                     '（CHATBI_ROLE_TOKENS / CHATBI_ACCESS_TOKEN / CHATBI_AUTH_SECRET / '
                     'CHATBI_TRUST_PROXY_AUTH）')
    return _fail('缺少身份凭证（Authorization: Bearer 或 X-Access-Token）')
