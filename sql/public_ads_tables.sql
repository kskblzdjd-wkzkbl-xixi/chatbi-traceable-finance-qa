-- CHATBI 公开数据湖仓 ADS 问答小表（MySQL 8.0.16+）
-- 来源：chatbi_public_data/warehouse/ads/*.csv（ADS v1 每表 <= 10,000 行）
-- 原则：只新增 5 张公开数据 ADS 表；不修改、不删除任何已有业务表/台账表。
-- 金额统一 DECIMAL(18,2)；count 指标用 BIGINT；财年 SMALLINT（-1 表示缺失/无法解析）。
-- 本文件只包含 CREATE TABLE IF NOT EXISTS，可重复执行。

SET NAMES utf8mb4;

-- ---------------------------------------------------------------------------
-- 1. pub_contract_agency_year_tb：公开合同-授标机构-财年汇总（USAspending 全量有效合同）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS pub_contract_agency_year_tb (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
    awarding_agency_code VARCHAR(16) NOT NULL COMMENT '授标机构代码（USAspending awarding_agency_code；缺失记 (missing)）',
    awarding_agency_name VARCHAR(255) NOT NULL COMMENT '授标机构名称（USAspending awarding_agency_name）',
    fiscal_year SMALLINT NOT NULL COMMENT '美国联邦财年 FY（-1 表示缺失）',
    transaction_count BIGINT NOT NULL DEFAULT 0 COMMENT '合同交易笔数（COUNT(*)）',
    award_count BIGINT NOT NULL DEFAULT 0 COMMENT '合同/奖励数（COUNT(DISTINCT award_key)）',
    recipient_count BIGINT NOT NULL DEFAULT 0 COMMENT '受援方数（COUNT(DISTINCT recipient_uei)，空白 UEI 不计）',
    obligation_sum DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '联邦义务金额合计 USD（federal_action_obligation 可加总，含负值冲销）',
    obligation_avg DECIMAL(18,2) NULL COMMENT '单笔联邦义务金额均值 USD',
    obligation_max DECIMAL(18,2) NULL COMMENT '单笔联邦义务金额最大值 USD',
    PRIMARY KEY (id),
    UNIQUE KEY uq_pub_contract_agency_year (awarding_agency_code, awarding_agency_name, fiscal_year),
    KEY idx_pub_cay_fy (fiscal_year),
    KEY idx_pub_cay_name_fy (awarding_agency_name, fiscal_year, obligation_sum)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_as_cs
  COMMENT='公开合同 ADS：授标机构 × 财年汇总（USAspending Contracts Delta 全量有效行，金额 USD）';

-- ---------------------------------------------------------------------------
-- 2. pub_contract_naics_year_tb：公开合同-NAICS 行业-财年汇总
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS pub_contract_naics_year_tb (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
    naics_code VARCHAR(16) NOT NULL COMMENT 'NAICS 行业代码（缺失记 (missing)）',
    naics_description VARCHAR(512) NULL COMMENT 'NAICS 行业描述（源数据英文描述，未翻译）',
    fiscal_year SMALLINT NOT NULL COMMENT '美国联邦财年 FY（-1 表示缺失）',
    transaction_count BIGINT NOT NULL DEFAULT 0 COMMENT '合同交易笔数',
    award_count BIGINT NOT NULL DEFAULT 0 COMMENT '合同/奖励数（COUNT(DISTINCT award_key)）',
    obligation_sum DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '联邦义务金额合计 USD（federal_action_obligation）',
    PRIMARY KEY (id),
    UNIQUE KEY uq_pub_contract_naics_year (naics_code, fiscal_year),
    KEY idx_pub_cny_fy (fiscal_year),
    KEY idx_pub_cny_naics_fy (naics_code, fiscal_year, obligation_sum)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_as_cs
  COMMENT='公开合同 ADS：NAICS × 财年汇总（v1 截断 Top 10,000 行，完整明细见 DWS Parquet）';

-- ---------------------------------------------------------------------------
-- 3. pub_contract_state_year_tb：公开合同-受援州-财年汇总
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS pub_contract_state_year_tb (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
    recipient_state_code VARCHAR(16) NOT NULL COMMENT '受援方州/地区代码（recipient_state_code；缺失记 (missing)）',
    fiscal_year SMALLINT NOT NULL COMMENT '美国联邦财年 FY（-1 表示缺失）',
    transaction_count BIGINT NOT NULL DEFAULT 0 COMMENT '合同交易笔数',
    recipient_count BIGINT NOT NULL DEFAULT 0 COMMENT '受援方数（COUNT(DISTINCT recipient_uei)）',
    obligation_sum DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '联邦义务金额合计 USD（federal_action_obligation）',
    PRIMARY KEY (id),
    UNIQUE KEY uq_pub_contract_state_year (recipient_state_code, fiscal_year),
    KEY idx_pub_csy_fy (fiscal_year),
    KEY idx_pub_csy_state_fy (recipient_state_code, fiscal_year, obligation_sum)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_as_cs
  COMMENT='公开合同 ADS：受援州 × 财年汇总（USAspending Contracts Delta 全量有效行，金额 USD）';

-- ---------------------------------------------------------------------------
-- 4. pub_fsds_tag_year_tb：SEC FSDS-科目-财年汇总（8-ZIP 抽样）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS pub_fsds_tag_year_tb (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
    tag VARCHAR(255) NOT NULL COMMENT 'SEC XBRL 科目 tag（缺失记 (missing)）',
    fiscal_year SMALLINT NOT NULL COMMENT '财年（-1 表示缺失）',
    uom VARCHAR(32) NOT NULL COMMENT '计量单位（uom，例如 USD/SHARES/PURE，不可跨单位直接加总）',
    company_count BIGINT NOT NULL DEFAULT 0 COMMENT '公司数（COUNT(DISTINCT cik)）',
    fact_count BIGINT NOT NULL DEFAULT 0 COMMENT '事实条数（num 事实行数）',
    value_sum DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '数值合计（单位由 uom 决定；仅 USD 行为美元）',
    value_avg DECIMAL(18,2) NULL COMMENT '数值均值（单位由 uom 决定；仅 USD 行为美元）',
    PRIMARY KEY (id),
    UNIQUE KEY uq_pub_fsds_tag_year (tag, fiscal_year, uom),
    KEY idx_pub_fty_fy (fiscal_year),
    KEY idx_pub_fty_tag_fy (tag, fiscal_year, fact_count)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_as_cs
  COMMENT='公开财报 ADS：SEC XBRL 科目 × 财年 × 单位汇总（8-ZIP 抽样，v1 截断 Top 10,000 行）';

-- ---------------------------------------------------------------------------
-- 5. pub_assistance_agency_year_tb：公开援助-援助机构-财年汇总（clean 抽样）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS pub_assistance_agency_year_tb (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
    awarding_agency_name VARCHAR(255) NOT NULL COMMENT '援助机构名称（awarding_agency_name）',
    fiscal_year SMALLINT NOT NULL COMMENT '美国联邦财年 FY（-1 表示缺失）',
    transaction_count BIGINT NOT NULL DEFAULT 0 COMMENT '援助交易笔数',
    recipient_count BIGINT NOT NULL DEFAULT 0 COMMENT '受援方数（COUNT(DISTINCT recipient_uei)，空白 UEI 不计）',
    obligation_sum DECIMAL(18,2) NOT NULL DEFAULT 0.00 COMMENT '联邦援助义务金额合计 USD（federal_action_obligation，不是合同额）',
    PRIMARY KEY (id),
    UNIQUE KEY uq_pub_assistance_agency_year (awarding_agency_name, fiscal_year),
    KEY idx_pub_aay_fy (fiscal_year),
    KEY idx_pub_aay_name_fy (awarding_agency_name, fiscal_year, obligation_sum)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_as_cs
  COMMENT='公开援助 ADS：援助机构 × 财年汇总（clean_samples 81,163 条中的 5,504 条抽样）';
