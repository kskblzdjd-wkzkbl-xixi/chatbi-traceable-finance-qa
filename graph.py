import math
import os
import re
import time
import threading
from collections import OrderedDict
from contextlib import contextmanager
import pymysql
import sqlglot
from sqlglot import exp
from typing import TypedDict, Annotated, Literal
from operator import add

from langchain_ollama import ChatOllama
from langchain_core.prompts import ChatPromptTemplate, FewShotChatMessagePromptTemplate
from langchain_core.output_parsers import StrOutputParser
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import MemorySaver

from settings import DB, OLLAMA_URL as OLLAMA, LLM_MODEL as MODEL, STATE_DB, RAG_TOP_K  # 配置统一来自 settings（.env 可覆盖）
import settings  # LLM 适配层：按 settings.LLM_PROVIDER 切换 Ollama / OpenAI 兼容接口
import schema_index   # schema 检索：生成 SQL 前把候选表缩到 top-k，降低选错表概率
import security       # RBAC：执行前按 role/dept 做表级/行级收窄（不依赖 graph，无循环导入）
SQL_BLOCK_KEYWORDS = ('insert','update','delete','drop','alter','truncate',
                      'create','grant','revoke','set','call')
SAFE_TABLES = {'contract_tb','payment_tb','fin_report_tb',
               'contract_main_tb','contract_change_tb','contract_party_tb',
               'contract_acceptance_tb','contract_pay_stage_tb','contract_receive_stage_tb',
               # 公开数据 ADS 5 张只读问答小表（USAspending / SEC EDGAR）
               'pub_contract_agency_year_tb', 'pub_contract_naics_year_tb',
               'pub_contract_state_year_tb', 'pub_fsds_tag_year_tb',
               'pub_assistance_agency_year_tb',
               # schema v2 增量核心表（只读查询）
               'party_tb', 'contract_txn_tb', 'contract_payment_plan_tb',
               'contract_payment_tb', 'contract_receipt_tb', 'payment_allocation_tb',
               # schema v2 只读对账视图（按合同汇总，无明细敏感列）
               'v_contract_balance'}
SAFE_COLUMNS = {
    'contract_no','contract_name','contract_amount','net_amount',
    'contract_type', 'tax_rate', 'tax_amount', 'remark', 'source_month',
    # payment_tb（物业付款台账，18 列）
    'company', 'project_code', 'project_name', 'contract_no', 'contract_name',
    'party_a', 'party_b', 'cat1', 'cat2', 'sign_date', 'dept', 'handler',
    'start_date', 'contract_amount', 'net_amount', 'tax_amount',
    'paid_amount', 'unpaid_amount',
    # fin_report_tb（财务月报指标，7 列）
    'report_type', 'item', 'row_no', 'month_amount', 'ytd_amount',
    'prev_ytd_amount', 'report_month',
    # contract_main_tb（合同台账主表）
    'settlement_amount', 'payable_unpaid', 'received_amount', 'receivable_unpaid', 'change_count',
    # contract_change_tb（变更阶段子表）
    'change_no', 'change_date', 'changed', 'reason', 'change_amount', 'new_amount',
    # contract_party_tb（相对方子表）
    'party_name', 'party_role',
    # contract_acceptance_tb（验收阶段子表）
    'acceptance_unit', 'acceptor', 'acceptance_date',
    # contract_pay_stage_tb（付款阶段子表）
    'pay_date', 'pay_amount', 'pay_doc_no',
    # contract_receive_stage_tb（收款阶段子表）
    'receive_date', 'receive_amount', 'receive_doc_no',
    # ---- 公开数据 ADS 5 张表（列与 ads_manifest.json 一致）----
    'awarding_agency_code', 'awarding_agency_name', 'fiscal_year',
    'transaction_count', 'award_count', 'recipient_count',
    'obligation_sum', 'obligation_avg', 'obligation_max',
    'naics_code', 'naics_description',
    'recipient_state_code',
    'tag', 'uom', 'company_count', 'fact_count', 'value_sum', 'value_avg',
    # ---- schema v2 增量核心表 ----
    'id', 'party_id', 'party_name_norm', 'party_type', 'tax_no', 'bank_account', 'uei', 'duns',
    'country_code', 'parent_party_id', 'status', 'human_verified', 'verified_by', 'verified_at',
    'txn_no', 'award_key', 'txn_type', 'txn_date', 'effective_date', 'amount', 'amount_type',
    'currency', 'exchange_rate', 'base_amount', 'period_type', 'fiscal_period',
    'correction_delete_ind', 'is_deleted', 'reversal_of_txn_no', 'version_no', 'valid_from', 'last_modified',
    'plan_no', 'installment_no', 'due_date', 'portion_pct', 'planned_amount', 'amended_from_plan_no',
    'payment_no', 'plan_id', 'payment_date', 'payment_method', 'payer_party_id', 'payee_party_id',
    'voucher_no', 'external_ref', 'reversal_of_payment_no',
    'invoice_no',   # payment_allocation_tb 有该列，补进白名单与 schema_index 保持一致（G6 P0-3）
    'receipt_no', 'receipt_date', 'receipt_method', 'reversal_of_receipt_no',
    'allocation_no', 'allocated_amount', 'allocation_date', 'difference_amount', 'reversal_of_allocation_no',
    'source_batch', 'source_dataset', 'source_file', 'source_row_no', 'source_row_hash',
    'rule_version', 'idempotency_key', 'created_by', 'created_at', 'updated_at',
    # ---- v_contract_balance 只读对账视图列 ----
    'txn_count', 'obligation_base_amount', 'reversal_base_amount', 'net_txn_base_amount',
    'payment_amount', 'payment_base_amount', 'receipt_amount', 'receipt_base_amount',
    'payment_allocated_amount', 'payment_allocated_base_amount', 'balance_base_amount',
}
SQL_KEYWORDS = {
    'select','from','where','group','by','order','limit','having','as', 'and', 'or', 'not', 'in', 'between', 'like', 'is', 'null',
    'distinct', 'on', 'join', 'left', 'right', 'inner', 'full', 'outer',
    'asc', 'desc',
    'row_number', 'over', 'partition', 'rank', 'dense_rank',   # 窗口函数：取每组最新一条
    'sum', 'count', 'avg', 'min', 'max', 'if', 'nullif', 'coalesce', 'round',
    'case', 'when', 'then', 'else', 'end', 'abs',
    'existing', 'matches',
}
_BLOCK_KEYWORD_SET = frozenset(SQL_BLOCK_KEYWORDS)


def _iter_sql_word_tokens(sql: str):
    """单遍词法扫描：只产出字符串字面量/反引号标识符/注释之外的单词 token（小写）。

    用于替代关键字正则：字面量里的 'call'、反引号里的 `delete`、注释里的 set 都不算关键字。
    """
    i, n = 0, len(sql or '')
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ''
        if ch in ("'", '"'):
            quote = ch
            i += 1
            while i < n:
                if sql[i] == '\\':
                    i += 2
                    continue
                if sql[i] == quote:
                    if i + 1 < n and sql[i + 1] == quote:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if ch == '`':
            i += 1
            while i < n:
                if sql[i] == '`':
                    if i + 1 < n and sql[i + 1] == '`':
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if ch == '-' and nxt == '-':
            while i < n and sql[i] not in '\r\n':
                i += 1
            continue
        if ch == '#':
            while i < n and sql[i] not in '\r\n':
                i += 1
            continue
        if ch == '/' and nxt == '*':
            i += 2
            while i + 1 < n and not (sql[i] == '*' and sql[i + 1] == '/'):
                i += 1
            i = min(n, i + 2)
            continue
        if ch.isalpha() or ch == '_':
            j = i + 1
            while j < n and (sql[j].isalnum() or sql[j] in '_$'):
                j += 1
            yield sql[i:j].lower()
            i = j
            continue
        i += 1


def find_block_keyword(sql: str) -> str:
    # 词法 token 级判断：跳过字符串字面量/反引号标识符/注释，只拦独立写操作关键字
    for token in _iter_sql_word_tokens(sql):
        if token in _BLOCK_KEYWORD_SET:
            return token
    return ''


_SYSTEM_SCHEMAS = ('mysql', 'information_schema', 'performance_schema', 'sys')
_BLOCKED_SQL_FUNCS = {
    'sleep', 'benchmark', 'load_file', 'get_lock', 'release_lock', 'is_free_lock', 'is_used_lock',
    'master_pos_wait', 'wait_for_executed_gtid_set',
    'user', 'current_user', 'session_user', 'system_user',
    'database', 'schema', 'current_schema', 'version', 'current_version', 'connection_id',
    'uuid', 'uuid_short', 'password', 'random_bytes',
    'aes_encrypt', 'aes_decrypt', 'des_decrypt', 'encrypt', 'decrypt', 'md5', 'sha1', 'sha2', 'sha',
    'extractvalue', 'updatexml',   # 报错注入常用函数
}


def _scan_sql(sql: str):
    """单遍词法扫描：返回 (剥离字符串字面量后的 SQL, 是否出现注释)。

    一次扫描同时识别单引号/双引号字符串（含 \\ 转义与 '' 双写）、反引号标识符、
    -- / # / /* */ 注释，避免多趟独立正则互相错位（混合引号把注释藏进「字面量」里）。
    """
    out: list[str] = []
    i, n = 0, len(sql)
    has_comment = False
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ''
        if ch in ("'", '"'):
            quote = ch
            i += 1
            while i < n:
                if sql[i] == '\\':
                    i += 2
                    continue
                if sql[i] == quote:
                    if i + 1 < n and sql[i + 1] == quote:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            out.append(quote + quote)
            continue
        if ch == '`':
            # 反引号是标识符：去掉定界符后原样保留（内部不按注释/引号解释）
            i += 1
            buf = []
            while i < n:
                if sql[i] == '`':
                    if i + 1 < n and sql[i + 1] == '`':
                        buf.append('`')
                        i += 2
                        continue
                    i += 1
                    break
                buf.append(sql[i])
                i += 1
            out.append(''.join(buf))
            continue
        if ch == '-' and nxt == '-':
            has_comment = True
            while i < n and sql[i] not in '\r\n':
                i += 1
            out.append(' ')
            continue
        if ch == '#':
            has_comment = True
            while i < n and sql[i] not in '\r\n':
                i += 1
            out.append(' ')
            continue
        if ch == '/' and nxt == '*':
            has_comment = True
            i += 2
            while i + 1 < n and not (sql[i] == '*' and sql[i + 1] == '/'):
                i += 1
            i = min(n, i + 2)
            out.append(' ')
            continue
        out.append(ch)
        i += 1
    return ''.join(out), has_comment


def _alias_has_as(sql: str, ident) -> bool:
    """校验别名前确有 AS 关键字（沿用提示词规则：只允许显式 AS 起别名）。"""
    meta = getattr(ident, 'meta', None) or {}
    start = meta.get('start')
    if start is None:
        return True
    return bool(re.search(r'(?is)\bas\s*$', sql[:start]))


def _cte_scope(node) -> dict:
    """节点位置可见的 CTE 映射 {CTE 名: CTE 节点}（按词法作用域，沿父链逐层收集 WITH）。

    - 只收集祖先链上的 WITH 子句：子查询内部声明的 CTE 不会污染外层；
    - 排除节点自身所在 CTE 的名字（非 RECURSIVE 语义下自引用按真实表处理，防止同名 CTE 豁免真实表）。
    """
    mapping: dict = {}
    own: set[str] = set()
    cur = node
    while cur is not None:
        if isinstance(cur, exp.CTE):
            own.add(str(cur.alias_or_name or '').strip().lower())
        with_ = cur.args.get('with_')
        if isinstance(with_, exp.With):
            for cte in with_.expressions:
                name = str(cte.alias_or_name or '').strip().lower()
                if name and name not in mapping:
                    mapping[name] = cte
        cur = cur.parent
    for name in own:
        mapping.pop(name, None)
    return mapping


def _select_sources(sel):
    """一个 SELECT 的 FROM / JOIN 数据源节点列表"""
    sources = []
    from_ = sel.args.get('from_')
    if isinstance(from_, exp.From):
        if from_.this is not None:
            sources.append(from_.this)
        sources.extend(from_.args.get('expressions') or [])
    for join in sel.args.get('joins') or []:
        if isinstance(join, exp.Join) and join.this is not None:
            sources.append(join.this)
    return sources


def _source_columns(src, cte_map: dict):
    """派生表 / CTE 数据源的输出列集合；真实物理表返回 None（走 SAFE_COLUMNS 校验）"""
    inner = None
    cols: set[str] = set()
    if isinstance(src, exp.Subquery):
        inner = src.this
        ta = src.args.get('alias')
        if ta is not None:
            cols |= {str(c.name).strip().lower() for c in (ta.args.get('columns') or [])
                     if getattr(c, 'name', '')}
    elif isinstance(src, exp.Table):
        name = str(src.name or '').strip().lower()
        if not src.db and not src.catalog and name in cte_map:
            cte = cte_map[name]
            inner = cte.this
            cta = cte.args.get('alias')
            if cta is not None:
                cols |= {str(c.name).strip().lower() for c in (cta.args.get('columns') or [])
                         if getattr(c, 'name', '')}
    if inner is None:
        return None
    if isinstance(inner, exp.Select):
        try:
            cols |= {str(c).strip().lower() for c in inner.named_selects if c}
        except Exception:
            pass
    return cols


def _projection_aliases(sel) -> set[str]:
    """该 SELECT 投影里用 AS 起的列别名（ORDER BY / GROUP BY 可引用）"""
    out = set()
    for expr in sel.expressions or []:
        if isinstance(expr, exp.Alias):
            name = str(expr.alias or '').strip().lower()
            if name:
                out.add(name)
    return out


