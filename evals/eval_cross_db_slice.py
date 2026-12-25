# -*- coding: utf-8 -*-
"""CHATBI 跨库最小竖切片（xdb_retail_slice_v1）

目的：换一套全新业务库（零售门店经营，3 张表；表名/列名/期间字段与 finance_chatbi 不同），
用 20 条零 few-shot 问题量出 NL2SQL 的跨库泛化真实水位，避免只看同库 95%+。

口径：
  - 新库 chatbi_xdb_retail：store_sales_tb / store_cost_tb / supplier_contract_tb；
  - 20 题全部为新库问题，题面与 200/118/20 题零重复；
  - 锚点由只读 ref_sql 打真实 MySQL 校准；
  - 零 few-shot：prompt 不含任何示例 SQL，仅给表结构、字段含义与取值说明；
  - 复用主链路同一模型配置（graph._get_llm，默认 qwen3:8b）与同样的只读 SQL 护栏思路；
  - 只做最小竖切片：不启用演示库的指标字典/槽位/季度归一化/同构表换表等特判；
  - 报告单独归档，不混入主评测/回归集口径。

用法：
  python evals/eval_cross_db_slice.py --init-db   # 建库建表灌数（幂等）
  python evals/eval_cross_db_slice.py --verify    # 校验题面、ref_sql、锚点
  python evals/eval_cross_db_slice.py --run       # 零 few-shot 跑 20 题并写报告
  python evals/eval_cross_db_slice.py --run --limit 3
"""
from __future__ import annotations

import os as _os
import sys as _sys

_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)

import argparse
import json
import os
import re
import sys
import time

sys.stdout.reconfigure(encoding='utf-8')

import pymysql
import sqlglot
from sqlglot import exp

import settings

DATASET_PATH = os.path.join(
    _ROOT, 'knowledge_assets', 'cross_db', 'xdb_retail_slice_v1.json')
REPORT_PATH = os.path.join(
    _ROOT, 'reports', 'archive', '2026-12-25', 'eval_cross_db_slice.txt')

BLOCKED_WORDS = {
    'insert', 'update', 'delete', 'drop', 'alter', 'truncate', 'create', 'grant',
    'revoke', 'call', 'set', 'rename', 'replace', 'load', 'outfile', 'dumpfile',
}
BLOCKED_FUNCS = {
    'sleep', 'benchmark', 'load_file', 'get_lock', 'release_lock', 'is_free_lock',
    'is_used_lock', 'master_pos_wait', 'user', 'current_user', 'session_user',
    'system_user', 'database', 'schema', 'current_schema', 'version',
    'current_version', 'connection_id', 'uuid', 'uuid_short', 'password',
    'random_bytes', 'aes_encrypt', 'aes_decrypt', 'md5', 'sha1', 'sha2',
}
SYSTEM_DBS = {'mysql', 'information_schema', 'performance_schema', 'sys'}


def load_dataset(path: str = DATASET_PATH) -> dict:
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def _db_conn(database: str | None = None):
    cfg = dict(settings.DB)
    if database is not None:
        cfg['database'] = database
    else:
        cfg.pop('database', None)
    cfg.setdefault('charset', 'utf8mb4')
    return pymysql.connect(**cfg, autocommit=True,
                           connect_timeout=10, read_timeout=30, write_timeout=30)


def init_db(data: dict) -> None:
    dbname = data['database']
    conn = _db_conn(None)
    try:
        with conn.cursor() as cur:
            cur.execute(f'CREATE DATABASE IF NOT EXISTS `{dbname}` DEFAULT CHARSET utf8mb4')
            conn.select_db(dbname)
            for table in data['tables']:
                cur.execute(f"DROP TABLE IF EXISTS `{table['name']}`")
                cur.execute(table['ddl'])
                rows = table.get('rows') or []
                if rows:
                    ph = ','.join(['%s'] * len(rows[0]))
                    cur.executemany(
                        f"INSERT INTO `{table['name']}` VALUES ({ph})", rows)
        print(f"[init-db] {dbname}: {len(data['tables'])} 张表，"
              f"{sum(len(t.get('rows') or []) for t in data['tables'])} 行")
    finally:
        conn.close()


def _schema_index(data: dict):
    tables = set()
    columns = set()
    for t in data['tables']:
        name = t['name'].lower()
        tables.add(name)
        # 从 DDL 取列名（sqlglot 解析 CREATE TABLE）
        parsed = sqlglot.parse_one(t['ddl'], read='mysql')
        for col in parsed.find_all(exp.ColumnDef):
            columns.add(col.name.lower())
    return tables, columns


