#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CHATBI 公开数据湖仓（DWD / DWS / ADS）本地 Spark 构仓脚本。

数据全部来自仓库外官方公开数据目录（默认 C:\\Users\\26647\\Desktop\\chatbi_public_data）：
  - DWD：dwd_usaspending_contracts（合同全量 3,671,500 行，复用既有 Spark Parquet）
         dwd_sec_fsds_facts（SEC Spark 8-ZIP 抽样产物，scope=sample_8zips）
         dwd_public_clean_samples（81,163 条 clean 抽样，scope=clean_sample_81163）
  - DWS：5 张按机构/NAICS/州/科目/援助机构 + 财年的聚合 Parquet
  - ADS：5 张问答小表（CSV + Parquet，默认 v1 每表 <= 10,000 行），去掉内部 metadata

只读取已完成的公开数据产物、只写仓库外 warehouse 与仓库内报告目录；
不修改任何 MySQL 业务表、不删除旧表、不写 git。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import shutil
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RULE_VERSION = "public-ads-v1"
DATASET_VERSION = "public_ads_v1"
ADS_MAX_ROWS = 10000

DEFAULT_PUBLIC_DATA_DIR = Path(
    os.environ.get("CHATBI_PUBLIC_DATA_DIR", str(Path.home() / "Desktop" / "chatbi_public_data"))
)

# ---------------------------------------------------------------------------
# ADS 表定义（同时作为 catalog / manifest / import / 测试的唯一口径来源）
# columns 只含业务列：source_dataset / batch_id / rule_version / scope 等内部
# metadata 保留在 DWS/DWD 与 catalog，不进入 ADS 表。
# ---------------------------------------------------------------------------
ADS_TABLES = {
    "pub_contract_agency_year_tb": {
        "dws_table": "dws_contract_agency_year",
        "cn_name": "公开合同-授标机构-财年汇总",
        "grain": "一行 = 一个授标机构（awarding_agency_code + awarding_agency_name）× 一个美国联邦财年",
        "columns": [
            "awarding_agency_code", "awarding_agency_name", "fiscal_year",
            "transaction_count", "award_count", "recipient_count",
            "obligation_sum", "obligation_avg", "obligation_max",
        ],
        "money_columns": ["obligation_sum", "obligation_avg", "obligation_max"],
        "count_columns": ["transaction_count", "award_count", "recipient_count"],
        "key_columns": ["awarding_agency_code", "awarding_agency_name", "fiscal_year"],
        "amount_column": "obligation_sum",
        "count_column": "transaction_count",
        "order_by": [("obligation_sum", "desc")],
        "scope": "full",
        "source_dataset": "usaspending_contracts",
        "source": "USAspending Award Data Archive Contracts Delta 20261216（全量合同交易，剔除 correction_delete_ind='D' 的作废行后聚合）",
    },
    "pub_contract_naics_year_tb": {
        "dws_table": "dws_contract_naics_year",
        "cn_name": "公开合同-NAICS 行业-财年汇总",
        "grain": "一行 = 一个 NAICS 行业代码 × 一个美国联邦财年",
        "columns": [
            "naics_code", "naics_description", "fiscal_year",
            "transaction_count", "award_count", "obligation_sum",
        ],
        "money_columns": ["obligation_sum"],
        "count_columns": ["transaction_count", "award_count"],
        "key_columns": ["naics_code", "fiscal_year"],
        "amount_column": "obligation_sum",
        "count_column": "transaction_count",
        "order_by": [("obligation_sum", "desc")],
        "scope": "full",
        "source_dataset": "usaspending_contracts",
        "source": "USAspending Award Data Archive Contracts Delta 20261216（全量合同交易，剔除作废行后聚合）",
    },
    "pub_contract_state_year_tb": {
        "dws_table": "dws_contract_state_year",
        "cn_name": "公开合同-受援州-财年汇总",
        "grain": "一行 = 一个受援州/地区代码（recipient_state_code）× 一个美国联邦财年",
        "columns": [
            "recipient_state_code", "fiscal_year",
            "transaction_count", "recipient_count", "obligation_sum",
        ],
        "money_columns": ["obligation_sum"],
        "count_columns": ["transaction_count", "recipient_count"],
        "key_columns": ["recipient_state_code", "fiscal_year"],
        "amount_column": "obligation_sum",
        "count_column": "transaction_count",
        "order_by": [("obligation_sum", "desc")],
        "scope": "full",
        "source_dataset": "usaspending_contracts",
        "source": "USAspending Award Data Archive Contracts Delta 20261216（全量合同交易，剔除作废行后聚合）",
    },
    "pub_fsds_tag_year_tb": {
        "dws_table": "dws_fsds_tag_year",
        "cn_name": "SEC FSDS-科目-财年汇总",
        "grain": "一行 = 一个 XBRL 科目 tag × 一个财年 × 一个计量单位 uom",
        "columns": [
            "tag", "fiscal_year", "uom",
            "company_count", "fact_count", "value_sum", "value_avg",
        ],
        "money_columns": ["value_sum", "value_avg"],
        "count_columns": ["company_count", "fact_count"],
        "key_columns": ["tag", "fiscal_year", "uom"],
        "amount_column": "value_sum",
        "count_column": "fact_count",
        "order_by": [("fact_count", "desc"), ("value_sum", "desc")],
        "scope": "sample_8zips",
        "source_dataset": "sec_fsds",
        "source": "SEC EDGAR Financial Statement Data Sets（既有 Spark 8-ZIP 抽样产物，非 71 个季度 ZIP 全量）",
    },
    "pub_assistance_agency_year_tb": {
        "dws_table": "dws_assistance_agency_year",
        "cn_name": "公开援助-援助机构-财年汇总（抽样）",
        "grain": "一行 = 一个援助机构（awarding_agency_name）× 一个美国联邦财年",
        "columns": [
            "awarding_agency_name", "fiscal_year",
            "transaction_count", "recipient_count", "obligation_sum",
        ],
        "money_columns": ["obligation_sum"],
        "count_columns": ["transaction_count", "recipient_count"],
        "key_columns": ["awarding_agency_name", "fiscal_year"],
        "amount_column": "obligation_sum",
        "count_column": "transaction_count",
        "order_by": [("obligation_sum", "desc")],
        "scope": "clean_sample_81163",
        "source_dataset": "usaspending_assistance",
        "source": "chatbi_public_data/derived/full_audit/clean_samples.jsonl.gz 中的 usaspending_assistance 抽样（5,504 条），非全量援助数据",
    },
}