def _in_alias_ref_position(col, sel) -> bool:
    """该列是否位于允许引用投影别名的位置（ORDER BY / GROUP BY / HAVING）；WHERE 里引用别名不合法"""
    cur = col.parent
    while cur is not None and cur is not sel:
        if isinstance(cur, (exp.Order, exp.Group, exp.Having)):
            return True
        cur = cur.parent
    return False


def _star_exposes_unlisted(table_name: str) -> list[str]:
    """该表用 SELECT * 会带出的、不在 SAFE_COLUMNS 里的列（空列表 = 安全，允许 SELECT *）"""
    doc = getattr(schema_index, 'TABLE_DOCS', {}).get((table_name or '').lower()) or {}
    cols = [str(c).strip().lower() for c in (doc.get('columns') or [])]
    return sorted(c for c in cols if c and c not in SAFE_COLUMNS)


def check_sql_whitelist(sql: str) -> str:
    """基于 sqlglot AST 的只读 SQL 白名单护栏（MySQL 方言）

    四道关：① 单遍词法扫描（字面量剥离 + 注释检测）② 整棵 AST 递归检查（集合运算/锁/INTO/参数/危险函数）
    ③ 表名按词法作用域区分 CTE 与真实表 ④ 列名按作用域校验（别名/派生表列不污染物理列白名单）。
    """
    if not sql or not str(sql).strip():
        return '空 SQL'
    sql = str(sql)
    stripped, has_comment = _scan_sql(sql)
    if has_comment:
        return '禁止 SQL 中包含注释'
    # 系统库/未授权 schema 一律拒绝（如 mysql.user / information_schema.tables）
    if re.search(r'\b(mysql|information_schema|performance_schema|sys)\s*\.', stripped.lower()):
        return '禁止访问系统库或未授权 schema'
    try:
        parsed = sqlglot.parse(sql, read='mysql')
    except Exception:
        return 'SQL 解析失败'
    if len(parsed) != 1 or any(s is None for s in parsed):
        return '仅允许单条 SELECT 语句（禁止多语句）'
    stmt = parsed[0]
    if isinstance(stmt, exp.SetOperation):
        return '禁止 UNION 查询注入'
    if not isinstance(stmt, exp.Select):
        return '仅允许 SELECT 只读查询'
    # 递归整棵 AST：嵌套子查询/CTE 里的 UNION、锁子句、SELECT INTO、不可解析命令一律拒绝
    for node in stmt.walk():
        if isinstance(node, exp.SetOperation):
            return '禁止 UNION 查询注入'
        if isinstance(node, exp.Command):
            return '仅允许 SELECT 只读查询'
        if isinstance(node, exp.Select):
            if node.args.get('locks'):
                return '禁止加锁查询（FOR UPDATE / LOCK IN SHARE MODE）'
            if node.args.get('into'):
                return '禁止 SELECT INTO'
        if isinstance(node, (exp.SessionParameter, exp.Parameter)):
            return '禁止使用会话变量或参数'
    for fn in stmt.find_all(exp.Func):
        if isinstance(fn, exp.Anonymous):
            fname = str(fn.name or '')
        else:
            try:
                fname = str(fn.sql_name() or '')
            except Exception:
                fname = ''
        if fname.lower() in _BLOCKED_SQL_FUNCS:
            return f'禁止使用危险函数: {fname.lower()}'

    # 别名必须显式 AS（表/子查询别名、列别名）
    for ta in stmt.find_all(exp.TableAlias):
        alias_name = str(ta.name or '').strip().lower()
        if isinstance(ta.parent, exp.CTE) or not alias_name:
            continue
        if not _alias_has_as(sql, ta.this):
            return f'表/子查询别名必须使用 AS 关键字: {alias_name}'
    for al in stmt.find_all(exp.Alias):
        alias_name = str(al.alias or '').strip().lower()
        if not alias_name:
            continue
        alias_ident = al.args.get('alias')
        if alias_ident is not None and not _alias_has_as(sql, alias_ident):
            return f'列别名必须使用 AS 关键字: {alias_name}'

    # 表名：按词法作用域判断是否为 CTE 引用；非 CTE 必须命中 SAFE_TABLES
    for tbl in stmt.find_all(exp.Table):
        name = str(tbl.name or '').strip().lower()
        db = str(tbl.db or '').strip().lower()
        catalog = str(tbl.catalog or '').strip().lower()
        if db or catalog:
            schema_name = db or catalog
            if schema_name in _SYSTEM_SCHEMAS or db in _SYSTEM_SCHEMAS or catalog in _SYSTEM_SCHEMAS:
                return '禁止访问系统库或未授权 schema'
            return f'禁止跨库引用: {schema_name}.{name}'
        if not name:
            return 'SQL 中存在无法识别的表引用'
        if name in _cte_scope(tbl):
            continue
        if name not in SAFE_TABLES:
            return f'表名未在白名单内: {name}'

    # SELECT * / t.*：星号会带出整表所有列，目标表若有白名单之外的列一律拒绝（不再无条件放行）
    for star in stmt.find_all(exp.Star):
        parent = star.parent
        qualifier = str(parent.table or '').strip().lower() if isinstance(parent, exp.Column) else ''
        sel = star.find_ancestor(exp.Select)
        if sel is None:
            continue
        cte_map = _cte_scope(star)
        sources = _select_sources(sel)
        if qualifier:
            sources = [s for s in sources
                       if str(s.alias_or_name or '').strip().lower() == qualifier]
            if not sources:
                return f'未知表名或别名: {qualifier}'
        for tgt in sources:
            if not isinstance(tgt, exp.Table):
                continue          # 派生表/CTE 的列来自已校验的内层查询
            tname = str(tgt.name or '').strip().lower()
            if tname in cte_map:
                continue
            bad_cols = _star_exposes_unlisted(tname)
            if bad_cols:
                return (f'禁止 SELECT * 暴露未授权列: {tname}({", ".join(bad_cols)})，'
                        '请显式列出列名')

    # 列名：按所在 SELECT 作用域解析（派生表/CTE 的列、当前投影别名可引用；物理列只认 SAFE_COLUMNS）
    unknown = set()
    for col in stmt.find_all(exp.Column):
        cname = str(col.name or '').strip().lower()
        qualifier = str(col.table or '').strip().lower()
        db = str(col.args.get('db') or '').strip().lower()
        if db:
            return f'禁止跨库列引用: {db}.{qualifier}.{cname}'
        cte_map = _cte_scope(col)
        # 所在 SELECT 及外层 SELECT 链（支持相关子查询引用外层别名）
        sel_chain = []
        s = col.find_ancestor(exp.Select)
        while s is not None:
            sel_chain.append(s)
            s = s.find_ancestor(exp.Select)
        src_map: dict = {}
        for owner in sel_chain:
            for src in _select_sources(owner):
                if isinstance(src, exp.Table):
                    qn = str(src.alias_or_name or '').strip().lower()
                    if qn:
                        src_map.setdefault(qn, src)
                elif isinstance(src, exp.Subquery):
                    ta = src.args.get('alias')
                    if ta is not None and ta.name:
                        src_map.setdefault(str(ta.name).strip().lower(), src)
        own_sel = sel_chain[0] if sel_chain else None
        if isinstance(col.this, exp.Star) or cname == '*':
            continue          # 星号暴露面由下面的 exp.Star 统一检查
        if not cname:
            continue
        if qualifier:
            if qualifier not in src_map:
                return f'未知表名或别名: {qualifier}'
            dcols = _source_columns(src_map[qualifier], cte_map)
            if dcols is not None:
                if cname not in dcols and cname not in SAFE_COLUMNS and cname not in SQL_KEYWORDS:
                    unknown.add(cname)
                continue
            if cname not in SAFE_COLUMNS and cname not in SQL_KEYWORDS:
                unknown.add(cname)
            continue
        # 无限定列：物理列白名单 / 当前 SELECT 投影别名 / 当前 FROM 数据源（派生表、CTE）输出列
        if cname in SAFE_COLUMNS or cname in SQL_KEYWORDS:
            continue
        if (own_sel is not None and _in_alias_ref_position(col, own_sel)
                and cname in _projection_aliases(own_sel)):
            continue
        if own_sel is not None and any(
                cname in (_source_columns(src, cte_map) or set())
                for src in _select_sources(own_sel)):
            continue
        unknown.add(cname)
    if unknown:
        return '列名/标识符未在白名单内: ' + ', '.join(sorted(unknown))[:150]
    return 'ok'


# ---- MySQL 线程本地连接复用（只读查询；参考 state_store._mysql_tls 思路） ----
_mysql_tls = threading.local()


def _new_db_conn():
    return pymysql.connect(**DB)


def _drop_db_conn(raw=None):
    """丢弃并安全关闭线程本地连接（异常/失联时调用，确保下条查询可重连）。"""
    cached = getattr(_mysql_tls, 'conn', None)
    if raw is None:
        raw = cached
    if cached is raw:
        _mysql_tls.conn = None
        _mysql_tls.connect_fn = None
    if raw is None:
        return
    try:
        raw.close()
    except Exception:
        pass


def _get_db_conn():
    """每个线程复用一条连接；取用前 ping 保活，失联或连接工厂被替换时重建。"""
    connect_fn = pymysql.connect
    raw = getattr(_mysql_tls, 'conn', None)
    if raw is not None and getattr(_mysql_tls, 'connect_fn', None) is connect_fn:
        try:
            ping = getattr(raw, 'ping', None)
            if callable(ping):
                ping(reconnect=True)
            return raw
        except Exception:
            _drop_db_conn(raw)
    elif raw is not None:
        _drop_db_conn(raw)
    raw = connect_fn(**DB)
    _mysql_tls.conn = raw
    _mysql_tls.connect_fn = connect_fn
    return raw


@contextmanager
def _db_cursor():
    """借出只读游标：正常结束只关游标；异常则回滚、丢弃并关闭连接后再抛出。"""
    conn = _get_db_conn()
    cur = None
    try:
        cur = conn.cursor()
        yield conn, cur
    except Exception:
        if cur is not None:
            try:
                cur.close()
            except Exception:
                pass
            cur = None
        rollback = getattr(conn, 'rollback', None)
        if callable(rollback):
            try:
                rollback()
            except Exception:
                pass
        _drop_db_conn(conn)
        raise
    finally:
        if cur is not None:
            try:
                cur.close()
            except Exception:
                pass
class FinanceState(TypedDict):
    question: str
    intent: str
    answer: str
    sql: str
    validation: str
    retry_count: int
    source: str
    slots: dict
    history: Annotated[list,add]
    sources: list
    entity_missing: str
    metric_missing: str
    sql_rows: list          # SQL 执行结果行预览（JSON-safe，最多 20 行，供多 Agent 复核取证）
    sql_columns: list       # SQL 结果列名
    sql_row_count: int      # SQL 执行结果总行数
    role: str               # RBAC 角色（server 传入；执行前在 validate/run_sql 收窄，检查点只留隔离后结果）
    dept: str               # RBAC 部门（finance 角色按此做行级过滤）
    review_feedback: str    # 可选：多 Agent 复核反馈（默认空；仅 116 评测 R1 实验重跑传入，空值不改变原 prompt）


def _apply_state_rbac_scope(sql: str, state) -> str:
    """执行前 RBAC 收窄：RBAC 开启且带 role 时按 role/dept 改写 SQL；越权抛 PermissionError"""
    role = str((state or {}).get('role') or '').strip().lower()
    if not role or not getattr(settings, 'RBAC_ENABLED', False):
        return sql
    return security.apply_row_scope(sql, role, (state or {}).get('dept') or None)


def _build_llm():
    # LLM 适配层：provider=openai/vllm 走 OpenAI 兼容接口（延迟导入，默认 ollama 不依赖 langchain-openai）
    if settings.LLM_PROVIDER == 'openai':
        from langchain_openai import ChatOpenAI
        return ChatOpenAI(model=settings.OPENAI_MODEL,
                          base_url=settings.OPENAI_BASE_URL,
                          api_key=settings.OPENAI_API_KEY,
                          temperature=0.1,
                          timeout=180.0)
    if settings.LLM_PROVIDER == 'vllm':
        from langchain_openai import ChatOpenAI
        return ChatOpenAI(model=settings.LLM_MODEL,
                          base_url=settings.VLLM_BASE_URL,
                          api_key=settings.VLLM_API_KEY,
                          temperature=0.1,
                          timeout=180.0,
                          extra_body={'chat_template_kwargs': {'enable_thinking': False}})
    return ChatOllama(model=MODEL, base_url=OLLAMA, temperature=0.1, client_kwargs={'timeout': 180.0})


class Intent(TypedDict):
    intent: Literal['sql','rag','chat']


# ---- 懒加载：import graph 时不再创建 LLM 客户端 / Embedding / 加载向量库，首次实际用到才初始化 ----
# 仍支持模块属性访问（graph.llm / graph.rag_chain / graph.store 等）与测试 monkeypatch.setattr。
_LAZY_LOCK = threading.RLock()


def _get_llm():
    obj = globals().get('llm')
    if obj is None:
        with _LAZY_LOCK:
            obj = globals().get('llm')
            if obj is None:
                obj = _build_llm()
                globals()['llm'] = obj
    return obj


def _get_intent_llm():
    obj = globals().get('intent_llm')
    if obj is None:
        with _LAZY_LOCK:
            obj = globals().get('intent_llm')
            if obj is None:
                obj = _get_llm().with_structured_output(Intent)
                globals()['intent_llm'] = obj
    return obj
