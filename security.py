# -*- coding: utf-8 -*-
# 安全层轻量实现（P2）：
#   1) PII 脱敏：日志/审计里把手机号、身份证号、银行卡号打码（不落明文）
#   2) 输出安全过滤：统一把违规/敏感类别词替换为 ***（演示用最小词表；生产接内容安全服务）
#   3) RBAC：角色 → 可访问表 + 部门级行级过滤（不改数据库表结构，只在 SQL 上收窄）
import re

import sqlglot
from sqlglot import exp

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
    # schema v2 只读对账视图（按合同汇总，无明细敏感列；无 dept 字段不做行级过滤）
    'v_contract_balance',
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

# SQL 解析/生成方言：本项目经 pymysql 执行 MySQL，同时兼容 MySQL 反引号写法
_SQL_DIALECT = 'mysql'

# 只读查询里不允许出现的写操作/管理类节点（fail-closed）
_WRITE_NODE_TYPES = tuple(
    t for t in (
        getattr(exp, name, None) for name in (
            'Insert', 'Update', 'Delete', 'Drop', 'Create', 'Alter', 'Merge',
            'Command', 'TruncateTable', 'Grant', 'Revoke', 'LoadData', 'Copy', 'Into',
        )
    ) if isinstance(t, type)
)


def _parse_single_query(sql: str):
    """解析为单条只读查询 AST；解析失败/多语句/非只读一律 PermissionError（fail-closed）"""
    if not sql or not sql.strip():
        raise PermissionError('SQL 为空，拒绝执行')
    try:
        statements = [s for s in sqlglot.parse(sql, read=_SQL_DIALECT) if s is not None]
    except Exception as e:
        raise PermissionError(f'SQL 解析失败，拒绝执行: {e}') from e
    if len(statements) != 1:
        raise PermissionError('仅允许单条只读查询语句（拒绝多语句/空语句）')
    ast = statements[0]
    if not isinstance(ast, exp.Query):
        raise PermissionError(f'仅允许只读查询，拒绝执行: {type(ast).__name__}')
    for node in ast.walk():
        if isinstance(node, _WRITE_NODE_TYPES):
            raise PermissionError(f'仅允许只读查询，拒绝执行: {type(node).__name__}')
    return ast


def _is_cte_reference(table: exp.Table) -> bool:
    """FROM/JOIN 中的表引用是否为当前作用域可见的 CTE 名（CTE 不是真实表）"""
    name = (table.name or '').lower()
    if not name or table.db or table.catalog:
        return False
    visible: set[str] = set()
    own_cte_names: set[str] = set()
    node = table.parent
    while node is not None:
        if isinstance(node, exp.CTE):
            # CTE 自身定义体里同名标识默认按真实表处理（非 RECURSIVE 语义），避免自引用绕过
            own_cte_names.add((node.alias_or_name or '').lower())
        with_ = node.args.get('with_')
        if isinstance(with_, exp.With):
            for cte in with_.expressions:
                visible.add((cte.alias_or_name or '').lower())
        node = node.parent
    return name in (visible - own_cte_names)


def _real_tables(ast) -> list[exp.Table]:
    """SQL 中真正引用的表节点（跳过 CTE 名称与字符串/注释里的伪表名）"""
    return [t for t in ast.find_all(exp.Table) if not _is_cte_reference(t)]


def referenced_tables(sql: str) -> list[str]:
    """抽取 SQL 里引用的真实表名（AST 解析，跳过 CTE 名称，去重保序）"""
    ast = _parse_single_query(sql or '')
    out: list[str] = []
    for tbl in _real_tables(ast):
        name = tbl.name
        if name and name not in out:
            out.append(name)
    return out


def can_access_table(table: str, role: str) -> bool:
    """角色是否可访问该表（未知角色/非业务表一律 False；'*' 表示全部已知业务表）"""
    role_def = ROLE_DEFS.get(role)
    if not role_def or not table:
        return False
    t = str(table).strip().lower()
    allowed = role_def['allowed_tables']
    if '*' in allowed:
        return t in BUSINESS_TABLES
    return t in {a.lower() for a in allowed}


def _check_table_access(ast, role: str) -> None:
    """表级校验：系统库/跨库表、未知角色、无权表一律拒绝"""
    denied: list[str] = []
    for tbl in _real_tables(ast):
        raw = tbl.name or ''
        if tbl.db or tbl.catalog:
            qual = '.'.join(x for x in (tbl.catalog, tbl.db, raw) if x)
            raise PermissionError(f'角色 {role} 无权访问系统库/跨库表: {qual}')
        if not raw or not can_access_table(raw, role):
            if raw not in denied:
                denied.append(raw)
    if denied:
        raise PermissionError(f'角色 {role} 无权访问: {", ".join(denied)}')


