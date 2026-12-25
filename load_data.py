import sys
sys.stdout.reconfigure(encoding='utf-8')
import csv
import os
import pymysql

from settings import DB  # DB 连接配置来自 settings（.env 可覆盖）

# ↓ 开源版数据源：synthetic/*.csv（由 generate_synthetic_data.py 生成，schema 与真实台账一致、公司与金额已虚构）
#   以脚本所在目录为基准，避免依赖运行目录（开源后任意位置可运行）
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'synthetic')
def get_conn():
    return pymysql.connect(**DB)
def init_db_and_tables():
    conn = pymysql.connect(host=DB['host'],port=DB['port'],user=DB['user'],password=DB['password'],charset='utf8mb4')
    cur=conn.cursor()
    cur.execute("CREATE DATABASE IF NOT EXISTS finance_chatbi DEFAULT CHARSET utf8mb4")
    conn.select_db('finance_chatbi')
    cur.execute("""
        CREATE TABLE IF NOT EXISTS contract_tb (
            id INT AUTO_INCREMENT PRIMARY KEY,
            contract_no  VARCHAR(64)  COMMENT '合同编号',
            contract_name VARCHAR(255) COMMENT '合同名称',
            contract_amount DECIMAL(18,2) COMMENT '合同金额',
            net_amount    DECIMAL(18,2) COMMENT '不含税价款',
            contract_type VARCHAR(32)  COMMENT '合同类型(服务/施工/租赁)',
            tax_rate      DECIMAL(8,4) COMMENT '税率',
            tax_amount    DECIMAL(18,2) COMMENT '税额',
            remark        VARCHAR(64)  COMMENT '备注',
            source_month  VARCHAR(32)  COMMENT '所属期间',
            KEY idx_no (contract_no)
        )
    """)
    cur.execute("""
CREATE TABLE IF NOT EXISTS payment_tb (
            id INT AUTO_INCREMENT PRIMARY KEY,
            company      VARCHAR(64)  COMMENT '所属公司',
            project_code VARCHAR(64)  COMMENT '集团统一项目编码',
            project_name VARCHAR(255) COMMENT '项目名称',
            contract_no  VARCHAR(64)  COMMENT '合同编号',
            contract_name VARCHAR(255) COMMENT '合同名称',
            party_a      VARCHAR(128) COMMENT '合同甲方',
            party_b      VARCHAR(128) COMMENT '合同乙方',
            cat1         VARCHAR(64)  COMMENT '合同一级类别',
            cat2         VARCHAR(64)  COMMENT '合同二级类别',
            sign_date    VARCHAR(32)  COMMENT '签订日期',
            dept         VARCHAR(64)  COMMENT '部门名称',
            handler      VARCHAR(64)  COMMENT '经办人',
            start_date   VARCHAR(32)  COMMENT '起始日期',
            contract_amount DECIMAL(18,2) COMMENT '合同当前金额',
            net_amount   DECIMAL(18,2) COMMENT '不含税金额',
            tax_amount   DECIMAL(18,2) COMMENT '税金',
            paid_amount  DECIMAL(18,2) COMMENT '已付款金额',
            unpaid_amount DECIMAL(18,2) COMMENT '未付款金额',
            KEY idx_no (contract_no),
            KEY idx_proj (project_name))
    """)
    cur.execute("""
CREATE TABLE IF NOT EXISTS fin_report_tb (
            id INT AUTO_INCREMENT PRIMARY KEY,
            report_type VARCHAR(64) COMMENT '报表类型',
            item        VARCHAR(255) COMMENT '项目',
            row_no      INT COMMENT '行次',
            month_amount  DECIMAL(18,2) COMMENT '本月数',
            ytd_amount    DECIMAL(18,2) COMMENT '本年累计',
            prev_ytd_amount DECIMAL(18,2) COMMENT '上年同期',
            report_month VARCHAR(32) COMMENT '报表月份'
        )
    """)

    # ---- 合同台账主子表（行业数据字典 schema，合成脱敏数据）----
    cur.execute("""
CREATE TABLE IF NOT EXISTS contract_main_tb (
            id INT AUTO_INCREMENT PRIMARY KEY,
            contract_no   VARCHAR(64)  COMMENT '合同编号',
            contract_name VARCHAR(255) COMMENT '合同名称',
            project_name  VARCHAR(255) COMMENT '项目名称',
            company       VARCHAR(64)  COMMENT '所属企业',
            contract_type VARCHAR(32)  COMMENT '合同类型',
            contract_amount DECIMAL(18,2) COMMENT '合同金额',
            sign_date     VARCHAR(32)  COMMENT '签订日期',
            settlement_amount DECIMAL(18,2) COMMENT '项目结算金额',
            paid_amount   DECIMAL(18,2) COMMENT '已付金额',
            payable_unpaid DECIMAL(18,2) COMMENT '应付未付金额',
            received_amount DECIMAL(18,2) COMMENT '已收金额',
            receivable_unpaid DECIMAL(18,2) COMMENT '应收未收金额',
            handler       VARCHAR(64)  COMMENT '经办人',
            dept          VARCHAR(64)  COMMENT '经办部门',
            change_count  INT COMMENT '合同变更次数合计',
            KEY idx_no (contract_no), KEY idx_proj (project_name))
    """)
    cur.execute("""
CREATE TABLE IF NOT EXISTS contract_change_tb (
            id INT AUTO_INCREMENT PRIMARY KEY,
            contract_no  VARCHAR(64) COMMENT '合同编号',
            change_no    VARCHAR(64) COMMENT '变更审批单编号',
            change_date  VARCHAR(32) COMMENT '变更日期',
            changed      VARCHAR(8)  COMMENT '合同是否变更',
            reason       VARCHAR(255) COMMENT '变更原因',
            change_amount DECIMAL(18,2) COMMENT '变更金额',
            new_amount   DECIMAL(18,2) COMMENT '变更后合同金额',
            KEY idx_no (contract_no))
    """)
    cur.execute("""
CREATE TABLE IF NOT EXISTS contract_party_tb (
            id INT AUTO_INCREMENT PRIMARY KEY,
            contract_no VARCHAR(64) COMMENT '合同编号',
            party_name  VARCHAR(255) COMMENT '相对方名称',
            party_role  VARCHAR(16) COMMENT '相对方角色(甲方/乙方)',
            KEY idx_no (contract_no))
    """)
    cur.execute("""
CREATE TABLE IF NOT EXISTS contract_acceptance_tb (
            id INT AUTO_INCREMENT PRIMARY KEY,
            contract_no VARCHAR(64) COMMENT '合同编号',
            acceptance_unit VARCHAR(128) COMMENT '验收单位',
            acceptor VARCHAR(64) COMMENT '验收人',
            acceptance_date VARCHAR(32) COMMENT '验收时间',
            KEY idx_no (contract_no))
    """)
    cur.execute("""
CREATE TABLE IF NOT EXISTS contract_pay_stage_tb (
            id INT AUTO_INCREMENT PRIMARY KEY,
            contract_no VARCHAR(64) COMMENT '合同编号',
            pay_date   VARCHAR(32) COMMENT '款项支付时间',
            pay_amount DECIMAL(18,2) COMMENT '支付金额',
            pay_doc_no VARCHAR(64) COMMENT '付款单据号',
            KEY idx_no (contract_no))
    """)
    cur.execute("""
CREATE TABLE IF NOT EXISTS contract_receive_stage_tb (
            id INT AUTO_INCREMENT PRIMARY KEY,
            contract_no VARCHAR(64) COMMENT '合同编号',
            receive_date VARCHAR(32) COMMENT '款项收款时间',
            receive_amount DECIMAL(18,2) COMMENT '收款金额',
            receive_doc_no VARCHAR(64) COMMENT '收款单据号',
            KEY idx_no (contract_no))
    """)
    for t in ('contract_tb', 'payment_tb', 'fin_report_tb',
              'contract_main_tb', 'contract_change_tb', 'contract_party_tb',
              'contract_acceptance_tb', 'contract_pay_stage_tb', 'contract_receive_stage_tb'):
        cur.execute(f"DELETE FROM {t}")
    conn.commit()
    cur.close();conn.close()
    print("[init]库/表就绪，历史数据清空")
