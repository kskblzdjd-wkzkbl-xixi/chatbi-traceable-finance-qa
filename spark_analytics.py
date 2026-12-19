# -*- coding: utf-8 -*-
# spark_analytics.py — Spark SQL 离线分析任务（不是 ETL 管道：只有 Spark SQL 加工 + 结果写回）
# 作用：对合同台账做离线预计算，产出 2 张分析结果表，供在线合同审查 Agent 读取（缺表自动回退明细层）
#   1) spark_contract_metrics  ：每份合同一行的指标 + 风险标记（join/聚合/条件表达式）
#   2) spark_project_summary   ：按项目汇总的收付/风险指标
# 运行：python spark_analytics.py（PySpark local[*]，约 15-25s）
# 设计说明：
#   - 为什么用 Spark：练习/巩固 Spark SQL（多表 join、GROUP BY 聚合、CASE WHEN 特征标记），
#     在线服务只读结果表，不把 Spark 放进请求链路（延迟不可控）；
#   - 只读写 MySQL（PyMySQL），不落本地文件，避免 Windows 缺 winutils 的 Hadoop 文件系统问题。
import os
import sys
import time
from datetime import datetime
from decimal import Decimal

sys.stdout.reconfigure(encoding='utf-8')

import pymysql

from settings import DB

BATCH = datetime.now().strftime('%Y%m%d%H%M%S')

CONTRACT_COLS = [
    'contract_no', 'contract_name', 'project_name', 'company', 'contract_type',
    'contract_amount', 'settlement_amount', 'paid_amount', 'payable_unpaid',
    'received_amount', 'receivable_unpaid', 'sign_date', 'handler', 'dept', 'change_count',
    'change_sum', 'acceptance_count', 'latest_acceptance_date',
    'pay_stage_count', 'pay_stage_sum', 'payment_max_single', 'payment_over_limit_count',
    'receive_stage_count', 'receive_stage_sum', 'change_ratio', 'paid_ratio',
    'flag_acceptance_missing', 'flag_over_settlement', 'flag_change_frequent',
    'flag_change_ratio_high', 'flag_payment_over_limit', 'flag_approval_escalation',
    'flag_pay_mismatch',
]
CONTRACT_DDL = """
CREATE TABLE IF NOT EXISTS spark_contract_metrics (
  contract_no VARCHAR(64) PRIMARY KEY,
  contract_name VARCHAR(255),
  project_name VARCHAR(255),
  company VARCHAR(64),
  contract_type VARCHAR(32),
  contract_amount DECIMAL(18,2),
  settlement_amount DECIMAL(18,2),
  paid_amount DECIMAL(18,2),
  payable_unpaid DECIMAL(18,2),
  received_amount DECIMAL(18,2),
  receivable_unpaid DECIMAL(18,2),
  sign_date VARCHAR(32),
  handler VARCHAR(64),
  dept VARCHAR(64),
  change_count INT,
  change_sum DECIMAL(18,2),
  acceptance_count INT,
  latest_acceptance_date VARCHAR(32),
  pay_stage_count INT,
  pay_stage_sum DECIMAL(18,2),
  payment_max_single DECIMAL(18,2),
  payment_over_limit_count INT,
  receive_stage_count INT,
  receive_stage_sum DECIMAL(18,2),
  change_ratio DECIMAL(10,4),
  paid_ratio DECIMAL(10,4),
  flag_acceptance_missing TINYINT,
  flag_over_settlement TINYINT,
  flag_change_frequent TINYINT,
  flag_change_ratio_high TINYINT,
  flag_payment_over_limit TINYINT,
  flag_approval_escalation TINYINT,
  flag_pay_mismatch TINYINT,
  etl_batch VARCHAR(32)
) COMMENT='Spark SQL 离线分析：合同指标与风险标记'
"""
PROJECT_COLS = [
    'project_name', 'contract_count', 'contract_sum', 'paid_sum', 'payable_sum',
    'received_sum', 'receivable_sum', 'change_sum', 'acceptance_missing_cnt',
    'payment_over_limit_cnt', 'avg_paid_ratio', 'etl_batch',
]
PROJECT_DDL = """
CREATE TABLE IF NOT EXISTS spark_project_summary (
  project_name VARCHAR(255) PRIMARY KEY,
  contract_count INT,
  contract_sum DECIMAL(18,2),
  paid_sum DECIMAL(18,2),
  payable_sum DECIMAL(18,2),
  received_sum DECIMAL(18,2),
  receivable_sum DECIMAL(18,2),
  change_sum DECIMAL(18,2),
  acceptance_missing_cnt INT,
  payment_over_limit_cnt INT,
  avg_paid_ratio DECIMAL(10,4),
  etl_batch VARCHAR(32)
) COMMENT='Spark SQL 离线分析：项目级收付款汇总'
"""