DWS_SOURCE = {
    "dws_contract_agency_year": ADS_TABLES["pub_contract_agency_year_tb"]["source"],
    "dws_contract_naics_year": ADS_TABLES["pub_contract_naics_year_tb"]["source"],
    "dws_contract_state_year": ADS_TABLES["pub_contract_state_year_tb"]["source"],
    "dws_fsds_tag_year": ADS_TABLES["pub_fsds_tag_year_tb"]["source"],
    "dws_assistance_agency_year": ADS_TABLES["pub_assistance_agency_year_tb"]["source"],
}

DWD_GRAIN = {
    "dwd_usaspending_contracts": "一行 = 一笔 USAspending 联邦合同交易（contract_transaction，含作废标记行）",
    "dwd_sec_fsds_facts": "一行 = 一条 SEC FSDS num 事实（经清洗去重后的 8-ZIP 抽样）",
    "dwd_public_clean_samples": "一行 = 一条公开数据 clean 抽样记录（81,163 条，规则预标注）",
}


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def json_default(o):
    if isinstance(o, Decimal):
        return str(o)
    if isinstance(o, Path):
        return str(o)
    return str(o)


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, default=json_default) + "\n", encoding="utf-8")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _dir_fingerprint(path: Path) -> dict:
    if not path.exists():
        return {"path": str(path), "exists": False}
    if path.is_file():
        return {"path": str(path), "exists": True, "bytes": path.stat().st_size, "sha256": sha256_file(path)}
    files = 0
    total = 0
    entries = sorted(p.name for p in path.iterdir())
    for p in path.rglob("*"):
        if p.is_file():
            files += 1
            total += p.stat().st_size
    return {"path": str(path), "exists": True, "entries": entries[:80], "entry_count": len(entries),
            "files": files, "bytes": total}


def source_paths(public_data_dir: Path) -> dict:
    return {
        "contracts_parquet": public_data_dir / "derived" / "spark_usaspending" / "parquet" / "contract_transactions",
        "contracts_result": public_data_dir / "derived" / "spark_usaspending" / "spark_usaspending_result.json",
        "sec_parquet": public_data_dir / "derived" / "spark_analysis" / "parquet" / "num_fact",
        "sec_result": public_data_dir / "derived" / "spark_analysis" / "spark_result.json",
        "sec_extraction_manifest": public_data_dir / "derived" / "spark_analysis" / "extraction_manifest.json",
        "clean_samples": public_data_dir / "derived" / "full_audit" / "clean_samples.jsonl.gz",
    }


def source_fingerprint(paths: dict, scope: str) -> dict:
    return {
        "rule_version": RULE_VERSION,
        "dataset_version": DATASET_VERSION,
        "scope_profile": scope,
        "contracts_parquet": _dir_fingerprint(paths["contracts_parquet"]),
        "sec_parquet": _dir_fingerprint(paths["sec_parquet"]),
        "clean_samples": _dir_fingerprint(paths["clean_samples"]),
    }


def compute_batch_id(scope: str, fingerprint: dict) -> str:
    payload = json.dumps(fingerprint, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]
    return f"pubads-{scope}-{digest}"


def default_java_home() -> str:
    """Windows 上优先使用 Spark 3.5 兼容的 JDK 8。"""
    for p in (os.environ.get("CHATBI_JAVA_HOME", ""), r"C:\Program Files\Java\jdk1.8.0_92",
              r"C:\Program Files\Java\jre1.8.0_92"):
        if p and Path(p).exists():
            return p
    return ""


def setup_spark_env() -> None:
    jh = default_java_home()
    if jh:
        os.environ.setdefault("JAVA_HOME", jh)
        os.environ["PATH"] = str(Path(jh) / "bin") + os.pathsep + os.environ.get("PATH", "")
    os.environ.setdefault("SPARK_LOCAL_IP", "127.0.0.1")
    os.environ.setdefault("PYSPARK_PYTHON", sys.executable)
    hh = os.environ.get("HADOOP_HOME", "").strip()
    if " 2>&1" in hh:
        hh = hh.split(" 2>&1")[0].strip().strip('"')
    if hh and (Path(hh) / "bin" / "winutils.exe").exists():
        os.environ["HADOOP_HOME"] = str(Path(hh))
    else:
        fallback = Path(r"C:\Users\26647\Desktop\PySpark-资料\资料\hadoop-3.3.0")
        if (fallback / "bin" / "winutils.exe").exists():
            os.environ["HADOOP_HOME"] = str(fallback)
    if os.environ.get("HADOOP_HOME"):
        hadoop_bin = str(Path(os.environ["HADOOP_HOME"]) / "bin")
        if hadoop_bin not in os.environ.get("PATH", "").split(os.pathsep):
            os.environ["PATH"] = hadoop_bin + os.pathsep + os.environ.get("PATH", "")


def _remove_dir(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)


def write_parquet_and_readback(spark, df, path: Path, partition_by: list[str] | None = None,
                               repartition_by: list[str] | None = None) -> dict:
    """覆盖写 Parquet 并回读校验行数/列。"""
    path = Path(path)
    _remove_dir(path)
    out = df
    if repartition_by:
        out = out.repartition(*[out[c] for c in repartition_by])
    writer = out.write.mode("overwrite")
    if partition_by:
        writer = writer.partitionBy(*partition_by)
    writer.parquet(str(path))
    back = spark.read.parquet(str(path))
    count = int(back.count())
    return {
        "row_count": count,
        "columns": list(back.columns),
        "dtypes": {f.name: f.dataType.simpleString() for f in back.schema.fields},
    }


# ---------------------------------------------------------------------------
# DWD 构建
# ---------------------------------------------------------------------------
def _add_metadata(df, source_dataset: str, scope: str, batch_id: str, rule_version: str):
    from pyspark.sql import functions as F
    out = df
    if "source_dataset" not in out.columns:
        out = out.withColumn("source_dataset", F.lit(source_dataset))
    return (
        out.withColumn("batch_id", F.lit(batch_id))
        .withColumn("rule_version", F.lit(rule_version))
        .withColumn("scope", F.lit(scope))
    )