def validate_xdb_sql(sql: str, data: dict) -> str:
    """跨库最小 SQL 护栏：单条只读 SELECT + 新库表/列白名单 + 危险函数拒绝。"""
    raw = (sql or '').strip()
    if not raw:
        return '空 SQL'
    raw = raw.rstrip(';').strip()
    low = raw.lower()
    for token in re.findall(r'[a-z_][a-z0-9_]*', low):
        if token in BLOCKED_WORDS:
            return f'包含危险关键字 {token!r}'
    try:
        parsed = sqlglot.parse(raw, read='mysql')
    except Exception as e:
        return f'SQL 解析失败: {e}'
    if len(parsed) != 1 or parsed[0] is None:
        return '只允许单条 SQL'
    stmt = parsed[0]
    if not isinstance(stmt, (exp.Select, exp.Union)):
        return '只允许 SELECT 查询'
    allowed_tables, allowed_cols = _schema_index(data)
    aliases = set()
    for alias in stmt.find_all(exp.Alias):
        if alias.alias:
            aliases.add(str(alias.alias).lower())
    for cte in stmt.find_all(exp.CTE):
        if cte.alias:
            aliases.add(str(cte.alias).lower())
    for tbl in stmt.find_all(exp.Table):
        name = (tbl.name or '').lower()
        db = (tbl.db or '').lower()
        cat = (tbl.catalog or '').lower()
        if db in SYSTEM_DBS or cat in SYSTEM_DBS:
            return f'禁止访问系统库: {db or cat}'
        if db and db != str(data['database']).lower():
            return f'禁止跨库引用: {db}.{name}'
        if name and name not in allowed_tables:
            return f'表不在跨库切片白名单: {name}'
    for func in stmt.find_all(exp.Func):
        fname = str(getattr(func, 'name', '') or func.sql_name() or '').lower()
        if fname in BLOCKED_FUNCS:
            return f'禁止危险函数: {fname}'
    for col in stmt.find_all(exp.Column):
        cname = (col.name or '').lower()
        if not cname:
            continue
        if cname in allowed_cols or cname in aliases:
            continue
        return f'列不在跨库切片白名单: {cname}'
    return 'ok'


def _schema_block(data: dict) -> str:
    lines = []
    lines.append('store_sales_tb(门店销售): 列[sale_no, store_name, city, category, '
                 'period_label, revenue_amount, refund_amount, order_count]')
    lines.append('  - store_name 取值: 上海静安店 / 北京朝阳店 / 深圳南山店；'
                 'city 取值: 上海 / 北京 / 深圳')
    lines.append('  - category 取值: 生鲜 / 日用 / 家电；'
                 'period_label 取值: 2026Q1 / 2026Q2（2026年第一季度=2026Q1，第二季度=2026Q2）')
    lines.append('  - revenue_amount=营业收入，refund_amount=退款金额，order_count=订单数')
    lines.append('store_cost_tb(门店费用): 列[cost_no, store_name, city, cost_type, '
                 'period_label, cost_amount, approved]')
    lines.append('  - cost_type 取值: 房租 / 人工 / 营销；'
                 'approved: 1=已审批，0=未审批')
    lines.append('  - store_name / city / period_label 取值同上')
    lines.append('supplier_contract_tb(供应商合同): 列[contract_no, supplier_name, '
                 'category, sign_date, contract_amount, paid_amount, status]')
    lines.append('  - category 取值: 食材 / 包装 / 设备；'
                 'status 取值: 执行中 / 已完成 / 已终止')
    lines.append('  - contract_amount=合同金额，paid_amount=已付款金额')
    return '\n'.join(lines)


def build_prompt(question: str, data: dict, feedback: str = '') -> str:
    fb = f'\n上次错误：{feedback}\n请修正后只输出一条 SELECT。' if feedback else ''
    return (
        '你是 MySQL 只读 SQL 生成器。只输出一条可直接执行的 SELECT 语句，'
        '禁止解释、禁止 markdown 代码块、禁止分号、禁止额外文字。\n'
        '【表结构】\n' + _schema_block(data) + '\n'
        '【规则】\n'
        '1. 仅允许 SELECT；表名和列名必须与上面完全一致，禁止臆造表/列。\n'
        '2. 汇总用 SUM/COUNT/AVG；问“最高/最多/哪个”先按对象 GROUP BY，'
        '再 ORDER BY 聚合值 DESC LIMIT 1。\n'
        '3. 期间过滤用 period_label=\'2026Q1\'（2026年第一季度）或 \'2026Q2\'（2026年第二季度）。\n'
        '4. 问“已审批”用 approved=1；问“执行中/已完成/已终止”用 status 等值过滤。\n'
        '5. 问“多多少/差额”用两个标量子查询相减，或按同一维度聚合后相减。\n'
        f'问题：{question}{fb}\n答：'
    )


