-- LangGraph 会话检查点 MySQL 表（CHATBI_CHECKPOINT_BACKEND=mysql）
-- 幂等增量 DDL：只 CREATE TABLE IF NOT EXISTS，不修改业务库/状态库旧表；需在目标库（如 finance_chatbi）执行。
-- checkpoint_store.MySQLCheckpointSaver.setup() 初始化时会自动执行同一套 DDL；本文件供 DBA 预置/审计使用。
-- 主键长度说明：InnoDB 默认 utf8mb4 4 字节/字符、索引键上限 3072 字节；
-- checkpoints: 191 + 255 + 128 = 574 字符（2296 字节）；checkpoint_writes: + task_id 128（2808 字节）+ idx 4 字节 < 3072。

CREATE TABLE IF NOT EXISTS checkpoints (
    thread_id VARCHAR(191) NOT NULL,
    checkpoint_ns VARCHAR(255) NOT NULL DEFAULT '',
    checkpoint_id VARCHAR(128) NOT NULL,
    parent_checkpoint_id VARCHAR(128) NULL,
    `type` VARCHAR(32) NULL,
    `checkpoint` LONGBLOB NULL,
    `metadata` LONGBLOB NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS checkpoint_writes (
    thread_id VARCHAR(191) NOT NULL,
    checkpoint_ns VARCHAR(255) NOT NULL DEFAULT '',
    checkpoint_id VARCHAR(128) NOT NULL,
    task_id VARCHAR(128) NOT NULL,
    task_path VARCHAR(512) NOT NULL DEFAULT '',
    idx INT NOT NULL,
    channel VARCHAR(255) NOT NULL,
    `type` VARCHAR(32) NULL,
    `value` LONGBLOB NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