sql_examples = [
    {"q":"二季度服务类收款合同有多少个？",
     "a":"SELECT COUNT(*) FROM contract_tb WHERE source_month='2026Q2' AND contract_type='服务' "},
     {"q":"二季度服务类收款合同税额合计",
      "a":"SELECT SUM(tax_amount) FROM contract_tb WHERE source_month='2026Q2' AND contract_type='服务'"
      },
      {"q": "滨海应急指挥平台项目累计付了多少款？",
     "a": "SELECT SUM(paid_amount) FROM payment_tb WHERE project_name='滨海应急指挥平台'"},
    {"q": "8月营业总收入本年累计是多少？",
     "a": "SELECT ytd_amount FROM fin_report_tb WHERE item LIKE '%营业总收入%' AND report_month='202608'"},
    {"q": "上月资产负债表现金及现金等价物是多少？",
     "a": "SELECT month_amount FROM fin_report_tb WHERE item LIKE '%现金%' AND report_month='202608'"},
    {"q": "2026年8月资产总额是多少？",
     "a": "SELECT ytd_amount FROM fin_report_tb WHERE item LIKE '%资产总额%' AND report_month='202608'"},
    {"q": "2026年8月应交所得税是多少？",
     "a": "SELECT ytd_amount FROM fin_report_tb WHERE item LIKE '%应交所得税%' AND report_month='202608'"},
    {"q": "二季度一共签了多少份收款合同？",
     "a": "SELECT COUNT(*) FROM contract_tb WHERE source_month='2026Q2'"},
    {"q": "付款合同里合同金额最高的前三名是什么？",
     "a": "SELECT contract_name, contract_amount FROM payment_tb ORDER BY contract_amount DESC LIMIT 3"},
    {"q": "印花税率0.1%的收款合同有哪些？",
     "a": "SELECT contract_name, tax_rate FROM contract_tb WHERE tax_rate=0.0010"},
    # ---- 合同台账主子表（多表 JOIN）示例 ----
    {"q": "滨海应急指挥平台项目的合同一共变更了几次？",
     "a": "SELECT SUM(contract_main_tb.change_count) FROM contract_main_tb WHERE contract_main_tb.project_name='滨海应急指挥平台'"},
    {"q": "HT-2026-001 合同在付款阶段一共付了多少钱？",
     "a": "SELECT SUM(contract_pay_stage_tb.pay_amount) FROM contract_pay_stage_tb WHERE contract_pay_stage_tb.contract_no='HT-2026-001'"},
    {"q": "滨海应急指挥平台项目已验收的合同有几份？",
     "a": "SELECT COUNT(DISTINCT contract_acceptance_tb.contract_no) FROM contract_acceptance_tb JOIN contract_main_tb ON contract_acceptance_tb.contract_no = contract_main_tb.contract_no WHERE contract_main_tb.project_name='滨海应急指挥平台'"},
    {"q": "临港智慧停车项目变更后合同金额最高是多少？",
     "a": "SELECT MAX(contract_change_tb.new_amount) FROM contract_change_tb JOIN contract_main_tb ON contract_change_tb.contract_no = contract_main_tb.contract_no WHERE contract_main_tb.project_name='临港智慧停车项目'"},
    {"q": "临港智慧停车项目目前付了多少钱？",
     "a": "SELECT SUM(paid_amount) FROM payment_tb WHERE project_name='临港智慧停车项目'"},
    # ---- 合同变更场景补充示例（只追加，不改已有示例）----
    {"q": "HT-2026-001 合同变更后金额是多少？",
     "a": "SELECT MAX(contract_change_tb.new_amount) FROM contract_change_tb WHERE contract_change_tb.contract_no='HT-2026-001'"},
    {"q": "滨海应急指挥平台项目合同变更金额合计多少？",
     "a": "SELECT SUM(contract_change_tb.change_amount) FROM contract_change_tb JOIN contract_main_tb ON contract_change_tb.contract_no = contract_main_tb.contract_no WHERE contract_main_tb.project_name='滨海应急指挥平台'"},
    # ---- 台账口径：已付金额取合同台账主表 / 变更后金额取每份合同最新一条 ----
    {"q": "智慧园区综合管理平台项目已付金额合计是多少？",
     "a": "SELECT SUM(contract_main_tb.paid_amount) FROM contract_main_tb WHERE contract_main_tb.project_name='智慧园区综合管理平台'"},
    {"q": "天晟大楼租赁项目变更后合同金额合计是多少？",
     "a": "SELECT SUM(t.new_amount) FROM (SELECT contract_change_tb.new_amount, contract_change_tb.contract_no, ROW_NUMBER() OVER (PARTITION BY contract_change_tb.contract_no ORDER BY contract_change_tb.change_date DESC, contract_change_tb.change_no DESC) AS rn FROM contract_change_tb WHERE contract_change_tb.contract_no IN (SELECT contract_main_tb.contract_no FROM contract_main_tb WHERE contract_main_tb.project_name='天晟大楼租赁')) AS t WHERE t.rn=1"},
]
example_prompt = ChatPromptTemplate.from_messages([
    ('human', '问：{q}'),
    ('ai',   '答：{a}'),
])
few_shot = FewShotChatMessagePromptTemplate(
    examples=sql_examples,          # 示例是数据：加示例不改模板
    example_prompt=example_prompt,
)
NL2SQL_SYS = """你只输出一条可直接执行的 MySQL SELECT 语句,禁止输出任何解释、注释、markdown 代码块或额外文字。
表名必须一字不差使用：
contract_tb(收款合同台账): 列[contract_no, contract_name, contract_amount, net_amount, contract_type, tax_rate, tax_amount, remark, source_month]
  - 该表所有记录同属一家公司(天晟)，问题里出现"天晟/天晟有线/有线"时【不要】做任何公司过滤
  - contract_type 取值: 服务/施工/租赁/购销/承揽/融资/借款
  - 季度过滤: source_month='2026Q2'
  - tax_rate 为印花税率小数(如0.1%=0.0010, 0.03%=0.0003)：问税率就用 tax_rate=0.0010 这种小数形式
  - 表内【没有】contract_type='收款'：问"一共多少份收款合同"指全表，用 SELECT COUNT(*) FROM contract_tb，不要加 type 过滤
payment_tb(付款合同台账): 列[company, project_name, contract_no, contract_name, party_a, party_b, cat1, cat2, sign_date, dept, contract_amount, net_amount, tax_amount, paid_amount, unpaid_amount]
  - 该表全表就是"物业板块"的付款合同，问题里出现"物业板块"时【不要】做任何板块过滤
  - 项目过滤: project_name, 需按公司: company
  - 【覆盖范围】project_name 只有 4 个值: 滨海智慧园区视频监控项目 / 临港智慧停车项目 / 滨海应急指挥平台 / 社区宽带接入项目；dept 只有: 工程管理部 / 技术研发部 / 采购部 / 运营部
fin_report_tb(财务报表指标): 列[item, row_no, month_amount, ytd_amount, prev_ytd_amount, report_month]
  - 月份过滤: report_month='202608'; 本月数=month_amount, 本年累计=ytd_amount, 上年同期=prev_ytd_amount
  - 存量/期间指标(资产总额/负债/所得税/税费等)数值多在 ytd_amount,month_amount 常为空：取这类指标优先用 ytd_amount
contract_main_tb(合同台账主表): 列[contract_no, contract_name, project_name, company, contract_type, contract_amount, sign_date, settlement_amount, paid_amount, payable_unpaid, received_amount, receivable_unpaid, handler, dept, change_count]
  - 项目过滤: project_name; 合同编号过滤: contract_no; 合同变更次数合计: change_count
  - 【覆盖范围】project_name 只有 5 个值: 滨海应急指挥平台 / 临港智慧停车项目 / 国资大厦弱电改造项目 / 智慧园区综合管理平台 / 天晟大楼租赁；dept 只有: 工程部 / 采购部 / 设计部 / 信息部 / 资产部
  - paid_amount = 该合同台账的已付金额、dept = 经办部门；问"某项目/某部门(经办合同)的已付金额"以此表为主要口径
contract_change_tb(合同台账-变更阶段子表): 列[contract_no, change_no, change_date, changed, reason, change_amount, new_amount]
  - 变更后合同金额看 new_amount; 变更次数 = COUNT(*) 或主表 change_count
  - change_amount = 单次变更增减额; new_amount = 该次变更【后】的合同金额(累计口径，不是增量)
  - 问"变更后合同金额合计/变更后金额合计"必须取每份合同【最新一条】变更的 new_amount 再加总，禁止把同一合同多笔变更的 new_amount 直接 SUM
contract_party_tb(合同台账-相对方子表): 列[contract_no, party_name, party_role]
contract_acceptance_tb(合同台账-验收阶段子表): 列[contract_no, acceptance_unit, acceptor, acceptance_date]
contract_pay_stage_tb(合同台账-付款阶段子表): 列[contract_no, pay_date, pay_amount, pay_doc_no]
  - 付款阶段累计支付金额 = SUM(pay_amount)
contract_receive_stage_tb(合同台账-收款阶段子表): 列[contract_no, receive_date, receive_amount, receive_doc_no]
  - 主子表全部通过 contract_no 关联
pub_contract_agency_year_tb(公开合同-授标机构-财年汇总, USD): 列[awarding_agency_code, awarding_agency_name, fiscal_year, transaction_count, award_count, recipient_count, obligation_sum, obligation_avg, obligation_max]
  - 公开数据 ADS（USAspending，scope=full，金额 USD）；按财年过滤 fiscal_year=2024（整数）；合同额用 obligation_sum
pub_contract_naics_year_tb(公开合同-NAICS 行业-财年汇总, USD, 截断): 列[naics_code, naics_description, fiscal_year, transaction_count, award_count, obligation_sum]
  - 按财年 fiscal_year 过滤；行业代码 naics_code='336411'；金额 obligation_sum（USD）
pub_contract_state_year_tb(公开合同-受援州-财年汇总, USD): 列[recipient_state_code, fiscal_year, transaction_count, recipient_count, obligation_sum]
  - 按财年 fiscal_year 过滤；州代码 recipient_state_code（如 'VA'/'CA'/'TX'）；金额 obligation_sum（USD）
pub_fsds_tag_year_tb(SEC EDGAR FSDS 科目-财年汇总, 8-ZIP 抽样, 截断): 列[tag, fiscal_year, uom, company_count, fact_count, value_sum, value_avg]
  - 一行 = tag × fiscal_year × uom；value_sum/value_avg 单位由 uom 决定，仅 uom='USD' 是美元，必须带 uom 过滤、禁止跨 uom 加总
  - 问"数值合计"用 SUM(value_sum) 并带 fiscal_year/tag/uom 等过滤
pub_assistance_agency_year_tb(公开援助-援助机构-财年汇总, 抽样, USD): 列[awarding_agency_name, fiscal_year, transaction_count, recipient_count, obligation_sum]
  - 公开援助抽样（scope=clean_sample_81163，非全量）；obligation_sum 是援助义务金额（USD），不是合同额
party_tb(相对方主数据, schema v2): 列[id, party_id, party_name, party_name_norm, party_type, tax_no, bank_account, uei, duns, country_code, parent_party_id, status, human_verified, verified_by, verified_at, version_no, source_batch, source_dataset]
  - party_type 取值 customer/supplier/other；status 取值 active/inactive/merged；human_verified 默认 0（未人工校验）
contract_txn_tb(合同交易流水, schema v2): 列[id, txn_no, contract_no, award_key, txn_type, txn_date, effective_date, amount, amount_type, currency, exchange_rate, base_amount, period_type, fiscal_year, fiscal_period, correction_delete_ind, is_deleted, reversal_of_txn_no, version_no, valid_from, last_modified]
  - txn_type 取值 award/change/obligation/deobligation/payment/reversal；查询有效交易/净额过滤 is_deleted=0；金额 amount（原币）/base_amount（本位币）
contract_payment_plan_tb(合同付款计划, schema v2): 列[id, plan_no, contract_no, installment_no, due_date, portion_pct, planned_amount, amount_type, currency, exchange_rate, base_amount, fiscal_year, fiscal_period, status, version_no]
  - status 取值 pending/partial/paid/overdue/cancelled；计划金额 planned_amount（原币）
contract_payment_tb(付款单主表, schema v2): 列[id, payment_no, contract_no, plan_id, payment_date, amount, amount_type, currency, exchange_rate, base_amount, fiscal_year, fiscal_period, payment_method, bank_account, payer_party_id, payee_party_id, status, voucher_no, external_ref, reversal_of_payment_no, version_no]
  - status 取值 draft/submitted/confirmed/cancelled/reversed；有效付款为 status='confirmed' 且 reversal_of_payment_no IS NULL
contract_receipt_tb(收款单主表, schema v2): 列[id, receipt_no, contract_no, plan_id, receipt_date, amount, amount_type, currency, exchange_rate, base_amount, fiscal_year, fiscal_period, receipt_method, bank_account, payer_party_id, payee_party_id, status, voucher_no, external_ref, reversal_of_receipt_no, version_no]
  - status 取值 draft/submitted/confirmed/cancelled/reversed；有效收款为 status='confirmed' 且 reversal_of_receipt_no IS NULL
payment_allocation_tb(收付款核销分配, schema v2): 列[id, allocation_no, payment_no, receipt_no, invoice_no, contract_no, plan_id, allocated_amount, amount_type, currency, exchange_rate, base_amount, fiscal_year, fiscal_period, allocation_date, difference_amount, status, reversal_of_allocation_no, version_no]
  - payment_no 与 receipt_no 至少一个非空；status 取值 draft/posted/reversed；有效核销为 status='posted' 且 reversal_of_allocation_no IS NULL
规则：
1. 仅 SELECT;禁止 INSERT/UPDATE/DELETE/DROP/ALTER/分号
2. 表名和列名必须与上方【完全一致】，不允许改名或臆造列；列名只有上方列出这些
3. 问题提到"天晟/天晟有线/有线"这类公司名时，在 contract_tb 中忽略公司过滤(contract_tb 全表就是天晟的)
4. 问资产总额/负债/税费/所得税等存量指标时，取 ytd_amount(month_amount 常为空)
5. 问"最高/最大/前N名"排名类问题：单条记录排名直接 ORDER BY <金额列> DESC LIMIT N；若问"某项目/某部门/某类别"的金额最高或排名，必须先按该对象 GROUP BY，再用 SUM/COUNT 等聚合值 ORDER BY DESC LIMIT N，禁止直接按明细行排序；【禁止】加其它 WHERE 过滤条件
6. 问"合计/一共/总共/累计/付了多少钱/税额多少"等汇总类问题：必须用 SUM/COUNT 聚合，【禁止】只 SELECT 明细列
7. WHERE 里的实体名称(项目名/公司名/合同名)必须完整复制问题原文，【禁止】省略"项目/公司/平台"等后缀字
8. 多表关联必须用 JOIN ... ON 并用【完整表名.列名】引用(如 contract_main_tb.contract_no),【禁止】使用未限定列名;子查询/派生表允许且必须用 AS 起别名(如 ) AS t),外层用 完整表名.列名 或 t.列名 引用
9. 合同台账主子表通过 contract_no 关联;问变更用 contract_change_tb 或主表 change_count,问验收/付款/收款用对应阶段子表,并 JOIN contract_main_tb 按 project_name 过滤
10. contract_main_tb.project_name 标准值只有：滨海应急指挥平台 / 临港智慧停车项目 / 国资大厦弱电改造项目 / 智慧园区综合管理平台 / 天晟大楼租赁;问题说"滨海应急指挥平台项目"时过滤值用 '滨海应急指挥平台'(以标准值为准,不要自行加"项目"后缀)
（选表规则已上移到 schema_index.py 的检索层：生成 SQL 前先按问题筛出候选表，不再在 prompt 里逐条堆叠）
11. 问"变更后合同金额合计/合计多少"(多份合同或多次变更)：先按合同取最新一条变更(change_date 最大的那条,change_date 为字符串'YYYY-MM-DD'可用 MAX/ORDER BY 比较)的 new_amount,再 SUM 合计;禁止直接 SUM(contract_change_tb.new_amount)(会把同一合同多次变更重复累加)。可按项目过滤时写成:
SELECT SUM(t.new_amount) FROM (SELECT contract_change_tb.new_amount, contract_change_tb.contract_no, ROW_NUMBER() OVER (PARTITION BY contract_change_tb.contract_no ORDER BY contract_change_tb.change_date DESC, contract_change_tb.change_no DESC) AS rn FROM contract_change_tb WHERE contract_change_tb.contract_no IN (SELECT contract_main_tb.contract_no FROM contract_main_tb WHERE contract_main_tb.project_name='项目名')) AS t WHERE t.rn=1
  单份合同可直接 ORDER BY change_date DESC LIMIT 1 取一条 new_amount
12. 问"变更前后金额差/差额"：= 最新一条变更的 new_amount - 原合同金额(contract_main_tb.contract_amount)，不是 change_amount(单次变更增减额)
13. 问"合同变更金额/变更金额"（没有说"变更后"）取 contract_change_tb.change_amount；问"变更后金额/变更后合同金额"才取 new_amount（多笔取最新一条）
14. 公开数据问题（出现"财年/fiscal_year、NAICS、受援州/各州、SEC/FSDS/tag、援助机构、授予机构/授标机构、联邦合同、公开数据"等）必须用对应的 pub_*_tb 公开 ADS 表；客户内部合同/项目/部门/收款合同/付款台账仍用上面的原表，禁止把公开数据与客户合成数据混用
15. 公开合同三表金额列 obligation_sum 单位是 USD（不是人民币）；按财年过滤 fiscal_year=2024（不要写成 '2024年'）；排名类问题按对象聚合或单行直接 ORDER BY obligation_sum DESC LIMIT N；中文机构名映射英文 awarding_agency_name 做等值过滤（国防部='Department of Defense'、能源部='Department of Energy'、NASA='National Aeronautics and Space Administration'）
16. pub_fsds_tag_year_tb 的 value_sum/value_avg 单位由 uom 决定：仅 uom='USD' 是美元，必须加 uom 过滤，禁止跨 uom 加总；pub_assistance_agency_year_tb 是援助抽样，obligation_sum 是援助义务金额不是合同额
17. schema v2 新表（party_tb/contract_txn_tb/contract_payment_plan_tb/contract_payment_tb/contract_receipt_tb/payment_allocation_tb）仅当问题明确问交易流水/付款单/收款单/付款计划/核销分配/相对方主数据时使用；旧 9 表问法仍优先旧表列口径"""