def read_csv_rows(name: str, cols: list) -> list:
    # ↓ 读 synthetic/{name}.csv：空字符串转 None，按 cols 顺序出元组（列顺序与建表/INSERT 一致）
    path = f'{DATA_DIR}/{name}.csv'
    with open(path, newline='', encoding='utf-8') as f:
        rows = []
        for rec in csv.DictReader(f):
            rows.append(tuple(None if (rec.get(c) or '') == '' else rec.get(c) for c in cols))
    print(f'  [read] {path}  {len(rows)} 条')
    return rows
def load_contract():
    cols = ['contract_no','contract_name','contract_amount','net_amount',
            'contract_type','tax_rate','tax_amount','remark','source_month']
    rows = read_csv_rows('contract', cols)
    conn = get_conn(); cur = conn.cursor()
    cur.executemany(
            "INSERT INTO contract_tb (contract_no,contract_name,contract_amount,net_amount,"
        "contract_type,tax_rate,tax_amount,remark,source_month) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)", rows)
    conn.commit()
    print(f"[contract_tb]写入 {len(rows)} 条")
    cur.close();conn.close()
def load_payment():
    cols = ['company','project_code','project_name','contract_no','contract_name',
            'party_a','party_b','cat1','cat2','sign_date','dept','handler','start_date',
            'contract_amount','net_amount','tax_amount','paid_amount','unpaid_amount']
    rows = read_csv_rows('payment', cols)
    conn = get_conn(); cur = conn.cursor()
    cur.executemany(
        "INSERT INTO payment_tb (company,project_code,project_name,contract_no,contract_name,"
        "party_a,party_b,cat1,cat2,sign_date,dept,handler,start_date,"
        "contract_amount,net_amount,tax_amount,paid_amount,unpaid_amount) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", rows)
    conn.commit()
    print(f"[payment_tb]写入 {len(rows)} 条")
    cur.close(); conn.close()
