"""SEC 公开财报数据 Spark 离线分析。

真实使用 PySpark DataFrame / Spark SQL：
  ZIP(TSV) -> 抽样落地 TSV -> Spark 清洗/去重/规则标注 -> Parquet 分区表
  -> Spark SQL 聚合画像 -> JSON/Markdown 结果

只处理已经下载完成的 .zip，跳过 *.part；不修改 CHATBI 业务库。
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import sys
import time
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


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


def extract_zips(zips: list[Path], staging: Path, max_rows_per_file: int) -> dict:
    """流式读取 ZIP 内 TSV，按行抽样落地到 staging，供 Spark 读取。

    这里只做文件解包/抽样，不做分析；真正的清洗、去重、关联和聚合全部在 Spark。
    """
    staging.mkdir(parents=True, exist_ok=True)
    files = ("sub.txt", "num.txt", "pre.txt")
    handles = {name: open(staging / name, "w", encoding="utf-8", newline="") for name in files}
    writers = {name: csv.writer(handles[name], delimiter="\t", lineterminator="\n") for name in files}
    extracted = {name: 0 for name in files}
    source_total_rows = {name: 0 for name in files}
    zip_rows = []
    for zp in zips:
        rows_this_zip = {"zip": zp.name, "size_mb": round(zp.stat().st_size / 1024 / 1024, 2)}
        with zipfile.ZipFile(zp) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            for name in files:
                member = names.get(name)
                if not member:
                    continue
                with zf.open(member) as raw:
                    text = io.TextIOWrapper(raw, encoding="utf-8", errors="ignore", newline="")
                    reader = csv.reader(text, delimiter="\t")
                    header = next(reader, None)
                    if not header:
                        continue
                    # 只写一次表头到 staging
                    if extracted[name] == 0:
                        writers[name].writerow(header)
                    written = 0
                    for row in reader:
                        source_total_rows[name] += 1
                        if max_rows_per_file and written >= max_rows_per_file:
                            continue
                        writers[name].writerow(row)
                        written += 1
                    extracted[name] += max(0, written - (0 if extracted[name] else 0))
                    rows_this_zip[name + "_sampled"] = written
        zip_rows.append(rows_this_zip)
    for h in handles.values():
        h.close()
    return {"zips": zip_rows, "source_total_rows": source_total_rows,
            "sampled_rows": {k: max(0, v) for k, v in extracted.items()}}


def run_spark(staging: Path, out_dir: Path, shuffle_partitions: int, master: str) -> dict:
    from pyspark.sql import SparkSession, functions as F
    from pyspark.sql.types import StringType

    spark = (
        SparkSession.builder.master(master)
        .appName("chatbi-sec-spark-analysis")
        .config("spark.ui.enabled", "false")
        .config("spark.sql.shuffle.partitions", str(shuffle_partitions))
        .config("spark.sql.session.timeZone", "UTC")
        .config("spark.driver.memory", "1500m")
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("WARN")

    def read_tsv(name: str, required: set[str]):
        path = str(staging / name)
        df = spark.read.csv(path, sep="\t", header=True, inferSchema=False, quote='"', escape='"')
        cols = df.columns
        if "value" in cols:
            df = df.withColumn("value", df["value"].cast("double"))
        return df, cols

    timings = {}
    t0 = time.perf_counter()
    num, num_cols = read_tsv("num.txt", {"adsh", "tag", "value", "ddate", "qtrs", "uom"})
    pre, pre_cols = read_tsv("pre.txt", {"adsh", "tag", "stmt", "report"})
    sub, sub_cols = read_tsv("sub.txt", {"adsh", "cik", "name", "form", "period", "fy", "fp", "filed"})
    num_count = num.count()
    timings["read_tsv_sec"] = round(time.perf_counter() - t0, 3)

    t0 = time.perf_counter()
    # 数值清洗：非法金额/缺失金额隔离；日期只保留 1990-2030；单位白名单
    valid_units = ["USD", "EUR", "GBP", "CAD", "AUD", "JPY", "CNY", "CHF", "HKD", "INR", "BRL"]
    num_clean = (
        num.withColumn("value_num", F.col("value").cast("double"))
        .withColumn("ddate_str", F.trim(F.col("ddate").cast(StringType())))
        .withColumn("ddate_parsed", F.to_date(F.col("ddate_str"), "yyyyMMdd"))
        .withColumn("qtrs_num", F.col("qtrs").cast("int"))
        .withColumn("uom_clean", F.upper(F.trim(F.col("uom").cast(StringType()))))
        .withColumn("period_type", F.when(F.col("qtrs_num") == 0, "instant").otherwise("duration"))
    )
    num_bad = num_clean.filter(
        F.col("value_num").isNull()
        | (F.col("ddate_parsed").isNull())
        | (F.col("uom_clean").isNull())
        | (~F.col("uom_clean").isin(valid_units))
        | (F.col("ddate_parsed") < F.lit(datetime(1990, 1, 1).date()))
        | (F.col("ddate_parsed") > F.lit(datetime(2030, 12, 31).date()))
    )
    num_good = num_clean.subtract(num_bad)
    num_clean_dedup = num_good.dropDuplicates(["adsh", "tag", "ddate_str", "qtrs_num", "uom_clean", "segments", "coreg", "value_num"])
    bad_count = num_bad.count()
    dedup_count = num_clean_dedup.count()

    # 科目角色规则标注
    role_expr = (
        F.when(F.upper(F.col("tag")).rlike("NETINCOME|PROFITLOSS|EARNINGS|OPERATINGINCOME|INCOMELOSS"), "net_income")
        .when(F.upper(F.col("tag")).rlike("^REVENUE|^REVENUES|SALESREVENUE|^SALES"), "revenue")
        .when(F.upper(F.col("tag")).rlike("ASSETS"), "assets")
        .when(F.upper(F.col("tag")).rlike("LIABILIT"), "liabilities")
        .when(F.upper(F.col("tag")).rlike("EQUITY|STOCKHOLDERS"), "equity")
        .when(F.upper(F.col("tag")).rlike("CASH"), "cash")
        .when(F.upper(F.col("tag")).rlike("EXPENSE|COSTOF|OPERATINGCOST"), "expense")
        .when(F.upper(F.col("tag")).rlike("DEBT|BORROW|LOAN"), "debt")
        .otherwise("other")
    )
    num_labeled = (
        num_clean_dedup.withColumn("tag_role", role_expr)
        .withColumn("fy_num", F.year(F.col("ddate_parsed")))
        .withColumn("fp_label", F.quarter(F.col("ddate_parsed")))
    )

    # 与 sub / pre 关联：保留未匹配记录但记录匹配情况
    sub_clean = (
        sub.select("adsh", "cik", "name", "form", "period", "fy", "fp", "filed")
        .withColumn("sub_period", F.to_date(F.trim(F.col("period").cast(StringType())), "yyyyMMdd"))
        .withColumn("sub_filed", F.to_date(F.trim(F.col("filed").cast(StringType())), "yyyyMMdd"))
        .withColumn("form_clean", F.upper(F.trim(F.col("form").cast(StringType()))))
    )
    pre_clean = pre.select("adsh", "tag", "stmt", "report").dropDuplicates(["adsh", "tag"])
    stmt_map = F.when(F.col("stmt") == "BS", "balance_sheet").when(F.col("stmt") == "IS", "income_statement") \
        .when(F.col("stmt") == "CF", "cash_flow").when(F.col("stmt") == "EQ", "equity") \
        .when(F.col("stmt") == "CI", "comprehensive_income").otherwise("unknown")
    pre_clean = pre_clean.withColumn("report_type", stmt_map)

    fact = (
        num_labeled.join(sub_clean, on="adsh", how="left")
        .join(pre_clean, on=["adsh", "tag"], how="left")
        .withColumn("report_type", F.coalesce(F.col("report_type"), F.lit("unmatched")))
        .withColumn("fy_final", F.coalesce(F.col("fy").cast("int"), F.col("fy_num")))
        .withColumn("fp_final", F.coalesce(F.col("fp"), F.lit("UNK")))
    )

    parquet_dir = out_dir / "parquet" / "num_fact"
    fact.write.mode("overwrite").partitionBy("fy_final", "fp_final").parquet(str(parquet_dir))
    timings["clean_label_parquet_sec"] = round(time.perf_counter() - t0, 3)

    t0 = time.perf_counter()
    agg_report_type = fact.groupBy("report_type").count().orderBy(F.desc("count")).collect()
    agg_role = fact.groupBy("tag_role").count().orderBy(F.desc("count")).collect()
    agg_units = fact.groupBy("uom_clean").count().orderBy(F.desc("count")).collect()
    agg_period = fact.groupBy("period_type").count().orderBy(F.desc("count")).collect()
    agg_form = fact.groupBy("form_clean").count().orderBy(F.desc("count")).collect()
    agg_year = fact.groupBy("fy_final").count().orderBy(F.desc("fy_final")).collect()
    top_tags = fact.groupBy("tag", "tag_role", "report_type").count().orderBy(F.desc("count")).limit(30).collect()
    bad_reasons = {
        "bad_value_or_date_or_unit": bad_count,
        "source_num_rows": num_count,
        "clean_num_rows": dedup_count,
    }
    matched_pre_rows = fact.filter(F.col("report_type") != "unmatched").count()
    # 金额分位数（只对非空金额取近似分位）
    quant = fact.filter(F.col("value_num").isNotNull()).approxQuantile("value_num", [0.5, 0.9, 0.99], 0.01)
    timings["spark_sql_aggregations_sec"] = round(time.perf_counter() - t0, 3)

    # Parquet 回读对比：同一聚合在 TSV vs Parquet 上执行
    t0 = time.perf_counter()
    ts_agg = num.groupBy("uom").count().orderBy(F.desc("count")).collect()
    timings["tsv_aggregation_sec"] = round(time.perf_counter() - t0, 3)
    t0 = time.perf_counter()
    pq = spark.read.parquet(str(parquet_dir))
    pq.count()
    pq.filter(F.col("tag_role") == "revenue").count()
    timings["parquet_read_and_filter_sec"] = round(time.perf_counter() - t0, 3)

    plan = "unavailable"
    try:
        plan_df = fact.filter(F.col("report_type") == "income_statement").groupBy("fy_final").count()
        plan = plan_df._jdf.queryExecution().executedPlan().toString()
    except Exception as exc:  # 执行计划只做报告展示，不让它阻塞主结果
        plan = f"plan unavailable: {exc}"
    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "spark_version": spark.version,
        "master": master,
        "input": {
            "sampled_rows": {"sub": int(sub.count()), "num": int(num_count), "pre": int(pre.count())},
            "columns": {"sub": sub_cols, "num": num_cols, "pre": pre_cols},
        },
        "cleaning": bad_reasons,
        "pre_join": {
            "matched_report_type_rows": matched_pre_rows,
            "unmatched_report_type_rows": dedup_count - matched_pre_rows,
            "note": "pre.txt 与 num.txt 独立抽样，未匹配不代表源数据缺失；report_type 分布只应看已匹配行",
        },
        "distributions": {
            "report_type": [{"key": r["report_type"], "count": r["count"]} for r in agg_report_type],
            "tag_role": [{"key": r["tag_role"], "count": r["count"]} for r in agg_role],
            "unit": [{"key": r["uom_clean"], "count": r["count"]} for r in agg_units],
            "period_type": [{"key": r["period_type"], "count": r["count"]} for r in agg_period],
            "form": [{"key": r["form_clean"], "count": r["count"]} for r in agg_form],
            "fy_final": [{"key": r["fy_final"], "count": r["count"]} for r in agg_year],
        },
        "top_tags": [
            {"tag": r["tag"], "role": r["tag_role"], "report_type": r["report_type"], "count": r["count"]}
            for r in top_tags
        ],
        "value_quantiles_50_90_99": quant,
        "tsv_vs_parquet_uom_keys": len(ts_agg),
        "timings": timings,
        "parquet_dir": str(parquet_dir),
        "spark_plan_excerpt": plan,
    }
    spark.stop()
    return result


def to_markdown(res: dict, out_dir: Path, extraction: dict) -> str:
    dist = res["distributions"]
    lines = [
        "# SEC 公开财报数据 Spark 离线分析结果\n",
        f"- 生成时间：{res['generated_at']}",
        f"- Spark 版本：{res['spark_version']}；master：`{res['master']}`",
        f"- 输入（抽样后）：sub={res['input']['sampled_rows']['sub']:,}，num={res['input']['sampled_rows']['num']:,}，pre={res['input']['sampled_rows']['pre']:,}",
        f"- 处理 ZIP 数：{len(extraction['zips'])}；ZIP 大小合计：{sum(z['size_mb'] for z in extraction['zips']):.1f} MiB",
        f"- 原始 TSV 扫描行数：sub={extraction['source_total_rows']['sub.txt']:,}，num={extraction['source_total_rows']['num.txt']:,}，pre={extraction['source_total_rows']['pre.txt']:,}",
        f"- Parquet 分区表：`{res['parquet_dir']}`",
        f"- 耗时：{json.dumps(res['timings'], ensure_ascii=False)}",
        f"- 数值清洗：{json.dumps(res['cleaning'], ensure_ascii=False)}",
        f"- pre 关联：{json.dumps(res.get('pre_join', {}), ensure_ascii=False)}",
        f"- 金额分位（P50/P90/P99，混合单位，仅作量级观察）：{res['value_quantiles_50_90_99']}",
        "",
        "## 分布结果",
    ]
    for name in ("report_type", "tag_role", "unit", "period_type", "form", "fy_final"):
        lines.append(f"\n### {name}\n")
        lines.append("| 值 | 行数 |\n|---|---|")
        for row in dist[name][:15]:
            lines.append(f"| {row['key']} | {row['count']:,} |")
    lines.append("\n## Top 科目\n")
    lines.append("| tag | role | report_type | 行数 |\n|---|---|---|---|")
    for row in res["top_tags"][:20]:
        lines.append(f"| {row['tag']} | {row['role']} | {row['report_type']} | {row['count']:,} |")
    lines.append("\n## 执行计划（节选）\n```\n" + res["spark_plan_excerpt"][:4000] + "\n```\n")
    lines.append("\n> 说明：这是 SEC 公开财报数据（XBRL 报表科目），不是中国企业内部合同/付款台账；当前是已完成 ZIP 的抽样/子集 Spark 实跑结果，不能冒充 10GB 全量或真实客户数据。\n")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default=str(Path.home() / "Desktop" / "chatbi_public_data" / "raw" / "sec" / "financial_statement_data_sets"))
    ap.add_argument("--output", default=str(Path.home() / "Desktop" / "chatbi_public_data" / "derived" / "spark_analysis"))
    ap.add_argument("--max-zips", type=int, default=12)
    ap.add_argument("--max-rows-per-file", type=int, default=150000)
    ap.add_argument("--shuffle-partitions", type=int, default=4)
    ap.add_argument("--master", default="local[2]")
    ap.add_argument("--zipped", action="store_true", help="跳过解包（复用 staging 时）")
    args = ap.parse_args()
    setup_env()
    input_dir = Path(args.input)
    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)
    staging = out_dir / "staging_tsv"
    zips = sorted(p for p in input_dir.glob("*.zip") if p.is_file())
    if args.max_zips:
        # 取已完成 ZIP 中较大的若干，保证不是只摸小文件
        zips = sorted(zips, key=lambda p: p.stat().st_size, reverse=True)[: args.max_zips]
    if not zips:
        raise SystemExit(f"no completed zip found in {input_dir}")
    extraction = extract_zips(zips, staging, args.max_rows_per_file)
    res = run_spark(staging, out_dir, args.shuffle_partitions, args.master)
    (out_dir / "spark_result.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    md = to_markdown(res, out_dir, extraction)
    (out_dir / "spark_summary.md").write_text(md, encoding="utf-8")
    (out_dir / "extraction_manifest.json").write_text(json.dumps(extraction, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": True, "zips": len(zips), "result": str(out_dir / "spark_result.json"), "markdown": str(out_dir / "spark_summary.md")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
