-- state_store MySQL 状态表（CHATBI_STATE_BACKEND=mysql）
-- 幂等增量 DDL：只 CREATE TABLE IF NOT EXISTS，不修改业务库旧表；需在目标库（如 finance_chatbi / chatbi_state）执行。
-- init_db() 在 MySQL 后端也会按相同结构自动建表；本文件供 DBA 预置/审计使用。

CREATE TABLE IF NOT EXISTS jobs (
    job_id VARCHAR(64) PRIMARY KEY,
    session_id VARCHAR(255) NULL,
    question TEXT NULL,
    status VARCHAR(16) NULL,
    created DOUBLE NULL,
    started DOUBLE NULL,
    finished DOUBLE NULL,
    result_json LONGTEXT NULL,
    error TEXT NULL,
    worker_id VARCHAR(128) NULL,
    lease_until DOUBLE NULL,
    lease_token VARCHAR(64) NULL,
    role VARCHAR(32) NULL,
    dept VARCHAR(100) NULL,
    kind VARCHAR(32) NULL,
    request_id VARCHAR(64) NULL,
    log_id BIGINT NULL,
    KEY idx_jobs_status_created (status, created),
    KEY idx_jobs_session_status (session_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS audit (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    ts DOUBLE NULL,
    request_id VARCHAR(64) NULL,
    job_id VARCHAR(64) NULL,
    session_id VARCHAR(255) NULL,
    question TEXT NULL,
    intent VARCHAR(64) NULL,
    source TEXT NULL,
    sql_text TEXT NULL,
    answer_len INT NULL,
    latency_ms DOUBLE NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS feedback (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    ts DOUBLE NULL,
    job_id VARCHAR(64) NULL,
    session_id VARCHAR(255) NULL,
    rating INT NULL,
    comment TEXT NULL,
    question TEXT NULL,
    intent VARCHAR(64) NULL,
    source TEXT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS query_log (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    ts DOUBLE NULL,
    job_id VARCHAR(64) NULL,
    session_id VARCHAR(255) NULL,
    question TEXT NULL,
    intent VARCHAR(64) NULL,
    source TEXT NULL,
    status VARCHAR(16) NULL,
    elapsed_ms INT NULL,
    ua VARCHAR(300) NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS review_queue (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    ts DOUBLE NULL,
    job_id VARCHAR(64) NULL,
    session_id VARCHAR(255) NULL,
    question TEXT NULL,
    intent VARCHAR(64) NULL,
    answer TEXT NULL,
    sql_text TEXT NULL,
    meta_json LONGTEXT NULL,
    status VARCHAR(16) DEFAULT 'pending',
    reviewer VARCHAR(100) NULL,
    decision_note TEXT NULL,
    decided_ts DOUBLE NULL,
    UNIQUE KEY uq_review_queue_job (job_id),
    KEY idx_review_queue_status_ts (status, ts)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS review_events (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    ts DOUBLE NULL,
    review_id BIGINT NULL,
    job_id VARCHAR(64) NULL,
    action VARCHAR(32) NULL,
    reviewer VARCHAR(100) NULL,
    role VARCHAR(50) NULL,
    note TEXT NULL,
    KEY idx_review_events_ts (ts)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS resource_owners (
    resource_type VARCHAR(32) NOT NULL,
    resource_id VARCHAR(128) NOT NULL,
    tenant_id VARCHAR(64) NOT NULL DEFAULT 'default',
    user_id VARCHAR(128) NOT NULL DEFAULT 'anonymous',
    created_ts DOUBLE NULL,
    PRIMARY KEY (resource_type, resource_id),
    KEY idx_resource_owners_owner (tenant_id, user_id, resource_type)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