def build_dwd_contracts(spark, paths: dict, warehouse: Path, batch_id: str, rule_version: str) -> dict:
    from pyspark.sql import functions as F
    from pyspark.sql.types import DecimalType

    src = paths["contracts_parquet"]
    raw = spark.read.parquet(str(src))
    df = raw.select(
        F.col("tx_key").alias("transaction_key"),
        F.col("award_key"),
        F.col("award_id_piid"),
        F.col("modification_number"),
        F.col("action_date"),
        F.coalesce(F.col("action_fy"), F.lit(-1)).cast("int").alias("fiscal_year"),
        F.col("awarding_agency_code"),
        F.col("awarding_agency_name"),
        F.col("awarding_sub_agency_code"),
        F.col("awarding_sub_agency_name"),
        F.col("recipient_uei"),
        F.col("recipient_name"),
        F.col("recipient_state_code"),
        F.col("naics_code"),
        F.col("naics_description"),
        F.col("contract_type"),
        F.col("federal_action_obligation").cast(DecimalType(20, 2)).alias("obligation_amount"),
        F.col("total_dollars_obligated").cast(DecimalType(20, 2)).alias("total_dollars_obligated"),
        F.col("is_deleted"),
        F.col("correction_delete_ind"),
    )
    df = _add_metadata(df, "usaspending_contracts", "full", batch_id, rule_version)
    path = warehouse / "dwd" / "dwd_usaspending_contracts"
    stats = write_parquet_and_readback(
        spark, df, path,
        partition_by=["source_dataset", "fiscal_year"],
        repartition_by=["fiscal_year"],
    )
    meta = {
        "layer": "dwd",
        "name": "dwd_usaspending_contracts",
        "path": str(path),
        "relative_path": "warehouse/dwd/dwd_usaspending_contracts",
        "grain": DWD_GRAIN["dwd_usaspending_contracts"],
        "columns": stats["columns"],
        "dtypes": stats["dtypes"],
        "source": "chatbi_public_data/derived/spark_usaspending/parquet/contract_transactions（已有 USAspending Contracts Delta 全量 Spark Parquet）",
        "source_path": str(src),
        "partitions": ["source_dataset", "fiscal_year"],
        "scope": "full",
        "batch_id": batch_id,
        "rule_version": rule_version,
        "row_count": stats["row_count"],
        "generated_at": utc_now(),
        "notes": [
            "全量 3,671,500 行合同交易（含 correction_delete_ind='D' 的作废行，is_deleted 保留以支持审计）。",
            "金额字段 obligation_amount = federal_action_obligation（USD，可加总的 action obligation）。",
            "DWS 合同聚合仅使用 is_deleted=false 的有效行（3,644,204 行）。",
        ],
    }
    return meta


def build_dwd_sec(spark, paths: dict, warehouse: Path, batch_id: str, rule_version: str) -> dict:
    from pyspark.sql import functions as F
    from pyspark.sql.types import DecimalType

    src = paths["sec_parquet"]
    raw = spark.read.parquet(str(src))
    df = raw.select(
        F.col("adsh"),
        F.col("cik"),
        F.col("name").alias("company_name"),
        F.col("tag"),
        F.col("tag_role"),
        F.coalesce(F.col("fy_final"), F.lit(-1)).cast("int").alias("fiscal_year"),
        F.col("fp_final").alias("fiscal_period"),
        F.col("form_clean").alias("form"),
        F.col("report_type"),
        F.col("period_type"),
        F.col("ddate_parsed").alias("period_end_date"),
        F.col("qtrs_num").cast("int").alias("qtrs"),
        F.coalesce(F.col("uom_clean"), F.lit("(missing)")).alias("uom"),
        F.col("value_num").cast(DecimalType(28, 4)).alias("value_amount"),
    )
    df = _add_metadata(df, "sec_fsds", "sample_8zips", batch_id, rule_version)
    path = warehouse / "dwd" / "dwd_sec_fsds_facts"
    stats = write_parquet_and_readback(
        spark, df, path,
        partition_by=["source_dataset", "fiscal_year"],
        repartition_by=["fiscal_year"],
    )
    zip_names = []
    ext_path = paths.get("sec_extraction_manifest")
    if ext_path and Path(ext_path).exists():
        try:
            ext = json.loads(Path(ext_path).read_text(encoding="utf-8"))
            zip_names = [z.get("zip") for z in ext.get("zips", []) if z.get("zip")]
        except Exception:
            zip_names = []
    meta = {
        "layer": "dwd",
        "name": "dwd_sec_fsds_facts",
        "path": str(path),
        "relative_path": "warehouse/dwd/dwd_sec_fsds_facts",
        "grain": DWD_GRAIN["dwd_sec_fsds_facts"],
        "columns": stats["columns"],
        "dtypes": stats["dtypes"],
        "source": "chatbi_public_data/derived/spark_analysis/parquet/num_fact（SEC FSDS Spark 8-ZIP 抽样清洗产物）",
        "source_path": str(src),
        "source_zips": zip_names,
        "partitions": ["source_dataset", "fiscal_year"],
        "scope": "sample_8zips",
        "batch_id": batch_id,
        "rule_version": rule_version,
        "row_count": stats["row_count"],
        "generated_at": utc_now(),
        "notes": [
            "来源为既有 SEC Spark 8-ZIP 抽样产物（num.txt 抽样 800,000 行 -> 清洗去重后 661,937 条事实），不是 71 个季度 ZIP 全量。",
            "value_amount 来源于清洗后的 value_num（double 转 DECIMAL(28,4)），uom 保留原始单位（USD/SHARES/PURE 等）。",
        ],
    }
    return meta


def _nonempty(col_ref, df_cols):
    from pyspark.sql import functions as F
    out = []
    for n in col_ref:
        if n in df_cols:
            v = F.trim(F.col(n).cast("string"))
            out.append(F.when(v.isNotNull() & (v != ""), v))
    return out


def _coalesce_nonempty(col_ref, df_cols, default=""):
    from pyspark.sql import functions as F
    exprs = _nonempty(col_ref, df_cols)
    if not exprs:
        return F.lit(default)
    return F.coalesce(*exprs, F.lit(default))


def _to_decimal_expr(col_expr, precision: int = 28, scale: int = 4):
    from pyspark.sql import functions as F
    from pyspark.sql.types import DecimalType
    s = F.trim(col_expr.cast("string"))
    return (
        F.when(s.isNull() | (s == "") | s.rlike("(?i)^(nan|inf|-inf|infinity|-infinity)$"), F.lit(None))
        .otherwise(s.cast(DecimalType(precision, scale)))
    )