def _strip_sql(text: str) -> str:
    s = str(text or '')
    if '</think>' in s:
        s = s.split('</think>')[-1]
    elif '<think>' in s:
        s = s.replace('<think>', ' ')
    s = s.strip()
    s = re.sub(r'^```[a-zA-Z0-9_-]*\s*', '', s)
    s = re.sub(r'\s*```$', '', s).strip()
    low = s.lower()
    if 'select' in low:
        s = s[low.index('select'):]
    s = s.split(';')[0].strip()
    return s


def _execute(conn, sql: str):
    with conn.cursor() as cur:
        cur.execute('SET SESSION max_execution_time=5000')
        cur.execute(sql)
        rows = cur.fetchall()
        cols = [d[0] for d in (cur.description or [])]
    if len(rows) == 1 and len(cols) == 1:
        val = rows[0][0]
        return '' if val is None else str(val)
    if not rows:
        return ''
    lines = ['|'.join(str(c) for c in cols)]
    for r in rows[:50]:
        lines.append('|'.join('' if v is None else str(v) for v in r))
    return '\n'.join(lines)


def _existing_questions() -> set[str]:
    qs = set()
    try:
        import eval_bench
        qs |= {it['question'] for it in eval_bench.build_items()}
    except Exception:
        pass
    try:
        import eval_set
        qs |= {row[0] for row in eval_set.QAS_ALL}
    except Exception:
        pass
    try:
        import graph
        qs |= {e['q'] for e in graph.sql_examples}
    except Exception:
        pass
    return qs


def verify(data: dict) -> list[str]:
    errors = []
    existing = _existing_questions()
    seen = set()
    conn = _db_conn(data['database'])
    try:
        with conn.cursor() as cur:
            cur.execute('SHOW TABLES')
            tables = {str(r[0]) for r in cur.fetchall()}
            expected_tables = {t['name'] for t in data['tables']}
            if not expected_tables <= tables:
                errors.append(f'表缺失: {sorted(expected_tables - tables)}')
            for it in data['questions']:
                q = it['question']
                if q in existing:
                    errors.append(f'{it["id"]} 题面与现有题重复: {q}')
                if q in seen:
                    errors.append(f'{it["id"]} 题面在本集内重复: {q}')
                seen.add(q)
                sql = it['ref_sql']
                v = validate_xdb_sql(sql, data)
                if v != 'ok':
                    errors.append(f'{it["id"]} ref_sql 护栏不通过: {v} | {sql}')
                    continue
                try:
                    cur.execute(sql)
                    rows = cur.fetchall()
                except Exception as e:
                    errors.append(f'{it["id"]} ref_sql 执行失败: {e}')
                    continue
                ans = ' '.join(str(v) for row in rows for v in row)
                import eval_bench
                if not rows or not eval_bench.anchors_hit(ans, it['anchors']):
                    errors.append(f'{it["id"]} 锚点未命中: anchors={it["anchors"]} rows={rows}')
    finally:
        conn.close()
    return errors


def run(data: dict, limit: int = 0, max_attempts: int = 3) -> dict:
    import graph
    import eval_bench

    llm = graph._get_llm()
    conn = _db_conn(data['database'])
    items = data['questions'][:limit] if limit else data['questions']
    results = []
    started = time.time()
    try:
        for idx, it in enumerate(items, 1):
            q = it['question']
            feedback = ''
            attempts = 0
            final_sql = ''
            final_answer = ''
            error = ''
            passed = False
            first_attempt_passed = False
            for attempt in range(1, max_attempts + 1):
                attempts = attempt
                prompt = build_prompt(q, data, feedback=feedback)
                try:
                    resp = llm.invoke(prompt)
                    text = getattr(resp, 'content', resp)
                except Exception as e:
                    error = f'LLM 调用失败: {e}'
                    break
                sql = _strip_sql(text)
                final_sql = sql
                verdict = validate_xdb_sql(sql, data)
                if verdict != 'ok':
                    error = verdict
                    feedback = verdict
                    continue
                try:
                    answer = _execute(conn, sql)
                except Exception as e:
                    error = f'SQL 执行失败: {e}'
                    feedback = error
                    continue
                final_answer = answer
                passed = bool(answer) and eval_bench.anchors_hit(answer, it['anchors'])
                if attempt == 1:
                    first_attempt_passed = passed
                if passed:
                    error = ''
                    break
                error = f'答案未命中锚点: expected={it["anchors"]} got={answer[:200]}'
                feedback = error
            rec = {
                'id': it['id'], 'question': q, 'anchors': it['anchors'],
                'ref_sql': it['ref_sql'], 'ref_answer': it.get('ref_answer', ''),
                'generated_sql': final_sql, 'answer': final_answer,
                'passed': passed, 'first_attempt_passed': first_attempt_passed,
                'attempts': attempts, 'error': error,
            }
            results.append(rec)
            flag = 'PASS' if passed else 'FAIL'
            print(f'[{flag}] {it["id"]} {q} | attempts={attempts} | answer={final_answer[:80]!r} | err={error[:120]}')
    finally:
        conn.close()
    total = len(results)
    passed_n = sum(1 for r in results if r['passed'])
    first_n = sum(1 for r in results if r['first_attempt_passed'])
    summary = {
        'dataset_version': data['dataset_version'],
        'database': data['database'],
        'total': total,
        'passed': passed_n,
        'accuracy': round(passed_n / total, 4) if total else 0.0,
        'first_attempt_passed': first_n,
        'first_attempt_accuracy': round(first_n / total, 4) if total else 0.0,
        'duration_seconds': round(time.time() - started, 2),
        'results': results,
    }
    return summary