def load_fin_report():
    cols = ['report_type','item','row_no','month_amount','ytd_amount',
            'prev_ytd_amount','report_month']
    rows = read_csv_rows('fin_report', cols)
    conn = get_conn(); cur =conn.cursor()
    cur.executemany(
        "INSERT INTO fin_report_tb (report_type,item,row_no,month_amount,ytd_amount,"
        "prev_ytd_amount,report_month) VALUES (%s,%s,%s,%s,%s,%s,%s)",rows)
    conn.commit()
    print(f"[fin_report_tb]写入 {len(rows)} 条")
    cur.close(); conn.close()
LEDGER_TABLES = {
    'contract_main': ['contract_no','contract_name','project_name','company','contract_type',
                      'contract_amount','sign_date','settlement_amount','paid_amount','payable_unpaid',
                      'received_amount','receivable_unpaid','handler','dept','change_count'],
    'contract_change': ['contract_no','change_no','change_date','changed','reason','change_amount','new_amount'],
    'contract_party': ['contract_no','party_name','party_role'],
    'contract_acceptance': ['contract_no','acceptance_unit','acceptor','acceptance_date'],
    'contract_pay_stage': ['contract_no','pay_date','pay_amount','pay_doc_no'],
    'contract_receive_stage': ['contract_no','receive_date','receive_amount','receive_doc_no'],
}


def load_ledger():
    # 合同台账主子表：CSV → MySQL（合成脱敏数据，见 generate_ledger_synthetic.py）
    for name, cols in LEDGER_TABLES.items():
        rows = read_csv_rows(name, cols)
        conn = get_conn(); cur = conn.cursor()
        col_sql = ','.join(cols)
        ph = ','.join(['%s'] * len(cols))
        cur.executemany(f"INSERT INTO {name}_tb ({col_sql}) VALUES ({ph})", rows)
        conn.commit()
        print(f"[{name}_tb]写入 {len(rows)} 条")
        cur.close(); conn.close()


def invalidate_sql_cache():
    """灌数后清空进程内 SQL 结果缓存（同进程调用 load_data 时避免读到旧数据）。"""
    try:
        import graph
        graph.clear_sql_cache()
    except Exception:
        pass


if __name__=='__main__':
    init_db_and_tables()
    load_contract()
    load_payment()
    load_fin_report()
    load_ledger()
    invalidate_sql_cache()
    print("[完成] 全部灌数成功")
    