def build_dwd_clean_samples(spark, paths: dict, warehouse: Path, batch_id: str, rule_version: str) -> dict:
    from pyspark.sql import functions as F

    src = Path(paths["clean_samples"])
    raw = spark.read.json(str(src))
    cols = set(raw.columns)
    fy_raw = _coalesce_nonempty(["fy", "fiscal_year"], cols, "")
    fy_norm = F.trim(fy_raw)
    fiscal_year = F.when(fy_norm.rlike(r"^\d{4}$"), fy_norm.cast("int")).otherwise(F.lit(-1))
    value_raw = _coalesce_nonempty(["value", "federal_action_obligation"], cols, "")
    quality_cols = []
    if "quality_flags" in cols:
        quality_cols.append(F.concat_ws("|", F.col("quality_flags")))
    quality_expr = F.coalesce(*quality_cols, F.lit("")) if quality_cols else F.lit("")
    human_expr = F.coalesce(F.col("human_reviewed").cast("boolean"), F.lit(False)) if "human_reviewed" in cols else F.lit(False)
    source_zip_expr = _coalesce_nonempty(["source_zip"], cols, "")
    source_csv_expr = _coalesce_nonempty(["source_csv"], cols, "")

    df = raw.select(
        _coalesce_nonempty(["dataset_type"], cols, "unknown").alias("source_dataset"),
        _coalesce_nonempty(["cik", "recipient_uei", "adsh"], cols, "").alias("entity_key"),
        _coalesce_nonempty(["entity_name", "recipient_name"], cols, "").alias("entity_name"),
        _coalesce_nonempty(["tag", "concept", "naics_code", "product_or_service_code",
                            "award_id_piid", "assistance_award_unique_key"], cols, "").alias("metric_key"),
        _coalesce_nonempty(["concept_role"], cols, "").alias("metric_role"),
        fiscal_year.alias("fiscal_year"),
        _coalesce_nonempty(["fp"], cols, "").alias("fiscal_period"),
        _coalesce_nonempty(["uom", "unit", "currency", "amount_unit"], cols, "").alias("unit"),
        _to_decimal_expr(value_raw).alias("value_amount"),
        _coalesce_nonempty(["statement_type", "contract_type", "assistance_type", "form_group", "form"],
                           cols, "").alias("statement_type"),
        _coalesce_nonempty(["awarding_agency_name"], cols, "").alias("agency_name"),
        _coalesce_nonempty(["awarding_sub_agency_name"], cols, "").alias("agency_sub_name"),
        source_zip_expr.alias("source_zip"),
        source_csv_expr.alias("source_csv"),
        quality_expr.alias("quality_flags"),
        _coalesce_nonempty(["label_status"], cols, "").alias("label_status"),
        human_expr.alias("human_reviewed"),
        _coalesce_nonempty(["label_taxonomy_version"], cols, "").alias("label_taxonomy_version"),
    )
    df = _add_metadata(df, "public_clean_samples", "clean_sample_81163", batch_id, rule_version)
    path = warehouse / "dwd" / "dwd_public_clean_samples"
    stats = write_parquet_and_readback(
        spark, df, path,
        partition_by=["source_dataset", "fiscal_year"],
        repartition_by=["source_dataset", "fiscal_year"],
    )
    meta = {
        "layer": "dwd",
        "name": "dwd_public_clean_samples",
        "path": str(path),
        "relative_path": "warehouse/dwd/dwd_public_clean_samples",
        "grain": DWD_GRAIN["dwd_public_clean_samples"],
        "columns": stats["columns"],
        "dtypes": stats["dtypes"],
        "source": "chatbi_public_data/derived/full_audit/clean_samples.jsonl.gz（各公开源 clean 抽样，规则预标注）",
        "source_path": str(src),
        "source_sha256": sha256_file(src),
        "partitions": ["source_dataset", "fiscal_year"],
        "scope": "clean_sample_81163",
        "batch_id": batch_id,
        "rule_version": rule_version,
        "row_count": stats["row_count"],
        "generated_at": utc_now(),
        "notes": [
            "读取 81,163 条 clean 抽样（sec_fsds 30,000 / sec_companyfacts 25,463 / sec_submissions 16,560 / usaspending_assistance 5,504 / usaspending_contracts 3,636）。",
            "统一核心列：source_dataset/entity_key/entity_name/metric_key/metric_role/fiscal_year/unit/value_amount/statement_type/agency_name 等。",
            "source_dataset 重新用 dataset_type 原值标注；不改变原始抽样范围。",
        ],
    }
    return meta


# ---------------------------------------------------------------------------
# DWS 构建
# ---------------------------------------------------------------------------
def _norm_missing(col_expr, default="(missing)"):
    from pyspark.sql import functions as F
    t = F.trim(col_expr.cast("string"))
    return F.when(t.isNull() | (t == ""), F.lit(default)).otherwise(t)


def _count_distinct_nonempty(col_expr):
    from pyspark.sql import functions as F
    t = F.trim(col_expr.cast("string"))
    return F.countDistinct(F.when(t.isNotNull() & (t != ""), t))


def _write_dws_table(spark, df, warehouse: Path, name: str, grain: str, source: str,
                     scope: str, batch_id: str, rule_version: str) -> dict:
    path = warehouse / "dws" / name
    stats = write_parquet_and_readback(spark, df.coalesce(1), path)
    return {
        "layer": "dws",
        "name": name,
        "path": str(path),
        "relative_path": f"warehouse/dws/{name}",
        "grain": grain,
        "columns": stats["columns"],
        "dtypes": stats["dtypes"],
        "source": source,
        "scope": scope,
        "batch_id": batch_id,
        "rule_version": rule_version,
        "row_count": stats["row_count"],
        "generated_at": utc_now(),
    }