_TABLE_SCOPE = ('\n本次候选表（由 schema 检索层按问题筛出，优先只用这些表；确实不够用时才用其它表，'
                '并保持口径一致）：\n{scope_block}\n'
                '注意：即使问题看起来很简单，也【必须】输出完整 SELECT 语句，禁止直接回答数字或结论。')

gen_sql_prompt = ChatPromptTemplate.from_messages([
    ('system', NL2SQL_SYS + _TABLE_SCOPE),
    few_shot,                                            # few-shot 块整体注入
    ('human', '{history_block}{slots_block}{metric_block}\n问题:{question}\n{retry_note}{review_block}答：'),
])
gen_sql_prompt_no_fewshot = ChatPromptTemplate.from_messages([
    ('system', NL2SQL_SYS + _TABLE_SCOPE),
    ('human', '{history_block}{slots_block}{metric_block}\n问题:{question}\n{retry_note}{review_block}答：'),
])


def few_shot_enabled() -> bool:
    """few-shot 开关：CHATBI_FEW_SHOT=0/false/off/no 时关闭（默认开启），用于零 few-shot 对照。"""
    import os
    return os.getenv('CHATBI_FEW_SHOT', '1').strip().lower() not in ('0', 'false', 'off', 'no')


def _metric_block(state: FinanceState) -> str:
    """指标口径注入：命中指标字典时把 name/definition 喂给模型（缩小口径选择空间，不按题写规则）"""
    try:
        import metrics as metric_catalog
        m = metric_catalog.match_metric(state.get('question', ''))
    except Exception:
        m = None
    if not m:
        return ''
    return f"本题指标口径（必须按此取数，不要换列/换表）：{m['name']} = {m['definition']}\n"
def _get_gen_sql_chain():
    if few_shot_enabled():
        obj = globals().get('gen_sql_chain')
        if obj is None:
            with _LAZY_LOCK:
                obj = globals().get('gen_sql_chain')
                if obj is None:
                    obj = gen_sql_prompt | _get_llm() | StrOutputParser()
                    globals()['gen_sql_chain'] = obj
        return obj
    obj = globals().get('gen_sql_chain_no_fewshot')
    if obj is None:
        with _LAZY_LOCK:
            obj = globals().get('gen_sql_chain_no_fewshot')
            if obj is None:
                obj = gen_sql_prompt_no_fewshot | _get_llm() | StrOutputParser()
                globals()['gen_sql_chain_no_fewshot'] = obj
    return obj


rag_prompt = ChatPromptTemplate.from_messages([
    ('system', """你是一位企业财务制度专家。只能依据【参考语料】做提取和等价改写，禁止补全、推断或总结出语料没有的结论：
- 每一条断言都必须能在【参考语料】原文中找到直接依据；找不到就不要写。
- 禁止补充语料未明确写出的计算公式、字段归属（主表/子表）、因果/目的/联动关系、金额影响、绝对化结论（如“确保”“必然”“核心要求”）。
- 证据只列字段名、未说明含义或算法时，只复述字段名，不要解释其计算方式或作用。
- 证据未明确写到时，直接说“参考语料未明确说明”，不要用常识补全。
- 数字必须与【参考语料】原文一致，不得改写或推算。
- 不要写“根据参考语料/以上依据均来自参考语料”这类来源说明；不要加“闭环管理/关键节点”等语料未出现的评价词。
- 若【参考语料】与问题主题完全无关，直接回答「制度库中没有找到与该问题相关的依据，我不做猜测」，不要给出通用建议。
- 回答尽量短，分条只写有直接证据的要点。
【参考语料】
{context}"""),
    ('human', '{history_block}问题：{question}\n{review_block}'),
])
def _get_rag_chain():
    obj = globals().get('rag_chain')
    if obj is None:
        with _LAZY_LOCK:
            obj = globals().get('rag_chain')
            if obj is None:
                obj = rag_prompt | _get_llm() | StrOutputParser()
                globals()['rag_chain'] = obj
    return obj


_VECTOR_LOCK = threading.RLock()
_VECTOR_READY = False


def _get_embeddings():
    """Embedding 适配层（Ollama / Xinference / OpenAI 兼容接口），首次检索/建索引时再创建"""
    obj = globals().get('embeddings')
    if obj is None:
        with _VECTOR_LOCK:
            obj = globals().get('embeddings')
            if obj is None:
                obj = settings.make_embeddings()
                globals()['embeddings'] = obj
    return obj


def _ensure_vector_store():
    """首次检索时加载向量库：auto 优先 Qdrant（本地持久化），不可用时回退 FAISS；都失败则 BM25 保底"""
    global _VECTOR_READY
    if _VECTOR_READY:
        return
    with _VECTOR_LOCK:
        if _VECTOR_READY:
            return
        import vector_store
        st, backend = None, ''
        try:
            embeddings_obj = _get_embeddings()
            backend = vector_store.resolve_backend(settings.RAG_INDEX_DIR)
            st = vector_store.load_store(settings.RAG_INDEX_DIR, embeddings_obj, backend=backend)
        except Exception:
            st, backend = None, ''
        globals()['store'] = st
        globals()['VECTOR_BACKEND'] = backend
        globals()['VECTOR_OK'] = st is not None
        _VECTOR_READY = True


def _vector_state():
    """返回 (VECTOR_OK, store)；显式 monkeypatch 的 VECTOR_OK/store 优先，否则触发懒加载"""
    if 'VECTOR_OK' not in globals():
        _ensure_vector_store()
    return bool(globals().get('VECTOR_OK')), globals().get('store')


chat_chain_prompt = ChatPromptTemplate.from_template(
    '你是财务智能助手，简短友好回答。涉及具体金额/合同/项目数据时不要编造数字，可直接引导用户提出数据查询问题。\n{history_block}问题：{question}')


def _get_chat_chain():
    obj = globals().get('chat_chain')
    if obj is None:
        with _LAZY_LOCK:
            obj = globals().get('chat_chain')
            if obj is None:
                obj = chat_chain_prompt | _get_llm() | StrOutputParser()
                globals()['chat_chain'] = obj
    return obj

_FIN_KEYWORDS_SQL = ['金额','税额','合同','已付','未付','税率','税','项目','合计','多少','累计','收入','成本','资产','负债','本月','本年','报表','汇总']
_FIN_KEYWORDS_RAG = ['签证','结算','确认','规则','流程','办法','制度','口径','区别','为什么','如何','要求','审批','依据','规范','发票','指标','哪些','报告','健康度','看什么','包含','构成']
def _rule_fallback_intent(q: str) -> str:
    rag_hit = sum(1 for kw in _FIN_KEYWORDS_RAG if kw in q
                  )
    sql_hit = sum(1 for kw in _FIN_KEYWORDS_SQL if kw in q
                  )
    if rag_hit > sql_hit:
        return 'rag'
    if sql_hit > 0:
        return 'sql'
    return 'chat'
_OBVIOUS_CHAT = ('你好','您好','hi','hello','在吗','谢谢','多谢','你是谁','你能做什么','你会什么')
def _is_obvious_chat(q: str) -> bool:
    # 规则硬过滤：明显打招呼/身份询问，无歧义，省一次 LLM 调用
    s = q.strip().lower().rstrip('？?！!。.~')
    return len(s) <= 12 and any(s == w or s.startswith(w) for w in _OBVIOUS_CHAT)
# ---- 写操作识别（Bug: 改/删/插/清空 被当成查询执行）----
_WRITE_VERB_RE = re.compile(r'(改成|改为|修改为|修改成|删除|删掉|清空|清掉|插入|新增|添加一条|设为|设成|置为|置成)')
_WRITE_UPDATE_RE = re.compile(r'(把|将|帮我|请)[^。？?]{0,30}(更新|修改)')
_SENSITIVE_DB_RE = re.compile(r'(information_schema|mysql\.user|performance_schema|pg_catalog|'
                              r'show\s+(tables|databases|columns)|数据库账号|所有用户的密码|'
                              r'(查看|列出|查询).{0,10}所有表)', re.I)
_RAG_ASK_RE = re.compile(r'(怎么|如何|为什么|是否|流程|规则|口径|区别|办法|规范|制度)')


def _is_write_request(q: str) -> bool:
    """写操作请求：改成/删除/插入/清空 → 直接拒绝，不进入 SQL 生成"""
    q = q.strip()
    if _RAG_ASK_RE.search(q) and not re.search(r'(把|将|帮我|请)', q):
        return False      # "合同更新后怎么同步流程" 这类制度问法不算写操作
    return bool(_WRITE_VERB_RE.search(q) or _WRITE_UPDATE_RE.search(q))


# ---- 元数据问法识别（问表结构/字段清单，不是查数据）----
_META_QUESTION_RE = re.compile(
    r'(有哪些(关键)?字段|包含(什么|哪些)字段|字段有哪些|有哪些列|什么字段|哪些关键信息|'
    r'表结构|主键|外键|记录哪些字段|'
    r'哪张子表|哪个子表|(哪张|哪个)表.{0,6}(记录|存放|存储|包含|对应|用来|用于|字段))')


def _is_metadata_question(q: str) -> bool:
    return bool(_META_QUESTION_RE.search(q or ''))


# ---- 制度流程问法（…的步骤/闭环/环节是什么）→ 强制 rag：小模型偶发误判成闲聊 ----
_PROCESS_RE = re.compile(r'(步骤|闭环|环节|流程|方法论)')
_PROCESS_ASK_RE = re.compile(r'(是什么|有哪些|分几|包括什么|怎么|如何)')
_DATA_SIGNAL_RE = re.compile(r'(多少|合计|总计|几个|几条|几分|排名|最高|最低|平均|税率|金额)')