def write_report(summary: dict) -> str:
    os.makedirs(os.path.dirname(REPORT_PATH), exist_ok=True)
    lines = [
        '# CHATBI 跨库最小竖切片 · 零 few-shot 结果',
        f"dataset_version: {summary['dataset_version']}",
        f"database: {summary['database']}",
        f"questions: {summary['total']}",
        f"passed: {summary['passed']}/{summary['total']} = {summary['accuracy'] * 100:.1f}%",
        f"first_attempt_passed: {summary['first_attempt_passed']}/{summary['total']} = {summary['first_attempt_accuracy'] * 100:.1f}%",
        f"duration_seconds: {summary['duration_seconds']}",
        '口径: 全新零售库 3 张表；零 few-shot（prompt 无示例 SQL）；锚点由 ref_sql 打真实 MySQL 校准；不启用演示库指标/槽位/季度/换表特判。',
        '',
        '| id | 结果 | 首次 | 尝试 | 问题 | 锚点 | 模型答案 | 生成 SQL / 错误 |',
        '|---|---|---|---|---|---|---|---|',
    ]
    for r in summary['results']:
        ans = str(r['answer']).replace('|', '\\|').replace('\n', ' ')[:120]
        sql = (r['generated_sql'] or '').replace('|', '\\|').replace('\n', ' ')[:220]
        err = (r['error'] or '').replace('|', '\\|').replace('\n', ' ')[:160]
        lines.append(
            f"| {r['id']} | {'PASS' if r['passed'] else 'FAIL'} | "
            f"{'Y' if r['first_attempt_passed'] else 'N'} | {r['attempts']} | "
            f"{r['question']} | {r['anchors']} | {ans} | {sql}{(' / ' + err) if err else ''} |")
    with open(REPORT_PATH, 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(lines) + '\n')
    return REPORT_PATH


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='CHATBI 跨库最小竖切片（零 few-shot）')
    ap.add_argument('--init-db', action='store_true', help='建库建表灌数（幂等）')
    ap.add_argument('--verify', action='store_true', help='校验题面/ref_sql/锚点')
    ap.add_argument('--run', action='store_true', help='零 few-shot 跑题并写报告')
    ap.add_argument('--limit', type=int, default=0, help='只跑前 N 题（冒烟用）')
    ap.add_argument('--max-attempts', type=int, default=3, help='单题最多生成次数（默认 3）')
    args = ap.parse_args(argv)
    data = load_dataset()
    if args.init_db:
        init_db(data)
    if args.verify:
        errors = verify(data)
        if errors:
            print('[verify] FAIL')
            for e in errors:
                print(' -', e)
            return 1
        print(f"[verify] PASS：{len(data['questions'])} 题，题面零重复，ref_sql 可执行且锚点命中")
    if args.run:
        # 确保库存在（幂等）
        init_db(data)
        summary = run(data, limit=args.limit, max_attempts=args.max_attempts)
        path = write_report(summary)
        print(f"\n[run] {summary['passed']}/{summary['total']} = {summary['accuracy'] * 100:.1f}% "
              f"(first={summary['first_attempt_passed']}/{summary['total']} = "
              f"{summary['first_attempt_accuracy'] * 100:.1f}%)")
        print(f'[report] {path}')
        return 0 if summary['passed'] == summary['total'] else 1
    if not (args.init_db or args.verify or args.run):
        ap.print_help()
    return 0


if __name__ == '__main__':
    sys.exit(main())
