# -*- coding: utf-8 -*-
# 安全层轻量实现（P2）：
#   1) PII 脱敏：日志/审计里把手机号、身份证号、银行卡号打码（不落明文）
#   2) 输出安全过滤：统一把违规/敏感类别词替换为 ***（演示用最小词表；生产接内容安全服务）
#   3) RBAC：角色 → 可访问表 + 部门级行级过滤（不改数据库表结构，只在 SQL 上收窄）
import re

_PII_PATTERNS = [
    # 身份证（18 位，保留前 4 后 2）
    (re.compile(r'(?<!\d)(\d{4})\d{10}(\d{2}[\dXx])(?!\d)'), r'\1**********\2'),
    # 手机号（11 位，保留前 3 后 4）
    (re.compile(r'(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)'), r'\1****\2'),
    # 银行卡（16-19 位，保留前 4 后 4）
    (re.compile(r'(?<!\d)(\d{4})\d{8,11}(\d{4})(?!\d)'), r'\1****\2'),
]

# 最小敏感词表（演示：涉及违法/违规内容；生产应接专业内容安全审核服务）
_SENSITIVE_TERMS = ('色情', '赌博', '毒品', '暴力恐怖', '枪支买卖', '洗钱渠道')


def redact_pii(text: str) -> str:
    """日志/审计脱敏：手机号/身份证/银行卡号打码（顺序：先长串后手机号）"""
    if not text:
        return text
    s = str(text)
    for pat, rep in _PII_PATTERNS:
        s = pat.sub(rep, s)
    return s


def filter_output(text: str) -> str:
    """输出安全过滤：命中敏感类别词则打码（不返回具体违规内容）"""
    if not text:
        return text
    s = str(text)
    for w in _SENSITIVE_TERMS:
        if w in s:
            s = s.replace(w, '***')
    return s


def sanitize_output(text: str) -> str:
    return filter_output(redact_pii(text))


# ============================ RBAC：角色 + 部门级数据隔离 ============================
# 设计：角色决定「能看哪些表」（表级）+「能看哪些部门」（行级）；不改数据库表结构，
#       行级隔离通过在 SQL 上追加 dept 等值过滤实现（仅对确实有 dept 字段的表生效）。
#       总开关 CHATBI_RBAC_ENABLED 默认关闭，不传 role 时行为与旧版本完全一致。

# 业务表清单（与 graph.SAFE_TABLES 对齐；这里独立声明，避免安全层反向依赖 graph）
BUSINESS_TABLES = {
    'contract_tb', 'payment_tb', 'fin_report_tb',
    'contract_main_tb', 'contract_change_tb', 'contract_party_tb',
    'contract_acceptance_tb', 'contract_pay_stage_tb', 'contract_receive_stage_tb',
    # 公开数据 ADS 5 张只读问答小表（USAspending / SEC EDGAR）：三角色可只读，无 dept 字段不做行级过滤
    'pub_contract_agency_year_tb', 'pub_contract_naics_year_tb',
    'pub_contract_state_year_tb', 'pub_fsds_tag_year_tb',
    'pub_assistance_agency_year_tb',
    # schema v2 增量核心表（只读；无 dept 字段，不做部门行级过滤）
    'party_tb', 'contract_txn_tb', 'contract_payment_plan_tb',
    'contract_payment_tb', 'contract_receipt_tb', 'payment_allocation_tb',
}
# 哪些表带 dept 字段（行级隔离依据；没有该字段的表无法按部门收窄，只能做表级管控；
# 公开 ADS 与 schema v2 核心表均无 dept 列，按表级只读管控，不注入部门过滤）
TABLE_DEPT_COLUMNS = {'contract_main_tb': 'dept', 'payment_tb': 'dept'}

ROLE_DEFS = {
    # 管理员：全表 + 全部门（不受行级过滤影响）
    'admin': {'desc': '系统管理员（全表全部门）',
              'allowed_tables': {'*'},
              'dept_scope': 'all'},
    # 财务/业务经办：业务台账 + 财务报表，但只看本部门数据
    'finance': {'desc': '财务经办（业务与报表，按部门收窄）',
                'allowed_tables': set(BUSINESS_TABLES),
                'dept_scope': 'dept'},
    # 审计：只读全部门台账，但不含财务月报原始指标（越权示例：查 fin_report_tb 被拒）
    'auditor': {'desc': '审计（全部门只读，不含财务月报）',
                'allowed_tables': BUSINESS_TABLES - {'fin_report_tb'},
                'dept_scope': 'all'},
}

_TABLE_REF_RE = re.compile(r'\b(?:from|join)\s+([a-zA-Z_][a-zA-Z0-9_]*)', re.I)
# 部门过滤条件必须插在这些子句之前（否则 SQL 语法非法）
_TAIL_CLAUSE_RE = re.compile(r'\b(order\s+by|group\s+by|having|limit)\b', re.I)


def referenced_tables(sql: str) -> list[str]:
    """抽取 SQL 里引用的表名（from/join 后的标识符，去重保序）"""
    out: list[str] = []
    for t in _TABLE_REF_RE.findall(sql or ''):
        if t not in out:
            out.append(t)
    return out


def can_access_table(table: str, role: str) -> bool:
    """角色是否可访问该表（未知角色/非业务表一律 False；'*' 表示全部已知业务表）"""
    role_def = ROLE_DEFS.get(role)
    if not role_def or not table:
        return False
    allowed = role_def['allowed_tables']
    if '*' in allowed:
        return table in BUSINESS_TABLES
    return table in allowed


def _insert_condition(sql: str, cond: str) -> str:
    """把过滤条件插到 SQL 的 ORDER BY / GROUP BY / HAVING / LIMIT 之前"""
    m = _TAIL_CLAUSE_RE.search(sql)
    head = sql[:m.start()].rstrip() if m else sql.rstrip()
    tail = ' ' + sql[m.start():].strip() if m else ''
    joiner = ' AND ' if re.search(r'\bwhere\b', head, re.I) else ' WHERE '
    return f'{head}{joiner}({cond}){tail}'


def apply_row_scope(sql: str, role: str, dept: str | None = None) -> str:
    """按角色/部门给 SQL 追加行级过滤，返回改写后的 SQL

    规则：
      1) 未知角色 / 引用了角色无权访问的表 → 抛 PermissionError（越权拒绝，由调用方转成失败结果）
      2) 角色 dept_scope != 'dept'（admin/auditor）或未传部门 → 原样返回
      3) 只对带 dept 字段的表注入；表里没有 dept 字段 → 无法按部门收窄，原样返回
      4) SQL 里已显式写了 dept 条件 → 不重复注入（避免条件冲突）
    """
    sql = sql or ''
    tables = referenced_tables(sql)
    role_def = ROLE_DEFS.get(role)
    if role_def is None:
        raise PermissionError(f'未知角色: {role!r}（可选: {"/".join(ROLE_DEFS)}）')
    denied = [t for t in tables if not can_access_table(t, role)]
    if denied:
        raise PermissionError(f'角色 {role} 无权访问: {", ".join(denied)}')
    if role_def['dept_scope'] != 'dept' or not dept:
        return sql
    if 'dept' in sql.lower():          # 已有部门条件，交给原 SQL 与后续规则
        return sql
    scoped = [t for t in tables if t in TABLE_DEPT_COLUMNS]
    if not scoped:
        return sql
    safe_dept = str(dept).replace("'", "''")       # 单引号转义，防注入
    cond = ' OR '.join(f'{t}.{TABLE_DEPT_COLUMNS[t]} = \'{safe_dept}\'' for t in scoped)
    return _insert_condition(sql, cond)

