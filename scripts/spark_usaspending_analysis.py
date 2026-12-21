"""USAspending 公开合同归档数据 Spark 离线分析。

真实使用 PySpark DataFrame / Spark SQL：
  ZIP(CSV, 299 列) -> 流式解包到 staging CSV -> Spark 读取/清洗/类型转换/标记删除与更正行
  -> 按财年分区写 Parquet -> 回读 Parquet + Spark SQL 做聚合/分位数/异常值/数据质量统计
  -> 汇总表 CSV + JSON/Markdown 结果

只读取已经完整下载的 .zip，不读取任何 *.part；不修改 CHATBI 业务库。
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import shutil
import sys
import time
import zipfile
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DEFAULT_ZIP_DIR = Path.home() / "Desktop" / "chatbi_public_data" / "raw" / "usaspending"
DEFAULT_ZIP_NAME = "usaspending_contracts_delta_20261216.zip"
DEFAULT_OUT = Path.home() / "Desktop" / "chatbi_public_data" / "derived" / "spark_usaspending"

# 分析需要的真实源列（以归档 CSV 表头为准；缺列会直接报错而不是静默跳过）
REQUIRED_SOURCE_COLUMNS = [
    "correction_delete_ind",
    "contract_transaction_unique_key",
    "contract_award_unique_key",
    "award_id_piid",
    "parent_award_id_piid",
    "modification_number",
    "federal_action_obligation",
    "total_dollars_obligated",
    "total_outlayed_amount_for_overall_award",
    "current_total_value_of_award",
    "potential_total_value_of_award",
    "base_and_exercised_options_value",
    "action_date",
    "action_date_fiscal_year",
    "period_of_performance_start_date",
    "period_of_performance_current_end_date",
    "awarding_agency_code",
    "awarding_agency_name",
    "awarding_sub_agency_code",
    "awarding_sub_agency_name",
    "awarding_office_name",
    "funding_agency_name",
    "recipient_uei",
    "recipient_name",
    "recipient_parent_name",
    "recipient_country_code",
    "recipient_state_code",
    "recipient_city_name",
    "primary_place_of_performance_country_code",
    "primary_place_of_performance_country_name",
    "primary_place_of_performance_state_code",
    "primary_place_of_performance_state_name",
    "award_or_idv_flag",
    "award_type_code",
    "award_type",
    "idv_type_code",
    "idv_type",
    "transaction_description",
    "action_type_code",
    "action_type",
    "product_or_service_code",
    "product_or_service_code_description",
    "naics_code",
    "naics_description",
    "extent_competed",
    "type_of_set_aside",
    "number_of_offers_received",
    "last_modified_date",
]


def default_java_home() -> str:
    """Windows 上优先使用 Spark 3.5 兼容的 JDK 8。"""
    candidates = [
        os.environ.get("CHATBI_JAVA_HOME", ""),
        r"C:\Program Files\Java\jdk1.8.0_92",
        r"C:\Program Files\Java\jre1.8.0_92",
    ]
    for p in candidates:
        if p and Path(p).exists():
            return p
    return ""


def setup_env() -> None:
    jh = default_java_home()
    if jh:
        os.environ.setdefault("JAVA_HOME", jh)
        os.environ["PATH"] = str(Path(jh) / "bin") + os.pathsep + os.environ.get("PATH", "")
    os.environ.setdefault("SPARK_LOCAL_IP", "127.0.0.1")
    os.environ.setdefault("PYSPARK_PYTHON", sys.executable)
    # 本机 HADOOP_HOME 曾带 " 2>&1" 尾巴，需要清洗后再交给 Hadoop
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


def jsonable(value):
    """把 Spark Row 里的 Decimal/date/datetime 转成可 JSON/CSV 序列化的值。"""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value


def inspect_zip(zip_path: Path, verify_crc: bool = False) -> dict:
    """用 Python zipfile 检查真实成员、真实表头与分隔符。"""
    with zipfile.ZipFile(zip_path) as zf:
        bad_member = zf.testzip() if verify_crc else None
        if bad_member is not None:
            raise zipfile.BadZipFile(f"CRC check failed at member: {bad_member}")
        members = []
        for info in zf.infolist():
            if info.is_dir():
                continue
            members.append(
                {
                    "name": info.filename,
                    "compress_size": info.compress_size,
                    "file_size": info.file_size,
                }
            )
        csv_members = [m for m in members if m["name"].lower().endswith((".csv", ".tsv", ".txt"))]
        if not csv_members:
            raise ValueError(f"no csv/tsv/txt member found in {zip_path.name}: {[m['name'] for m in members]}")
        first = csv_members[0]["name"]
        with zf.open(first) as raw:
            first_line = raw.readline().decode("utf-8-sig", "replace").rstrip("\r\n")
        delimiter = "\t" if first_line.count("\t") > first_line.count(",") else ","
        header = next(csv.reader(io.StringIO(first_line), delimiter=delimiter))
        missing = [c for c in REQUIRED_SOURCE_COLUMNS if c not in header]
        return {
            "zip_name": zip_path.name,
            "zip_size_bytes": zip_path.stat().st_size,
            "members": members,
            "csv_members": csv_members,
            "first_csv_member": first,
            "delimiter": delimiter,
            "header_column_count": len(header),
            "header_columns": header,
            "required_columns": len(REQUIRED_SOURCE_COLUMNS),
            "missing_required_columns": missing,
            "crc_verified": bool(verify_crc),
        }


def extract_csv_members(zip_path: Path, staging_dir: Path, reuse: bool = True, force: bool = False) -> dict:
    """把 ZIP 里的 CSV 成员流式解包到 staging（只解包，不做分析）。"""
    staging_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = staging_dir / "extraction_manifest.json"
    zip_stat = zip_path.stat()
    if reuse and not force and manifest_path.exists():
        old = json.loads(manifest_path.read_text(encoding="utf-8"))
        files = old.get("extracted_files", [])
        same_zip = old.get("zip_size_bytes") == zip_stat.st_size and old.get("zip_name") == zip_path.name
        files_ok = bool(files) and all(
            (staging_dir / f["csv_name"]).exists() and (staging_dir / f["csv_name"]).stat().st_size == f["csv_bytes"]
            for f in files
        )
        if same_zip and files_ok:
            old["reused"] = True
            return old
    t0 = time.perf_counter()
    files = []
    with zipfile.ZipFile(zip_path) as zf:
        csv_infos = [i for i in zf.infolist() if (not i.is_dir()) and i.filename.lower().endswith((".csv", ".tsv", ".txt"))]
        for idx, info in enumerate(csv_infos):
            csv_name = f"contracts_delta_{idx:02d}.csv"
            target = staging_dir / csv_name
            newlines = 0
            t_one = time.perf_counter()
            with zf.open(info) as src, open(target, "wb") as dst:
                while True:
                    chunk = src.read(8 * 1024 * 1024)
                    if not chunk:
                        break
                    dst.write(chunk)
                    newlines += chunk.count(b"\n")
            files.append(
                {
                    "member_name": info.filename,
                    "csv_name": csv_name,
                    "csv_path": str(target),
                    "compress_size": info.compress_size,
                    "zip_file_size": info.file_size,
                    "csv_bytes": target.stat().st_size,
                    "newline_count_approx": newlines,
                    "crc32": f"{info.CRC:08x}",
                    "extract_sec": round(time.perf_counter() - t_one, 3),
                }
            )
    manifest = {
        "zip_name": zip_path.name,
        "zip_size_bytes": zip_stat.st_size,
        "zip_mtime": datetime.fromtimestamp(zip_stat.st_mtime, tz=timezone.utc).isoformat(),
        "extracted_files": files,
        "total_csv_bytes": sum(f["csv_bytes"] for f in files),
        "total_newlines_approx": sum(f["newline_count_approx"] for f in files),
        "extract_sec": round(time.perf_counter() - t0, 3),
        "reused": False,
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def build_clean_frame(raw):
    """Spark DataFrame 清洗/类型转换/派生字段；返回带 is_deleted 等质量标记的明细。"""
    from pyspark.sql import functions as F
    from pyspark.sql.types import DecimalType

    money_type = DecimalType(20, 2)

    def s(name):
        t = F.trim(F.col(name))
        return F.when(t == "", F.lit(None)).otherwise(t)

    def present(name):
        t = F.trim(F.col(name))
        return t.isNotNull() & (t != "")

    def money(name):
        t = F.trim(F.col(name))
        return F.when(t.isNull() | (t == ""), F.lit(None).cast(money_type)).otherwise(t.cast(money_type))

    def norm_name(name):
        return F.regexp_replace(F.upper(F.trim(F.col(name))), r"\s+", " ")

    action_date = F.to_date(s("action_date"), "yyyy-MM-dd")
    fao = money("federal_action_obligation")
    fy_prov = s("action_date_fiscal_year").cast("int")
    # 美国联邦财年：10-12 月属于下一财年
    fy_calc = F.when(
        action_date.isNotNull(),
        F.year(action_date) + F.when(F.month(action_date) >= 10, 1).otherwise(0),
    )
    fiscal_quarter = F.when(
        action_date.isNotNull(),
        F.floor(F.pmod(F.month(action_date) + F.lit(2), F.lit(12)) / F.lit(3)) + F.lit(1),
    )
    corr = F.coalesce(F.upper(s("correction_delete_ind")), F.lit("NONE"))
    contract_type = F.coalesce(s("award_type"), s("idv_type"), F.lit("UNKNOWN"))

    df = raw.select(
        corr.alias("correction_delete_ind"),
        (corr == "D").alias("is_deleted"),
        (corr == "C").alias("is_correction"),
        s("contract_transaction_unique_key").alias("tx_key"),
        s("contract_award_unique_key").alias("award_key"),
        s("award_id_piid").alias("award_id_piid"),
        s("parent_award_id_piid").alias("parent_award_id_piid"),
        s("modification_number").alias("modification_number"),
        action_date.alias("action_date"),
        fy_calc.alias("action_fy_from_date"),
        fiscal_quarter.alias("fiscal_quarter"),
        F.coalesce(fy_prov, fy_calc, F.lit(-1)).alias("action_fy"),
        (present("action_date") & action_date.isNull()).alias("action_date_invalid"),
        (present("federal_action_obligation") & fao.isNull()).alias("federal_obligation_invalid"),
        (fy_prov.isNotNull() & fy_calc.isNotNull() & (fy_prov != fy_calc)).alias("fy_mismatch"),
        fao.alias("federal_action_obligation"),
        money("total_dollars_obligated").alias("total_dollars_obligated"),
        money("total_outlayed_amount_for_overall_award").alias("total_outlayed_amount"),
        money("current_total_value_of_award").alias("current_total_value_of_award"),
        money("potential_total_value_of_award").alias("potential_total_value_of_award"),
        money("base_and_exercised_options_value").alias("base_and_exercised_options_value"),
        F.coalesce(fao < 0, F.lit(False)).alias("is_negative_obligation"),
        F.coalesce(fao == 0, F.lit(False)).alias("is_zero_obligation"),
        s("awarding_agency_code").alias("awarding_agency_code"),
        s("awarding_agency_name").alias("awarding_agency_name"),
        norm_name("awarding_agency_name").alias("awarding_agency_norm"),
        s("awarding_sub_agency_code").alias("awarding_sub_agency_code"),
        s("awarding_sub_agency_name").alias("awarding_sub_agency_name"),
        norm_name("awarding_sub_agency_name").alias("awarding_sub_agency_norm"),
        s("awarding_office_name").alias("awarding_office_name"),
        s("funding_agency_name").alias("funding_agency_name"),
        s("recipient_uei").alias("recipient_uei"),
        s("recipient_name").alias("recipient_name"),
        norm_name("recipient_name").alias("recipient_name_norm"),
        s("recipient_parent_name").alias("recipient_parent_name"),
        s("recipient_country_code").alias("recipient_country_code"),
        s("recipient_state_code").alias("recipient_state_code"),
        s("recipient_city_name").alias("recipient_city_name"),
        s("primary_place_of_performance_country_code").alias("performance_country_code"),
        s("primary_place_of_performance_country_name").alias("performance_country_name"),
        s("primary_place_of_performance_state_code").alias("performance_state_code"),
        s("primary_place_of_performance_state_name").alias("performance_state_name"),
        s("award_or_idv_flag").alias("award_or_idv_flag"),
        s("award_type_code").alias("award_type_code"),
        s("award_type").alias("award_type"),
        s("idv_type_code").alias("idv_type_code"),
        s("idv_type").alias("idv_type"),
        contract_type.alias("contract_type"),
        s("action_type_code").alias("action_type_code"),
        s("action_type").alias("action_type"),
        s("product_or_service_code").alias("product_or_service_code"),
        s("product_or_service_code_description").alias("product_or_service_description"),
        s("naics_code").alias("naics_code"),
        s("naics_description").alias("naics_description"),
        s("transaction_description").alias("transaction_description"),
        s("extent_competed").alias("extent_competed"),
        s("type_of_set_aside").alias("type_of_set_aside"),
        s("number_of_offers_received").cast("int").alias("number_of_offers_received"),
        F.to_date(s("period_of_performance_start_date"), "yyyy-MM-dd").alias("period_of_performance_start_date"),
        F.to_date(s("period_of_performance_current_end_date"), "yyyy-MM-dd").alias("period_end_date"),
        s("last_modified_date").alias("last_modified_date"),
    )
    return df


def summarize_event_log(event_dir: Path) -> dict:
    """解析 Spark event log，汇总真实 shuffle/任务/阶段耗时指标。"""
    files = sorted(p for p in event_dir.glob("*") if p.is_file())
    shuffle_read_bytes = 0
    shuffle_read_records = 0
    shuffle_write_bytes = 0
    shuffle_write_records = 0
    input_bytes = 0
    output_bytes = 0
    tasks = 0
    disk_spill_bytes = 0
    memory_spill_bytes = 0
    peak_exec_mem = 0
    executor_run_ms = 0
    stage_names = {}
    stage_submit = {}
    stage_rows = []
    for p in files:
        try:
            fh = p.open("r", encoding="utf-8", errors="ignore")
        except OSError:
            continue
        with fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                et = ev.get("Event")
                if et == "SparkListenerStageSubmitted":
                    si = ev.get("Stage Info") or {}
                    stage_names[si.get("Stage ID")] = si.get("Stage Name")
                    stage_submit[si.get("Stage ID")] = si.get("Submission Time")
                elif et == "SparkListenerStageCompleted":
                    si = ev.get("Stage Info") or {}
                    sid = si.get("Stage ID")
                    dur = None
                    if si.get("Completion Time") and si.get("Submission Time"):
                        dur = (si["Completion Time"] - si["Submission Time"]) / 1000.0
                    stage_rows.append(
                        {
                            "stage_id": sid,
                            "stage_name": si.get("Stage Name"),
                            "num_tasks": si.get("Number of Tasks"),
                            "duration_sec": round(dur, 3) if dur is not None else None,
                        }
                    )
                elif et == "SparkListenerTaskEnd":
                    tasks += 1
                    tm = ev.get("Task Metrics") or {}
                    srm = tm.get("Shuffle Read Metrics") or {}
                    swm = tm.get("Shuffle Write Metrics") or {}
                    im = tm.get("Input Metrics") or {}
                    om = tm.get("Output Metrics") or {}
                    shuffle_read_bytes += int(srm.get("Remote Bytes Read", 0) or 0) + int(srm.get("Local Bytes Read", 0) or 0)
                    shuffle_read_records += int(srm.get("Total Records Read", 0) or 0)
                    shuffle_write_bytes += int(swm.get("Shuffle Bytes Written", 0) or 0)
                    shuffle_write_records += int(swm.get("Shuffle Records Written", 0) or 0)
                    input_bytes += int(im.get("Bytes Read", 0) or 0)
                    output_bytes += int(om.get("Bytes Written", 0) or 0)
                    disk_spill_bytes += int(tm.get("Disk Bytes Spilled", 0) or 0)
                    memory_spill_bytes += int(tm.get("Memory Bytes Spilled", 0) or 0)
                    peak_exec_mem = max(peak_exec_mem, int(tm.get("Peak Execution Memory", 0) or 0))
                    executor_run_ms += int(tm.get("Executor Run Time", 0) or 0)
    stage_rows.sort(key=lambda r: (r["duration_sec"] is None, -(r["duration_sec"] or 0)))
    return {
        "event_log_files": len(files),
        "tasks": tasks,
        "executor_run_sec_sum": round(executor_run_ms / 1000.0, 3),
        "shuffle_read_mb": round(shuffle_read_bytes / 1024 / 1024, 2),
        "shuffle_read_records": shuffle_read_records,
        "shuffle_write_mb": round(shuffle_write_bytes / 1024 / 1024, 2),
        "shuffle_write_records": shuffle_write_records,
        "input_bytes_read": input_bytes,
        "output_bytes_written": output_bytes,
        "disk_spill_mb": round(disk_spill_bytes / 1024 / 1024, 2),
        "memory_spill_mb": round(memory_spill_bytes / 1024 / 1024, 2),
        "peak_execution_memory_mb": round(peak_exec_mem / 1024 / 1024, 2),
        "stages": stage_rows,
    }


def collect_table(df):
    cols = df.columns
    out = []
    for row in df.collect():
        out.append({c: jsonable(row[c]) for c in cols})
    return out


def write_table_csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(columns)
        for r in rows:
            w.writerow(["" if r.get(c) is None else r.get(c) for c in columns])


def run_spark_analysis(
    csv_paths: list[str],
    out_dir: Path,
    master: str,
    shuffle_partitions: int,
    driver_memory: str,
    max_rows: int,
) -> dict:
    from pyspark.sql import SparkSession, functions as F
    from pyspark.sql.types import DecimalType, DoubleType

    event_dir = out_dir / "spark_events"
    if event_dir.exists():
        shutil.rmtree(event_dir)
    event_dir.mkdir(parents=True, exist_ok=True)

    spark = (
        SparkSession.builder.master(master)
        .appName("chatbi-usaspending-spark-analysis")
        .config("spark.ui.enabled", "false")
        .config("spark.sql.shuffle.partitions", str(shuffle_partitions))
        .config("spark.sql.session.timeZone", "UTC")
        .config("spark.driver.memory", driver_memory)
        .config("spark.eventLog.enabled", "true")
        .config("spark.eventLog.dir", event_dir.resolve().as_uri())
        .config("spark.eventLog.compress", "false")
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("WARN")

    timings = {}
    queries_sql = {}
    query_seconds = {}
    tables = {}
    table_columns = {}

    def run_sql(name: str, sql: str) -> dict:
        queries_sql[name] = " ".join(sql.split())
        t = time.perf_counter()
        df = spark.sql(sql)
        rows = collect_table(df)
        query_seconds[name] = round(time.perf_counter() - t, 3)
        tables[name] = rows
        table_columns[name] = list(df.columns)
        return {"df": df, "rows": rows}

    t0 = time.perf_counter()
    raw = (
        spark.read.option("header", True)
        .option("sep", ",")
        .option("quote", '"')
        .option("escape", '"')
        .option("mode", "PERMISSIVE")
        .option("multiLine", False)
        .option("inferSchema", False)
        .csv(csv_paths)
    )
    actual_cols = raw.columns
    missing = [c for c in REQUIRED_SOURCE_COLUMNS if c not in actual_cols]
    if missing:
        spark.stop()
        raise ValueError(f"CSV 缺少所需列: {missing[:10]} ... 共 {len(missing)} 列")

    if max_rows and max_rows > 0:
        raw = raw.limit(max_rows)

    clean = build_clean_frame(raw)
    parquet_dir = out_dir / "parquet" / "contract_transactions"
    clean = clean.repartition(F.col("action_fy"))
    clean.write.mode("overwrite").partitionBy("action_fy").parquet(str(parquet_dir))
    timings["read_clean_write_partitioned_parquet_sec"] = round(time.perf_counter() - t0, 3)

    t0 = time.perf_counter()
    fact = spark.read.parquet(str(parquet_dir))
    fact.createOrReplaceTempView("contract_fact")
    valid = fact.filter(~F.col("is_deleted"))
    valid.createOrReplaceTempView("contract_valid")
    timings["parquet_view_setup_sec"] = round(time.perf_counter() - t0, 3)

    # ---------- 数据质量统计（Spark SQL） ----------
    t_quality = time.perf_counter()
    run_sql(
        "quality_overall",
        """
        SELECT COUNT(*) AS total_rows,
               SUM(CASE WHEN is_deleted THEN 1 ELSE 0 END) AS deleted_rows,
               SUM(CASE WHEN is_correction THEN 1 ELSE 0 END) AS correction_rows,
               SUM(CASE WHEN NOT is_deleted THEN 1 ELSE 0 END) AS valid_rows,
               COUNT(DISTINCT tx_key) AS distinct_tx_keys,
               COUNT(DISTINCT CASE WHEN NOT is_deleted THEN tx_key END) AS valid_distinct_tx_keys,
               COUNT(DISTINCT award_key) AS distinct_award_keys
        FROM contract_fact
        """,
    )
    run_sql(
        "quality_duplicate_tx_keys",
        """
        SELECT COUNT(*) AS dup_key_groups_total,
               SUM(CASE WHEN c > 1 THEN 1 ELSE 0 END) AS dup_key_groups,
               SUM(CASE WHEN c > 1 THEN c - 1 ELSE 0 END) AS duplicate_excess_rows
        FROM (SELECT tx_key, COUNT(*) AS c FROM contract_fact GROUP BY tx_key) t
        """,
    )
    run_sql(
        "quality_duplicate_tx_keys_valid",
        """
        SELECT COUNT(*) AS valid_dup_key_groups
        FROM (SELECT tx_key FROM contract_valid GROUP BY tx_key HAVING COUNT(*) > 1) t
        """,
    )
    run_sql(
        "quality_correction_delete_distribution",
        """
        SELECT correction_delete_ind, is_deleted, is_correction,
               COUNT(*) AS row_count, SUM(federal_action_obligation) AS obligation_sum
        FROM contract_fact
        GROUP BY correction_delete_ind, is_deleted, is_correction
        ORDER BY row_count DESC
        """,
    )
    run_sql(
        "quality_missing_fields_valid",
        """
        SELECT
          SUM(CASE WHEN action_date IS NULL THEN 1 ELSE 0 END) AS action_date_null,
          SUM(CASE WHEN awarding_agency_name IS NULL THEN 1 ELSE 0 END) AS awarding_agency_name_null,
          SUM(CASE WHEN awarding_sub_agency_name IS NULL THEN 1 ELSE 0 END) AS awarding_sub_agency_name_null,
          SUM(CASE WHEN recipient_name IS NULL THEN 1 ELSE 0 END) AS recipient_name_null,
          SUM(CASE WHEN recipient_uei IS NULL THEN 1 ELSE 0 END) AS recipient_uei_null,
          SUM(CASE WHEN award_key IS NULL THEN 1 ELSE 0 END) AS award_key_null,
          SUM(CASE WHEN award_id_piid IS NULL THEN 1 ELSE 0 END) AS award_id_piid_null,
          SUM(CASE WHEN naics_code IS NULL THEN 1 ELSE 0 END) AS naics_code_null,
          SUM(CASE WHEN product_or_service_code IS NULL THEN 1 ELSE 0 END) AS product_or_service_code_null,
          SUM(CASE WHEN transaction_description IS NULL THEN 1 ELSE 0 END) AS transaction_description_null,
          SUM(CASE WHEN period_end_date IS NULL THEN 1 ELSE 0 END) AS period_end_date_null,
          SUM(CASE WHEN recipient_state_code IS NULL THEN 1 ELSE 0 END) AS recipient_state_code_null,
          SUM(CASE WHEN performance_country_code IS NULL THEN 1 ELSE 0 END) AS performance_country_code_null,
          SUM(CASE WHEN federal_action_obligation IS NULL THEN 1 ELSE 0 END) AS federal_action_obligation_null,
          SUM(CASE WHEN total_dollars_obligated IS NULL THEN 1 ELSE 0 END) AS total_dollars_obligated_null
        FROM contract_valid
        """,
    )
    run_sql(
        "quality_invalid_and_flags_valid",
        """
        SELECT
          SUM(CASE WHEN action_date_invalid THEN 1 ELSE 0 END) AS action_date_unparseable,
          SUM(CASE WHEN federal_obligation_invalid THEN 1 ELSE 0 END) AS obligation_unparseable,
          SUM(CASE WHEN action_fy = -1 THEN 1 ELSE 0 END) AS missing_fiscal_year,
          SUM(CASE WHEN fy_mismatch THEN 1 ELSE 0 END) AS fy_mismatch_with_action_date,
          SUM(CASE WHEN is_negative_obligation THEN 1 ELSE 0 END) AS negative_obligation_rows,
          SUM(CASE WHEN is_zero_obligation THEN 1 ELSE 0 END) AS zero_obligation_rows,
          SUM(CASE WHEN tx_key IS NULL AND award_key IS NULL AND award_id_piid IS NULL THEN 1 ELSE 0 END) AS core_identity_all_null_rows
        FROM contract_valid
        """,
    )
    timings["quality_sql_sec"] = round(time.perf_counter() - t_quality, 3)

    # ---------- 金额分布：分位数与异常值 ----------
    t_quant = time.perf_counter()
    probs = [0.01, 0.25, 0.5, 0.75, 0.9, 0.99, 0.999]
    prob_labels = ["p01", "p25", "p50", "p75", "p90", "p99", "p999"]
    # 合同金额极度长尾，relativeError=0.01 会把 P99 近似成最大值，这里收紧到 0.0001
    quant_rel_error = 0.0001
    quant_vals = (
        valid.select(F.col("federal_action_obligation").cast(DoubleType()).alias("obligation_double"))
        .filter(F.col("obligation_double").isNotNull())
        .approxQuantile("obligation_double", probs, quant_rel_error)
    )
    quantiles = {label: float(val) for label, val in zip(prob_labels, quant_vals)}
    timings["quantile_sec"] = round(time.perf_counter() - t_quant, 3)

    q1, q3 = quantiles["p25"], quantiles["p75"]
    iqr = q3 - q1
    iqr_low = q1 - 1.5 * iqr
    iqr_high = q3 + 1.5 * iqr
    p99 = quantiles["p99"]

    run_sql(
        "obligation_summary",
        f"""
        SELECT COUNT(*) AS non_null_rows,
               SUM(federal_action_obligation) AS obligation_sum,
               AVG(CAST(federal_action_obligation AS DOUBLE)) AS obligation_avg,
               STDDEV_SAMP(CAST(federal_action_obligation AS DOUBLE)) AS obligation_stddev,
               MIN(federal_action_obligation) AS obligation_min,
               MAX(federal_action_obligation) AS obligation_max,
               SUM(CASE WHEN federal_action_obligation > {iqr_high!r} THEN 1 ELSE 0 END) AS iqr_high_rows,
               SUM(CASE WHEN federal_action_obligation > {iqr_high!r} THEN federal_action_obligation ELSE 0 END) AS iqr_high_sum,
               SUM(CASE WHEN federal_action_obligation < {iqr_low!r} THEN 1 ELSE 0 END) AS iqr_low_rows,
               SUM(CASE WHEN federal_action_obligation < {iqr_low!r} THEN federal_action_obligation ELSE 0 END) AS iqr_low_sum,
               SUM(CASE WHEN federal_action_obligation >= {p99!r} THEN 1 ELSE 0 END) AS at_or_above_p99_rows,
               SUM(CASE WHEN federal_action_obligation >= {p99!r} THEN federal_action_obligation ELSE 0 END) AS at_or_above_p99_sum,
               SUM(CASE WHEN federal_action_obligation < 0 THEN 1 ELSE 0 END) AS negative_rows,
               SUM(CASE WHEN federal_action_obligation < 0 THEN federal_action_obligation ELSE 0 END) AS negative_sum,
               SUM(CASE WHEN federal_action_obligation = 0 THEN 1 ELSE 0 END) AS zero_rows,
               SUM(CASE WHEN federal_action_obligation > 0 THEN 1 ELSE 0 END) AS positive_rows
        FROM contract_valid
        WHERE federal_action_obligation IS NOT NULL
        """,
    )

    # ---------- 核心聚合（Spark SQL） ----------
    t_agg = time.perf_counter()
    fy_res = run_sql(
        "fy_summary",
        """
        SELECT action_fy AS fiscal_year,
               COUNT(*) AS transaction_count,
               COUNT(DISTINCT award_key) AS award_count,
               COUNT(DISTINCT recipient_uei) AS recipient_uei_count,
               SUM(federal_action_obligation) AS federal_obligation_sum,
               SUM(total_dollars_obligated) AS total_obligated_sum,
               AVG(CAST(federal_action_obligation AS DOUBLE)) AS obligation_avg,
               MAX(federal_action_obligation) AS obligation_max,
               SUM(CASE WHEN is_negative_obligation THEN 1 ELSE 0 END) AS negative_rows,
               SUM(CASE WHEN is_zero_obligation THEN 1 ELSE 0 END) AS zero_rows
        FROM contract_valid
        GROUP BY action_fy
        ORDER BY action_fy
        """,
    )
    plan_excerpt = ""
    try:
        plan_excerpt = fy_res["df"]._jdf.queryExecution().executedPlan().toString()[:3000]
    except Exception as exc:  # 执行计划仅用于报告展示
        plan_excerpt = f"plan unavailable: {exc}"

    run_sql(
        "fiscal_quarter_summary",
        """
        SELECT fiscal_quarter,
               COUNT(*) AS transaction_count,
               COUNT(DISTINCT award_key) AS award_count,
               SUM(federal_action_obligation) AS federal_obligation_sum
        FROM contract_valid
        WHERE action_date IS NOT NULL
        GROUP BY fiscal_quarter
        ORDER BY fiscal_quarter
        """,
    )
    run_sql(
        "top_awarding_agencies",
        """
        SELECT COALESCE(awarding_agency_code, '(missing)') AS awarding_agency_code,
               COALESCE(awarding_agency_name, '(missing)') AS awarding_agency_name,
               COUNT(*) AS transaction_count,
               COUNT(DISTINCT award_key) AS award_count,
               COUNT(DISTINCT recipient_uei) AS recipient_uei_count,
               SUM(federal_action_obligation) AS federal_obligation_sum,
               AVG(CAST(federal_action_obligation AS DOUBLE)) AS obligation_avg,
               MAX(federal_action_obligation) AS max_single_obligation
        FROM contract_valid
        GROUP BY COALESCE(awarding_agency_code, '(missing)'), COALESCE(awarding_agency_name, '(missing)')
        ORDER BY federal_obligation_sum DESC
        LIMIT 25
        """,
    )
    run_sql(
        "top_sub_agencies",
        """
        SELECT COALESCE(awarding_agency_name, '(missing)') AS awarding_agency_name,
               COALESCE(awarding_sub_agency_code, '(missing)') AS awarding_sub_agency_code,
               COALESCE(awarding_sub_agency_name, '(missing)') AS awarding_sub_agency_name,
               COUNT(*) AS transaction_count,
               COUNT(DISTINCT award_key) AS award_count,
               SUM(federal_action_obligation) AS federal_obligation_sum,
               AVG(CAST(federal_action_obligation AS DOUBLE)) AS obligation_avg
        FROM contract_valid
        GROUP BY COALESCE(awarding_agency_name, '(missing)'),
                 COALESCE(awarding_sub_agency_code, '(missing)'),
                 COALESCE(awarding_sub_agency_name, '(missing)')
        ORDER BY federal_obligation_sum DESC
        LIMIT 25
        """,
    )
    run_sql(
        "top_recipients",
        """
        SELECT COALESCE(recipient_name_norm, '(missing)') AS recipient_name,
               COUNT(*) AS transaction_count,
               COUNT(DISTINCT award_key) AS award_count,
               COUNT(DISTINCT awarding_agency_name) AS agency_count,
               SUM(federal_action_obligation) AS federal_obligation_sum,
               AVG(CAST(federal_action_obligation AS DOUBLE)) AS obligation_avg,
               MAX(federal_action_obligation) AS max_single_obligation
        FROM contract_valid
        GROUP BY COALESCE(recipient_name_norm, '(missing)')
        ORDER BY federal_obligation_sum DESC
        LIMIT 25
        """,
    )
    run_sql(
        "top_recipient_ueis",
        """
        SELECT recipient_uei,
               MAX(recipient_name) AS recipient_name,
               MAX(recipient_parent_name) AS recipient_parent_name,
               COUNT(*) AS transaction_count,
               COUNT(DISTINCT award_key) AS award_count,
               SUM(federal_action_obligation) AS federal_obligation_sum
        FROM contract_valid
        WHERE recipient_uei IS NOT NULL
        GROUP BY recipient_uei
        ORDER BY federal_obligation_sum DESC
        LIMIT 25
        """,
    )
    run_sql(
        "top_recipient_parents",
        """
        SELECT UPPER(TRIM(recipient_parent_name)) AS recipient_parent_name,
               COUNT(*) AS transaction_count,
               COUNT(DISTINCT recipient_uei) AS recipient_uei_count,
               COUNT(DISTINCT recipient_name) AS recipient_name_count,
               COUNT(DISTINCT award_key) AS award_count,
               SUM(federal_action_obligation) AS federal_obligation_sum
        FROM contract_valid
        WHERE recipient_parent_name IS NOT NULL
        GROUP BY UPPER(TRIM(recipient_parent_name))
        ORDER BY federal_obligation_sum DESC
        LIMIT 15
        """,
    )
    run_sql(
        "contract_type_summary",
        """
        SELECT COALESCE(contract_type, 'UNKNOWN') AS contract_type,
               COALESCE(award_or_idv_flag, 'UNKNOWN') AS award_or_idv_flag,
               COUNT(*) AS transaction_count,
               COUNT(DISTINCT award_key) AS award_count,
               SUM(federal_action_obligation) AS federal_obligation_sum,
               AVG(CAST(federal_action_obligation AS DOUBLE)) AS obligation_avg
        FROM contract_valid
        GROUP BY COALESCE(contract_type, 'UNKNOWN'), COALESCE(award_or_idv_flag, 'UNKNOWN')
        ORDER BY federal_obligation_sum DESC
        """,
    )
    run_sql(
        "award_type_code_summary",
        """
        SELECT COALESCE(award_type_code, '(missing)') AS award_type_code,
               COALESCE(award_type, '(missing)') AS award_type,
               COALESCE(award_or_idv_flag, '(missing)') AS award_or_idv_flag,
               COUNT(*) AS transaction_count,
               SUM(federal_action_obligation) AS federal_obligation_sum
        FROM contract_valid
        GROUP BY COALESCE(award_type_code, '(missing)'), COALESCE(award_type, '(missing)'),
                 COALESCE(award_or_idv_flag, '(missing)')
        ORDER BY federal_obligation_sum DESC
        LIMIT 25
        """,
    )
    run_sql(
        "top_awards",
        """
        SELECT award_key,
               MAX(award_id_piid) AS award_id_piid,
               MAX(recipient_name) AS recipient_name,
               MAX(awarding_agency_name) AS awarding_agency_name,
               MAX(awarding_sub_agency_name) AS awarding_sub_agency_name,
               MAX(contract_type) AS contract_type,
               COUNT(*) AS transaction_count,
               MIN(action_date) AS first_action_date,
               MAX(action_date) AS last_action_date,
               SUM(federal_action_obligation) AS federal_obligation_sum,
               MAX(total_dollars_obligated) AS total_obligated_max,
               MAX(current_total_value_of_award) AS current_total_value_max,
               MAX(potential_total_value_of_award) AS potential_total_value_max
        FROM contract_valid
        WHERE award_key IS NOT NULL
        GROUP BY award_key
        ORDER BY federal_obligation_sum DESC
        LIMIT 25
        """,
    )
    run_sql(
        "top_transactions",
        """
        SELECT tx_key, award_id_piid, action_date, awarding_agency_name, awarding_sub_agency_name,
               recipient_name, contract_type, federal_action_obligation, total_dollars_obligated,
               current_total_value_of_award, naics_code,
               SUBSTRING(transaction_description, 1, 180) AS description_excerpt
        FROM contract_valid
        ORDER BY federal_action_obligation DESC NULLS LAST
        LIMIT 25
        """,
    )
    run_sql(
        "top_negative_transactions",
        """
        SELECT tx_key, award_id_piid, action_date, awarding_agency_name, awarding_sub_agency_name,
               recipient_name, contract_type, federal_action_obligation, total_dollars_obligated,
               SUBSTRING(transaction_description, 1, 180) AS description_excerpt
        FROM contract_valid
        WHERE federal_action_obligation < 0
        ORDER BY federal_action_obligation ASC
        LIMIT 15
        """,
    )
    run_sql(
        "naics_summary",
        """
        SELECT COALESCE(naics_code, '(missing)') AS naics_code,
               MAX(naics_description) AS naics_description,
               COUNT(*) AS transaction_count,
               COUNT(DISTINCT award_key) AS award_count,
               SUM(federal_action_obligation) AS federal_obligation_sum
        FROM contract_valid
        GROUP BY COALESCE(naics_code, '(missing)')
        ORDER BY federal_obligation_sum DESC
        LIMIT 15
        """,
    )
    run_sql(
        "recipient_state_summary",
        """
        SELECT COALESCE(recipient_state_code, '(missing)') AS recipient_state_code,
               COUNT(*) AS transaction_count,
               COUNT(DISTINCT recipient_uei) AS recipient_uei_count,
               SUM(federal_action_obligation) AS federal_obligation_sum
        FROM contract_valid
        GROUP BY COALESCE(recipient_state_code, '(missing)')
        ORDER BY federal_obligation_sum DESC
        LIMIT 15
        """,
    )
    run_sql(
        "recipient_country_summary",
        """
        SELECT COALESCE(recipient_country_code, '(missing)') AS recipient_country_code,
               COUNT(*) AS transaction_count,
               COUNT(DISTINCT recipient_uei) AS recipient_uei_count,
               SUM(federal_action_obligation) AS federal_obligation_sum
        FROM contract_valid
        GROUP BY COALESCE(recipient_country_code, '(missing)')
        ORDER BY federal_obligation_sum DESC
        LIMIT 15
        """,
    )
    run_sql(
        "set_aside_summary",
        """
        SELECT COALESCE(type_of_set_aside, '(missing)') AS type_of_set_aside,
               COUNT(*) AS transaction_count,
               SUM(federal_action_obligation) AS federal_obligation_sum
        FROM contract_valid
        GROUP BY COALESCE(type_of_set_aside, '(missing)')
        ORDER BY federal_obligation_sum DESC
        LIMIT 15
        """,
    )
    timings["aggregation_sql_sec"] = round(time.perf_counter() - t_agg, 3)

    # ---------- Parquet 回读验证 ----------
    t0 = time.perf_counter()
    pq_count = fact.count()
    pq_partition_years = fact.select("action_fy").distinct().count()
    timings["parquet_readback_count_distinct_sec"] = round(time.perf_counter() - t0, 3)

    spark_version = spark.version
    spark.stop()

    event_metrics = summarize_event_log(event_dir)
    return {
        "spark_version": spark_version,
        "master": master,
        "shuffle_partitions": shuffle_partitions,
        "driver_memory": driver_memory,
        "timings": timings,
        "query_seconds": query_seconds,
        "queries_sql": queries_sql,
        "tables": tables,
        "table_columns": table_columns,
        "quantiles": quantiles,
        "quantile_probs": dict(zip(prob_labels, probs)),
        "outlier_thresholds": {
            "iqr": iqr,
            "iqr_low": iqr_low,
            "iqr_high": iqr_high,
            "p99": p99,
            "relative_error": quant_rel_error,
            "method": f"approxQuantile(relativeError={quant_rel_error}); IQR fence = Q1-1.5*IQR / Q3+1.5*IQR",
        },
        "parquet_readback_count": pq_count,
        "parquet_distinct_fy": pq_partition_years,
        "plan_excerpt": plan_excerpt,
        "event_metrics": event_metrics,
    }


def scan_parquet_dir(parquet_dir: Path) -> dict:
    partition_dirs = []
    files = 0
    total_bytes = 0
    if not parquet_dir.exists():
        return {"exists": False, "partition_dirs": [], "files": 0, "bytes": 0}
    for p in sorted(parquet_dir.iterdir()):
        if p.is_dir() and p.name.startswith("action_fy="):
            p_files = list(p.glob("*.parquet"))
            p_bytes = sum(f.stat().st_size for f in p_files)
            files += len(p_files)
            total_bytes += p_bytes
            partition_dirs.append(
                {"partition": p.name, "files": len(p_files), "bytes": p_bytes, "mb": round(p_bytes / 1024 / 1024, 2)}
            )
    return {
        "exists": True,
        "partition_dirs": partition_dirs,
        "partition_count": len(partition_dirs),
        "files": files,
        "bytes": total_bytes,
        "mb": round(total_bytes / 1024 / 1024, 2),
    }


def _first_row(res: dict, table: str) -> dict:
    rows = res["tables"].get(table) or [{}]
    return rows[0]


def to_markdown(res: dict) -> str:
    ds = res["dataset"]
    q = res["quality"]
    m = res["metrics"]
    lines = [
        "# USAspending 公开合同归档 Spark 离线分析结果\n",
        f"- 生成时间：{res['generated_at']}",
        f"- 数据集：`{ds['zip_name']}`（{ds['zip_size_mb']:.2f} MiB），ZIP 内成员 {len(ds['members'])} 个，CSV 列数 {ds['header_column_count']}",
        f"- 解包 CSV：{res['extraction']['total_csv_mb']:.2f} MiB，CSV 内换行数（近似行数）{res['extraction']['total_newlines_approx']:,}",
        f"- Spark 版本：{res['environment']['spark_version']}；master：`{res['environment']['master']}`；shuffle.partitions：{res['environment']['shuffle_partitions']}",
        f"- 采样口径：{res['sampling']['description']}",
        f"- Parquet 分区表：`{res['outputs']['parquet_dir']}`（{res['outputs']['parquet']['files']} 个 parquet 文件，{res['outputs']['parquet']['mb']:.2f} MiB，{res['outputs']['parquet'].get('partition_count', 0)} 个财年分区）",
        "",
        "## 行数与质量\n",
    ]
    for k, v in q["overall"].items():
        lines.append(f"- `{k}`：{v:,}")
    lines.append("")
    for k, v in q["invalid_and_flags"].items():
        lines.append(f"- `{k}`：{v:,}")
    lines.append("")
    lines.append("## 运行耗时（实测）\n")
    for k, v in res["timings"].items():
        lines.append(f"- {k}：{v} s")
    em = res["event_metrics"]
    lines.append(
        f"- Spark event log：tasks={em.get('tasks')}, shuffle_read={em.get('shuffle_read_mb')} MiB, "
        f"shuffle_write={em.get('shuffle_write_mb')} MiB, disk_spill={em.get('disk_spill_mb')} MiB, "
        f"peak_exec_mem={em.get('peak_execution_memory_mb')} MiB"
    )
    lines.append("\n## 金额分位数与异常值\n")
    lines.append("| 分位 | 值 |\n|---|---:|")
    for k, v in res["metrics"]["quantiles"].items():
        lines.append(f"| {k} | {v:,.2f} |")
    lines.append("")
    os_ = _first_row(res, "obligation_summary")
    for k in (
        "non_null_rows", "obligation_sum", "obligation_avg", "obligation_stddev", "obligation_min", "obligation_max",
        "iqr_high_rows", "iqr_high_sum", "at_or_above_p99_rows", "at_or_above_p99_sum", "negative_rows", "negative_sum", "zero_rows",
    ):
        if k in os_:
            lines.append(f"- `{k}`：{os_[k]:,.2f}" if isinstance(os_[k], (int, float)) else f"- `{k}`：{os_[k]}")
    lines.append("\n## 按财年汇总\n")
    lines.append("| 财年 | 交易数 | 合同数 | 受益方UEI数 | 联邦义务金额 | 负金额交易 | 零金额交易 |\n|---:|---:|---:|---:|---:|---:|---:|")
    for r in res["tables"]["fy_summary"]:
        lines.append(
            f"| {r['fiscal_year']} | {r['transaction_count']:,} | {r['award_count']:,} | {r['recipient_uei_count']:,} | "
            f"{r['federal_obligation_sum']:,.2f} | {r['negative_rows']:,} | {r['zero_rows']:,} |"
        )
    lines.append("\n## Top 机构（按联邦义务金额）\n")
    lines.append("| 机构 | 交易数 | 合同数 | 金额 |\n|---|---:|---:|---:|")
    for r in res["tables"]["top_awarding_agencies"][:12]:
        lines.append(
            f"| {r['awarding_agency_name']} | {r['transaction_count']:,} | {r['award_count']:,} | {r['federal_obligation_sum']:,.2f} |"
        )
    lines.append("\n## Top 受益方\n")
    lines.append("| 受益方 | 交易数 | 合同数 | 金额 |\n|---|---:|---:|---:|")
    for r in res["tables"]["top_recipients"][:12]:
        lines.append(
            f"| {r['recipient_name']} | {r['transaction_count']:,} | {r['award_count']:,} | {r['federal_obligation_sum']:,.2f} |"
        )
    lines.append("\n## 合同类型\n")
    lines.append("| 合同类型 | AWARD/IDV | 交易数 | 合同数 | 金额 |\n|---|---|---:|---:|---:|")
    for r in res["tables"]["contract_type_summary"]:
        lines.append(
            f"| {r['contract_type']} | {r['award_or_idv_flag']} | {r['transaction_count']:,} | {r['award_count']:,} | {r['federal_obligation_sum']:,.2f} |"
        )
    lines.append("\n## Top 合同\n")
    lines.append("| award_id_piid | 受益方 | 机构 | 交易数 | 金额 |\n|---|---|---|---:|---:|")
    for r in res["tables"]["top_awards"][:12]:
        lines.append(
            f"| {r['award_id_piid']} | {r['recipient_name']} | {r['awarding_sub_agency_name'] or r['awarding_agency_name']} | "
            f"{r['transaction_count']:,} | {r['federal_obligation_sum']:,.2f} |"
        )
    lines.append("\n## 口径与限制\n")
    for note in res.get("notes", []):
        lines.append(f"- {note}")
    lines.append("\n> 说明：这是 USAspending 公开合同归档增量快照（Delta 归档）实跑结果，不是企业内部合同/付款台账；金额为联邦 action obligation 等公开口径，不能冒充 CHATBI 业务数据。\n")
    return "\n".join(lines)


def summarize_result(res: dict) -> None:
    """把 Spark 结果整理成 quality/metrics 结构，原地填充 res。"""
    tables = res["tables"]
    overall = tables.get("quality_overall", [{}])[0]
    invalid_flags = tables.get("quality_invalid_and_flags_valid", [{}])[0]
    missing_row = tables.get("quality_missing_fields_valid", [{}])[0]
    obligation = tables.get("obligation_summary", [{}])[0]
    res["quality"] = {
        "overall": {k: int(v or 0) for k, v in overall.items()},
        "correction_delete_distribution": tables.get("quality_correction_delete_distribution", []),
        "duplicate_tx_keys": tables.get("quality_duplicate_tx_keys", []),
        "duplicate_tx_keys_valid": tables.get("quality_duplicate_tx_keys_valid", []),
        "missing_fields_valid": missing_row,
        "invalid_and_flags": {k: int(v or 0) for k, v in invalid_flags.items()},
    }
    res["notes"] = []
    res["metrics"] = {
        "obligation_summary": obligation,
        "quantiles": res.pop("quantiles"),
    }
    res.pop("quantile_probs", None)


def main() -> int:
    ap = argparse.ArgumentParser(description="USAspending 公开合同归档 Spark 离线分析")
    ap.add_argument("--zip", default="", help="完整 ZIP 路径；默认取 --input-dir 下 usaspending_contracts_delta_20261216.zip")
    ap.add_argument("--input-dir", default=str(DEFAULT_ZIP_DIR))
    ap.add_argument("--output", default=str(DEFAULT_OUT))
    ap.add_argument("--master", default="local[4]")
    ap.add_argument("--shuffle-partitions", type=int, default=16)
    ap.add_argument("--driver-memory", default="3g")
    ap.add_argument("--max-rows", type=int, default=0, help=">0 时仅取前 N 行（诚实采样口径，默认全量）")
    ap.add_argument("--force-extract", action="store_true", help="忽略已缓存的解包 CSV 重新解包")
    ap.add_argument("--dry-run", action="store_true", help="仅校验 ZIP/表头/所需列，不启动 Spark")
    args = ap.parse_args()

    input_dir = Path(args.input_dir)
    zip_path = Path(args.zip) if args.zip else input_dir / DEFAULT_ZIP_NAME
    if not zip_path.exists():
        candidates = sorted(p for p in input_dir.glob("*.zip") if p.is_file())
        parts = sorted(input_dir.glob("*.part"))
        if candidates:
            zip_path = max(candidates, key=lambda p: p.stat().st_size)
        else:
            raise SystemExit(
                f"未找到完整 ZIP：{zip_path}；当前仅有未完成分片 {[p.name for p in parts]}，不读取 .part"
            )
    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)

    info = inspect_zip(zip_path, verify_crc=args.dry_run)
    print(
        json.dumps(
            {
                "zip": str(zip_path),
                "zip_size_mb": round(info["zip_size_bytes"] / 1024 / 1024, 2),
                "members": [m["name"] for m in info["members"]],
                "csv_members": [m["name"] for m in info["csv_members"]],
                "delimiter": info["delimiter"],
                "header_column_count": info["header_column_count"],
                "missing_required_columns": info["missing_required_columns"],
            },
            ensure_ascii=False,
        )
    )
    if info["missing_required_columns"]:
        raise SystemExit(f"ZIP 表头缺少必需列: {info['missing_required_columns']}")
    if args.dry_run:
        print("dry-run ok: ZIP 可读、表头校验通过、所需列齐全；未解包、未启动 Spark")
        return 0

    setup_env()
    extraction = extract_csv_members(zip_path, out_dir / "staging_csv", reuse=True, force=args.force_extract)
    csv_paths = [f["csv_path"] for f in extraction["extracted_files"]]
    res = run_spark_analysis(
        csv_paths=csv_paths,
        out_dir=out_dir,
        master=args.master,
        shuffle_partitions=args.shuffle_partitions,
        driver_memory=args.driver_memory,
        max_rows=args.max_rows,
    )
    res["generated_at"] = datetime.now(timezone.utc).isoformat()
    res["sampling"] = {
        "mode": "full" if not args.max_rows else "limit_rows",
        "max_rows": args.max_rows,
        "description": "全量读取归档 CSV 后清洗" if not args.max_rows else f"仅取 CSV 前 {args.max_rows:,} 行（limit）",
    }
    res["dataset"] = {
        "zip_name": info["zip_name"],
        "zip_path": str(zip_path),
        "zip_size_mb": round(info["zip_size_bytes"] / 1024 / 1024, 2),
        "members": info["members"],
        "csv_members": [m["name"] for m in info["csv_members"]],
        "delimiter": info["delimiter"],
        "header_column_count": info["header_column_count"],
        "header_columns": info["header_columns"],
        "selected_source_columns": REQUIRED_SOURCE_COLUMNS,
        "missing_required_columns": info["missing_required_columns"],
    }
    res["extraction"] = {
        "reused": extraction.get("reused", False),
        "extract_sec": extraction.get("extract_sec"),
        "total_csv_bytes": extraction["total_csv_bytes"],
        "total_csv_mb": round(extraction["total_csv_bytes"] / 1024 / 1024, 2),
        "total_newlines_approx": extraction["total_newlines_approx"],
        "extracted_files": extraction["extracted_files"],
    }
    res["environment"] = {
        "spark_version": res.pop("spark_version"),
        "master": res.pop("master"),
        "shuffle_partitions": res.pop("shuffle_partitions"),
        "driver_memory": res.pop("driver_memory"),
        "java_home": os.environ.get("JAVA_HOME", ""),
    }

    parquet_dir = out_dir / "parquet" / "contract_transactions"
    summary_dir = out_dir / "summary"
    summary_dir.mkdir(parents=True, exist_ok=True)
    table_columns = res.pop("table_columns")
    # 所有汇总表写 CSV
    for name, rows in res["tables"].items():
        cols = table_columns.get(name) or (list(rows[0].keys()) if rows else [])
        write_table_csv(summary_dir / f"{name}.csv", cols, rows)

    summarize_result(res)
    overall = res["quality"]["overall"]
    res["notes"] = [
        f"数据集为 USAspending Award Data Archive 的 Delta 归档快照（{info['zip_name']}，{len(info['csv_members'])} 个 CSV 成员，Spark 读取 {overall['total_rows']:,} 行），不是 USAspending 完整历史全量库。",
        "联邦合同金额主口径使用 federal_action_obligation（本次 action 新增义务金额，可加总，含负值 deobligation、零值行政修改）。",
        "total_dollars_obligated / current_total_value_of_award / potential_total_value_of_award 是 award 级累计值，会在同一 award 的多条交易中重复出现，不能跨交易 SUM；脚本仅以 MAX 形式写入 top_awards。",
        f"correction_delete_ind='D' 的 {overall['deleted_rows']:,} 行视为删除/作废标记，分析在过滤掉它们后进行；有效集内交易键重复组数={res['quality']['duplicate_tx_keys_valid'][0].get('valid_dup_key_groups') if res['quality']['duplicate_tx_keys_valid'] else 'n/a'}。",
    ]
    res["outputs"] = {
        "parquet_dir": str(parquet_dir),
        "parquet": scan_parquet_dir(parquet_dir),
        "summary_dir": str(summary_dir),
        "summary_csvs": sorted(p.name for p in summary_dir.glob("*.csv")),
        "result_json": str(out_dir / "spark_usaspending_result.json"),
        "summary_md": str(out_dir / "spark_usaspending_summary.md"),
        "extraction_manifest": str(out_dir / "staging_csv" / "extraction_manifest.json"),
        "event_log_dir": str(out_dir / "spark_events"),
    }

    result_path = out_dir / "spark_usaspending_result.json"
    result_path.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=jsonable), encoding="utf-8")
    md_path = out_dir / "spark_usaspending_summary.md"
    md_path.write_text(to_markdown(res), encoding="utf-8")
    print(
        json.dumps(
            {
                "ok": True,
                "rows_read_by_spark": res["parquet_readback_count"],
                "parquet_partitions": res["parquet_distinct_fy"],
                "result": str(result_path),
                "markdown": str(md_path),
                "summary_dir": str(summary_dir),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