def _q(sql: str) -> list:
    conn = pymysql.connect(**DB)
    try:
        cur = conn.cursor(pymysql.cursors.DictCursor)
        cur.execute(sql)
        rows = cur.fetchall()
        cur.close()
        return [{k: (float(v) if isinstance(v, Decimal) else v) for k, v in r.items()} for r in rows]
    finally:
        conn.close()


def _ensure_tables():
    conn = pymysql.connect(**DB)
    try:
        cur = conn.cursor()
        cur.execute(CONTRACT_DDL)
        cur.execute(PROJECT_DDL)
        conn.commit()
        cur.close()
    finally:
        conn.close()


def _write_table(table: str, cols: list, rows: list):
    conn = pymysql.connect(**DB)
    try:
        cur = conn.cursor()
        cur.execute(f'DELETE FROM {table}')
        if rows:
            col_sql = ','.join(cols)
            ph = ','.join(['%s'] * len(cols))
            cur.executemany(f'INSERT INTO {table} ({col_sql}) VALUES ({ph})',
                            [tuple(r.get(c) for c in cols) for r in rows])
        conn.commit()
        cur.close()
    finally:
        conn.close()


METRICS_SQL = """
SELECT
  m.contract_no, m.contract_name, m.project_name, m.company, m.contract_type,
  ROUND(m.contract_amount, 2) AS contract_amount,
  ROUND(m.settlement_amount, 2) AS settlement_amount,
  ROUND(m.paid_amount, 2) AS paid_amount,
  ROUND(m.payable_unpaid, 2) AS payable_unpaid,
  ROUND(m.received_amount, 2) AS received_amount,
  ROUND(m.receivable_unpaid, 2) AS receivable_unpaid,
  m.sign_date, m.handler, m.dept,
  CAST(COALESCE(ch.change_rows, 0) AS INT) AS change_count,
  ROUND(COALESCE(ch.change_sum, 0), 2) AS change_sum,
  CAST(COALESCE(ac.acceptance_count, 0) AS INT) AS acceptance_count,
  ac.latest_acceptance_date,
  CAST(COALESCE(pay.pay_stage_count, 0) AS INT) AS pay_stage_count,
  ROUND(COALESCE(pay.pay_stage_sum, 0), 2) AS pay_stage_sum,
  ROUND(COALESCE(pay.payment_max_single, 0), 2) AS payment_max_single,
  CAST(COALESCE(pay.payment_over_limit_count, 0) AS INT) AS payment_over_limit_count,
  CAST(COALESCE(rec.receive_stage_count, 0) AS INT) AS receive_stage_count,
  ROUND(COALESCE(rec.receive_stage_sum, 0), 2) AS receive_stage_sum,
  CASE WHEN m.contract_amount > 0 THEN ROUND(COALESCE(ch.change_sum, 0) / m.contract_amount, 4) ELSE 0 END AS change_ratio,
  CASE WHEN m.contract_amount > 0 THEN ROUND(m.paid_amount / m.contract_amount, 4) ELSE 0 END AS paid_ratio,
  CASE WHEN (m.paid_amount > 0 OR COALESCE(pay.pay_stage_sum, 0) > 0)
            AND COALESCE(ac.acceptance_count, 0) = 0 THEN 1 ELSE 0 END AS flag_acceptance_missing,
  CASE WHEN m.settlement_amount > 0 AND m.paid_amount > m.settlement_amount + 0.01
       THEN 1 ELSE 0 END AS flag_over_settlement,
  CASE WHEN COALESCE(ch.change_rows, 0) >= 2 THEN 1 ELSE 0 END AS flag_change_frequent,
  CASE WHEN m.contract_amount > 0 AND COALESCE(ch.change_sum, 0) / m.contract_amount >= 0.10
       THEN 1 ELSE 0 END AS flag_change_ratio_high,
  CASE WHEN COALESCE(pay.payment_over_limit_count, 0) > 0 THEN 1 ELSE 0 END AS flag_payment_over_limit,
  CASE WHEN COALESCE(ch.change_rows, 0) > 0 AND m.contract_amount > 0
            AND m.contract_amount <= 500000 AND m.contract_amount + COALESCE(ch.change_sum, 0) > 500000
       THEN 1 ELSE 0 END AS flag_approval_escalation,
  CASE WHEN m.paid_amount > 0 AND COALESCE(pay.pay_stage_sum, 0) > 0
            AND ABS(m.paid_amount - pay.pay_stage_sum) > 0.01 THEN 1 ELSE 0 END AS flag_pay_mismatch
FROM v_main m
LEFT JOIN (
  SELECT contract_no,
         COUNT(*) AS change_rows,
         SUM(COALESCE(change_amount, 0)) AS change_sum
  FROM contract_change GROUP BY contract_no
) ch ON m.contract_no = ch.contract_no
LEFT JOIN (
  SELECT contract_no,
         COUNT(*) AS acceptance_count,
         MAX(acceptance_date) AS latest_acceptance_date
  FROM contract_acceptance GROUP BY contract_no
) ac ON m.contract_no = ac.contract_no
LEFT JOIN (
  SELECT contract_no,
         COUNT(*) AS pay_stage_count,
         SUM(COALESCE(pay_amount, 0)) AS pay_stage_sum,
         MAX(pay_amount) AS payment_max_single,
         SUM(CASE WHEN pay_amount > 500000 THEN 1 ELSE 0 END) AS payment_over_limit_count
  FROM contract_pay_stage GROUP BY contract_no
) pay ON m.contract_no = pay.contract_no
LEFT JOIN (
  SELECT contract_no,
         COUNT(*) AS receive_stage_count,
         SUM(COALESCE(receive_amount, 0)) AS receive_stage_sum
  FROM contract_receive_stage GROUP BY contract_no
) rec ON m.contract_no = rec.contract_no
ORDER BY m.contract_no
"""