def build_dws(spark, warehouse: Path, batch_id: str, rule_version: str) -> tuple[dict, list[dict]]:
    from pyspark.sql import functions as F
    from pyspark.sql.types import DecimalType

    steps = []
    tables = {}

    dwd_contracts_path = warehouse / "dwd" / "dwd_usaspending_contracts"
    dwd_sec_path = warehouse / "dwd" / "dwd_sec_fsds_facts"
    dwd_samples_path = warehouse / "dwd" / "dwd_public_clean_samples"
    for p in (dwd_contracts_path, dwd_sec_path, dwd_samples_path):
        if not p.exists():
            raise FileNotFoundError(f"DWD 表不存在，请先构建 DWD: {p}")

    # ---- 合同 DWS：仅有效行（is_deleted=false）----
    t0 = time.perf_counter()
    contracts = spark.read.parquet(str(dwd_contracts_path))
    valid = contracts.filter((F.col("is_deleted").isNull()) | (F.col("is_deleted") == False))  # noqa: E712
    valid_count = int(valid.count())
    money = F.col("obligation_amount").cast(DecimalType(20, 2))
    sum_expr = F.coalesce(F.sum(money), F.lit(0).cast(DecimalType(20, 2))).cast(DecimalType(18, 2))
    avg_expr = F.avg(money).cast(DecimalType(18, 2))

    agency = (
        valid.groupBy(
            _norm_missing(F.col("awarding_agency_code")).alias("awarding_agency_code"),
            _norm_missing(F.col("awarding_agency_name")).alias("awarding_agency_name"),
            F.col("fiscal_year"),
        )
        .agg(
            F.count(F.lit(1)).cast("long").alias("transaction_count"),
            _count_distinct_nonempty(F.col("award_key")).cast("long").alias("award_count"),
            _count_distinct_nonempty(F.col("recipient_uei")).cast("long").alias("recipient_count"),
            sum_expr.alias("obligation_sum"),
            avg_expr.alias("obligation_avg"),
            F.max(money).cast(DecimalType(18, 2)).alias("obligation_max"),
        )
    )
    agency = _add_metadata(agency, "usaspending_contracts", "full", batch_id, rule_version)
    meta = _write_dws_table(
        spark, agency, warehouse, "dws_contract_agency_year",
        "一行 = 授标机构（awarding_agency_code + awarding_agency_name）× 财年；有效合同交易聚合",
        DWS_SOURCE["dws_contract_agency_year"], "full", batch_id, rule_version,
    )
    meta["notes"] = [f"输入 DWD 有效合同交易 {valid_count:,} 行（全量 3,671,500 行中剔除 is_deleted=true 的作废行）。"]
    tables[meta["name"]] = meta
    steps.append({"step": "dws_contract_agency_year", "layer": "dws", "rows": meta["row_count"],
                  "rows_input": valid_count, "elapsed_sec": round(time.perf_counter() - t0, 3), "path": meta["path"]})

    t0 = time.perf_counter()
    naics = (
        valid.groupBy(
            _norm_missing(F.col("naics_code")).alias("naics_code"),
            F.col("fiscal_year"),
        )
        .agg(
            F.max(F.col("naics_description")).alias("naics_description"),
            F.count(F.lit(1)).cast("long").alias("transaction_count"),
            _count_distinct_nonempty(F.col("award_key")).cast("long").alias("award_count"),
            sum_expr.alias("obligation_sum"),
        )
        .select("naics_code", "naics_description", "fiscal_year", "transaction_count", "award_count", "obligation_sum")
    )
    naics = _add_metadata(naics, "usaspending_contracts", "full", batch_id, rule_version)
    meta = _write_dws_table(
        spark, naics, warehouse, "dws_contract_naics_year",
        "一行 = NAICS 行业代码 × 财年；有效合同交易聚合",
        DWS_SOURCE["dws_contract_naics_year"], "full", batch_id, rule_version,
    )
    tables[meta["name"]] = meta
    steps.append({"step": "dws_contract_naics_year", "layer": "dws", "rows": meta["row_count"],
                  "rows_input": valid_count, "elapsed_sec": round(time.perf_counter() - t0, 3), "path": meta["path"]})

    t0 = time.perf_counter()
    state = (
        valid.groupBy(
            _norm_missing(F.col("recipient_state_code")).alias("recipient_state_code"),
            F.col("fiscal_year"),
        )
        .agg(
            F.count(F.lit(1)).cast("long").alias("transaction_count"),
            _count_distinct_nonempty(F.col("recipient_uei")).cast("long").alias("recipient_count"),
            sum_expr.alias("obligation_sum"),
        )
    )
    state = _add_metadata(state, "usaspending_contracts", "full", batch_id, rule_version)
    meta = _write_dws_table(
        spark, state, warehouse, "dws_contract_state_year",
        "一行 = 受援州/地区代码（recipient_state_code）× 财年；有效合同交易聚合",
        DWS_SOURCE["dws_contract_state_year"], "full", batch_id, rule_version,
    )
    tables[meta["name"]] = meta
    steps.append({"step": "dws_contract_state_year", "layer": "dws", "rows": meta["row_count"],
                  "rows_input": valid_count, "elapsed_sec": round(time.perf_counter() - t0, 3), "path": meta["path"]})

    # ---- SEC FSDS DWS：tag + 财年 + uom（uom 必须进粒度，避免跨单位相加）----
    t0 = time.perf_counter()
    sec = spark.read.parquet(str(dwd_sec_path))
    sec_count = int(sec.count())
    sec_value = F.col("value_amount").cast(DecimalType(20, 2))
    fsds = (
        sec.groupBy(
            _norm_missing(F.col("tag")).alias("tag"),
            F.col("fiscal_year"),
            _norm_missing(F.col("uom")).alias("uom"),
        )
        .agg(
            _count_distinct_nonempty(F.col("cik")).cast("long").alias("company_count"),
            F.count(F.lit(1)).cast("long").alias("fact_count"),
            F.coalesce(F.sum(sec_value), F.lit(0).cast(DecimalType(20, 2))).cast(DecimalType(18, 2)).alias("value_sum"),
            F.avg(sec_value).cast(DecimalType(18, 2)).alias("value_avg"),
        )
    )
    fsds = _add_metadata(fsds, "sec_fsds", "sample_8zips", batch_id, rule_version)
    meta = _write_dws_table(
        spark, fsds, warehouse, "dws_fsds_tag_year",
        "一行 = XBRL 科目 tag × 财年 × 计量单位 uom；SEC FSDS 8-ZIP 抽样事实聚合",
        DWS_SOURCE["dws_fsds_tag_year"], "sample_8zips", batch_id, rule_version,
    )
    meta["notes"] = [
        f"输入 DWD SEC 事实 {sec_count:,} 行（8-ZIP 抽样，scope=sample_8zips）。",
        "uom 进入聚合粒度；value_sum/value_avg 单位由 uom 决定，不同 uom 之间不可直接相加/比较。",
    ]
    tables[meta["name"]] = meta
    steps.append({"step": "dws_fsds_tag_year", "layer": "dws", "rows": meta["row_count"],
                  "rows_input": sec_count, "elapsed_sec": round(time.perf_counter() - t0, 3), "path": meta["path"]})

    # ---- 援助 DWS：来自 clean_samples 中的 usaspending_assistance 抽样 ----
    t0 = time.perf_counter()
    samples = spark.read.parquet(str(dwd_samples_path))
    assistance = samples.filter(F.col("source_dataset") == "usaspending_assistance")
    assistance_count = int(assistance.count())
    assist_value = F.col("value_amount").cast(DecimalType(20, 2))
    assist = (
        assistance.groupBy(
            _norm_missing(F.col("agency_name")).alias("awarding_agency_name"),
            F.col("fiscal_year"),
        )
        .agg(
            F.count(F.lit(1)).cast("long").alias("transaction_count"),
            _count_distinct_nonempty(F.col("entity_key")).cast("long").alias("recipient_count"),
            F.coalesce(F.sum(assist_value), F.lit(0).cast(DecimalType(20, 2))).cast(DecimalType(18, 2)).alias("obligation_sum"),
        )
    )
    assist = _add_metadata(assist, "usaspending_assistance", "clean_sample_81163", batch_id, rule_version)
    meta = _write_dws_table(
        spark, assist, warehouse, "dws_assistance_agency_year",
        "一行 = 援助机构（awarding_agency_name）× 财年；仅来自 clean_samples 的 5,504 条援助抽样",
        DWS_SOURCE["dws_assistance_agency_year"], "clean_sample_81163", batch_id, rule_version,
    )
    meta["notes"] = [
        f"输入 DWD clean 抽样中 usaspending_assistance {assistance_count:,} 行（非全量援助数据）。",
        "clean 抽样不含 awarding_agency_code，故只按 awarding_agency_name 聚合，未编造机构代码列。",
        "obligation_sum 为 federal_action_obligation（联邦援助义务金额，USD），不是合同金额。",
        "recipient_count = COUNT(DISTINCT recipient_uei)，空白/脱敏 UEI 不计入。",
    ]
    tables[meta["name"]] = meta
    steps.append({"step": "dws_assistance_agency_year", "layer": "dws", "rows": meta["row_count"],
                  "rows_input": assistance_count, "elapsed_sec": round(time.perf_counter() - t0, 3), "path": meta["path"]})

    return tables, steps