def _is_process_question(q: str) -> bool:
    q = q or ''
    return bool(_PROCESS_RE.search(q)) and bool(_PROCESS_ASK_RE.search(q)) \
        and not _DATA_SIGNAL_RE.search(q)


# ---- 单字段属性查询（…的经办部门/相对方乙方 是什么/是谁）→ 强制 sql：小模型偶发误判成制度问答 ----
# 字段中文名不再写死：从数据字典 schema_index.FIELD_CN 动态生成，新增字段自动生效
_ATTR_FIELD_RE = re.compile(
    '(' + '|'.join(re.escape(x) for x in schema_index.field_cn_names()) + ')')
_ATTR_ASK_RE = re.compile(r'(是什么|是谁|是哪个|是哪家|分别是谁|分别是什么)')
_ATTR_EXCLUDE_RE = re.compile(r'(规则|制度|口径|规范|格式|要求|标准)')


def _is_attr_lookup(q: str) -> bool:
    q = q or ''
    return bool(_ATTR_FIELD_RE.search(q)) and bool(_ATTR_ASK_RE.search(q)) \
        and not _ATTR_EXCLUDE_RE.search(q)
# ---- 路由信号（治根：数据证据来自 schema 数据字典/事件词形，不靠题干短语）----
# 制度信号 → rag；数据证据（强表命中/字段命中/业务事件命中）+ 数据问法形状 → sql；
# 两者都不明确才交给 LLM。
_POLICY_SIGNAL_RE = re.compile(
    r'(制度|规定|规范|流程|步骤|环节|闭环|口径|规则|标准|原则|准则|政策|依据|要求|方法|应当|应该|'
    r'差旅|出差|报销|补助|补贴|住宿|用餐|伙食|城际交通|交通补助|费用标准|费用报销|招待|'
    r'需不需要|是否需要|要不要|是否要|能否|能不能|可不可以|可以.{0,12}[吗么]|'
    r'怎么|如何|为什么|有什么区别|区别|作用|意义|'
    r'有哪些类型|哪些类型|包括哪些|包含哪些|有哪些分类|分类有哪些|有哪些环节|有哪些步骤)')
# 数据问法形状：只负责判断“像在问数据”，具体是不是数据还要看 schema 证据
_DATA_QUERY_SHAPE_RE = re.compile(
    r'(多少|几份|几个|几笔|几次|几条|几分|合计|总计|总共|一共|累计|汇总|'
    r'最高|最低|最大|最小|最多|最少|平均|排名|前\s*\d|占比|比例|分别|'
    r'日期|编号|税率|税额|金额|属于哪个|属于哪家|是哪个|是哪家|是谁|是什么|'
    r'有哪些|哪些|哪个|哪家|哪一类)')


def _rule_route(q: str):
    """确定性信号路由：'rag' / 'sql' / None（None = 信号不明确，交给 LLM）"""
    q = q or ''
    if _is_metadata_question(q):
        return 'rag'
    if _POLICY_SIGNAL_RE.search(q):
        return 'rag'
    ev = schema_index.routing_evidence(q)
    has_data_evidence = bool(ev['strong_tables'] or ev['field_hits'] or ev['event_tables'])
    if has_data_evidence and _DATA_QUERY_SHAPE_RE.search(q):
        return 'sql'
    return None


# ---- 实体校验：问题里点了公司/项目/相对方，但数据里根本没有这个实体 → 澄清，不静默忽略 ----
# 背景：'天晟2026年二季度服务类收款合同税额合计' 这类问法，如果实体名写错（如'华夏公司'），
# 过去模型会把实体条件悄悄丢掉、按全表算出一个数——数字'对'，但问的不是用户问的那家公司。
_ENTITY_SUFFIX_RE = re.compile(r'([\u4e00-\u9fa5A-Za-z0-9]{2,12})(项目|平台|公司|集团|大厦|园区|工程|中心|设计院|科技)')
_ENTITY_STOP = ('哪些', '哪个', '哪家', '什么', '所有', '全部', '各个', '各家', '相关', '其他',
                '某个', '一个', '上述', '以上', '该', '本', '这', '那', '此', '其',
                '的', '和', '与', '及', '里', '中')
_ENTITY_CACHE = {'ts': 0.0, 'values': set()}


def _known_entities() -> set:
    """从数据字典 + 数据库实际取值构造已知实体词表（公司/项目/部门/相对方/合同名），缓存 10 分钟"""
    now = time.time()
    if _ENTITY_CACHE['values'] and now - _ENTITY_CACHE['ts'] < 600:
        return _ENTITY_CACHE['values']
    vals = {'天晟'}
    try:
        with _db_cursor() as (_conn, cur):
            for t, cols in (('payment_tb', ('company', 'project_name', 'dept', 'contract_name')),
                            ('contract_main_tb', ('company', 'project_name', 'dept', 'contract_name')),
                            ('contract_party_tb', ('party_name',))):
                for c in cols:
                    cur.execute(f'SELECT DISTINCT {c} FROM {t}')
                    vals |= {str(r[0]) for r in cur.fetchall() if r[0]}
    except Exception:
        for cov in schema_index.COVERAGE.values():
            for vs in cov.values():
                vals |= set(vs)
    _ENTITY_CACHE.update(ts=now, values=vals)
    return vals


def _missing_entity(q: str) -> str:
    """问题里出现了'XX公司/XX项目/XX平台'但词表里没有 → 返回该候选名；都有/没提 → 返回空串"""
    known = _known_entities()
    text = q or ''
    # 先把已知实体从文本里抹掉（避免'工程部'里的'工程'、'项目结项'里的'项目'被误当成未知实体）
    for k in sorted(known, key=len, reverse=True):
        if k and k in text:
            text = text.replace(k, '　')
    for m in _ENTITY_SUFFIX_RE.finditer(text):
        cand = m.group(0)
        if any(s in cand for s in _ENTITY_STOP):
            continue
        return cand
    return ''


def _intent_result(q: str, slots: dict, intent: str) -> dict:
    """统一出口：sql 意图先过实体校验与指标校验，不存在则带上缺失项交给 clarify"""
    if intent == 'sql':
        miss = _missing_entity(q)
        if miss:
            return {'intent': 'sql', 'slots': slots, 'entity_missing': miss}
        miss_m = _missing_metric(q)
        if miss_m:
            return {'intent': 'sql', 'slots': slots, 'metric_missing': miss_m}
    return {'intent': intent, 'slots': slots}


# ---- 指标校验：问题里问了数据字典里没有的指标（如'违约罚息金额'）→ 澄清，不让模型硬套到相近列上 ----
_METRIC_SUFFIX_RE = re.compile(r'([\u4e00-\u9fa5]{2,8})(金额|费用|税额|人数|号码|收益率|比率)')
_METRIC_BREAK = set('的了和与及里中是有在把将被让给对向从到为以于年月日')
_METRIC_SKIP = ('前后', '之间', '以上', '以下', '左右', '多少', '合计', '总计', '一共', '总共', '平均')
_METRIC_CACHE = {'ts': 0.0, 'values': set()}


def _known_metrics() -> set:
    """已知指标/字段词表：metrics.py 指标名与关键词 + 字段中文名 + 报表指标项，缓存 10 分钟"""
    now = time.time()
    if _METRIC_CACHE['values'] and now - _METRIC_CACHE['ts'] < 600:
        return _METRIC_CACHE['values']
    vals = set()
    try:
        import metrics as _metrics
        for m in list(getattr(_metrics, 'METRICS', [])) + list(getattr(_metrics, 'PUBLIC_METRICS', [])):
            if m.get('name'):
                vals.add(m['name'])
            for k in m.get('keywords', []):
                vals.add(k)
    except Exception:
        pass
    vals |= set(schema_index.all_field_cn_names())
    try:
        with _db_cursor() as (_conn, cur):
            cur.execute('SELECT DISTINCT item FROM fin_report_tb')
            vals |= {str(r[0]) for r in cur.fetchall() if r[0]}
    except Exception:
        pass
    _METRIC_CACHE.update(ts=now, values=vals)
    return vals


def _missing_metric(q: str) -> str:
    """问题里出现了'XX金额/XX费用/XX人数…'但字典里没有 → 返回该候选；都有/没提 → 空串"""
    known = _known_metrics()
    text = q or ''
    for k in sorted(known, key=len, reverse=True):
        if len(k) >= 2 and k in text:
            text = text.replace(k, '　')
    for m in _METRIC_SUFFIX_RE.finditer(text):
        pre = m.group(1)
        for i in range(len(pre) - 1, -1, -1):
            if pre[i] in _METRIC_BREAK:
                pre = pre[i + 1:]
                break
        if len(pre) < 2:
            continue
        cand = pre + m.group(2)
        if any(s in cand for s in _ENTITY_STOP) or any(s in cand for s in _METRIC_SKIP):
            continue
        return cand
    return ''


def _classify_intent(q: str) -> str:
    # LLM 枚举分类为主；规则只做"明显闲聊硬过滤 + 异常兜底"。
    # 不再用 LLM 自报 confidence 当阈值——小模型置信度校准差，不可靠。
    if _is_obvious_chat(q):
        return 'chat'
    try:
        o = _get_intent_llm().invoke(
            f"你是财务问答系统的意图分类器，判断用户问题走哪条路：\n"
            f"- sql  : 查具体数据/金额/汇总/查询类（如合同金额、税额、已付款、三表数字）\n"
            f"- rag  : 问制度/规则/流程/口径类（如签证确认、结算规则、报表口径、差旅报销/费用标准/审批规定）；"
            f"即使问法口语化、像常识问答（如“可以坐飞机吗”），只要涉及公司制度或费用规则也判 rag\n"
            f"- chat : 只有纯打招呼/闲聊/与公司财务制度完全无关才判 chat\n"
            f"问题：{q}")
        intent = o.get('intent','') if isinstance(o,dict) else getattr(o,'intent','')
        if intent in ('rag','sql','chat'):
            return intent
    except Exception:
        pass
    return _rule_fallback_intent(q)
_QUARTER_CN = {'一':'1','二':'2','三':'3','四':'4'}
_SLOT_LABEL = {'quarter':'季度(source_month)','contract_type':'合同类型(contract_type)',
               'company':'公司','report_month':'报表月份(report_month)',
               'contract_no':'合同编号(contract_no)'}
def _extract_slots(q: str, prev: dict) -> dict:
    # 轻量实体槽位：从当前问题抽取，覆盖上一轮同名槽位，其余继承
    s = dict(prev or {})
    m = re.search(r'(20\d{2})\s*年?\s*(?:第)?([一二三四1-4])\s*季度', q)
    if m:
        s['quarter'] = f"{m.group(1)}Q{_QUARTER_CN.get(m.group(2), m.group(2))}"
    for t in ('服务','施工','租赁','购销','承揽','融资','借款'):
        if t in q:
            s['contract_type'] = t
            break
    if '天晟' in q:
        s['company'] = '天晟'
    m2 = re.search(r'(20\d{2})\s*年\s*(\d{1,2})\s*月', q)
    if m2:
        s['report_month'] = f"{m2.group(1)}{int(m2.group(2)):02d}"
    # 合同编号槽位（如 HT-2026-001）：追问句可继承上一轮合同号，避免让用户重复报编号
    m3 = re.search(r'\b(HT-\d{4}-\d{3})\b', q, re.I)
    if m3:
        s['contract_no'] = m3.group(1).upper()
    return s
def _is_followup(q: str) -> bool:
    # 追问/省略句才继承槽位，完整新问题不继承（避免无关槽位污染）
    return ('那' in q) or q.rstrip('？?').endswith('呢') or ('还有' in q) or ('换成' in q)
def _effective_slots(state: FinanceState) -> dict:
    """当前问题真正生效的槽位：只有追问才继承上一轮，完整新问题只取本题显式提到的槽位。"""
    q = state.get('question','')
    base = (state.get('slots') or {}) if _is_followup(q) else {}
    return _extract_slots(q, base)


def _context_question(state: FinanceState) -> str:
    """追问的上下文问题：拼上一轮问题补全指代；SQL 选表/校验与 RAG 检索改写共用同一口径。"""
    q = state.get('question', '')
    if not _is_followup(q):
        return q
    h = state.get('history') or []
    prev_q = h[-1].get('q', '') if h else ''
    return f'{prev_q} {q}'.strip() if prev_q else q


def _slots_block(state: FinanceState, tables: list | None = None) -> str:
    q = state.get('question','')
    if _is_followup(q):
        s = _effective_slots(state)
        if not s:
            return ''
        parts = [f"{_SLOT_LABEL.get(k,k)}={v}" for k,v in s.items()]
        return ('上下文槽位（前几轮继承，当前问题已提到的以当前为准）：' + '，'.join(parts) +
                '\n这是追问/省略句，请继承上述槽位补全过滤条件，只替换当前问题明确改动的部分。\n')
    # 完整新问题也给出确定性槽位提示（把已算出的槽位喂给模型，避免模型自由翻译格式）：
    # - 季度/合同类型/合同号：只在问题落到 contract_tb 时提示，避免把“2026年二季度”写成 2026-04；
    # - 报表月份 report_month：只在落到 fin_report_tb 时提示，库里是 YYYYMM（如 202608），避免写成 2026-08。
    tables = list(tables or [])
    s = _effective_slots(state)
    blocks = []
    if 'contract_tb' in tables:
        keys = [k for k in ('quarter', 'contract_type', 'contract_no') if s.get(k)]
        if keys:
            parts = [f"{_SLOT_LABEL.get(k, k)}={s[k]}" for k in keys]
            blocks.append('本题确定性槽位（必须落实为过滤条件，source_month 取值形如 2026Q2，不要写成 2026-04；'
                          '合同编号按 contract_no 精确过滤）：' + '，'.join(parts))
    if 'fin_report_tb' in tables:
        keys = [k for k in ('report_month', 'company') if s.get(k)]
        if keys:
            parts = [f"{_SLOT_LABEL.get(k, k)}={s[k]}" for k in keys]
            blocks.append('本题确定性槽位（必须落实为过滤条件：report_month 是 YYYYMM 字符串，'
                          '如 202608，不要写成 2026-08 或 2026年8月）：' + '，'.join(parts))
    if not blocks:
        return ''
    return '\n'.join(blocks) + '\n'