def assert_table_access(sql: str, role: str):
    """表级权限校验（单条只读 AST）：未知角色/越权表/跨库表抛 PermissionError，返回解析后的 AST"""
    ast = _parse_single_query(sql)
    _check_table_access(ast, role)
    return ast


def _table_qualifier(table: exp.Table) -> str:
    """表引用在 SQL 里的限定名（有别名用别名，否则用表名）"""
    alias = table.args.get('alias')
    if alias is not None and getattr(alias, 'this', None) is not None:
        return str(alias.this.name or '').lower()
    return str(table.name or '').lower()


def _dept_condition(table: exp.Table, dept_value: str, dept_col: str) -> exp.Expression:
    """构造带别名/表名限定的部门等值条件：p.dept = '当前部门'"""
    alias = table.args.get('alias')
    if alias is not None and getattr(alias, 'this', None) is not None:
        qualifier = alias.this.copy()
    elif isinstance(table.this, exp.Identifier):
        qualifier = table.this.copy()
    else:
        qualifier = exp.to_identifier(table.name or '')
    col = exp.Column(this=exp.to_identifier(dept_col), table=qualifier)
    return exp.Paren(this=exp.EQ(this=col, expression=exp.Literal.string(str(dept_value))))


def _has_same_dept_condition(where_node, qualifier: str, dept_col: str, dept_value: str) -> bool:
    """该作用域的 WHERE 是否已存在同一个「限定列 = 当前部门」条件（保证 apply_row_scope 幂等）"""
    if where_node is None:
        return False
    for eq in where_node.find_all(exp.EQ):
        col, lit = eq.this, eq.expression
        if not isinstance(col, exp.Column) or not isinstance(lit, exp.Literal):
            continue
        if str(col.name or '').lower() != dept_col.lower():
            continue
        if str(col.table or '').lower() not in ('', qualifier):
            continue
        if str(lit.this) == str(dept_value):
            return True
    return False


def _apply_dept_scope(ast, dept_value: str) -> bool:
    """对所有直接引用 dept 字段表的 SELECT 作用域强制追加部门条件（AND 连接）"""
    changed = False
    for sel in list(ast.find_all(exp.Select)):
        sources: list[exp.Expression] = []
        from_ = sel.args.get('from_')
        if isinstance(from_, exp.From) and from_.this is not None:
            sources.append(from_.this)
            sources.extend(from_.args.get('expressions') or [])
        for join in sel.args.get('joins') or []:
            if isinstance(join, exp.Join) and join.this is not None:
                sources.append(join.this)
        conds: list[exp.Expression] = []
        where_existing = sel.args.get('where')
        for src in sources:
            if not isinstance(src, exp.Table) or _is_cte_reference(src):
                continue
            if src.db or src.catalog:
                continue
            dept_col = TABLE_DEPT_COLUMNS.get((src.name or '').lower())
            if not dept_col:
                continue
            # 幂等：同一作用域已注入过同部门条件就不再重复追加（避免二次调用叠加重复条件）
            if where_existing is not None and _has_same_dept_condition(
                    where_existing.this, _table_qualifier(src), dept_col, dept_value):
                continue
            conds.append(_dept_condition(src, dept_value, dept_col))
        if not conds:
            continue
        where = sel.args.get('where')
        if where is None:
            node = conds[0]
            for c in conds[1:]:
                node = exp.and_(node, c, copy=False)
            sel.set('where', exp.Where(this=node))
        else:
            node = where.this
            for c in conds:
                node = exp.and_(node, c, copy=False)
            where.set('this', node)
        changed = True
    return changed


def apply_row_scope(sql: str, role: str, dept: str | None = None) -> str:
    """按角色/部门给 SQL 追加行级过滤，返回改写后的 SQL

    规则：
      1) 未知角色 / 解析失败 / 多语句 / 非只读 / 引用了系统库或角色无权访问的表
         → 抛 PermissionError（越权拒绝，由调用方转成失败结果）
      2) 角色 dept_scope != 'dept'（admin/auditor）或未传部门 → 原样返回
      3) 只对带 dept 字段的表注入；表里没有 dept 字段 → 无法按部门收窄，原样返回
      4) 无论原 SQL 是否出现 dept 字符串/别名/已有 dept 条件，都对 DEPT 表强制追加
         「限定列 = 当前部门」，多表/JOIN 用 AND 连接，嵌套子查询/派生表逐作用域覆盖
    """
    sql = sql or ''
    role_def = ROLE_DEFS.get(role)
    if role_def is None:
        raise PermissionError(f'未知角色: {role!r}（可选: {"/".join(ROLE_DEFS)}）')
    if not sql.strip():
        return sql
    ast = _parse_single_query(sql)
    _check_table_access(ast, role)
    if role_def['dept_scope'] != 'dept' or not dept:
        return sql
    if not _apply_dept_scope(ast, str(dept)):
        return sql
    return ast.sql(dialect=_SQL_DIALECT)