# ---------------------------------------------------------------------------
# ADS 导出与对账
# ---------------------------------------------------------------------------
def _cast_ads_columns(df, spec: dict):
    from pyspark.sql import functions as F
    from pyspark.sql.types import DecimalType, IntegerType, LongType, StringType

    money = set(spec["money_columns"])
    counts = set(spec["count_columns"])
    exprs = []
    for c in spec["columns"]:
        if c in money:
            exprs.append(F.col(c).cast(DecimalType(18, 2)).alias(c))
        elif c in counts:
            exprs.append(F.col(c).cast(LongType()).alias(c))
        elif c == "fiscal_year":
            exprs.append(F.col(c).cast(IntegerType()).alias(c))
        else:
            exprs.append(F.col(c).cast(StringType()).alias(c))
    return df.select(*exprs)


def _dws_metrics(df, spec: dict) -> dict:
    from pyspark.sql import functions as F
    aggs = [F.count(F.lit(1)).alias("row_count")]
    for m in spec["money_columns"]:
        aggs.append(F.coalesce(F.sum(F.col(m).cast("decimal(38,2)")), F.lit(0).cast("decimal(38,2)")).alias(m))
    for c in spec["count_columns"]:
        aggs.append(F.coalesce(F.sum(F.col(c).cast("decimal(38,0)")), F.lit(0).cast("decimal(38,0)")).alias(c))
    row = df.agg(*aggs).first().asDict()
    out = {"row_count": int(row["row_count"])}
    for m in spec["money_columns"]:
        out[m] = Decimal(str(row[m] if row[m] is not None else 0)).quantize(Decimal("0.01"))
    for c in spec["count_columns"]:
        out[c] = int(row[c] if row[c] is not None else 0)
    return out


def _ads_metrics_from_rows(rows: list[dict], spec: dict) -> dict:
    out = {"row_count": len(rows)}
    for m in spec["money_columns"]:
        total = sum((r.get(m) if isinstance(r.get(m), Decimal) else Decimal(str(r.get(m) or 0)) for r in rows), Decimal("0"))
        out[m] = total.quantize(Decimal("0.01"))
    for c in spec["count_columns"]:
        out[c] = sum(int(r.get(c) or 0) for r in rows)
    return out


def _csv_value(v, is_money: bool) -> str:
    if v is None:
        return ""
    if is_money:
        d = v if isinstance(v, Decimal) else Decimal(str(v))
        return f"{d:.2f}"
    if isinstance(v, Decimal):
        return format(v, "f")
    return str(v)