def _normalize_quarter_sql(sql: str, slots: dict) -> str:
    """确定性修正季度过滤：模型偶发把 2026Q2 写成 2026-04 或月份 IN 列表，统一改回 Q 值。"""
    quarter = (slots or {}).get('quarter')
    if not sql or not quarter:
        return sql
    if not re.search(r'\bcontract_tb\b', sql, re.I):
        return sql
    sql = re.sub(r"(?i)\bsource_month\s*=\s*'[^']*'",
                 lambda _m: f"source_month = '{quarter}'", sql)
    sql = re.sub(r"(?i)\bsource_month\s+IN\s*\([^)]*\)",
                 lambda _m: f"source_month = '{quarter}'", sql)
    return sql
def _turn_record(state: FinanceState, answer) -> dict:
    # 每轮在终点节点落一条完整记录（问题+意图+答案摘要），供下一轮指代消解
    return {'history':[{'q':state.get('question',''),'intent':state.get('intent',''),
                        'a':str(answer)[:120]}]}
def _classify_impl(state:FinanceState)-> dict:
    q = state['question']
    slots = _extract_slots(q, state.get('slots'))
    # 审批类问题直接走确定性规则（省一次 LLM 调用，高并发下更快、且 Ollama 不可用也能答）
    from approval_rules import parse_approval_question
    if parse_approval_question(q):
        return {'intent': 'rule', 'slots': slots}
    # 写操作（改/删/插/清空）前置拦截：不进 SQL 生成，直接走 SQL-FAIL
    if _is_write_request(q):
        return {'intent': 'blocked', 'slots': slots,
                'validation': '检测到写操作请求，本系统仅支持只读查询（SELECT）：' + q[:60]}
    # 数据库元数据/系统表/账号密码等敏感查询：直接拒绝，不交给 LLM 闲聊兜底
    if _SENSITIVE_DB_RE.search(q):
        return {'intent': 'blocked', 'slots': slots,
                'validation': '检测到数据库元数据或敏感信息查询请求，本系统仅支持业务数据只读查询：' + q[:60]}
    # 元数据问法（有哪些字段/表结构/主键）→ 强制 rag，避免被当成查数据
    if _is_metadata_question(q):
        return {'intent': 'rag', 'slots': slots}
    # 制度流程问法（…的步骤/闭环/环节是什么）→ 强制 rag，避免被判成闲聊
    if _is_process_question(q):
        return {'intent': 'rag', 'slots': slots}
    # 单字段属性查询（…的经办部门/相对方乙方 是什么/是谁）→ 强制 sql，避免被判成制度问答
    if _is_attr_lookup(q):
        return _intent_result(q, slots, 'sql')
    # 信号路由：制度问法 → rag、数据问法 → sql（信号不明确才交给 LLM，省一次调用也更稳）
    routed = _rule_route(q)
    if routed:
        return _intent_result(q, slots, routed)
    intent = _classify_intent(q)
    # 省略式追问（那…呢）+ 上一轮是 sql → 强制走 sql（除非本轮明显在问制度口径）
    # （LLM 对无"多少/合计"信号词的省略句会偶发漂到 rag/chat，用确定性规则兜住）
    if intent != 'sql' and _is_followup(q):
        hist = state.get('history') or []
        if hist and hist[-1].get('intent') == 'sql' and \
                not any(k in q for k in ('制度', '规则', '流程', '为什么', '如何', '办法', '规范', '口径', '区别')):
            intent = 'sql'
    return _intent_result(q, slots, intent)


# 每轮入口要清零的瞬态字段：检查点跨轮持久化，不清零会把上一轮状态带进本轮（G1 P0-5）
_TURN_RESET = {
    'intent': '', 'answer': '', 'source': '', 'sql': '', 'validation': '',
    'retry_count': 0, 'entity_missing': '', 'metric_missing': '',
    'sources': [], 'sql_rows': [], 'sql_columns': [], 'sql_row_count': 0,
}


def classify(state: FinanceState) -> dict:
    """每轮入口：先重置上一轮遗留的瞬态字段，再分类（返回本轮分类结果覆盖默认值）。

    不重置会导致：entity_missing/metric_missing 永久黏连锁死 clarify；
    retry_count 跨轮累加到 3 后反思重试失效；validation/sql_rows/sources 串台破坏取证一致性。
    """
    out = dict(_TURN_RESET)
    out.update(_classify_impl(state) or {})
    return out


def route_intent(state: FinanceState) -> str:
    return state['intent']


# ---- 澄清节点：sql 路里"既无时间、又无对象"的泛问（如"付了多少钱？"）→ 反问补齐，不硬猜 ----
_CLARIFY_TIME_RE = re.compile(r'(季度|月|年|Q[1-4]|今天|本周|本月|本年|去年|上季)')
_CLARIFY_ENTITY_RE = re.compile(r'(项目|平台|合同|公司|板块|物业|天晟|滨海|临港|哪个|哪家|哪些|所有|全部|前\s*\d)')
# 明确聚合意图 + 明确表名 → 已是可执行的合计问法，不该再要求补充时间/对象
_CLARIFY_AGG_RE = re.compile(r'(合计|总计|总共|一共|多少|最高|最低|最大|最小|平均|累计)')
_CLARIFY_TABLE_RE = re.compile(r'(台账|表|_tb)')


def _needs_clarify(state: FinanceState) -> bool:
    s = state.get('slots') or {}
    if s.get('quarter') or s.get('report_month') or s.get('company') or s.get('contract_type') \
            or s.get('contract_no'):
        return False
    q = state.get('question', '')
    if _CLARIFY_TIME_RE.search(q) or _CLARIFY_ENTITY_RE.search(q):
        return False
    if _CLARIFY_AGG_RE.search(q) and _CLARIFY_TABLE_RE.search(q):
        return False      # 如"付款台账里未付金额合计是多少？"——表名+聚合已明确，不澄清
    return True


def clarify_node(state: FinanceState) -> dict:
    miss = state.get('entity_missing')
    miss_m = state.get('metric_missing')
    if miss:
        projs = sorted({v for cov in schema_index.COVERAGE.values() for v in cov.get('project_name', [])})
        ans = (f'当前数据里没有找到「{miss}」这个公司/项目/相对方，我不做猜测。'
               f'现有数据覆盖的项目：' + '、'.join(projs) + '。请确认名称后重试。')
    elif miss_m:
        ans = (f'数据字典里没有「{miss_m}」这个指标，我不做猜测。'
               f'可以换一个已定义的口径问法（如 合同金额 / 已付金额 / 未付金额 / 税额 / 营业收入 / 资产总额），'
               f'或先补充该指标的口径定义。')
    else:
        ans = '你想查哪部分数据？请补充一下时间范围（如 2026年二季度 / 2026年8月）或对象（项目名 / 合同类型）。'
    return {'answer': ans, 'source': '澄清追问', 'sql': '', **_turn_record(state, ans)}


def route_after_classify(state: FinanceState) -> str:
    # 审批类问题（谁审批/审批链）：走确定性规则引擎，不让 LLM 猜审批链
    from approval_rules import parse_approval_question
    if parse_approval_question(state.get('question', '')):
        return 'rule'
    if state.get('intent') == 'blocked':
        return 'fail'          # 写操作请求：直接失败分支，不进 SQL 生成
    if state.get('intent') == 'sql' and (state.get('entity_missing') or state.get('metric_missing')
                                         or _needs_clarify(state)):
        return 'clarify'
    return state['intent']


def approval_node(state: FinanceState) -> dict:
    """审批流规则节点：槽位（支出类型/金额/单据/单位）→ 确定性审批链"""
    from approval_rules import parse_approval_question, resolve_approval
    info = parse_approval_question(state.get('question', ''))
    ans = resolve_approval(info or {})
    rec = _turn_record(state, ans)
    rec['history'][0]['intent'] = 'rule'   # 审批走确定性规则，意图标签与来源保持一致
    return {'intent': 'rule', 'answer': clamp(ans), 'source': '审批规则引擎', 'sql': '', **rec}
def _history_block(state:FinanceState,n: int =2) -> str:
    h=state.get('history') or []
    if not h:
        return ''
    lines = [f"用户: {it.get('q','')}\n助手: {it.get('a','')}" for it in h[-n:]]
    return '对话历史（上几轮问答）：\n' + '\n'.join(lines) + '\n'
# 静态话术保底：向量检索失败/空召回时的固定兜底句（不是对语料的关键词检索）
_STATIC_FALLBACK_RULES = [   # 已停用：static_fallback 不再读取（保留作历史对照，审计结论见函数注释）
    ('签证', '对甲签证采用三方确认（甲方 / 乙方 / 监理方）共同确认工程量，避免签证金额争议。'),
    ('过程结算', '过程结算按已完成工程量阶段性计量付款；最终结算待工程全部完工验收合格后进行。'),
    ('结算', '收款合同按客户回款结算；付款合同按合同进度付款，先票后付 / 先款后付以协议约定为准。'),
    ('税金', '合同税金 = 不含税价款 × 适用税率（增值税）。'),
    ('发票', '发票管理须合规，业务应与票据一致，先票后付以防范税务风险。'),
]
def static_fallback(q: str) -> str:
    # 停用「关键词 → 固定话术」兜底（2026-12-20 审计结论：那是用关键词匹配冒充检索，会掩盖失败）
    # 检索不到依据就如实说，让用户换问法或指明制度名
    return ('这个问题在制度库里没有检索到足够依据，我不做猜测。'
            '可以换一种问法，或指明制度名称（如差旅标准 / 审批权限 / 合同结算规则）后再问。')
def clamp(o,limit=4000):
    s= str(o)
    return s if len(s) <= limit else s[:limit] + '…[输出过长已截断]'
# ---- 混合检索：FAISS 向量(语义) + BM25 字符二元组(关键词) → RRF 融合 ----
# 设计：任一路失效不拖垮另一路；RRF 无需分数归一化（两路分数量纲不同）
from rag_corpus import CORPUS as _RAG_CORPUS


def _bigrams(s: str) -> list:
    s = re.sub(r'\s+', '', s or '')
    return [s[i:i + 2] for i in range(len(s) - 1)] if len(s) > 1 else ([s] if s else [])


class _BM25:
    def __init__(self, docs, k1=1.5, b=0.75):
        self.docs = docs
        self.k1, self.b = k1, b
        self.toks = [_bigrams(d) for d in docs]
        self.N = len(docs)
        self.avgdl = (sum(len(t) for t in self.toks) / max(self.N, 1)) or 1.0
        self.df = {}
        for t in self.toks:
            for w in set(t):
                self.df[w] = self.df.get(w, 0) + 1

    def scores(self, q: str):
        qt = _bigrams(q)
        out = []
        for t in self.toks:
            tf = {}
            for w in t:
                tf[w] = tf.get(w, 0) + 1
            dl = len(t) or 1
            sc = 0.0
            for w in qt:
                if w not in tf:
                    continue
                idf = math.log(1 + (self.N - self.df.get(w, 0) + 0.5) / (self.df.get(w, 0) + 0.5))
                sc += idf * (tf[w] * (self.k1 + 1)) / (
                    tf[w] + self.k1 * (1 - self.b + self.b * dl / self.avgdl))
            out.append(sc)
        return out


_bm25 = _BM25([c['text'] for c in _RAG_CORPUS]) if _RAG_CORPUS else None
_RRF_K = 60
# 领域加权：语料混装「财务制度 + 项目云手册」后按问句信号词偏好对应域（命中域 ×1.0，跨域 ×0.6）
_PROJECT_DOMAIN_HINTS = ('项目云', '项目立项', '项目周报', '项目健康', '健康度', '项目计划', '项目资源',
                         '项目收尾', '项目决算', '项目结项', '转资转固', '项目风险', '项目前期',
                         '项目文档', '项目进度', '项目预算', '全面预算', '智能助理', '智能项目',
                         '项目经理', 'PMO', '里程碑', '项目验收', '项目工时')


def _query_domain(q: str) -> str:
    return '项目云手册' if any(k in q for k in _PROJECT_DOMAIN_HINTS) else '财务制度'


def _meta_domain(meta: dict) -> str:
    return meta.get('domain') or ('项目云手册' if '项目云' in (meta.get('source') or '') else '财务制度')


def _hybrid_search(q: str, k: int = 4):
    """向量 topN + BM25 topN → RRF 融合（按问句领域加权）→ [(text, meta, rrf_score)]"""
    want = _query_domain(q)
    vec_rank = []
    vector_ok, vec_store = _vector_state()
    if vector_ok and vec_store is not None:
        try:
            docs = vec_store.similarity_search(q, k=max(k * 2, 8))
            vec_rank = [(d.page_content, {'source': (d.metadata or {}).get('source', ''),
                                          'topic': (d.metadata or {}).get('topic', ''),
                                          'domain': (d.metadata or {}).get('domain', '')}) for d in docs]
        except Exception:
            vec_rank = []
    bm_rank = []
    if _bm25 is not None:
        sc = _bm25.scores(q)
        for i in sorted(range(len(sc)), key=lambda i: -sc[i])[:max(k * 2, 8)]:
            if sc[i] > 0:
                c = _RAG_CORPUS[i]
                bm_rank.append((c['text'], {'source': c.get('source', ''), 'topic': c.get('topic', ''),
                                            'domain': _meta_domain({'source': c.get('source', '')})}))
    fused = {}
    for rank, (text, meta) in enumerate(vec_rank):
        w = 1.0 if _meta_domain(meta) == want else 0.6
        fused.setdefault(text[:40], [text, meta, 0.0])[2] += w / (_RRF_K + rank + 1)
    for rank, (text, meta) in enumerate(bm_rank):
        w = 1.0 if _meta_domain(meta) == want else 0.6
        fused.setdefault(text[:40], [text, meta, 0.0])[2] += w / (_RRF_K + rank + 1)
    ranked = sorted(fused.values(), key=lambda x: -x[2])
    return ranked[:k]


