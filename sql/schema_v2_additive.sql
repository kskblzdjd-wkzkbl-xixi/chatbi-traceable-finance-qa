-- CHATBI schema v2 增量迁移（MySQL 8.0.16+）
-- 原则：只新增表、索引、约束、视图；不修改旧 9 张台账表的结构与数据。
-- 旧 9 表：contract_tb / payment_tb / fin_report_tb / contract_main_tb /
--          contract_change_tb / contract_party_tb / contract_acceptance_tb /
--          contract_pay_stage_tb / contract_receive_stage_tb
-- 执行前请备份数据库；执行顺序与注意事项见 sql/README.md。
-- 注意：contract_no 等业务编号暂不设指向旧表的外键，因为旧表无唯一约束，
--       且本迁移不改动旧表；新旧一致性由应用层与对账视图校验。
-- 注意：所有金额字段统一 DECIMAL(18,2)，汇率 DECIMAL(18,6)；
--       金额事件表都带 currency / exchange_rate / base_amount /
--       amount_type / period_type / fiscal_year / fiscal_period；
--       所有新表都带 created_at / updated_at / source_batch 等追溯字段与 idempotency_key 幂等键。

SET NAMES utf8mb4;

-- ---------------------------------------------------------------------------
-- 1. party_tb：相对方/主体主数据（替代直接按名称 GROUP BY）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS party_tb (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
    party_id VARCHAR(64) NOT NULL COMMENT '相对方业务主键',
    party_name VARCHAR(255) NOT NULL COMMENT '相对方名称（原始）',
    party_name_norm VARCHAR(255) NULL COMMENT '归一化名称（去后缀/全半角/大小写）',
    party_type VARCHAR(16) NOT NULL DEFAULT 'other' COMMENT 'customer/supplier/other',
    tax_no VARCHAR(64) NULL COMMENT '统一社会信用代码/税号',
    bank_account VARCHAR(64) NULL COMMENT '默认银行账号',
    uei VARCHAR(32) NULL COMMENT 'SAM UEI（公开合同数据实体标识）',
    duns VARCHAR(32) NULL COMMENT 'DUNS 编号',
    country_code CHAR(2) NULL COMMENT '国家/地区代码',
    parent_party_id VARCHAR(64) NULL COMMENT '母公司/上级主体 party_id',
    status VARCHAR(16) NOT NULL DEFAULT 'active' COMMENT 'active/inactive/merged',
    human_verified TINYINT(1) NOT NULL DEFAULT 0 COMMENT '是否经人工校验，默认 0',
    verified_by VARCHAR(64) NULL COMMENT '人工校验人',
    verified_at DATETIME(6) NULL COMMENT '人工校验时间',
    version_no INT NOT NULL DEFAULT 1 COMMENT '版本号',
    created_by VARCHAR(64) NULL COMMENT '创建人',
    source_batch VARCHAR(64) NULL COMMENT '来源批次',
    source_dataset VARCHAR(64) NULL COMMENT '来源数据集',
    source_file VARCHAR(255) NULL COMMENT '来源文件',
    source_row_no BIGINT NULL COMMENT '来源行号',
    source_row_hash CHAR(64) NULL COMMENT '来源行哈希(sha256)',
    rule_version VARCHAR(64) NULL COMMENT '规则/清洗版本',
    idempotency_key VARCHAR(128) NOT NULL COMMENT '幂等键',
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间',
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '更新时间',
    PRIMARY KEY (id),
    UNIQUE KEY uq_party_party_id (party_id),
    UNIQUE KEY uq_party_tax_no (tax_no),
    UNIQUE KEY uq_party_idempotency (idempotency_key),
    KEY idx_party_name (party_name),
    KEY idx_party_name_norm (party_name_norm),
    KEY idx_party_uei (uei),
    KEY idx_party_parent (parent_party_id),
    CONSTRAINT chk_party_type CHECK (party_type IN ('customer', 'supplier', 'other')),
    CONSTRAINT chk_party_status CHECK (status IN ('active', 'inactive', 'merged')),
    CONSTRAINT fk_party_parent FOREIGN KEY (parent_party_id)
        REFERENCES party_tb (party_id) ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='相对方主数据（实体归一化 + 人工校验追溯）';

-- ---------------------------------------------------------------------------
-- 2. contract_line_tb：合同履约/标的行
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS contract_line_tb (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
    contract_no VARCHAR(64) NOT NULL COMMENT '合同编号（对应旧表 contract_main_tb.contract_no）',
    line_no INT NOT NULL COMMENT '合同行号',
    item_name VARCHAR(255) NOT NULL COMMENT '标的/服务名称',
    quantity DECIMAL(18,4) NULL COMMENT '数量',
    unit_price DECIMAL(18,2) NULL COMMENT '单价',
    amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '行含税金额',
    tax_rate DECIMAL(8,4) NULL COMMENT '税率',
    tax_amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '税额',
    net_amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '不含税金额',
    amount_type VARCHAR(32) NOT NULL DEFAULT 'contract_line' COMMENT '金额口径：contract_line',
    currency CHAR(3) NOT NULL DEFAULT 'CNY' COMMENT '原币币种',
    exchange_rate DECIMAL(18,6) NOT NULL DEFAULT 1.000000 COMMENT '汇率',
    base_amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '本位币金额',
    period_type VARCHAR(16) NOT NULL DEFAULT 'duration' COMMENT 'instant/duration',
    fiscal_year SMALLINT NULL COMMENT '财年',
    fiscal_period TINYINT NULL COMMENT '财期/财月(1-12)',
    cost_center VARCHAR(64) NULL COMMENT '成本中心',
    project_code VARCHAR(64) NULL COMMENT '项目编码',
    status VARCHAR(16) NOT NULL DEFAULT 'active' COMMENT 'draft/active/cancelled/closed',
    version_no INT NOT NULL DEFAULT 1 COMMENT '版本号',
    amended_from_line_id BIGINT UNSIGNED NULL COMMENT '修订来源行 id',
    is_deleted TINYINT(1) NOT NULL DEFAULT 0 COMMENT '逻辑删除标记',
    created_by VARCHAR(64) NULL COMMENT '创建人',
    source_batch VARCHAR(64) NULL COMMENT '来源批次',
    source_dataset VARCHAR(64) NULL COMMENT '来源数据集',
    source_file VARCHAR(255) NULL COMMENT '来源文件',
    source_row_no BIGINT NULL COMMENT '来源行号',
    source_row_hash CHAR(64) NULL COMMENT '来源行哈希(sha256)',
    rule_version VARCHAR(64) NULL COMMENT '规则/清洗版本',
    idempotency_key VARCHAR(128) NOT NULL COMMENT '幂等键',
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间',
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '更新时间',
    PRIMARY KEY (id),
    UNIQUE KEY uq_contract_line (contract_no, line_no),
    UNIQUE KEY uq_contract_line_idempotency (idempotency_key),
    KEY idx_contract_line_status (status),
    KEY idx_contract_line_project (project_code),
    CONSTRAINT chk_contract_line_status CHECK (status IN ('draft', 'active', 'cancelled', 'closed')),
    CONSTRAINT chk_contract_line_period_type CHECK (period_type IN ('instant', 'duration')),
    CONSTRAINT chk_contract_line_fiscal_period CHECK (fiscal_period IS NULL OR fiscal_period BETWEEN 1 AND 12),
    CONSTRAINT chk_contract_line_amount CHECK (amount >= 0 AND net_amount >= 0 AND tax_amount >= 0),
    CONSTRAINT fk_contract_line_amended FOREIGN KEY (amended_from_line_id)
        REFERENCES contract_line_tb (id) ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='合同行/履约清单（只新增，不修改旧合同台账）';

-- ---------------------------------------------------------------------------
-- 3. contract_txn_tb：合同交易流水（award/change/obligation/deobligation/payment/reversal）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS contract_txn_tb (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
    txn_no VARCHAR(64) NOT NULL COMMENT '交易流水号',
    contract_no VARCHAR(64) NOT NULL COMMENT '合同编号',
    award_key VARCHAR(128) NULL COMMENT '公开合同 award_key；合同数按 COUNT(DISTINCT award_key)',
    txn_type VARCHAR(32) NOT NULL COMMENT 'award/change/obligation/deobligation/payment/reversal',
    txn_date DATE NOT NULL COMMENT '交易日期',
    effective_date DATE NULL COMMENT '生效日期',
    amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '交易金额（按 txn_type 方向，可为负）',
    amount_type VARCHAR(32) NOT NULL DEFAULT 'new_obligation' COMMENT '金额口径：new_obligation/total_obligation/cumulative/net/gross/payment/reversal',
    currency CHAR(3) NOT NULL DEFAULT 'CNY' COMMENT '原币币种',
    exchange_rate DECIMAL(18,6) NOT NULL DEFAULT 1.000000 COMMENT '汇率',
    base_amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '本位币金额',
    period_type VARCHAR(16) NOT NULL DEFAULT 'duration' COMMENT 'instant/duration',
    fiscal_year SMALLINT NULL COMMENT '财年',
    fiscal_period TINYINT NULL COMMENT '财期/财月(1-12)',
    correction_delete_ind CHAR(1) NOT NULL DEFAULT 'N' COMMENT '更正/删除标记：N/A/C/D',
    is_deleted TINYINT(1) NOT NULL DEFAULT 0 COMMENT '逻辑删除标记（保留原行追溯）',
    reversal_of_txn_no VARCHAR(64) NULL COMMENT '冲销原交易流水号',
    version_no INT NOT NULL DEFAULT 1 COMMENT '版本号',
    valid_from DATE NULL COMMENT '源系统有效起始日',
    last_modified DATETIME NULL COMMENT '源系统最后修改时间',
    created_by VARCHAR(64) NULL COMMENT '创建人',
    source_batch VARCHAR(64) NULL COMMENT '来源批次',
    source_dataset VARCHAR(64) NULL COMMENT '来源数据集',
    source_file VARCHAR(255) NULL COMMENT '来源文件',
    source_row_no BIGINT NULL COMMENT '来源行号',
    source_row_hash CHAR(64) NULL COMMENT '来源行哈希(sha256)',
    rule_version VARCHAR(64) NULL COMMENT '规则/清洗版本',
    idempotency_key VARCHAR(128) NOT NULL COMMENT '幂等键',
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间',
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '更新时间',
    PRIMARY KEY (id),
    UNIQUE KEY uq_contract_txn_no (txn_no),
    UNIQUE KEY uq_contract_txn_idempotency (idempotency_key),
    KEY idx_contract_txn_contract_date (contract_no, txn_date),
    KEY idx_contract_txn_period (fiscal_year, fiscal_period),
    KEY idx_contract_txn_award (award_key),
    KEY idx_contract_txn_type (txn_type),
    KEY idx_contract_txn_reversal (reversal_of_txn_no),
    KEY idx_contract_txn_source (source_dataset, source_row_hash),
    CONSTRAINT chk_contract_txn_type CHECK (txn_type IN ('award', 'change', 'obligation', 'deobligation', 'payment', 'reversal')),
    CONSTRAINT chk_contract_txn_period_type CHECK (period_type IN ('instant', 'duration')),
    CONSTRAINT chk_contract_txn_fiscal_period CHECK (fiscal_period IS NULL OR fiscal_period BETWEEN 1 AND 12),
    CONSTRAINT chk_contract_txn_correction_delete CHECK (correction_delete_ind IN ('N', 'A', 'C', 'D')),
    CONSTRAINT fk_contract_txn_reversal FOREIGN KEY (reversal_of_txn_no)
        REFERENCES contract_txn_tb (txn_no) ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='合同交易流水（1:N 交易、冲销/负义务、版本与来源追溯）';

-- ---------------------------------------------------------------------------
-- 4. contract_payment_plan_tb：合同付款计划（已付/未付由流水与核销汇总，不在本表手工维护）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS contract_payment_plan_tb (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
    plan_no VARCHAR(64) NOT NULL COMMENT '付款计划编号',
    contract_no VARCHAR(64) NOT NULL COMMENT '合同编号',
    installment_no INT NOT NULL COMMENT '期次',
    due_date DATE NOT NULL COMMENT '计划到期日',
    portion_pct DECIMAL(9,4) NULL COMMENT '付款比例(%)',
    planned_amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '计划金额(原币)',
    amount_type VARCHAR(32) NOT NULL DEFAULT 'payment_plan' COMMENT '金额口径：payment_plan',
    currency CHAR(3) NOT NULL DEFAULT 'CNY' COMMENT '原币币种',
    exchange_rate DECIMAL(18,6) NOT NULL DEFAULT 1.000000 COMMENT '汇率',
    base_amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '计划金额(本位币)',
    period_type VARCHAR(16) NOT NULL DEFAULT 'duration' COMMENT 'instant/duration',
    fiscal_year SMALLINT NULL COMMENT '计划所属财年',
    fiscal_period TINYINT NULL COMMENT '计划所属财期(1-12)',
    status VARCHAR(16) NOT NULL DEFAULT 'pending' COMMENT 'pending/partial/paid/overdue/cancelled',
    version_no INT NOT NULL DEFAULT 1 COMMENT '版本号',
    amended_from_plan_no VARCHAR(64) NULL COMMENT '修订来源计划编号',
    created_by VARCHAR(64) NULL COMMENT '创建人',
    source_batch VARCHAR(64) NULL COMMENT '来源批次',
    source_dataset VARCHAR(64) NULL COMMENT '来源数据集',
    source_file VARCHAR(255) NULL COMMENT '来源文件',
    source_row_no BIGINT NULL COMMENT '来源行号',
    source_row_hash CHAR(64) NULL COMMENT '来源行哈希(sha256)',
    rule_version VARCHAR(64) NULL COMMENT '规则/清洗版本',
    idempotency_key VARCHAR(128) NOT NULL COMMENT '幂等键',
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间',
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '更新时间',
    PRIMARY KEY (id),
    UNIQUE KEY uq_payment_plan_no (plan_no),
    UNIQUE KEY uq_payment_plan_inst (contract_no, installment_no, version_no),
    UNIQUE KEY uq_payment_plan_idempotency (idempotency_key),
    KEY idx_payment_plan_due (due_date),
    KEY idx_payment_plan_status (status),
    KEY idx_payment_plan_amended (amended_from_plan_no),
    CONSTRAINT chk_payment_plan_status CHECK (status IN ('pending', 'partial', 'paid', 'overdue', 'cancelled')),
    CONSTRAINT chk_payment_plan_period_type CHECK (period_type IN ('instant', 'duration')),
    CONSTRAINT chk_payment_plan_fiscal_period CHECK (fiscal_period IS NULL OR fiscal_period BETWEEN 1 AND 12),
    CONSTRAINT chk_payment_plan_portion CHECK (portion_pct IS NULL OR (portion_pct >= 0 AND portion_pct <= 100)),
    CONSTRAINT chk_payment_plan_amount CHECK (planned_amount >= 0),
    CONSTRAINT fk_payment_plan_amended FOREIGN KEY (amended_from_plan_no)
        REFERENCES contract_payment_plan_tb (plan_no) ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='合同付款计划（余额由付款流水 + 核销分配视图计算）';

-- ---------------------------------------------------------------------------
-- 5. contract_invoice_tb：合同发票头（采购/销售、红冲/原票、状态机）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS contract_invoice_tb (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
    invoice_no VARCHAR(64) NOT NULL COMMENT '发票号码',
    contract_no VARCHAR(64) NOT NULL COMMENT '合同编号',
    invoice_type VARCHAR(16) NOT NULL COMMENT 'purchase/sales',
    invoice_date DATE NOT NULL COMMENT '开票日期',
    due_date DATE NULL COMMENT '到期日',
    amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '发票含税总额(原币)',
    net_amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '不含税金额(原币)',
    tax_amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '税额(原币)',
    amount_type VARCHAR(32) NOT NULL DEFAULT 'invoice_total' COMMENT '金额口径：invoice_total/credit_note',
    currency CHAR(3) NOT NULL DEFAULT 'CNY' COMMENT '原币币种',
    exchange_rate DECIMAL(18,6) NOT NULL DEFAULT 1.000000 COMMENT '汇率',
    base_amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '发票金额(本位币)',
    period_type VARCHAR(16) NOT NULL DEFAULT 'instant' COMMENT 'instant/duration',
    fiscal_year SMALLINT NULL COMMENT '所属财年',
    fiscal_period TINYINT NULL COMMENT '所属财期(1-12)',
    status VARCHAR(16) NOT NULL DEFAULT 'draft' COMMENT 'draft/issued/partially_paid/paid/void',
    return_against_invoice_no VARCHAR(64) NULL COMMENT '红冲/退货对应原发票号',
    original_invoice_no VARCHAR(64) NULL COMMENT '换开/重开前的原发票号',
    version_no INT NOT NULL DEFAULT 1 COMMENT '版本号',
    is_deleted TINYINT(1) NOT NULL DEFAULT 0 COMMENT '逻辑删除标记',
    created_by VARCHAR(64) NULL COMMENT '创建人',
    source_batch VARCHAR(64) NULL COMMENT '来源批次',
    source_dataset VARCHAR(64) NULL COMMENT '来源数据集',
    source_file VARCHAR(255) NULL COMMENT '来源文件',
    source_row_no BIGINT NULL COMMENT '来源行号',
    source_row_hash CHAR(64) NULL COMMENT '来源行哈希(sha256)',
    rule_version VARCHAR(64) NULL COMMENT '规则/清洗版本',
    idempotency_key VARCHAR(128) NOT NULL COMMENT '幂等键',
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间',
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '更新时间',
    PRIMARY KEY (id),
    UNIQUE KEY uq_invoice_no (invoice_no),
    UNIQUE KEY uq_invoice_idempotency (idempotency_key),
    KEY idx_invoice_contract (contract_no, invoice_date),
    KEY idx_invoice_status (status),
    KEY idx_invoice_return (return_against_invoice_no),
    KEY idx_invoice_original (original_invoice_no),
    CONSTRAINT chk_invoice_type CHECK (invoice_type IN ('purchase', 'sales')),
    CONSTRAINT chk_invoice_status CHECK (status IN ('draft', 'issued', 'partially_paid', 'paid', 'void')),
    CONSTRAINT chk_invoice_period_type CHECK (period_type IN ('instant', 'duration')),
    CONSTRAINT chk_invoice_fiscal_period CHECK (fiscal_period IS NULL OR fiscal_period BETWEEN 1 AND 12),
    CONSTRAINT chk_invoice_amount CHECK (amount >= 0 AND net_amount >= 0 AND tax_amount >= 0),
    CONSTRAINT fk_invoice_return FOREIGN KEY (return_against_invoice_no)
        REFERENCES contract_invoice_tb (invoice_no) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_invoice_original FOREIGN KEY (original_invoice_no)
        REFERENCES contract_invoice_tb (invoice_no) ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='合同发票头（独立于合同/付款，支持红冲与原票追溯）';

-- ---------------------------------------------------------------------------
-- 6. invoice_line_tb：发票行
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS invoice_line_tb (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
    invoice_no VARCHAR(64) NOT NULL COMMENT '发票号码（外键 -> contract_invoice_tb.invoice_no）',
    line_no INT NOT NULL COMMENT '发票行号',
    item_name VARCHAR(255) NOT NULL COMMENT '货物/服务名称',
    quantity DECIMAL(18,4) NULL COMMENT '数量',
    unit_price DECIMAL(18,2) NULL COMMENT '单价',
    amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '行含税金额(原币)',
    tax_rate DECIMAL(8,4) NULL COMMENT '税率',
    tax_amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '税额(原币)',
    net_amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '不含税金额(原币)',
    amount_type VARCHAR(32) NOT NULL DEFAULT 'invoice_line' COMMENT '金额口径：invoice_line',
    currency CHAR(3) NOT NULL DEFAULT 'CNY' COMMENT '原币币种',
    exchange_rate DECIMAL(18,6) NOT NULL DEFAULT 1.000000 COMMENT '汇率',
    base_amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '行金额(本位币)',
    period_type VARCHAR(16) NOT NULL DEFAULT 'instant' COMMENT 'instant/duration',
    fiscal_year SMALLINT NULL COMMENT '所属财年',
    fiscal_period TINYINT NULL COMMENT '所属财期(1-12)',
    cost_center VARCHAR(64) NULL COMMENT '成本中心',
    project_code VARCHAR(64) NULL COMMENT '项目编码',
    version_no INT NOT NULL DEFAULT 1 COMMENT '版本号',
    created_by VARCHAR(64) NULL COMMENT '创建人',
    source_batch VARCHAR(64) NULL COMMENT '来源批次',
    source_dataset VARCHAR(64) NULL COMMENT '来源数据集',
    source_file VARCHAR(255) NULL COMMENT '来源文件',
    source_row_no BIGINT NULL COMMENT '来源行号',
    source_row_hash CHAR(64) NULL COMMENT '来源行哈希(sha256)',
    rule_version VARCHAR(64) NULL COMMENT '规则/清洗版本',
    idempotency_key VARCHAR(128) NOT NULL COMMENT '幂等键',
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间',
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '更新时间',
    PRIMARY KEY (id),
    UNIQUE KEY uq_invoice_line (invoice_no, line_no),
    UNIQUE KEY uq_invoice_line_idempotency (idempotency_key),
    KEY idx_invoice_line_project (project_code),
    CONSTRAINT chk_invoice_line_period_type CHECK (period_type IN ('instant', 'duration')),
    CONSTRAINT chk_invoice_line_fiscal_period CHECK (fiscal_period IS NULL OR fiscal_period BETWEEN 1 AND 12),
    CONSTRAINT chk_invoice_line_amount CHECK (amount >= 0 AND net_amount >= 0 AND tax_amount >= 0),
    CONSTRAINT fk_invoice_line_invoice FOREIGN KEY (invoice_no)
        REFERENCES contract_invoice_tb (invoice_no) ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='发票明细行（发票头 + 行项目）';

-- ---------------------------------------------------------------------------
-- 7. contract_payment_tb：付款单主表（替代旧 contract_pay_stage_tb 的流水口径）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS contract_payment_tb (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
    payment_no VARCHAR(64) NOT NULL COMMENT '付款单号',
    contract_no VARCHAR(64) NOT NULL COMMENT '合同编号',
    plan_id BIGINT UNSIGNED NULL COMMENT '关联付款计划 id',
    payment_date DATE NOT NULL COMMENT '付款日期',
    amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '付款金额(原币)',
    amount_type VARCHAR(32) NOT NULL DEFAULT 'payment' COMMENT '金额口径：payment/prepayment/refund/reversal',
    currency CHAR(3) NOT NULL DEFAULT 'CNY' COMMENT '原币币种',
    exchange_rate DECIMAL(18,6) NOT NULL DEFAULT 1.000000 COMMENT '汇率',
    base_amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '付款金额(本位币)',
    period_type VARCHAR(16) NOT NULL DEFAULT 'instant' COMMENT 'instant/duration',
    fiscal_year SMALLINT NULL COMMENT '所属财年',
    fiscal_period TINYINT NULL COMMENT '所属财期(1-12)',
    payment_method VARCHAR(32) NULL COMMENT '付款方式',
    bank_account VARCHAR(64) NULL COMMENT '付款银行账户',
    payer_party_id VARCHAR(64) NULL COMMENT '付款方 party_id',
    payee_party_id VARCHAR(64) NULL COMMENT '收款方 party_id',
    status VARCHAR(16) NOT NULL DEFAULT 'draft' COMMENT 'draft/submitted/confirmed/cancelled/reversed',
    voucher_no VARCHAR(64) NULL COMMENT '记账凭证号',
    external_ref VARCHAR(128) NULL COMMENT '外部/银行流水参考号',
    reversal_of_payment_no VARCHAR(64) NULL COMMENT '冲销原付款单号',
    version_no INT NOT NULL DEFAULT 1 COMMENT '版本号',
    created_by VARCHAR(64) NULL COMMENT '创建人',
    source_batch VARCHAR(64) NULL COMMENT '来源批次',
    source_dataset VARCHAR(64) NULL COMMENT '来源数据集',
    source_file VARCHAR(255) NULL COMMENT '来源文件',
    source_row_no BIGINT NULL COMMENT '来源行号',
    source_row_hash CHAR(64) NULL COMMENT '来源行哈希(sha256)',
    rule_version VARCHAR(64) NULL COMMENT '规则/清洗版本',
    idempotency_key VARCHAR(128) NOT NULL COMMENT '幂等键',
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间',
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '更新时间',
    PRIMARY KEY (id),
    UNIQUE KEY uq_contract_payment_no (payment_no),
    UNIQUE KEY uq_contract_payment_idempotency (idempotency_key),
    KEY idx_contract_payment_contract_date (contract_no, payment_date),
    KEY idx_contract_payment_plan (plan_id),
    KEY idx_contract_payment_status (status),
    KEY idx_contract_payment_payer (payer_party_id),
    KEY idx_contract_payment_payee (payee_party_id),
    KEY idx_contract_payment_reversal (reversal_of_payment_no),
    CONSTRAINT chk_contract_payment_status CHECK (status IN ('draft', 'submitted', 'confirmed', 'cancelled', 'reversed')),
    CONSTRAINT chk_contract_payment_period_type CHECK (period_type IN ('instant', 'duration')),
    CONSTRAINT chk_contract_payment_fiscal_period CHECK (fiscal_period IS NULL OR fiscal_period BETWEEN 1 AND 12),
    CONSTRAINT chk_contract_payment_amount CHECK (amount >= 0 AND base_amount >= 0),
    CONSTRAINT fk_contract_payment_plan FOREIGN KEY (plan_id)
        REFERENCES contract_payment_plan_tb (id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_contract_payment_payer FOREIGN KEY (payer_party_id)
        REFERENCES party_tb (party_id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_contract_payment_payee FOREIGN KEY (payee_party_id)
        REFERENCES party_tb (party_id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_contract_payment_reversal FOREIGN KEY (reversal_of_payment_no)
        REFERENCES contract_payment_tb (payment_no) ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='付款单主表（状态机 + 冲销 + 币种/汇率/本位币 + 来源追溯）';

-- ---------------------------------------------------------------------------
-- 8. contract_receipt_tb：收款单主表（对称付款单）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS contract_receipt_tb (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
    receipt_no VARCHAR(64) NOT NULL COMMENT '收款单号',
    contract_no VARCHAR(64) NOT NULL COMMENT '合同编号',
    plan_id BIGINT UNSIGNED NULL COMMENT '关联付款/收款计划 id',
    receipt_date DATE NOT NULL COMMENT '收款日期',
    amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '收款金额(原币)',
    amount_type VARCHAR(32) NOT NULL DEFAULT 'receipt' COMMENT '金额口径：receipt/advance/refund/reversal',
    currency CHAR(3) NOT NULL DEFAULT 'CNY' COMMENT '原币币种',
    exchange_rate DECIMAL(18,6) NOT NULL DEFAULT 1.000000 COMMENT '汇率',
    base_amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '收款金额(本位币)',
    period_type VARCHAR(16) NOT NULL DEFAULT 'instant' COMMENT 'instant/duration',
    fiscal_year SMALLINT NULL COMMENT '所属财年',
    fiscal_period TINYINT NULL COMMENT '所属财期(1-12)',
    receipt_method VARCHAR(32) NULL COMMENT '收款方式',
    bank_account VARCHAR(64) NULL COMMENT '收款银行账户',
    payer_party_id VARCHAR(64) NULL COMMENT '付款方 party_id',
    payee_party_id VARCHAR(64) NULL COMMENT '收款方 party_id',
    status VARCHAR(16) NOT NULL DEFAULT 'draft' COMMENT 'draft/submitted/confirmed/cancelled/reversed',
    voucher_no VARCHAR(64) NULL COMMENT '记账凭证号',
    external_ref VARCHAR(128) NULL COMMENT '外部/银行流水参考号',
    reversal_of_receipt_no VARCHAR(64) NULL COMMENT '冲销原收款单号',
    version_no INT NOT NULL DEFAULT 1 COMMENT '版本号',
    created_by VARCHAR(64) NULL COMMENT '创建人',
    source_batch VARCHAR(64) NULL COMMENT '来源批次',
    source_dataset VARCHAR(64) NULL COMMENT '来源数据集',
    source_file VARCHAR(255) NULL COMMENT '来源文件',
    source_row_no BIGINT NULL COMMENT '来源行号',
    source_row_hash CHAR(64) NULL COMMENT '来源行哈希(sha256)',
    rule_version VARCHAR(64) NULL COMMENT '规则/清洗版本',
    idempotency_key VARCHAR(128) NOT NULL COMMENT '幂等键',
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间',
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '更新时间',
    PRIMARY KEY (id),
    UNIQUE KEY uq_contract_receipt_no (receipt_no),
    UNIQUE KEY uq_contract_receipt_idempotency (idempotency_key),
    KEY idx_contract_receipt_contract_date (contract_no, receipt_date),
    KEY idx_contract_receipt_plan (plan_id),
    KEY idx_contract_receipt_status (status),
    KEY idx_contract_receipt_payer (payer_party_id),
    KEY idx_contract_receipt_payee (payee_party_id),
    KEY idx_contract_receipt_reversal (reversal_of_receipt_no),
    CONSTRAINT chk_contract_receipt_status CHECK (status IN ('draft', 'submitted', 'confirmed', 'cancelled', 'reversed')),
    CONSTRAINT chk_contract_receipt_period_type CHECK (period_type IN ('instant', 'duration')),
    CONSTRAINT chk_contract_receipt_fiscal_period CHECK (fiscal_period IS NULL OR fiscal_period BETWEEN 1 AND 12),
    CONSTRAINT chk_contract_receipt_amount CHECK (amount >= 0 AND base_amount >= 0),
    CONSTRAINT fk_contract_receipt_plan FOREIGN KEY (plan_id)
        REFERENCES contract_payment_plan_tb (id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_contract_receipt_payer FOREIGN KEY (payer_party_id)
        REFERENCES party_tb (party_id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_contract_receipt_payee FOREIGN KEY (payee_party_id)
        REFERENCES party_tb (party_id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_contract_receipt_reversal FOREIGN KEY (reversal_of_receipt_no)
        REFERENCES contract_receipt_tb (receipt_no) ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='收款单主表（对称付款单，支持部分收款/预收款/冲销）';

-- ---------------------------------------------------------------------------
-- 9. payment_allocation_tb：付款/收款核销分配（多对多关联付款单、收款单、发票、合同、计划）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS payment_allocation_tb (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
    allocation_no VARCHAR(64) NOT NULL COMMENT '核销分配编号',
    payment_no VARCHAR(64) NULL COMMENT '付款单号（外键 -> contract_payment_tb.payment_no）',
    receipt_no VARCHAR(64) NULL COMMENT '收款单号（外键 -> contract_receipt_tb.receipt_no）',
    invoice_no VARCHAR(64) NULL COMMENT '发票号（外键 -> contract_invoice_tb.invoice_no）',
    contract_no VARCHAR(64) NOT NULL COMMENT '合同编号',
    plan_id BIGINT UNSIGNED NULL COMMENT '付款计划 id',
    allocated_amount DECIMAL(18,2) NOT NULL COMMENT '本次核销分配金额(原币)',
    amount_type VARCHAR(32) NOT NULL DEFAULT 'allocation' COMMENT '金额口径：allocation/advance/reversal',
    currency CHAR(3) NOT NULL DEFAULT 'CNY' COMMENT '原币币种',
    exchange_rate DECIMAL(18,6) NOT NULL DEFAULT 1.000000 COMMENT '汇率',
    base_amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '本次核销分配金额(本位币)',
    period_type VARCHAR(16) NOT NULL DEFAULT 'instant' COMMENT 'instant/duration',
    fiscal_year SMALLINT NULL COMMENT '所属财年',
    fiscal_period TINYINT NULL COMMENT '所属财期(1-12)',
    allocation_date DATE NOT NULL COMMENT '核销日期',
    difference_amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '汇率/折让等差异金额',
    status VARCHAR(16) NOT NULL DEFAULT 'draft' COMMENT 'draft/posted/reversed',
    reversal_of_allocation_no VARCHAR(64) NULL COMMENT '冲销原核销分配编号',
    version_no INT NOT NULL DEFAULT 1 COMMENT '版本号',
    created_by VARCHAR(64) NULL COMMENT '创建人',
    source_batch VARCHAR(64) NULL COMMENT '来源批次',
    source_dataset VARCHAR(64) NULL COMMENT '来源数据集',
    source_file VARCHAR(255) NULL COMMENT '来源文件',
    source_row_no BIGINT NULL COMMENT '来源行号',
    source_row_hash CHAR(64) NULL COMMENT '来源行哈希(sha256)',
    rule_version VARCHAR(64) NULL COMMENT '规则/清洗版本',
    idempotency_key VARCHAR(128) NOT NULL COMMENT '幂等键',
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间',
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '更新时间',
    PRIMARY KEY (id),
    UNIQUE KEY uq_allocation_no (allocation_no),
    UNIQUE KEY uq_allocation_idempotency (idempotency_key),
    KEY idx_allocation_contract (contract_no, allocation_date),
    KEY idx_allocation_payment (payment_no),
    KEY idx_allocation_receipt (receipt_no),
    KEY idx_allocation_invoice (invoice_no),
    KEY idx_allocation_plan (plan_id),
    KEY idx_allocation_status (status),
    KEY idx_allocation_reversal (reversal_of_allocation_no),
    CONSTRAINT chk_allocation_source CHECK (payment_no IS NOT NULL OR receipt_no IS NOT NULL),
    CONSTRAINT chk_allocation_status CHECK (status IN ('draft', 'posted', 'reversed')),
    CONSTRAINT chk_allocation_period_type CHECK (period_type IN ('instant', 'duration')),
    CONSTRAINT chk_allocation_fiscal_period CHECK (fiscal_period IS NULL OR fiscal_period BETWEEN 1 AND 12),
    CONSTRAINT chk_allocation_amount CHECK (allocated_amount > 0 AND base_amount >= 0),
    -- 注意：MySQL 8.0.16+ 不允许 CHECK 约束引用带 ON UPDATE/ON DELETE 级联动作的外键列，
    -- 因此 chk_allocation_source 涉及的 payment_no / receipt_no 外键不写 ON UPDATE CASCADE，
    -- 采用默认 NO ACTION/RESTRICT（业务单号不可变，删除父单前必须先处理核销分配）。
    CONSTRAINT fk_allocation_payment FOREIGN KEY (payment_no)
        REFERENCES contract_payment_tb (payment_no),
    CONSTRAINT fk_allocation_receipt FOREIGN KEY (receipt_no)
        REFERENCES contract_receipt_tb (receipt_no),
    CONSTRAINT fk_allocation_invoice FOREIGN KEY (invoice_no)
        REFERENCES contract_invoice_tb (invoice_no) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_allocation_plan FOREIGN KEY (plan_id)
        REFERENCES contract_payment_plan_tb (id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_allocation_reversal FOREIGN KEY (reversal_of_allocation_no)
        REFERENCES payment_allocation_tb (allocation_no) ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='付款/收款核销分配（多对多：付款单-发票-合同-计划）';

-- ---------------------------------------------------------------------------
-- 10. payment_ledger_tb：应收应付流水/分录（余额由流水计算，支持 reversal_of）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS payment_ledger_tb (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
    entry_no VARCHAR(64) NOT NULL COMMENT '分录/流水编号',
    posting_date DATE NOT NULL COMMENT '过账日期',
    account_type VARCHAR(16) NOT NULL COMMENT 'Receivable/Payable',
    party_id VARCHAR(64) NULL COMMENT '相对方 party_id',
    contract_no VARCHAR(64) NULL COMMENT '合同编号',
    voucher_type VARCHAR(32) NOT NULL COMMENT '来源单据类型',
    voucher_no VARCHAR(64) NOT NULL COMMENT '来源单据号',
    against_voucher_type VARCHAR(32) NULL COMMENT '被核销单据类型',
    against_voucher_no VARCHAR(64) NULL COMMENT '被核销单据号',
    debit_amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '借方金额(原币)',
    credit_amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '贷方金额(原币)',
    amount_type VARCHAR(32) NOT NULL DEFAULT 'ledger' COMMENT '金额口径：ledger/debit/credit/reversal',
    currency CHAR(3) NOT NULL DEFAULT 'CNY' COMMENT '原币币种',
    exchange_rate DECIMAL(18,6) NOT NULL DEFAULT 1.000000 COMMENT '汇率',
    base_amount DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '本位币净额(借-贷)',
    period_type VARCHAR(16) NOT NULL DEFAULT 'instant' COMMENT 'instant/duration',
    fiscal_year SMALLINT NULL COMMENT '所属财年',
    fiscal_period TINYINT NULL COMMENT '所属财期(1-12)',
    due_date DATE NULL COMMENT '到期日',
    cost_center VARCHAR(64) NULL COMMENT '成本中心',
    project_code VARCHAR(64) NULL COMMENT '项目编码',
    status VARCHAR(16) NOT NULL DEFAULT 'posted' COMMENT 'draft/posted/reversed',
    reversal_of_entry_no VARCHAR(64) NULL COMMENT '冲销原分录编号',
    version_no INT NOT NULL DEFAULT 1 COMMENT '版本号',
    created_by VARCHAR(64) NULL COMMENT '创建人',
    source_batch VARCHAR(64) NULL COMMENT '来源批次',
    source_dataset VARCHAR(64) NULL COMMENT '来源数据集',
    source_file VARCHAR(255) NULL COMMENT '来源文件',
    source_row_no BIGINT NULL COMMENT '来源行号',
    source_row_hash CHAR(64) NULL COMMENT '来源行哈希(sha256)',
    rule_version VARCHAR(64) NULL COMMENT '规则/清洗版本',
    idempotency_key VARCHAR(128) NOT NULL COMMENT '幂等键',
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间',
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '更新时间',
    PRIMARY KEY (id),
    UNIQUE KEY uq_payment_ledger_entry_no (entry_no),
    UNIQUE KEY uq_payment_ledger_idempotency (idempotency_key),
    KEY idx_payment_ledger_posting (posting_date, account_type),
    KEY idx_payment_ledger_party (party_id),
    KEY idx_payment_ledger_contract (contract_no),
    KEY idx_payment_ledger_voucher (voucher_type, voucher_no),
    KEY idx_payment_ledger_against (against_voucher_type, against_voucher_no),
    KEY idx_payment_ledger_period (fiscal_year, fiscal_period),
    KEY idx_payment_ledger_reversal (reversal_of_entry_no),
    CONSTRAINT chk_payment_ledger_account_type CHECK (account_type IN ('Receivable', 'Payable')),
    CONSTRAINT chk_payment_ledger_status CHECK (status IN ('draft', 'posted', 'reversed')),
    CONSTRAINT chk_payment_ledger_period_type CHECK (period_type IN ('instant', 'duration')),
    CONSTRAINT chk_payment_ledger_fiscal_period CHECK (fiscal_period IS NULL OR fiscal_period BETWEEN 1 AND 12),
    CONSTRAINT chk_payment_ledger_amount CHECK (debit_amount >= 0 AND credit_amount >= 0 AND (debit_amount > 0 OR credit_amount > 0)),
    CONSTRAINT fk_payment_ledger_party FOREIGN KEY (party_id)
        REFERENCES party_tb (party_id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_payment_ledger_reversal FOREIGN KEY (reversal_of_entry_no)
        REFERENCES payment_ledger_tb (entry_no) ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='应收应付流水/分录（余额与对账由流水聚合，错误用冲销而非覆盖）';

-- ---------------------------------------------------------------------------
-- 11. approval_instance_tb：审批实例（状态机）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS approval_instance_tb (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
    instance_no VARCHAR(64) NOT NULL COMMENT '审批实例编号',
    biz_type VARCHAR(32) NOT NULL COMMENT '业务类型（contract_change/payment/receipt/...）',
    biz_no VARCHAR(64) NOT NULL COMMENT '业务单据号',
    rule_id VARCHAR(64) NULL COMMENT '审批规则编号',
    amount_threshold DECIMAL(18,2) NULL COMMENT '触发审批的金额阈值(原币)',
    amount_type VARCHAR(32) NOT NULL DEFAULT 'approval_threshold' COMMENT '金额口径：approval_threshold',
    currency CHAR(3) NOT NULL DEFAULT 'CNY' COMMENT '阈值币种',
    exchange_rate DECIMAL(18,6) NOT NULL DEFAULT 1.000000 COMMENT '汇率',
    base_amount DECIMAL(18,2) NULL COMMENT '阈值本位币金额',
    period_type VARCHAR(16) NOT NULL DEFAULT 'duration' COMMENT 'instant/duration',
    fiscal_year SMALLINT NULL COMMENT '所属财年',
    fiscal_period TINYINT NULL COMMENT '所属财期(1-12)',
    status VARCHAR(16) NOT NULL DEFAULT 'pending' COMMENT 'pending/approved/rejected/cancelled',
    current_step INT NOT NULL DEFAULT 1 COMMENT '当前审批步骤',
    requester VARCHAR(64) NULL COMMENT '发起人',
    requested_at DATETIME NULL COMMENT '发起时间',
    finished_at DATETIME NULL COMMENT '结束时间',
    version_no INT NOT NULL DEFAULT 1 COMMENT '版本号',
    created_by VARCHAR(64) NULL COMMENT '创建人',
    source_batch VARCHAR(64) NULL COMMENT '来源批次',
    source_dataset VARCHAR(64) NULL COMMENT '来源数据集',
    source_file VARCHAR(255) NULL COMMENT '来源文件',
    source_row_no BIGINT NULL COMMENT '来源行号',
    source_row_hash CHAR(64) NULL COMMENT '来源行哈希(sha256)',
    rule_version VARCHAR(64) NULL COMMENT '规则/清洗版本',
    idempotency_key VARCHAR(128) NOT NULL COMMENT '幂等键',
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间',
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '更新时间',
    PRIMARY KEY (id),
    UNIQUE KEY uq_approval_instance_no (instance_no),
    UNIQUE KEY uq_approval_instance_idempotency (idempotency_key),
    KEY idx_approval_instance_biz (biz_type, biz_no),
    KEY idx_approval_instance_status (status),
    CONSTRAINT chk_approval_instance_status CHECK (status IN ('pending', 'approved', 'rejected', 'cancelled')),
    CONSTRAINT chk_approval_instance_period_type CHECK (period_type IN ('instant', 'duration')),
    CONSTRAINT chk_approval_instance_fiscal_period CHECK (fiscal_period IS NULL OR fiscal_period BETWEEN 1 AND 12),
    CONSTRAINT chk_approval_instance_current_step CHECK (current_step >= 1)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='审批实例（显式状态机 + 金额阈值 + 来源追溯）';

-- ---------------------------------------------------------------------------
-- 12. approval_record_tb：审批记录（每一步决策与证据）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS approval_record_tb (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
    instance_no VARCHAR(64) NOT NULL COMMENT '审批实例编号（外键 -> approval_instance_tb.instance_no）',
    step_no INT NOT NULL COMMENT '审批步骤号',
    approver VARCHAR(64) NOT NULL COMMENT '审批人',
    decision VARCHAR(16) NOT NULL COMMENT 'approved/rejected/delegated/recalled',
    `comment` TEXT NULL COMMENT '审批意见',
    decided_at DATETIME NULL COMMENT '决策时间',
    evidence_ref VARCHAR(255) NULL COMMENT '证据引用（单据/文件/链接）',
    version_no INT NOT NULL DEFAULT 1 COMMENT '版本号',
    created_by VARCHAR(64) NULL COMMENT '创建人',
    source_batch VARCHAR(64) NULL COMMENT '来源批次',
    source_dataset VARCHAR(64) NULL COMMENT '来源数据集',
    source_file VARCHAR(255) NULL COMMENT '来源文件',
    source_row_no BIGINT NULL COMMENT '来源行号',
    source_row_hash CHAR(64) NULL COMMENT '来源行哈希(sha256)',
    rule_version VARCHAR(64) NULL COMMENT '规则/清洗版本',
    idempotency_key VARCHAR(128) NOT NULL COMMENT '幂等键',
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间',
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '更新时间',
    PRIMARY KEY (id),
    UNIQUE KEY uq_approval_record_step (instance_no, step_no, approver),
    UNIQUE KEY uq_approval_record_idempotency (idempotency_key),
    KEY idx_approval_record_approver (approver),
    KEY idx_approval_record_decided (decided_at),
    CONSTRAINT chk_approval_record_decision CHECK (decision IN ('approved', 'rejected', 'delegated', 'recalled')),
    CONSTRAINT chk_approval_record_step CHECK (step_no >= 1),
    CONSTRAINT fk_approval_record_instance FOREIGN KEY (instance_no)
        REFERENCES approval_instance_tb (instance_no) ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='审批记录（步骤、审批人、决策、证据；不可覆盖历史）';

-- ---------------------------------------------------------------------------
-- 13. audit_log_tb：审计日志（变更前后快照、操作者、原因）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS audit_log_tb (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
    entity_type VARCHAR(64) NOT NULL COMMENT '实体类型（表名/业务对象）',
    entity_id VARCHAR(128) NOT NULL COMMENT '实体主键/业务编号',
    action VARCHAR(64) NOT NULL COMMENT '动作（create/update/confirm/reverse/...）',
    actor VARCHAR(64) NULL COMMENT '操作者',
    before_json JSON NULL COMMENT '变更前快照',
    after_json JSON NULL COMMENT '变更后快照',
    reason VARCHAR(255) NULL COMMENT '变更原因',
    trace_id VARCHAR(64) NULL COMMENT '链路追踪 id',
    version_no INT NOT NULL DEFAULT 1 COMMENT '版本号',
    created_by VARCHAR(64) NULL COMMENT '创建人',
    source_batch VARCHAR(64) NULL COMMENT '来源批次',
    source_dataset VARCHAR(64) NULL COMMENT '来源数据集',
    source_file VARCHAR(255) NULL COMMENT '来源文件',
    source_row_no BIGINT NULL COMMENT '来源行号',
    source_row_hash CHAR(64) NULL COMMENT '来源行哈希(sha256)',
    rule_version VARCHAR(64) NULL COMMENT '规则/清洗版本',
    idempotency_key VARCHAR(128) NOT NULL COMMENT '幂等键',
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间',
    updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6) COMMENT '更新时间',
    PRIMARY KEY (id),
    UNIQUE KEY uq_audit_log_idempotency (idempotency_key),
    KEY idx_audit_log_entity (entity_type, entity_id, created_at),
    KEY idx_audit_log_actor (actor, created_at),
    KEY idx_audit_log_batch (source_batch)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='审计日志（实体、动作、操作者、前后快照、原因与来源批次）';

-- ---------------------------------------------------------------------------
-- 兼容/汇总视图
-- 说明：以下视图只读新表；旧表依赖关系在各视图注释中列明，仅用于对账参照，
--       不修改旧表数据，也不替代旧表仍保留的兼容查询。
-- ---------------------------------------------------------------------------

-- v_contract_payment_summary：按合同的付款/收款/核销/计划汇总。
-- 旧表依赖说明：本视图不硬依赖旧表；它是旧快照 payment_tb(paid_amount/unpaid_amount)、
--   contract_pay_stage_tb、contract_receive_stage_tb、contract_main_tb 的汇总替代口径。
--   与旧台账对账时，请在查询外层显式 LEFT JOIN contract_main_tb（只读），不在视图内固化。
CREATE OR REPLACE VIEW v_contract_payment_summary AS
SELECT
    c.contract_no,
    COALESCE(p.payment_count, 0) AS payment_count,
    COALESCE(p.payment_amount, 0.00) AS payment_amount,
    COALESCE(p.payment_base_amount, 0.00) AS payment_base_amount,
    COALESCE(r.receipt_count, 0) AS receipt_count,
    COALESCE(r.receipt_amount, 0.00) AS receipt_amount,
    COALESCE(r.receipt_base_amount, 0.00) AS receipt_base_amount,
    COALESCE(a.allocation_count, 0) AS allocation_count,
    COALESCE(a.allocated_amount, 0.00) AS allocated_amount,
    COALESCE(a.allocated_base_amount, 0.00) AS allocated_base_amount,
    COALESCE(pl.plan_count, 0) AS plan_count,
    COALESCE(pl.planned_amount, 0.00) AS planned_amount,
    COALESCE(pl.planned_base_amount, 0.00) AS planned_base_amount
FROM (
    SELECT contract_no FROM contract_payment_tb
    UNION
    SELECT contract_no FROM contract_receipt_tb
    UNION
    SELECT contract_no FROM payment_allocation_tb
    UNION
    SELECT contract_no FROM contract_payment_plan_tb
) c
LEFT JOIN (
    SELECT
        contract_no,
        COUNT(*) AS payment_count,
        SUM(CASE WHEN status = 'confirmed' THEN amount ELSE 0.00 END) AS payment_amount,
        SUM(CASE WHEN status = 'confirmed' THEN base_amount ELSE 0.00 END) AS payment_base_amount
    FROM contract_payment_tb
    WHERE reversal_of_payment_no IS NULL
    GROUP BY contract_no
) p ON p.contract_no = c.contract_no
LEFT JOIN (
    SELECT
        contract_no,
        COUNT(*) AS receipt_count,
        SUM(CASE WHEN status = 'confirmed' THEN amount ELSE 0.00 END) AS receipt_amount,
        SUM(CASE WHEN status = 'confirmed' THEN base_amount ELSE 0.00 END) AS receipt_base_amount
    FROM contract_receipt_tb
    WHERE reversal_of_receipt_no IS NULL
    GROUP BY contract_no
) r ON r.contract_no = c.contract_no
LEFT JOIN (
    SELECT
        contract_no,
        COUNT(*) AS allocation_count,
        SUM(CASE WHEN status = 'posted' THEN allocated_amount ELSE 0.00 END) AS allocated_amount,
        SUM(CASE WHEN status = 'posted' THEN base_amount ELSE 0.00 END) AS allocated_base_amount
    FROM payment_allocation_tb
    WHERE reversal_of_allocation_no IS NULL
    GROUP BY contract_no
) a ON a.contract_no = c.contract_no
LEFT JOIN (
    SELECT
        contract_no,
        COUNT(*) AS plan_count,
        SUM(planned_amount) AS planned_amount,
        SUM(base_amount) AS planned_base_amount
    FROM contract_payment_plan_tb
    WHERE status <> 'cancelled'
    GROUP BY contract_no
) pl ON pl.contract_no = c.contract_no;

-- v_contract_balance：合同余额 = 交易流水净额 - 已核销分配额（本位币）。
-- 旧表依赖说明：旧表 contract_main_tb.contract_amount / paid_amount / payable_unpaid 与
--   contract_change_tb.change_amount/new_amount 仅作历史对账参照，本视图不读取、不写回；
--   如对账差异，请把本视图结果与上述旧表做外连接比对。
CREATE OR REPLACE VIEW v_contract_balance AS
SELECT
    s.contract_no,
    COALESCE(t.txn_count, 0) AS txn_count,
    COALESCE(t.obligation_base_amount, 0.00) AS obligation_base_amount,
    COALESCE(t.reversal_base_amount, 0.00) AS reversal_base_amount,
    COALESCE(t.net_txn_base_amount, 0.00) AS net_txn_base_amount,
    s.payment_amount,
    s.payment_base_amount,
    s.receipt_amount,
    s.receipt_base_amount,
    s.allocated_amount AS payment_allocated_amount,
    s.allocated_base_amount AS payment_allocated_base_amount,
    ROUND(COALESCE(t.net_txn_base_amount, 0.00) - COALESCE(s.allocated_base_amount, 0.00), 2) AS balance_base_amount
FROM v_contract_payment_summary s
LEFT JOIN (
    SELECT
        contract_no,
        COUNT(*) AS txn_count,
        SUM(CASE WHEN txn_type IN ('award', 'change', 'obligation') THEN base_amount ELSE 0.00 END) AS obligation_base_amount,
        SUM(CASE WHEN txn_type IN ('deobligation', 'reversal') THEN ABS(base_amount) ELSE 0.00 END) AS reversal_base_amount,
        SUM(base_amount) AS net_txn_base_amount
    FROM contract_txn_tb
    WHERE is_deleted = 0
    GROUP BY contract_no
) t ON t.contract_no = s.contract_no;

-- v_contract_txn_summary：按合同/财年/财期/币种/交易类型/金额口径汇总交易流水。
-- 旧表依赖说明：对应旧表 contract_change_tb（变更前后金额）与 contract_pay_stage_tb 的
--   流水口径升级；本视图只读新表 contract_txn_tb，不读取旧表。
CREATE OR REPLACE VIEW v_contract_txn_summary AS
SELECT
    contract_no,
    fiscal_year,
    fiscal_period,
    period_type,
    currency,
    txn_type,
    amount_type,
    COUNT(*) AS txn_count,
    COUNT(DISTINCT award_key) AS award_count,
    SUM(amount) AS net_amount,
    SUM(base_amount) AS net_base_amount,
    SUM(CASE WHEN amount < 0 THEN amount ELSE 0.00 END) AS negative_amount,
    SUM(CASE WHEN amount = 0 THEN 1 ELSE 0 END) AS zero_count,
    MIN(txn_date) AS first_txn_date,
    MAX(txn_date) AS last_txn_date
FROM contract_txn_tb
WHERE is_deleted = 0
GROUP BY contract_no, fiscal_year, fiscal_period, period_type, currency, txn_type, amount_type;