def _write_ads_csv(path: Path, columns: list[str], rows: list[dict], money_cols: set[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(columns)
        for r in rows:
            w.writerow([_csv_value(r.get(c), c in money_cols) for c in columns])


def _metrics_diff(ads: dict, dws: dict) -> dict:
    out = {}
    for k in dws:
        if k == "row_count":
            out[k] = int(ads[k]) - int(dws[k])
        elif isinstance(dws[k], Decimal):
            out[k] = str((ads[k] - dws[k]).quantize(Decimal("0.01")))
        else:
            out[k] = int(ads[k]) - int(dws[k])
    return out


def build_ads(spark, warehouse: Path, catalog_tables: dict, batch_id: str,
              rule_version: str, scope: str) -> tuple[dict, list[dict]]:
    from pyspark.sql import functions as F
    from pyspark.sql.types import DecimalType, IntegerType, LongType, StringType

    steps = []
    tables = {}
    for table_name, spec in ADS_TABLES.items():
        t0 = time.perf_counter()
        dws_path = warehouse / "dws" / spec["dws_table"]
        if not dws_path.exists():
            raise FileNotFoundError(f"DWS 表不存在，请先构建 DWS: {dws_path}")
        dws_df = spark.read.parquet(str(dws_path))
        dws_metrics = _dws_metrics(dws_df, spec)
        dws_rows = dws_metrics["row_count"]

        base = _cast_ads_columns(dws_df, spec)
        truncated = False
        selection = "全部 DWS 行（无截断）"
        if scope == "v1" and dws_rows > ADS_MAX_ROWS:
            order_exprs = []
            for c, direction in spec.get("order_by", []):
                order_exprs.append(F.col(c).desc_nulls_last() if direction == "desc" else F.col(c).asc_nulls_last())
            for c in spec["key_columns"]:
                order_exprs.append(F.col(c).asc_nulls_last())
            ads_df = base.orderBy(*order_exprs).limit(ADS_MAX_ROWS)
            truncated = True
            order_desc = ", ".join(f"{c} {d}" for c, d in spec.get("order_by", []))
            selection = (
                f"v1 问答小表截断：DWS 共 {dws_rows} 行，按 {order_desc}（并列按主键升序）保留前 {ADS_MAX_ROWS} 行；"
                "截断导致的行数/金额差异在 reconciliation 中如实记录，完整明细见 DWS Parquet。"
            )
        else:
            ads_df = base.orderBy(*[F.col(c).asc_nulls_last() for c in spec["key_columns"]])

        rows_raw = ads_df.collect()
        rows = [r.asDict(recursive=True) for r in rows_raw]
        columns = list(spec["columns"])
        # 主键唯一性校验（ADS 内不允许重复键）
        key_tuples = [tuple(r.get(k) for k in spec["key_columns"]) for r in rows]
        key_unique = len(key_tuples) == len(set(key_tuples))

        ads_dir = warehouse / "ads"
        csv_path = ads_dir / f"{table_name}.csv"
        _write_ads_csv(csv_path, columns, rows, set(spec["money_columns"]))
        parquet_dir = ads_dir / "parquet" / table_name
        _remove_dir(parquet_dir)
        ads_df.coalesce(1).write.mode("overwrite").parquet(str(parquet_dir))
        # Parquet schema 从 ADS DataFrame 获取（排序/limit 不影响 schema）
        dtypes = {f.name: f.dataType.simpleString() for f in ads_df.schema.fields}
        csv_sha = sha256_file(csv_path)

        ads_metrics = _ads_metrics_from_rows(rows, spec)
        diffs = _metrics_diff(ads_metrics, dws_metrics)
        amount_col = spec["amount_column"]
        count_col = spec["count_column"]
        if truncated:
            table_recon_ok = bool(key_unique) and ads_metrics["row_count"] == min(dws_rows, ADS_MAX_ROWS)
            note = selection
        else:
            table_recon_ok = (
                key_unique
                and diffs["row_count"] == 0
                and diffs[amount_col] == "0.00"
                and diffs[count_col] == 0
            )
            note = "ADS 与 DWS 行数/金额/计数汇总差异均为 0。"
        reconciliation = {
            "dws_row_count": dws_rows,
            "ads_row_count": ads_metrics["row_count"],
            "row_count_diff": diffs["row_count"],
            "truncated": truncated,
            "selection": selection,
            "key_columns": spec["key_columns"],
            "ads_key_unique": key_unique,
            "amount_column": amount_col,
            "count_column": count_col,
            "dws_metrics": {k: (str(v) if isinstance(v, Decimal) else v) for k, v in dws_metrics.items()},
            "ads_metrics": {k: (str(v) if isinstance(v, Decimal) else v) for k, v in ads_metrics.items()},
            "diffs": {k: (str(v) if isinstance(v, Decimal) else v) for k, v in diffs.items()},
            "amount_sum_diff": diffs[amount_col],
            "count_sum_diff": diffs[count_col],
            "subset_exact_by_construction": bool(truncated),
            "ok": table_recon_ok,
            "note": note,
        }
        meta = {
            "layer": "ads",
            "name": table_name,
            "cn_name": spec["cn_name"],
            "dws_table": spec["dws_table"],
            "path": str(csv_path),
            "csv_path": str(csv_path),
            "parquet_path": str(parquet_dir),
            "relative_csv_path": f"warehouse/ads/{table_name}.csv",
            "relative_parquet_path": f"warehouse/ads/parquet/{table_name}",
            "grain": spec["grain"],
            "columns": columns,
            "dtypes": dtypes,
            "money_columns": spec["money_columns"],
            "count_columns": spec["count_columns"],
            "key_columns": spec["key_columns"],
            "amount_column": amount_col,
            "count_column": count_col,
            "decimals": 2,
            "source": spec["source"],
            "source_dataset": spec["source_dataset"],
            "scope": spec["scope"],
            "batch_id": batch_id,
            "rule_version": rule_version,
            "row_count": ads_metrics["row_count"],
            "dws_row_count": dws_rows,
            "truncated": truncated,
            "selection": selection,
            "csv_sha256": csv_sha,
            "generated_at": utc_now(),
            "reconciliation": reconciliation,
        }
        tables[table_name] = meta
        steps.append({
            "step": table_name, "layer": "ads", "rows": ads_metrics["row_count"],
            "dws_rows": dws_rows, "rows_input": dws_rows, "truncated": truncated,
            "elapsed_sec": round(time.perf_counter() - t0, 3), "path": str(csv_path),
            "reconciliation_ok": table_recon_ok,
        })
    return tables, steps


# ---------------------------------------------------------------------------
# dry-run / 主入口
# ---------------------------------------------------------------------------
def _quick_clean_sample_count(path: Path) -> int | None:
    import gzip
    try:
        with gzip.open(path, "rt", encoding="utf-8", errors="ignore") as fh:
            return sum(1 for _ in fh)
    except Exception:
        return None


def dry_run_plan(paths: dict, scope: str) -> dict:
    missing = [k for k in ("contracts_parquet", "sec_parquet", "clean_samples") if not Path(paths[k]).exists()]
    contract_rows = None
    sec_rows = None
    try:
        res = json.loads(Path(paths["contracts_result"]).read_text(encoding="utf-8"))
        contract_rows = res.get("parquet_readback_count") or res.get("quality", {}).get("overall", {}).get("total_rows")
    except Exception:
        pass
    try:
        res = json.loads(Path(paths["sec_result"]).read_text(encoding="utf-8"))
        sec_rows = res.get("cleaning", {}).get("clean_num_rows")
    except Exception:
        pass
    sample_rows = _quick_clean_sample_count(Path(paths["clean_samples"])) if Path(paths["clean_samples"]).exists() else None
    return {
        "dry_run": True,
        "scope": scope,
        "ads_max_rows": ADS_MAX_ROWS,
        "sources": {k: {"path": str(v), "exists": Path(v).exists()} for k, v in paths.items()},
        "missing_sources": missing,
        "expected_inputs": {
            "dwd_usaspending_contracts": contract_rows,
            "dwd_sec_fsds_facts": sec_rows,
            "dwd_public_clean_samples": sample_rows,
        },
        "ads_tables": {t: {"dws_table": s["dws_table"], "columns": s["columns"], "scope": s["scope"]}
                       for t, s in ADS_TABLES.items()},
        "note": "dry-run 仅校验源产物路径并打印计划，不启动 Spark、不写 warehouse/catalog/report。",
        "ok": not missing,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="CHATBI 公开数据湖仓 DWD/DWS/ADS 本地 Spark 构仓")
    ap.add_argument("--stage", choices=["all", "dwd", "dws", "ads"], default="all")
    ap.add_argument("--scope", choices=["v1", "full"], default="v1",
                    help="v1（默认）：ADS 每表最多 10000 行问答小表；full：ADS 导出 DWS 全部行（不截断）")
    ap.add_argument("--dry-run", action="store_true", help="仅校验源产物并打印计划，不启动 Spark、不写文件")
    ap.add_argument("--public-data-dir", default=str(DEFAULT_PUBLIC_DATA_DIR))
    ap.add_argument("--warehouse-dir", default="", help="默认 <public-data-dir>/warehouse")
    ap.add_argument("--report-dir", default=str(ROOT / "eval_reports" / "public_ads"))
    ap.add_argument("--master", default="local[4]")
    ap.add_argument("--driver-memory", default="3g")
    ap.add_argument("--shuffle-partitions", type=int, default=8)
    ap.add_argument("--batch-id", default="", help="可选覆盖 batch_id（默认按源产物指纹生成）")
    args = ap.parse_args()

    public_data_dir = Path(args.public_data_dir)
    warehouse = Path(args.warehouse_dir) if args.warehouse_dir else public_data_dir / "warehouse"
    paths = source_paths(public_data_dir)

    if args.dry_run:
        plan = dry_run_plan(paths, args.scope)
        print(json.dumps(plan, ensure_ascii=False, indent=2, default=json_default))
        return 0 if plan["ok"] else 1

    missing = [k for k in ("contracts_parquet", "sec_parquet", "clean_samples") if not Path(paths[k]).exists()]
    if missing:
        print(json.dumps({"ok": False, "error": f"缺少公开数据源产物: {missing}"}, ensure_ascii=False))
        return 1

    started = utc_now()
    t_all = time.perf_counter()
    fingerprint = source_fingerprint(paths, args.scope)
    batch_id = args.batch_id or compute_batch_id(args.scope, fingerprint)
    report = {
        "schema_version": "warehouse-build-report-v1",
        "started_at": started,
        "stage": args.stage,
        "scope": args.scope,
        "dry_run": False,
        "batch_id": batch_id,
        "rule_version": RULE_VERSION,
        "dataset_version": DATASET_VERSION,
        "public_data_dir": str(public_data_dir),
        "warehouse_dir": str(warehouse),
        "fingerprint": fingerprint,
        "steps": [],
        "ok": False,
    }
    catalog_path = warehouse / "catalog.json"
    existing_tables = {}
    if catalog_path.exists() and args.stage != "all":
        try:
            old = json.loads(catalog_path.read_text(encoding="utf-8"))
            if isinstance(old.get("tables"), dict):
                existing_tables = old["tables"]
        except Exception:
            existing_tables = {}
    tables_meta = dict(existing_tables)

    setup_spark_env()
    from pyspark.sql import SparkSession
    spark = (
        SparkSession.builder.master(args.master)
        .appName("chatbi-public-warehouse-build")
        .config("spark.ui.enabled", "false")
        .config("spark.sql.shuffle.partitions", str(args.shuffle_partitions))
        .config("spark.sql.session.timeZone", "UTC")
        .config("spark.driver.memory", args.driver_memory)
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("WARN")
    try:
        warehouse.mkdir(parents=True, exist_ok=True)
        # ---------- DWD ----------
        if args.stage in ("all", "dwd"):
            for step_name, fn in (
                ("dwd_usaspending_contracts", build_dwd_contracts),
                ("dwd_sec_fsds_facts", build_dwd_sec),
                ("dwd_public_clean_samples", build_dwd_clean_samples),
            ):
                t0 = time.perf_counter()
                meta = fn(spark, paths, warehouse, batch_id, RULE_VERSION)
                tables_meta[meta["name"]] = meta
                report["steps"].append({
                    "step": step_name, "layer": "dwd", "rows": meta["row_count"],
                    "elapsed_sec": round(time.perf_counter() - t0, 3), "path": meta["path"],
                    "scope": meta["scope"],
                })
                print(f"[dwd] {step_name}: rows={meta['row_count']:,} scope={meta['scope']} "
                      f"elapsed={time.perf_counter() - t0:.1f}s", flush=True)
        # ---------- DWS ----------
        if args.stage in ("all", "dws"):
            dws_tables, dws_steps = build_dws(spark, warehouse, batch_id, RULE_VERSION)
            tables_meta.update(dws_tables)
            report["steps"].extend(dws_steps)
            for s in dws_steps:
                print(f"[dws] {s['step']}: rows={s['rows']:,} elapsed={s['elapsed_sec']}s", flush=True)
        # ---------- ADS ----------
        if args.stage in ("all", "ads"):
            ads_tables, ads_steps = build_ads(spark, warehouse, tables_meta, batch_id, RULE_VERSION, args.scope)
            tables_meta.update(ads_tables)
            report["steps"].extend(ads_steps)
            for s in ads_steps:
                print(f"[ads] {s['step']}: rows={s['rows']:,} dws={s['dws_rows']:,} "
                      f"truncated={s['truncated']} recon_ok={s['reconciliation_ok']}", flush=True)
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        report["finished_at"] = utc_now()
        report["elapsed_sec"] = round(time.perf_counter() - t_all, 3)
        report_dir = Path(args.report_dir)
        report_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        rpath = report_dir / f"warehouse_build_{ts}.json"
        write_json(rpath, report)
        print(f"[build_public_warehouse] FAILED: {report['error']} (report: {rpath})", file=sys.stderr)
        return 1
    finally:
        spark.stop()

    # 组织 catalog 表顺序：DWD -> DWS -> ADS
    ordered = {}
    for prefix in ("dwd_", "dws_", "pub_"):
        for k in sorted(k for k in tables_meta if k.startswith(prefix)):
            ordered[k] = tables_meta[k]
    for k in sorted(set(tables_meta) - set(ordered)):
        ordered[k] = tables_meta[k]

    ads_tables = {k: v for k, v in ordered.items() if v.get("layer") == "ads"}
    ads_recon = {k: v.get("reconciliation") for k, v in ads_tables.items()}
    recon_ok = all((r or {}).get("ok") for r in ads_recon.values()) if ads_recon else None
    generated_at = utc_now()
    catalog = {
        "schema_version": "public-warehouse-catalog-v1",
        "dataset_version": DATASET_VERSION,
        "batch_id": batch_id,
        "rule_version": RULE_VERSION,
        "build_scope": args.scope,
        "ads_max_rows": ADS_MAX_ROWS,
        "generated_at": generated_at,
        "public_data_dir": str(public_data_dir),
        "warehouse_dir": str(warehouse),
        "tables": ordered,
        "reconciliation": {
            "dws_vs_ads": ads_recon,
            "ok": recon_ok,
            "notes": [
                "ADS 默认 v1 每表最多 10,000 行；超过时按主指标降序截断并在各表 reconciliation 如实记录行数/金额差异。",
                "未截断表要求 DWS 与 ADS 行数、金额汇总、计数汇总差异均为 0。",
            ],
        },
    }
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(catalog_path, catalog)

    report["finished_at"] = utc_now()
    report["elapsed_sec"] = round(time.perf_counter() - t_all, 3)
    report["catalog"] = str(catalog_path)
    report["catalog_generated_at"] = generated_at
    report["totals"] = {
        "dwd_rows": sum(v["row_count"] for v in ordered.values() if v.get("layer") == "dwd"),
        "dws_rows": sum(v["row_count"] for v in ordered.values() if v.get("layer") == "dws"),
        "ads_rows": sum(v["row_count"] for v in ordered.values() if v.get("layer") == "ads"),
        "table_count": len(ordered),
    }
    report["reconciliation"] = catalog["reconciliation"]
    report["ok"] = bool(recon_ok is not False)
    report_dir = Path(args.report_dir)
    report_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    report_path = report_dir / f"warehouse_build_{ts}.json"
    write_json(report_path, report)
    print(json.dumps({
        "ok": report["ok"],
        "stage": args.stage,
        "scope": args.scope,
        "batch_id": batch_id,
        "elapsed_sec": report["elapsed_sec"],
        "catalog": str(catalog_path),
        "report": str(report_path),
        "totals": report["totals"],
        "reconciliation_ok": recon_ok,
    }, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