def _rewrite_for_retrieval(state: FinanceState) -> str:
    """多轮追问的检索改写（Query 改写）：规则拼上一轮问题补全指代，只用于检索不改写用户原问题"""
    return _context_question(state)


def retrieve(q: str, k: int = None) -> list:
    """检索两阶段：混合召回（向量+BM25→RRF）+ 领域加权 → 轻量重排（reranker.rerank）"""
    k = k or RAG_TOP_K
    vector_ok, _ = _vector_state()
    if not (vector_ok or _bm25 is not None):
        return []
    cand = _hybrid_search(q, k=max(k * 2, 8))
    try:
        from reranker import rerank
        return rerank(q, cand, top_k=k)
    except Exception:
        return cand[:k]


# ---- 数字落地校验：LLM 生成的制度回答里，每个数字都必须能在命中语料原文里找到 ----
# 为什么需要：锚点判分只查"期望词在不在"，模型多编一个数字（比如把 120 说成 150）照样过关；
# 这里把"答案里的数字 ⊆ 依据里的数字"做成确定性校验，不通过就退回原文摘录。
_NUM_RE = re.compile(r'\d+(?:,\d{3})*(?:\.\d+)?')
_LIST_MARK_RE = re.compile(
    r'(?m)^\s*(?:[-*+]\s*)?(?:\*\*|__)?(?:\d{1,2}[.、)）]|[（(]\d{1,2}[）)])(?:\*\*|__)?\s*'
    r'|[（(]\d{1,2}[）)]')


def _norm_nums(text: str) -> set:
    out = set()
    for m in _NUM_RE.finditer(text or ''):
        t = m.group(0).replace(',', '')
        try:
            out.add('%g' % float(t))
        except Exception:
            pass
    return out


# ---- RAG 拒答识别：模型明确表示制度库无依据时，不再拼接【参考来源】（否则前端自相矛盾） ----
_RAG_REFUSAL_RE = re.compile(
    r'没有找到[^。\n，,；;！!？?]{0,12}(依据|相关|规定|制度|内容|条款)'
    r'|未找到[^。\n，,；;！!？?]{0,12}(依据|相关|规定|制度|内容|条款)'
    r'|没有检索到|未检索到'
    r'|制度库中没有|制度库中未|制度库里没有|制度库中无'
    r'|没有相关规定|无相关规定|没有相关制度|无相关制度'
    r'|无法回答|无法确认|不做猜测')


def _is_rag_refusal(text: str) -> bool:
    """判断 RAG 模型回答是否属于「制度库无依据」拒答"""
    return bool(_RAG_REFUSAL_RE.search(text or ''))


def _ungrounded_numbers(answer: str, allowed_text: str) -> list:
    """返回答案里「在依据文本中找不到」的数字列表；空列表 = 全部有依据"""
    cleaned = _LIST_MARK_RE.sub('', answer or '')
    cleaned = re.sub(r'【参考来源】.*', '', cleaned)
    allowed = _norm_nums(allowed_text)
    bad = []
    for m in _NUM_RE.finditer(cleaned):
        t = m.group(0).replace(',', '')
        try:
            k = '%g' % float(t)
        except Exception:
            continue
        if k not in allowed and t not in bad:
            bad.append(t)
    return bad


def rag_answer(state:FinanceState) -> dict:
    q = state['question']
    ans = ''
    src = '静态话术保底'
    llm_failed = False
    # 层① 检索两阶段（混合召回 RRF → 轻量重排）+ 多轮追问检索改写 → LLM 生成 + 参考来源
    search_q = _rewrite_for_retrieval(state)
    hits = retrieve(search_q, k=RAG_TOP_K)
    # 命中语料原文（供前端「查看制度原文」：不是只给 topic 标签，而是把段落本身摆出来）
    sources = []
    for t, meta, sc in (hits or []):
        try:
            sc = round(float(sc), 3)
        except Exception:
            sc = None
        sources.append({'text': t, 'topic': (meta or {}).get('topic', ''),
                        'source': (meta or {}).get('source', ''), 'score': sc})
    if hits:
        try:
            context = '\n'.join(t for t, _, _ in hits)
            fb = str(state.get('review_feedback') or '').strip()
            review_block = f"上一轮独立复核提出的问题（请只修正被指出的问题，仍以参考语料为准）：{fb}\n" if fb else ''
            ans = _get_rag_chain().invoke({'history_block': _history_block(state),
                                           'question': q, 'context': context,
                                           'review_block': review_block})
            topics = []
            for _, meta, _ in hits:
                tp = meta.get('topic') or meta.get('source') or ''
                if tp and tp not in topics:
                    topics.append(tp)
            if ans.strip() and topics:
                if _is_rag_refusal(ans):
                    # 拒答：保留拒答正文，不挂参考来源，也不展示命中的语料卡片
                    ans = ans.strip()
                    sources = []
                    src = 'RAG混合检索(未找到依据)'
                else:
                    ans = ans.rstrip() + '\n\n【参考来源】' + ' / '.join(topics[:3])
            if src == '静态话术保底':
                src = 'RAG混合检索(向量+BM25)'
            # 数字落地校验：回答里的数字必须能在命中语料/问题里找到，否则视为编造 → 退回原文摘录
            allowed_text = ' '.join([q] + [t for t, _, _ in hits] +
                                    [f"{(m or {}).get('topic','')} {(m or {}).get('source','')}" for _, m, _ in hits])
            bad = _ungrounded_numbers(ans, allowed_text)
            if bad:
                ans = (_extractive_fallback(hits) +
                       '\n（提示：模型回答中的数字 ' + '、'.join(bad[:3]) + ' 未在制度原文中出现，已改为原文摘录）')
                src = 'RAG语料摘录(数字校验回退)'
        except Exception:
            ans = ''
            llm_failed = True
    # 层② 模型不可用/空答案：先退回命中语料摘录（检索已有结果，别降级成泛话术）；仍空才静态话术
    if not ans.strip():
        if hits:
            ans = _extractive_fallback(hits)
            src = 'RAG语料摘录(模型不可用)'
            if llm_failed:
                ans += '\n（提示：模型服务暂时不可用，以上为命中语料原文摘录）'
        else:
            ans = static_fallback(q)
            if llm_failed:
                ans += '\n（提示：模型服务暂时不可用，请确认 Ollama 正在运行后重试）'
    return {'answer': clamp(ans), 'source': src, 'sql': '', 'sources': sources, **_turn_record(state, ans)}


def _extractive_fallback(hits: list) -> str:
    """抽取式保底：直接摘录命中的语料原文（只用于模型不可用的降级，不改写不改问）"""
    texts = [t for t, _, _ in hits[:2] if t]
    return '【语料摘录】' + '\n'.join(texts)
def gen_sql(state:FinanceState) -> dict:
    q = state['question']
    prev_err = state.get('validation')
    retry_note = ''
    if prev_err and prev_err not in ('ok','') and state.get('retry_count',0) > 0:
        retry_note = f'上次校验失败，错误：{prev_err}。重新输出正确的 SQL。\n'
    fb = str(state.get('review_feedback') or '').strip()
    review_block = f"上一轮独立复核提出的问题（请只修正被指出的问题，其余口径保持不变）：{fb}\n" if fb else ''
    selected_tables = schema_index.select_tables(_context_question(state))
    try:
        sql = _get_gen_sql_chain().invoke({
            'history_block': _history_block(state),
            'slots_block': _slots_block(state, selected_tables),
            'metric_block': _metric_block(state),
            'question':q,
            'retry_note': retry_note,
            'review_block': review_block,
            'scope_block': schema_index.tables_block(selected_tables),
        }).strip()
        sql = re.sub(r'<think>.*?</think>','',sql,flags=re.S)
        if '```' in sql:
            sql = sql.split('```')[1] if sql.count('```') >= 2 else sql.replace('```','')
        sql = ' '.join(line for line in sql.splitlines() if not line.strip().startswith('--'))
        sql = sql.strip().rstrip(';')
        low = sql.lower()
        if 'select' in low:
            sql = sql[low.index('select'):]
        sql = _normalize_quarter_sql(sql, _effective_slots(state))
    except Exception as e:
        return {'sql':'','validation': f'LLM异常（请确认 Ollama 已启动）: {e}',
                'retry_count':state.get('retry_count',0) + 1}
    return {'sql': sql,'validation':'ok',
            'retry_count': state.get('retry_count',0) + 1}
_AGG_QUESTION_RE = re.compile(r'合计|一共|总共|总计|付了多少')
_AGG_FUNC_RE = re.compile(r'\b(sum|count)\s*\(', re.I)
def validate_sql(state:FinanceState) -> dict:
    sql = state.get('sql','')
    low = sql.lower().strip()
    if not low:
        return {'validation': '模型未返回 SQL（Ollama 服务可能未启动或正在重启），请稍后重试'}
    if not low.startswith('select'):
        return {'validation': f'非 SELECT 语句，仅允许只读查询: {sql[:60]}'}
    block = find_block_keyword(low)
    if block:
        return {'validation': f'包含危险关键字 {block!r}'}
    wl = check_sql_whitelist(sql)
    if wl != 'ok':
        return {'validation': wl}
    # 聚合语义校验：汇总类问法必须用 SUM/COUNT，否则判失败触发反思重试。
    # 触发词刻意不含"累计/是多少"——"本年累计是多少"是 ytd_amount 单值 lookup，不是聚合。
    if _AGG_QUESTION_RE.search(state.get('question','')) and not _AGG_FUNC_RE.search(sql):
        return {'validation': '语义校验失败:汇总类问题必须用 SUM/COUNT 聚合,当前SQL只查明细,请重写为聚合查询'}
    # 选表范围校验：SQL 用到的表必须全部落在候选表（含主表带出的子表）内（子集校验，不是有交集就放行）
    used = schema_index.used_tables(sql)
    allowed = schema_index.allowed_tables(_context_question(state))
    if used and not used <= allowed:
        return {'validation': f'选表超出检索层候选范围:{sorted(used)};本题应优先用{sorted(allowed)},请重写SQL'}
    eff_slots = _effective_slots(state)
    quarter = eff_slots.get('quarter')
    if quarter and 'contract_tb' in used:
        expected = f"source_month = '{quarter}'"
        if not re.search(r"(?i)\bsource_month\s*=\s*'" + re.escape(quarter) + r"'", sql):
            return {'validation': f"季度过滤校验失败:本题要求 {expected}，请按 source_month 季度值重写SQL"}
    try:
        scoped = _apply_state_rbac_scope(sql, state)   # RBAC 开启时先收窄再校验（越权抛 PermissionError）
    except PermissionError as e:
        return {'validation': f'RBAC 越权拒绝: {e}'}
    if 'limit' not in low:
        scoped += ' LIMIT 50'
    try:
        with _db_cursor() as (_conn, cur):
            cur.execute('SET SESSION max_execution_time=5000')   # 查询超时护栏：单条 SQL 最多 5s
            cur.execute(scoped)
            rows = cur.fetchall()
            cols = [d[0] for d in (cur.description or [])]
        # 校验阶段已真实执行过：命中非空结果时写入缓存，run_sql 直接复用，避免同一条 SQL 执行两遍
        if rows and any(v is not None for r in rows for v in r):
            _sql_cache_put(scoped, rows, cols)
        return {'validation': 'ok'}
    except Exception as e:
        return {'validation': f'SQL执行失败: {str(e)[:120]}'}
def route_validate(state: FinanceState) -> str:
    if state.get('validation') == 'ok':
        return 'ok'
    if state.get('retry_count',0) >= 3:
        return 'fail'
    return 'retry'
# 允许从「等值」放宽为「LIKE 包含」的实体名称列（币种/状态/编号/期间等枚举列不放宽，避免口径污染）
_RELAXABLE_EQ_COLUMNS = {
    'project_name', 'contract_name', 'party_name', 'company', 'party_a', 'party_b',
    'item', 'handler', 'acceptance_unit', 'acceptor', 'changed', 'reason', 'remark',
}


def _relax_eq_filters(sql: str) -> str:
    """语义回退：实体名称列的字符串等值过滤放宽为 LIKE 包含匹配（AST 改写，不用正则）。

    只改 EQ（不会碰 != / >= / <=），字面量里的 % _ \\ 先转义再包 %...%；
    解析失败/无匹配时原样返回，由调用方再过白名单校验后才执行。
    """
    try:
        parsed = sqlglot.parse(sql, read='mysql')
    except Exception:
        return sql
    if len(parsed) != 1 or parsed[0] is None:
        return sql
    stmt = parsed[0]
    changed = False
    for eq in list(stmt.find_all(exp.EQ)):
        col, lit = eq.this, eq.expression
        if not isinstance(col, exp.Column) or not isinstance(lit, exp.Literal) or not lit.is_string:
            continue
        if str(col.name or '').lower() not in _RELAXABLE_EQ_COLUMNS:
            continue
        raw = str(lit.this)
        escaped = raw.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        eq.replace(exp.Like(this=col.copy(), expression=exp.Literal.string(f'%{escaped}%')))
        changed = True
    if not changed:
        return sql
    return stmt.sql(dialect='mysql')