PROJECT_SQL = """
SELECT
  project_name,
  COUNT(*) AS contract_count,
  ROUND(SUM(contract_amount), 2) AS contract_sum,
  ROUND(SUM(paid_amount), 2) AS paid_sum,
  ROUND(SUM(payable_unpaid), 2) AS payable_sum,
  ROUND(SUM(received_amount), 2) AS received_sum,
  ROUND(SUM(receivable_unpaid), 2) AS receivable_sum,
  ROUND(SUM(change_sum), 2) AS change_sum,
  CAST(SUM(flag_acceptance_missing) AS INT) AS acceptance_missing_cnt,
  CAST(SUM(flag_payment_over_limit) AS INT) AS payment_over_limit_cnt,
  ROUND(AVG(paid_ratio), 4) AS avg_paid_ratio
FROM v_contract_metrics
GROUP BY project_name
ORDER BY project_name
"""


def run():
    t0 = time.time()
    _ensure_tables()

    # 1) 从 MySQL 读业务表（小数据；用 PyMySQL 读进来交给 Spark，避免 JDBC jar 依赖）
    main = _q("SELECT contract_no, contract_name, project_name, company, contract_type, "
              "contract_amount, settlement_amount, paid_amount, payable_unpaid, "
              "received_amount, receivable_unpaid, sign_date, handler, dept, change_count "
              "FROM contract_main_tb")
    changes = _q("SELECT contract_no, change_amount FROM contract_change_tb")
    acceptances = _q("SELECT contract_no, acceptance_date FROM contract_acceptance_tb")
    pays = _q("SELECT contract_no, pay_amount FROM contract_pay_stage_tb")
    recs = _q("SELECT contract_no, receive_amount FROM contract_receive_stage_tb")
    if not main:
        print('[spark] contract_main_tb 为空，请先运行 python load_data.py')
        return 1

    # Windows 下 Java 直接调 "python" 会命中微软商店别名 → 显式指定当前解释器；local[2] 避免启动过多 worker
    python_exe = sys.executable
    os.environ['PYSPARK_PYTHON'] = python_exe
    os.environ['PYSPARK_DRIVER_PYTHON'] = python_exe
    from pyspark.sql import SparkSession
    spark = (SparkSession.builder
             .master('local[2]')
             .appName('CHATBI-SparkSQL-ContractAnalytics')
             .config('spark.ui.enabled', 'false')
             .config('spark.sql.shuffle.partitions', '2')
             .config('spark.python.worker.reuse', 'true')
             .getOrCreate())
    spark.sparkContext.setLogLevel('ERROR')
    try:
        # 2) 注册为临时视图（Spark SQL 直接写 SQL，就是这次要巩固的部分）
        spark.createDataFrame(main).createOrReplaceTempView('raw_main')
        spark.createDataFrame(changes).createOrReplaceTempView('contract_change')
        spark.createDataFrame(acceptances).createOrReplaceTempView('contract_acceptance')
        spark.createDataFrame(pays).createOrReplaceTempView('contract_pay_stage')
        spark.createDataFrame(recs).createOrReplaceTempView('contract_receive_stage')

        base_view_sql = """
        CREATE OR REPLACE TEMP VIEW v_main AS
        SELECT contract_no, contract_name, project_name, company, contract_type,
          CAST(contract_amount AS DOUBLE) AS contract_amount,
          CAST(COALESCE(settlement_amount, 0) AS DOUBLE) AS settlement_amount,
          CAST(COALESCE(paid_amount, 0) AS DOUBLE) AS paid_amount,
          CAST(COALESCE(payable_unpaid, 0) AS DOUBLE) AS payable_unpaid,
          CAST(COALESCE(received_amount, 0) AS DOUBLE) AS received_amount,
          CAST(COALESCE(receivable_unpaid, 0) AS DOUBLE) AS receivable_unpaid,
          sign_date, handler, dept,
          CAST(COALESCE(change_count, 0) AS INT) AS change_count
        FROM raw_main
        """
        spark.sql(base_view_sql)
        spark.sql('CREATE OR REPLACE TEMP VIEW v_contract_metrics AS ' + METRICS_SQL)
        metrics = [r.asDict() for r in spark.sql('SELECT * FROM v_contract_metrics').collect()]
        for r in metrics:
            r['etl_batch'] = BATCH

        spark.sql('CREATE OR REPLACE TEMP VIEW v_contract_metrics_cached AS SELECT * FROM v_contract_metrics')
        projects = [r.asDict() for r in spark.sql(PROJECT_SQL.replace('FROM v_contract_metrics', 'FROM v_contract_metrics_cached')).collect()]
        for r in projects:
            r['etl_batch'] = BATCH

        # 3) 写回 MySQL 结果表（在线 Agent 读取）
        _write_table('spark_contract_metrics', CONTRACT_COLS + ['etl_batch'], metrics)
        _write_table('spark_project_summary', PROJECT_COLS, projects)
    finally:
        spark.stop()

    elapsed = round(time.time() - t0, 1)
    print(f'[spark] 离线分析完成（批次 {BATCH}，耗时 {elapsed}s）')
    print(f'[spark] spark_contract_metrics: {len(metrics)} 行；spark_project_summary: {len(projects)} 行')
    for p in projects:
        print(f"  - {p['project_name']}: 合同 {p['contract_count']} 份，合同额 {p['contract_sum']}，"
              f"已付 {p['paid_sum']}，未验收已付标记 {p['acceptance_missing_cnt']}，付款超限标记 {p['payment_over_limit_cnt']}")
    return 0


if __name__ == '__main__':
    sys.exit(run())
