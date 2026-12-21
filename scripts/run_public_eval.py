#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公开数据固定评测集只读校验 runner（不调用 LLM、不联网、不修改任何文件）。

校验内容：
- 固定 JSONL 的 sha256 / 题数 / 字段完整性 / suite=public_v1；
- 每道题的 truth 用 python_truth 从嵌入的真实抽样记录重新计算并逐题比对；
- 来源仅限 SEC / USAspending 公开数据，无客户/企业内部数据标记；
- 盲评输入样例仅包含 independent_finance_review 白名单字段且不泄露模型身份；
- 与元数据中的来源行号、记录哈希、计数、哈希保持一致。

用法：
    python scripts/run_public_eval.py
    python scripts/run_public_eval.py --eval-set <jsonl> --meta <meta.json> --review-input <jsonl>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_public_eval_set as bpe  # noqa: E402
import independent_finance_review as ifr  # noqa: E402

DEFAULT_EVAL = ROOT / "knowledge_assets" / "public_eval" / bpe.EVAL_FILENAME
DEFAULT_META = ROOT / "knowledge_assets" / "public_eval" / bpe.META_FILENAME
DEFAULT_REVIEW = ROOT / "knowledge_assets" / "public_eval" / bpe.REVIEW_FILENAME

MIN_COUNT = 40
MAX_COUNT = 60
REQUIRED_TRAPS = ("currency", "period", "zero", "negative", "missing", "entity")
FSDS_ZIP_RE = re.compile(r"^\d{4}q\d\.zip$")
REVIEW_FORBIDDEN_MARKERS = (
    "qwen",
    "generated_by",
    "generator_model",
    "internal_prompt",
    "system_prompt",
    "tuning",
    "canary",
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_jsonl(path: Path) -> list[dict]:
    items = []
    with path.open("r", encoding="utf-8") as f:
        for line_no, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if not isinstance(obj, dict):
                raise ValueError(f"{path} 第 {line_no} 行不是 JSON 对象")
            items.append(obj)
    return items


def _check_public_record(dataset: str, record: dict, errors: list[str], iid: str) -> None:
    for key in record:
        lowered = str(key).lower()
        for token in bpe.FORBIDDEN_KEY_TOKENS:
            if token in lowered:
                errors.append(f"{iid}: 源记录含疑似内部字段名 {key!r}")
    if record.get("dataset_type") != dataset:
        errors.append(f"{iid}: source_dataset={dataset} 与记录 dataset_type={record.get('dataset_type')} 不一致")
    if dataset == "sec_fsds":
        if not FSDS_ZIP_RE.match(str(record.get("source_zip", ""))):
            errors.append(f"{iid}: FSDS source_zip 非公开季度文件: {record.get('source_zip')!r}")
    elif dataset in ("usaspending_contracts", "usaspending_assistance"):
        if not str(record.get("source_zip", "")).startswith("usaspending_"):
            errors.append(f"{iid}: USAspending source_zip 非公开文件: {record.get('source_zip')!r}")


def verify_eval_set(eval_path: Path = DEFAULT_EVAL, meta_path: Path = DEFAULT_META,
                    review_input_path: Path | None = DEFAULT_REVIEW) -> dict:
    errors: list[str] = []
    report = {
        "ok": False,
        "eval_path": str(eval_path),
        "meta_path": str(meta_path),
        "review_input_path": str(review_input_path) if review_input_path else None,
        "sha256": None,
        "count": 0,
        "truth_verified": 0,
        "counts_by_source": {},
        "counts_by_query_type": {},
        "traps_coverage": {},
        "review_items": 0,
        "review_sha256": None,
        "errors": errors,
    }

    if not eval_path.exists():
        errors.append(f"评测集不存在: {eval_path}")
        return report
    if not meta_path.exists():
        errors.append(f"元数据不存在: {meta_path}")
        return report

    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        errors.append(f"元数据解析失败: {exc}")
        return report

    eval_bytes = eval_path.read_bytes()
    eval_sha = hashlib.sha256(eval_bytes).hexdigest()
    report["sha256"] = eval_sha
    meta_eval = meta.get("eval_jsonl", {})
    if meta_eval.get("sha256") != eval_sha:
        errors.append("评测集 sha256 与元数据不一致")
    if meta_eval.get("bytes") not in (None, len(eval_bytes)):
        errors.append("评测集字节数与元数据不一致")

    try:
        items = load_jsonl_for_bytes(eval_bytes)
    except (ValueError, json.JSONDecodeError) as exc:
        errors.append(f"评测集 JSONL 解析失败: {exc}")
        return report

    report["count"] = len(items)
    if not (MIN_COUNT <= len(items) <= MAX_COUNT):
        errors.append(f"题数 {len(items)} 不在 [{MIN_COUNT}, {MAX_COUNT}] 范围内")
    if meta.get("count") != len(items):
        errors.append(f"元数据 count={meta.get('count')} 与评测集题数 {len(items)} 不一致")
    if meta.get("suite") != bpe.SUITE:
        errors.append("元数据 suite 不是 public_v1")

    seen_ids: set[str] = set()
    counts_by_source: Counter = Counter()
    counts_by_query_type: Counter = Counter()
    traps_coverage: Counter = Counter()
    expected_by_id = {
        row.get("id"): row for row in meta.get("items_source_lines", []) if isinstance(row, dict)
    }

    for item in items:
        iid = str(item.get("id", "<missing-id>"))
        for field in bpe.REQUIRED_ITEM_FIELDS:
            if field not in item:
                errors.append(f"{iid}: 缺少必需字段 {field}")
        if iid in seen_ids:
            errors.append(f"{iid}: id 重复")
        seen_ids.add(iid)
        if item.get("suite") != bpe.SUITE:
            errors.append(f"{iid}: suite 不是 {bpe.SUITE}")
        if item.get("dataset_version") != bpe.DATASET_VERSION:
            errors.append(f"{iid}: dataset_version 不是 {bpe.DATASET_VERSION}")
        if item.get("dataset_version") != meta.get("dataset_version"):
            errors.append(f"{iid}: dataset_version 与元数据不一致")
        if item.get("rule_version") != meta.get("rule_version"):
            errors.append(f"{iid}: rule_version 与元数据不一致")
        dataset = item.get("source_dataset")
        if dataset not in bpe.ALLOWED_DATASETS:
            errors.append(f"{iid}: source_dataset 非公开允许来源: {dataset!r}")
            continue
        counts_by_source[dataset] += 1
        query_type = item.get("query_type")
        if query_type not in bpe.QUERY_TYPES:
            errors.append(f"{iid}: query_type 非预期: {query_type!r}")
        counts_by_query_type[query_type] += 1
        if not str(item.get("question", "")).strip():
            errors.append(f"{iid}: question 为空")
        if not str(item.get("evidence", "")).strip():
            errors.append(f"{iid}: evidence 为空")
        if not str(item.get("rubric", "")).strip():
            errors.append(f"{iid}: rubric 为空")
        if not isinstance(item.get("source_evidence"), list) or not item["source_evidence"]:
            errors.append(f"{iid}: source_evidence 必须为非空列表")
        if not isinstance(item.get("traps"), list):
            errors.append(f"{iid}: traps 必须为列表")
        else:
            traps_coverage.update(str(t) for t in item["traps"])

        source_records = item.get("source_records")
        line_nos = item.get("source_line_nos")
        shas = item.get("source_record_sha256s")
        if not isinstance(source_records, list) or not source_records:
            errors.append(f"{iid}: source_records 必须为非空列表")
            continue
        if not isinstance(line_nos, list) or len(line_nos) != len(source_records):
            errors.append(f"{iid}: source_line_nos 长度与 source_records 不一致")
        if not isinstance(shas, list) or len(shas) != len(source_records):
            errors.append(f"{iid}: source_record_sha256s 长度与 source_records 不一致")
        for idx, record in enumerate(source_records):
            if not isinstance(record, dict):
                errors.append(f"{iid}: source_records[{idx}] 不是对象")
                continue
            _check_public_record(dataset, record, errors, iid)
            actual_sha = bpe.record_sha256(record)
            if isinstance(shas, list) and idx < len(shas) and shas[idx] != actual_sha:
                errors.append(f"{iid}: source_records[{idx}] 哈希与 source_record_sha256s 不一致")
        if isinstance(line_nos, list):
            for ln in line_nos:
                if not isinstance(ln, int) or ln <= 0:
                    errors.append(f"{iid}: source_line_nos 含非法行号 {ln!r}")

        expected = expected_by_id.get(iid)
        if expected is None:
            errors.append(f"{iid}: 元数据 items_source_lines 缺少该题来源行标识")
        else:
            if expected.get("source_dataset") != dataset:
                errors.append(f"{iid}: 元数据来源来源数据集不一致")
            if expected.get("source_line_nos") != line_nos:
                errors.append(f"{iid}: 来源行号与元数据不一致")
            if expected.get("source_record_sha256s") != shas:
                errors.append(f"{iid}: 记录哈希与元数据不一致")

        # 公开文本守卫
        public_text = "\n".join([
            str(item.get("question", "")),
            str(item.get("evidence", "")),
            str(item.get("rubric", "")),
            "\n".join(str(x) for x in item.get("source_evidence", []) if isinstance(item.get("source_evidence"), list)),
        ])
        for marker in bpe.FORBIDDEN_TEXT_MARKERS:
            if marker in public_text:
                errors.append(f"{iid}: 题目/证据出现客户或企业内部标记 {marker!r}")

        # truth 确定性复算
        try:
            recomputed = bpe.compute_truth(item["python_truth"], source_records)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{iid}: truth 复算失败: {type(exc).__name__}: {exc}")
        else:
            if bpe.canonical_json(recomputed) != bpe.canonical_json(item.get("truth")):
                errors.append(
                    f"{iid}: truth 自洽失败 recomputed={recomputed!r} truth={item.get('truth')!r}"
                )
            else:
                report["truth_verified"] += 1

    report["counts_by_source"] = dict(counts_by_source)
    report["counts_by_query_type"] = dict(counts_by_query_type)
    report["traps_coverage"] = dict(traps_coverage)

    if len(counts_by_source) < 3:
        errors.append(f"来源覆盖不足（至少 3 类），实际={dict(counts_by_source)}")
    for source, count in counts_by_source.items():
        if meta.get("counts_by_source", {}).get(source) != count:
            errors.append(f"来源 {source} 计数与元数据不一致")
    if meta.get("counts_by_query_type") != dict(counts_by_query_type):
        errors.append("query_type 计数与元数据不一致")
    if meta.get("traps_coverage") != dict(traps_coverage):
        errors.append("traps_coverage 与元数据不一致")
    for trap in REQUIRED_TRAPS:
        if traps_coverage.get(trap, 0) <= 0:
            errors.append(f"缺少必要陷阱覆盖: {trap}")

    # 可选：校验盲评输入样例（白名单字段、无模型身份泄露、哈希一致）
    if review_input_path is not None:
        if not review_input_path.exists():
            errors.append(f"盲评输入样例不存在: {review_input_path}")
        else:
            review_bytes = review_input_path.read_bytes()
            review_sha = hashlib.sha256(review_bytes).hexdigest()
            report["review_sha256"] = review_sha
            if meta.get("review_input_jsonl", {}).get("sha256") != review_sha:
                errors.append("盲评输入样例 sha256 与元数据不一致")
            try:
                review_items = load_jsonl_for_bytes(review_bytes)
            except (ValueError, json.JSONDecodeError) as exc:
                errors.append(f"盲评输入样例解析失败: {exc}")
                review_items = []
            report["review_items"] = len(review_items)
            allowed_keys = {"id"} | set(ifr.BLIND_FIELDS)
            meta_ids = meta.get("review_input_jsonl", {}).get("ids", [])
            if len(review_items) != meta.get("review_input_jsonl", {}).get("lines"):
                errors.append("盲评输入样例条数与元数据不一致")
            if [x.get("id") for x in review_items] != meta_ids:
                errors.append("盲评输入样例 ids 与元数据不一致")
            for item in review_items:
                rid = str(item.get("id", "<missing-id>"))
                if rid not in seen_ids:
                    errors.append(f"{rid}: 盲评输入样例题号不在固定评测集中")
                extra_keys = set(item) - allowed_keys
                if extra_keys:
                    errors.append(f"{rid}: 盲评输入样例含非白名单字段 {sorted(extra_keys)}")
                if not str(item.get("question", "")).strip():
                    errors.append(f"{rid}: 盲评输入缺少 question")
                if "candidate_answer" not in item:
                    errors.append(f"{rid}: 盲评输入缺少 candidate_answer")
                if not str(item.get("db_result", "")).strip():
                    errors.append(f"{rid}: 盲评输入缺少 db_result")
                if not str(item.get("rubric", "")).strip():
                    errors.append(f"{rid}: 盲评输入缺少 rubric")
                payload_dump = json.dumps(
                    ifr.build_blind_payload(item), ensure_ascii=False, sort_keys=True
                ).lower()
                for marker in REVIEW_FORBIDDEN_MARKERS:
                    if marker in payload_dump:
                        errors.append(f"{rid}: 盲评输入疑似泄露模型身份/内部标记 {marker!r}")

    report["ok"] = not errors
    return report


def load_jsonl_for_bytes(data: bytes) -> list[dict]:
    items = []
    for line_no, line in enumerate(data.decode("utf-8").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        obj = json.loads(line)
        if not isinstance(obj, dict):
            raise ValueError(f"第 {line_no} 行不是 JSON 对象")
        items.append(obj)
    return items


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="公开数据固定评测集只读校验（无 LLM / 无网络）")
    parser.add_argument("--eval-set", default=str(DEFAULT_EVAL), help="固定评测集 JSONL")
    parser.add_argument("--meta", default=str(DEFAULT_META), help="元数据 JSON")
    parser.add_argument("--review-input", default=str(DEFAULT_REVIEW),
                        help="盲评输入样例 JSONL；传空字符串可跳过校验")
    args = parser.parse_args(argv)

    review_path = Path(args.review_input) if args.review_input else None
    report = verify_eval_set(Path(args.eval_set), Path(args.meta), review_path)
    if report["ok"]:
        print(
            "公开固定评测集校验通过（只读，无 LLM/网络）："
            f"count={report['count']} truth_verified={report['truth_verified']} "
            f"sources={report['counts_by_source']} query_types={report['counts_by_query_type']} "
            f"review_items={report['review_items']}"
        )
        print(f"eval_sha256={report['sha256']}")
        if report["review_sha256"]:
            print(f"review_input_sha256={report['review_sha256']}")
        return 0

    print("公开固定评测集校验失败：", file=sys.stderr)
    for err in report["errors"]:
        print(f"- {err}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