# ---- 同构表重查：两张台账都有 paid_amount，但覆盖的项目/部门不重叠 ----
# 换哪张表不再硬编码：查数据字典（哪些表有该列、源表有哪些独有列），见 schema_index
def _swap_paid_table(sql: str) -> str:
    """把 paid_amount 查询换成另一张台账表（确定性，零 LLM 调用）。不适用时原样返回。"""
    low = (sql or '').lower()
    sibs = schema_index.tables_with_column('paid_amount')
    # 词边界匹配表名：contract_payment_tb 不能命中 payment_tb
    src = next((t for t in sibs if re.search(rf'(?<![a-z0-9_]){re.escape(t)}(?![a-z0-9_])', low)), '')
    if not src or not re.search(r'\bpaid_amount\b', low):
        return sql
    if len(set(re.findall(r'\b[a-z_][a-z0-9_]*_tb\b', low))) != 1:
        return sql      # 多表 JOIN 语义不同，不换表
    dst = next((t for t in sibs if t != src), '')
    if not dst:
        return sql
    if set(re.findall(r'[a-z_][a-z0-9_]*', low)) & schema_index.columns_only_in(src, dst):
        return sql      # 引用了源表独有列，换表会改变语义
    return re.sub(r'\b' + src + r'\b', dst, sql)
_SQL_CACHE = OrderedDict()   # SQL -> (ts, rows, cols)：LRU + 短 TTL 缓存，降 DB 压力/延迟
_SQL_CACHE_TTL = 300
_SQL_CACHE_MAX = int(os.getenv('CHATBI_SQL_CACHE_MAX', '128') or 128)
_SQL_CACHE_LOCK = threading.Lock()
_SQL_TIMEOUT_MS = 5000
_SQL_EVIDENCE_LIMIT = 20


def clear_sql_cache() -> None:
    """清空 SQL 结果缓存（数据重灌/测试/配置热更新时调用）。"""
    with _SQL_CACHE_LOCK:
        _SQL_CACHE.clear()


def _sql_cache_get(sql: str):
    now = time.time()
    with _SQL_CACHE_LOCK:
        item = _SQL_CACHE.get(sql)
        if not item:
            return None
        ts, rows, cols = item
        if now - ts >= _SQL_CACHE_TTL:
            _SQL_CACHE.pop(sql, None)
            return None
        _SQL_CACHE.move_to_end(sql)
        return rows, cols


def _sql_cache_put(sql: str, rows, cols) -> None:
    with _SQL_CACHE_LOCK:
        _SQL_CACHE[sql] = (time.time(), rows, cols)
        _SQL_CACHE.move_to_end(sql)
        max_size = max(1, int(_SQL_CACHE_MAX))
        while len(_SQL_CACHE) > max_size:
            _SQL_CACHE.popitem(last=False)


_PAID_CONTEXT_WORDS = ('已付', '实付', '付款', '付了', '支付', 'paid')


def _allow_table_swap(question: str) -> bool:
    """同构表自动换表只在问题明确问“已付/付款”时允许，避免泛金额问题被静默换口径。"""
    q = (question or '').lower()
    return any(w in q for w in _PAID_CONTEXT_WORDS)


def _json_safe_value(v):
    """数据库返回的 Decimal/date/datetime/bytes 等转成 JSON-safe 标量（不改变可序列化原值）"""
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if isinstance(v, (bytes, bytearray, memoryview)):
        return bytes(v).decode('utf-8', errors='replace')
    return str(v)


def _rows_preview(rows, limit: int = _SQL_EVIDENCE_LIMIT) -> list:
    """SQL 执行结果行 → JSON-safe 预览（最多 limit 行），供多 Agent 复核核对数字真值"""
    return [[_json_safe_value(v) for v in (r or ())] for r in list(rows or [])[:limit]]


def run_sql(state:FinanceState) -> dict:
    sql = state.get('sql','')
    try:
        sql = _apply_state_rbac_scope(sql, state)   # 执行前收窄（幂等：validate 已收窄过则不再重复注入）
    except PermissionError as e:
        ans = f'无法执行：{e}'
        return {'answer': ans, 'source': 'SQL-FAIL', 'sql': '',
                'sql_rows': [], 'sql_columns': [], 'sql_row_count': 0, **_turn_record(state, ans)}
    if 'limit' not in sql.lower():
        sql += ' LIMIT 50'
    relaxed = False
    swapped = False
    cached = _sql_cache_get(sql)
    if cached is not None:
        rows, cols = cached
    else:
        with _db_cursor() as (_conn, cur):
            cur.execute(f'SET SESSION max_execution_time={_SQL_TIMEOUT_MS}')   # 查询超时护栏（同 validate）
            cur.execute(sql)
            rows = cur.fetchall()
            cols = [d[0] for d in cur.description]
            # 语义自检：聚合无匹配时 MySQL 返回 1 行全 NULL（不是 0 行），0 行则多为实体名对不上或表选错；
            # ① 等值过滤放宽为 LIKE（不改口径）② 仅当问题明确问“已付/付款”时才允许同构表重查
            #    （payment_tb ↔ contract_main_tb 的 paid_amount），并标记为需人工确认口径，零额外 LLM 调用
            if (not rows) or all(v is None for r in rows for v in r):
                candidates = [(_relax_eq_filters(sql), False)]
                if _allow_table_swap(state.get('question', '')):
                    candidates += [
                        (_swap_paid_table(sql), True),
                        (_swap_paid_table(_relax_eq_filters(sql)), True),
                    ]
                tried = set()
                for alt, is_swap in candidates:
                    if alt == sql or alt in tried:
                        continue
                    tried.add(alt)
                    # 回退改写后的 SQL 必须重新过白名单与危险词校验（防校验后篡改 / 解析器差异）
                    if find_block_keyword(alt) or check_sql_whitelist(alt) != 'ok':
                        continue
                    try:
                        cur.execute(alt)
                        rows2 = cur.fetchall()
                    except Exception:
                        continue   # 候选改写执行失败：跳过，继续下一个候选，不中断主流程
                    if rows2 and any(v is not None for r in rows2 for v in r):
                        rows, cols, sql, relaxed, swapped = (
                            rows2, [d[0] for d in cur.description], alt, True, is_swap)
                        break
        if rows and any(v is not None for r in rows for v in r):
            _sql_cache_put(sql, rows, cols)
    # 放宽后仍全为 NULL（聚合值不存在匹配）→ 按 0 行诚实返回，不展示无意义表头
    empty_evidence = {'sql_rows': [], 'sql_columns': [str(c) for c in (cols or [])], 'sql_row_count': 0}
    if rows and all(v is None for r in rows for v in r):
        ans = '未查询到满足条件的记录。若问题带金额/条件过滤，可能查询条件过严，可放宽或换种问法。'
        return {'answer': ans, 'source': 'SQL查询0行', 'sql': sql, **empty_evidence, **_turn_record(state, ans)}
    if not rows:
        ans = '未查询到满足条件的记录。若问题带金额/条件过滤，可能查询条件过严，可放宽或换种问法。'
        return {'answer': ans, 'source':'SQL查询0行', **empty_evidence, **_turn_record(state, ans)}
    if swapped:
        src = f'SQL查询 {len(rows)} 行(同构表回退·口径需确认)'
        fallback_meta = {
            'type': 'table_swap',
            'requires_confirmation': True,
            'note': '0 行后切换到同构表重查，口径可能与原表不同，请人工确认；实际执行 SQL 见 sql 字段',
        }
    else:
        src = f'SQL查询 {len(rows)} 行' + ('(模糊回退)' if relaxed else '')
        fallback_meta = ({'type': 'like_relax', 'requires_confirmation': False}
                         if relaxed else None)
    evidence = {'sql_rows': _rows_preview(rows), 'sql_columns': [str(c) for c in cols],
                'sql_row_count': len(rows)}
    # 单行单列（SUM/COUNT/MAX 等聚合）→ 只给数值，不把 SQL 表达式当答案表头展示
    if len(rows) == 1 and len(cols) == 1:
        ans = str(rows[0][0])
        out = {'answer': clamp(ans, 6000), 'source': src, **evidence, **_turn_record(state, ans)}
        if relaxed:
            out['sql'] = sql
        if fallback_meta:
            out['fallback'] = fallback_meta
        return out
    sep = '|'.join(cols)
    lines = [sep]
    for r in rows[:_SQL_EVIDENCE_LIMIT]:
        lines.append('|'.join(str(x) if x is not None else '' for x in r))
    ans = '\n'.join(lines)
    if len(rows) > _SQL_EVIDENCE_LIMIT:
        ans += (f'\n（提示：共查询到 {len(rows)} 行，仅展示前 {_SQL_EVIDENCE_LIMIT} 行；'
                f'如需查看全部，请缩小查询范围或导出明细。）')
    out = {'answer': clamp(ans, 6000), 'source': src, **evidence, **_turn_record(state, ans)}
    if relaxed:
        out['sql'] = sql   # 回退后前端展示实际执行的 SQL
    if fallback_meta:
        out['fallback'] = fallback_meta
    return out

def sql_fail(state: FinanceState) -> dict:
    err = state.get("validation", "")
    if state.get('intent') == 'blocked' or '写操作' in err or '敏感' in err:
        if '元数据' in err or '敏感' in err:
            ans = f'无法执行：本系统不开放数据库元数据或敏感信息查询，仅支持业务数据只读查询。{err}'
        else:
            ans = f'无法执行：本系统仅支持只读查询（SELECT），不支持改/删/插/清空数据。{err}'
    else:
        ans = f'无法生成有效查询，请换种问法。最近错误：{err}'
    return {'answer': ans, 'source': 'SQL-FAIL', 'sql': '',
            'sql_rows': [], 'sql_columns': [], 'sql_row_count': 0, **_turn_record(state, ans)}

def chat_reply(state:FinanceState) -> dict:
    q = state['question']
    try:
        ans = _get_chat_chain().invoke({'history_block': _history_block(state),'question': q})
    except Exception:
        ans = '你好！我是财务智能助手，可帮你查询合同/收付款/财务三表数据或了解制度口径。'
    return {'answer': clamp(ans),'source':'闲聊', 'sql': '', **_turn_record(state, ans)}
def build_graph():
    g = StateGraph(FinanceState)
    g.add_node('classify',classify)
    g.add_node('rag',rag_answer)
    g.add_node('gen_sql',gen_sql)
    g.add_node('validate',validate_sql)
    g.add_node('run_sql',run_sql)
    g.add_node('fail',sql_fail)
    g.add_node('chat',chat_reply)
    g.add_node('clarify',clarify_node)
    g.add_node('rule',approval_node)
    g.add_edge(START,'classify')
    g.add_conditional_edges('classify',route_after_classify,
                            {'rag':'rag','sql':'gen_sql','chat':'chat','clarify':'clarify','rule':'rule','fail':'fail'})
    g.add_edge('clarify',END)
    g.add_edge('rule',END)
    g.add_edge('rag',END)
    g.add_edge('chat',END)
    g.add_edge('gen_sql','validate')
    g.add_conditional_edges('validate',route_validate,{'ok':'run_sql','retry':'gen_sql','fail':'fail'})
    g.add_edge('run_sql',END)
    g.add_edge('fail',END)
    return g.compile(checkpointer=_make_checkpointer())


def _make_checkpointer():
    # 会话检查点后端：默认 sqlite（旧行为不变）；CHATBI_CHECKPOINT_BACKEND=mysql 时多实例共享 MySQL
    backend = str(getattr(settings, 'CHECKPOINT_BACKEND', 'sqlite') or 'sqlite').strip().lower()
    if backend == 'mysql':
        # 初始化/建表失败直接抛错，不静默降级 MemorySaver（否则多副本会话状态不一致且重启丢会话）
        from checkpoint_store import MySQLCheckpointSaver
        try:
            return MySQLCheckpointSaver()
        except Exception as exc:
            raise RuntimeError(f'CHATBI_CHECKPOINT_BACKEND=mysql 检查点初始化失败: {exc}') from exc
    if backend != 'sqlite':
        raise ValueError(f'未知 CHATBI_CHECKPOINT_BACKEND: {backend!r}（仅支持 sqlite / mysql）')
    # 默认：SqliteSaver（重启不丢多轮记忆）；不可用时退回 MemorySaver（保持旧行为）
    try:
        import os, sqlite3
        from langgraph.checkpoint.sqlite import SqliteSaver
        os.makedirs(os.path.dirname(STATE_DB) or '.', exist_ok=True)
        conn = sqlite3.connect(STATE_DB, check_same_thread=False)
        return SqliteSaver(conn)
    except Exception:
        return MemorySaver()
_LAZY_ATTRS = {
    'llm': _get_llm,
    'intent_llm': _get_intent_llm,
    'gen_sql_chain': _get_gen_sql_chain,
    'rag_chain': _get_rag_chain,
    'chat_chain': _get_chat_chain,
    'embeddings': _get_embeddings,
}


def __getattr__(name):
    """模块属性兼容：首次访问 graph.llm / graph.rag_chain / graph.store / graph.VECTOR_OK 时才初始化"""
    if name in _LAZY_ATTRS:
        return _LAZY_ATTRS[name]()
    if name in ('store', 'VECTOR_OK', 'VECTOR_BACKEND'):
        _ensure_vector_store()
        return globals()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


if __name__ == '__main__':
    app = build_graph()
    app.get_graph().print_ascii()
    print('=' * 50)
    demos = ['天晟2026年二季度有哪些服务类收款合同？税额合计多少？',
        '2026年8月资产负债表营业总收入本年累计是多少？',
        '对甲签证为什么要三方确认？',
        '你好',
        '上月提醒我财务数据有误',]
    for q in demos:
        print(f'\n>>> question: {q}')
        cfg ={'configurable': {'thread_id': 'demo-1'}}
        out = app.invoke({'question': q},config= cfg)
        print(f'[意图] {out["intent"]}')
        print(f'[来源] {out["source"]}')
        print(f'[答案] {str(out["answer"])[:400]} ')