#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据采集/清洗持续更新 + 版本联动（97 号计划基础实现）。

职责：
  1) 从目录或 manifest 生成数据批次记录（batch_id、文件 sha256/size/source），
     与历史 batch_history.jsonl 做新增/变更/未变/移除 diff；同一批内容重复运行幂等；
  2) 读取 rule_version / index_version / eval_version / embed_model（参数或配置 JSON），
     写出四版本联动记录 version_links.jsonl（batch_id ↔ rule_version ↔ 索引/embed ↔ 评测集版本）；
  3) 生成变更事件 change_events.jsonl / 变更清单：新增来源、变更文件、受影响规则版本、
     以及需要触发的清洗/评测/RAG 更新动作提示；
  4) 默认只输出变更计划（不写任何文件），传 --apply 才落盘。

说明：本脚本不读取 ZIP 内部、不跑重型清洗、不访问网络/MySQL；只做轻量台账与计划，
      真正的清洗/索引/评测由变更事件里给出的 command_hint 触发。
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
for _p in (str(SCRIPT_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import finance_rules  # noqa: E402

DEFAULT_PIPELINE_DIR = REPO_ROOT / "knowledge_assets" / "pipeline"
BATCH_HISTORY_NAME = "batch_history.jsonl"
VERSION_LINKS_NAME = "version_links.jsonl"
CHANGE_EVENTS_NAME = "change_events.jsonl"

PIPELINE_SCHEMA_VERSION = "pipeline-v1"
VERSION_KEYS = ("rule_version", "index_version", "eval_version", "embed_model")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _norm_rel(p: str) -> str:
    s = str(p).replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.lstrip("/")


def _stable_id(prefix: str, payload: dict) -> str:
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"{prefix}-{hashlib.sha256(blob.encode('utf-8')).hexdigest()[:16]}"


# ---------------------------------------------------------------------------
# 文件/清单采集
# ---------------------------------------------------------------------------
def infer_source(rel_path: str, default_source: str = "unspecified") -> str:
    """从相对路径推断来源：raw/<source>/... -> <source>；<top>/... -> <top>；否则默认来源。"""
    parts = [p for p in _norm_rel(rel_path).split("/") if p]
    if len(parts) >= 3 and parts[0].lower() == "raw":
        return parts[1]
    if len(parts) >= 2:
        return parts[0]
    return default_source or "unspecified"


def collect_files_from_dir(
    data_dir,
    patterns=None,
    default_source: str = "unspecified",
    exclude_dirs=(),
) -> list[dict]:
    """扫描目录生成文件清单（不进入 ZIP 内部）。"""
    root = Path(data_dir)
    if not root.is_dir():
        raise ValueError(f"数据目录不存在: {root}")
    excludes = [_norm_rel(e).rstrip("/") for e in exclude_dirs if str(e).strip()]
    files: list[dict] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        parts = rel.split("/")
        if any(part.startswith(".") for part in parts):
            continue
        if any(rel == ed or rel.startswith(ed + "/") for ed in excludes):
            continue
        if patterns and not any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(p.name, pat) for pat in patterns):
            continue
        files.append({
            "path": rel,
            "source": infer_source(rel, default_source),
            "size": p.stat().st_size,
            "sha256": sha256_file(p),
        })
    return sorted(files, key=lambda f: f["path"])


def load_manifest(manifest_path, base_dir=None, default_source: str = "unspecified") -> list[dict]:
    """读取 manifest（JSON list 或 {"files": [...]}），补齐 sha256/size/source。

    entry 可只给 {"path", "source", "sha256", "size"}；缺少 sha256 时若文件存在则现算。
    """
    mp = Path(manifest_path)
    raw = json.loads(mp.read_text(encoding="utf-8"))
    entries = raw.get("files") if isinstance(raw, dict) else raw
    if not isinstance(entries, list):
        raise ValueError("manifest 需为文件列表或包含 files 列表的 JSON 对象")
    base = Path(base_dir) if base_dir else mp.parent
    files: list[dict] = []
    seen: set[str] = set()
    for entry in entries:
        if isinstance(entry, str):
            entry = {"path": entry}
        if not isinstance(entry, dict) or not entry.get("path"):
            raise ValueError(f"manifest 条目非法: {entry!r}")
        rel = _norm_rel(entry["path"])
        if rel in seen:
            raise ValueError(f"manifest 中路径重复: {rel}")
        seen.add(rel)
        fp = base / rel
        sha = str(entry.get("sha256") or "").strip().lower()
        size = entry.get("size")
        if not sha:
            if not fp.is_file():
                raise ValueError(f"manifest 缺少 sha256 且文件不存在: {rel}")
            sha = sha256_file(fp)
        if size is None:
            size = fp.stat().st_size if fp.is_file() else 0
        source = entry.get("source") or infer_source(rel, default_source)
        files.append({
            "path": rel,
            "source": str(source),
            "size": int(size),
            "sha256": sha,
        })
    return sorted(files, key=lambda f: f["path"])


def compute_batch_id(files: list[dict]) -> str:
    """按 (path, sha256) 排序哈希生成确定性 batch_id；重复内容幂等。"""
    h = hashlib.sha256()
    for f in sorted(files, key=lambda x: x["path"]):
        h.update(f"{f['path']}:{f['sha256']}\n".encode("utf-8"))
    return "batch-" + h.hexdigest()[:16]


# ---------------------------------------------------------------------------
# JSONL 台账
# ---------------------------------------------------------------------------
def load_jsonl_records(path) -> list[dict]:
    p = Path(path)
    if not p.exists():
        return []
    records: list[dict] = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            records.append(json.loads(line))
    return records


def append_jsonl_records(path, records) -> int:
    records = list(records)
    if not records:
        return 0
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    needs_newline = False
    if p.exists() and p.stat().st_size > 0:
        with p.open("rb") as f:
            f.seek(-1, 2)
            needs_newline = f.read(1) != b"\n"
    with p.open("a", encoding="utf-8", newline="\n") as f:
        if needs_newline:
            f.write("\n")
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return len(records)


# ---------------------------------------------------------------------------
# 版本配置
# ---------------------------------------------------------------------------
def resolve_versions(
    config_path=None,
    *,
    rule_version=None,
    index_version=None,
    eval_version=None,
    embed_model=None,
) -> dict:
    """默认 rule_version 取 finance_rules.RULES_VERSION；其余三项从配置 JSON/参数读取。"""
    cfg: dict = {}
    if config_path:
        loaded = json.loads(Path(config_path).read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            nested = loaded.get("versions")
            cfg = {**loaded, **nested} if isinstance(nested, dict) else dict(loaded)
    overrides = {
        "rule_version": rule_version,
        "index_version": index_version,
        "eval_version": eval_version,
        "embed_model": embed_model,
    }
    defaults = {
        "rule_version": finance_rules.RULES_VERSION,
        "index_version": "",
        "eval_version": "",
        "embed_model": "",
    }
    resolved = {}
    for key in VERSION_KEYS:
        ov = overrides[key]
        if ov is not None:
            resolved[key] = str(ov)
        elif cfg.get(key) is not None:
            resolved[key] = str(cfg[key])
        else:
            resolved[key] = defaults[key]
    return resolved


def _extract_versions(record: dict) -> dict:
    versions = record.get("versions") if isinstance(record.get("versions"), dict) else {}
    out = {}
    for key in VERSION_KEYS:
        val = record.get(key)
        if val is None:
            val = versions.get(key)
        if val is not None:
            out[key] = val
    return out


# ---------------------------------------------------------------------------
# diff / 变更计划
# ---------------------------------------------------------------------------
def build_previous_state(history: list[dict]) -> tuple[dict, dict, set]:
    """从历史 batch_history 重建上一份文件快照、最近版本、已存在 batch_id 集合。"""
    state: dict[str, dict] = {}
    batch_ids: set[str] = set()
    last_versions = {key: None for key in VERSION_KEYS}
    for rec in history:
        if rec.get("batch_id"):
            batch_ids.add(rec["batch_id"])
        for f in rec.get("files") or []:
            if f.get("path"):
                state[_norm_rel(f["path"])] = {
                    "sha256": str(f.get("sha256", "")).lower(),
                    "source": f.get("source", ""),
                }
        for key, val in _extract_versions(rec).items():
            if val is not None:
                last_versions[key] = val
    return state, last_versions, batch_ids


def diff_files(previous_state: dict, current_files: list[dict]) -> dict:
    """对比历史快照与当前文件清单，返回 added/changed/unchanged/removed。"""
    current = {f["path"]: f for f in current_files}
    added, changed, unchanged = [], [], []
    for path in sorted(current):
        cur = current[path]
        prev = previous_state.get(path)
        if prev is None:
            added.append({
                "path": path, "source": cur["source"],
                "sha256": cur["sha256"], "size": cur.get("size", 0),
            })
        elif prev.get("sha256") != cur["sha256"]:
            changed.append({
                "path": path, "source": cur["source"],
                "sha256_before": prev.get("sha256", ""),
                "sha256_after": cur["sha256"],
                "size": cur.get("size", 0),
            })
        else:
            unchanged.append(path)
    removed = [
        {"path": path, "source": previous_state[path].get("source", ""),
         "sha256_before": previous_state[path].get("sha256", "")}
        for path in sorted(previous_state) if path not in current
    ]
    return {"added": added, "changed": changed, "unchanged": unchanged, "removed": removed}


def _actions_for(change_type: str, data_changed: bool, version_changes: dict,
                 sources_touched: list[str]) -> list[dict]:
    rule_changed = version_changes["rule_changed"]
    index_changed = version_changes["index_changed"]
    eval_changed = version_changes["eval_changed"]
    actions: list[dict] = []
    targets = sorted(sources_touched)
    if data_changed or rule_changed:
        reasons = []
        if data_changed:
            reasons.append("数据批次存在新增/变更/移除文件")
        if rule_changed:
            reasons.append("rule_version 变化需按新规则重算质量标记/预标注")
        actions.append({
            "action": "reclean_data",
            "required": True,
            "targets": targets,
            "reason": "；".join(reasons),
            "command_hint": "python scripts/audit_full_finance_data.py --sources <sources> --out-dir <derived/full_audit>",
        })
    if data_changed or rule_changed or index_changed:
        reasons = []
        if data_changed:
            reasons.append("数据变更影响清洗后语料/知识资产")
        if rule_changed:
            reasons.append("规则版本变化影响入库内容")
        if index_changed:
            reasons.append("index_version/embed_model 变化")
        actions.append({
            "action": "rebuild_rag_index",
            "required": True,
            "targets": ["rag_index"],
            "reason": "；".join(reasons),
            "command_hint": "python incremental_index.py 或 python build_index.py",
        })
    if data_changed or rule_changed:
        actions.append({
            "action": "update_eval_set",
            "required": True,
            "targets": ["knowledge_assets/public_eval"],
            "reason": "数据/规则变化后评测样本来源与 label_taxonomy_version 需同步",
            "command_hint": "python scripts/build_public_eval_set.py",
        })
    if data_changed or rule_changed or index_changed or eval_changed:
        actions.append({
            "action": "rerun_eval",
            "required": True,
            "targets": ["eval_reports"],
            "reason": f"版本联动（{change_type}）后需重跑公开评测/检索评测",
            "command_hint": "python scripts/run_public_eval.py",
        })
    return actions


def build_update_plan(
    files: list[dict],
    history: list[dict],
    version_links: list[dict],
    change_events: list[dict] | None = None,
    *,
    versions: dict | None = None,
    source_mode: str = "directory",
    data_dir: str = "",
    default_source: str = "unspecified",
    now: str | None = None,
) -> dict:
    """纯计划函数：不写盘，返回 batch/version_link/event 候选记录与写入标记。"""
    now = now or _utc_now()
    change_events = change_events or []
    raw_versions = versions or {}
    versions = {key: str(raw_versions.get(key, "")) for key in VERSION_KEYS}
    if not versions["rule_version"]:
        versions["rule_version"] = finance_rules.RULES_VERSION

    files = sorted(files, key=lambda f: f["path"])
    batch_id = compute_batch_id(files)
    previous_state, history_versions, known_batch_ids = build_previous_state(history)

    # 上一版版本记录优先取 version_links 最后一条，其次取 batch_history 最近记录
    prev_versions = {key: None for key in VERSION_KEYS}
    if history_versions:
        prev_versions.update(history_versions)
    for rec in version_links:
        for key, val in _extract_versions(rec).items():
            if val is not None:
                prev_versions[key] = val

    duplicate_batch = batch_id in known_batch_ids
    has_prior = bool(history or version_links)

    if duplicate_batch:
        diff = {
            "added": [], "changed": [],
            "unchanged": [f["path"] for f in files],
            "removed": [],
        }
    else:
        diff = diff_files(previous_state, files)

    data_changed = bool(diff["added"] or diff["changed"] or diff["removed"])
    version_changes = {
        "rule_changed": prev_versions["rule_version"] != versions["rule_version"],
        "index_changed": (
            prev_versions["index_version"] != versions["index_version"]
            or prev_versions["embed_model"] != versions["embed_model"]
        ),
        "eval_changed": prev_versions["eval_version"] != versions["eval_version"],
    }
    any_version_changed = any(version_changes.values())

    if not has_prior:
        change_type = "initial_batch"
    elif data_changed:
        change_type = "data_update"
    elif duplicate_batch and any_version_changed:
        change_type = "version_change"
    elif duplicate_batch:
        change_type = "duplicate_noop"
    else:
        change_type = "version_change" if any_version_changed else "noop"

    noop = change_type in ("noop", "duplicate_noop")

    changed_paths = {d["path"] for d in diff["added"] + diff["changed"]}
    sources_touched = sorted(
        {f["source"] for f in files if f["path"] in changed_paths}
        | {d["source"] for d in diff["removed"]}
    )
    # 未变更的批次被再次提交且仅版本变更时，也把该批覆盖的来源记入受影响来源
    if change_type == "version_change":
        sources_touched = sorted({f["source"] for f in files}) or sources_touched

    actions = [] if noop else _actions_for(change_type, data_changed, version_changes, sources_touched)

    diff_summary = {
        "added": len(diff["added"]),
        "changed": len(diff["changed"]),
        "unchanged": len(diff["unchanged"]),
        "removed": len(diff["removed"]),
    }
    source_counts: dict[str, int] = {}
    for f in files:
        source_counts[f["source"]] = source_counts.get(f["source"], 0) + 1

    batch_record = {
        "schema_version": PIPELINE_SCHEMA_VERSION,
        "batch_id": batch_id,
        "generated_at": now,
        "source_mode": source_mode,
        "data_dir": str(data_dir or ""),
        "default_source": default_source,
        "file_count": len(files),
        "total_bytes": sum(int(f.get("size", 0)) for f in files),
        "sources": sorted(source_counts),
        "source_counts": source_counts,
        "files": files,
        "diff_summary": diff_summary,
        "versions": dict(versions),
        "rules_version": finance_rules.RULES_VERSION,
    }

    link_payload = {"batch_id": batch_id, **{k: versions[k] for k in VERSION_KEYS}}
    link_id = _stable_id("link", link_payload)
    version_link = {
        "schema_version": PIPELINE_SCHEMA_VERSION,
        "link_id": link_id,
        "generated_at": now,
        "batch_id": batch_id,
        **{k: versions[k] for k in VERSION_KEYS},
        "data_files": len(files),
        "data_files_digest": _sha256_bytes(
            "".join(f"{f['path']}:{f['sha256']}\n" for f in files).encode("utf-8")
        ),
        "sources": sorted(source_counts),
        "version_changes": dict(version_changes),
        "prev_versions": dict(prev_versions),
    }

    event_payload = {
        "batch_id": batch_id,
        "change_type": change_type,
        "versions": versions,
        "added": [d["path"] for d in diff["added"]],
        "changed": [{"path": d["path"], "sha256_after": d["sha256_after"]} for d in diff["changed"]],
        "removed": [d["path"] for d in diff["removed"]],
        "actions": [a["action"] for a in actions],
    }
    event_id = _stable_id("evt", event_payload)
    change_event = {
        "schema_version": PIPELINE_SCHEMA_VERSION,
        "event_id": event_id,
        "generated_at": now,
        "event_type": change_type,
        "batch_id": batch_id,
        "duplicate_batch": duplicate_batch,
        "data_changed": data_changed,
        "sources_touched": sources_touched,
        "added_files": [d["path"] for d in diff["added"]],
        "changed_files": [d["path"] for d in diff["changed"]],
        "removed_files": [d["path"] for d in diff["removed"]],
        "unchanged_files_count": len(diff["unchanged"]),
        "affected_rule_version": versions["rule_version"],
        "rule_version_before": prev_versions["rule_version"],
        "rule_version_after": versions["rule_version"],
        "index_version_before": prev_versions["index_version"],
        "index_version_after": versions["index_version"],
        "eval_version_before": prev_versions["eval_version"],
        "eval_version_after": versions["eval_version"],
        "version_changes": dict(version_changes),
        "actions": actions,
    }

    existing_link_ids = {r.get("link_id") for r in version_links if r.get("link_id")}
    existing_event_ids = {r.get("event_id") for r in change_events if r.get("event_id")}
    writes = {
        "batch_history": (not duplicate_batch),
        "version_links": (link_id not in existing_link_ids) and (change_type != "duplicate_noop"),
        "change_events": (event_id not in existing_event_ids) and (not noop),
    }

    return {
        "schema_version": PIPELINE_SCHEMA_VERSION,
        "generated_at": now,
        "batch_id": batch_id,
        "duplicate_batch": duplicate_batch,
        "change_type": change_type,
        "data_changed": data_changed,
        "sources_touched": sources_touched,
        "diff": diff,
        "diff_summary": diff_summary,
        "versions": dict(versions),
        "version_changes": version_changes,
        "actions": actions,
        "batch_record": batch_record,
        "version_link": version_link,
        "change_event": change_event,
        "writes": writes,
    }


# ---------------------------------------------------------------------------
# 执行入口
# ---------------------------------------------------------------------------
def run_update_pipeline(
    *,
    data_dir=None,
    manifest_path=None,
    include=None,
    default_source: str = "unspecified",
    pipeline_dir=None,
    config_path=None,
    rule_version=None,
    index_version=None,
    eval_version=None,
    embed_model=None,
    dry_run: bool = True,
    now: str | None = None,
) -> dict:
    """采集清单 -> 计划 ->（非 dry-run 时）幂等落盘，返回计划与写入结果。"""
    pipeline = Path(pipeline_dir) if pipeline_dir else DEFAULT_PIPELINE_DIR

    if manifest_path:
        files = load_manifest(manifest_path, base_dir=data_dir, default_source=default_source)
        source_mode = "manifest"
    elif data_dir:
        patterns = None
        if include:
            if isinstance(include, str):
                patterns = [p.strip() for p in include.split(",") if p.strip()]
            else:
                patterns = [str(p).strip() for p in include if str(p).strip()]
        exclude_dirs = []
        try:
            rel_pipeline = pipeline.resolve().relative_to(Path(data_dir).resolve()).as_posix()
            if rel_pipeline not in ("", "."):
                exclude_dirs.append(rel_pipeline)
        except ValueError:
            pass
        files = collect_files_from_dir(
            data_dir, patterns=patterns or None,
            default_source=default_source, exclude_dirs=exclude_dirs,
        )
        source_mode = "directory"
    else:
        raise ValueError("必须提供 data_dir 或 manifest_path 之一")

    versions = resolve_versions(
        config_path,
        rule_version=rule_version,
        index_version=index_version,
        eval_version=eval_version,
        embed_model=embed_model,
    )

    history_path = pipeline / BATCH_HISTORY_NAME
    links_path = pipeline / VERSION_LINKS_NAME
    events_path = pipeline / CHANGE_EVENTS_NAME
    history = load_jsonl_records(history_path)
    links = load_jsonl_records(links_path)
    events = load_jsonl_records(events_path)

    plan = build_update_plan(
        files, history, links, events,
        versions=versions,
        source_mode=source_mode,
        data_dir=str(data_dir) if data_dir else "",
        default_source=default_source,
        now=now,
    )
    plan["dry_run"] = bool(dry_run)
    plan["pipeline_dir"] = str(pipeline)
    plan["written"] = {"batch_history": False, "version_links": False, "change_events": False}

    if not dry_run:
        if plan["writes"]["batch_history"]:
            plan["written"]["batch_history"] = append_jsonl_records(
                history_path, [plan["batch_record"]]) > 0
        if plan["writes"]["version_links"]:
            plan["written"]["version_links"] = append_jsonl_records(
                links_path, [plan["version_link"]]) > 0
        if plan["writes"]["change_events"]:
            plan["written"]["change_events"] = append_jsonl_records(
                events_path, [plan["change_event"]]) > 0
    return plan


def _cli_summary(plan: dict) -> dict:
    return {
        "schema_version": plan["schema_version"],
        "dry_run": plan["dry_run"],
        "pipeline_dir": plan["pipeline_dir"],
        "batch_id": plan["batch_id"],
        "duplicate_batch": plan["duplicate_batch"],
        "change_type": plan["change_type"],
        "data_changed": plan["data_changed"],
        "sources_touched": plan["sources_touched"],
        "diff_summary": plan["diff_summary"],
        "diff": {
            "added": [d["path"] for d in plan["diff"]["added"]],
            "changed": [d["path"] for d in plan["diff"]["changed"]],
            "removed": [d["path"] for d in plan["diff"]["removed"]],
            "unchanged_count": len(plan["diff"]["unchanged"]),
        },
        "versions": plan["versions"],
        "version_changes": plan["version_changes"],
        "actions": plan["actions"],
        "writes_planned": plan["writes"],
        "written": plan["written"],
        "version_link": plan["version_link"],
        "change_event": plan["change_event"],
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="数据批次持续更新与版本联动（默认只输出变更计划，不写盘）",
    )
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--data-dir", help="待扫描的数据目录（只做文件级 sha256，不解压 ZIP）")
    src.add_argument("--manifest", help="文件清单 JSON（path/source/sha256/size）")
    ap.add_argument("--include", default="", help="目录模式下逗号分隔的 glob 过滤，如 *.zip,*.jsonl.gz")
    ap.add_argument("--source", default="unspecified", help="无法从路径推断来源时的默认来源")
    ap.add_argument("--pipeline-dir", default=str(DEFAULT_PIPELINE_DIR),
                    help="台账目录（batch_history/version_links/change_events）")
    ap.add_argument("--config", default="", help="版本配置 JSON（rule_version/index_version/eval_version/embed_model）")
    ap.add_argument("--rule-version", default=None)
    ap.add_argument("--index-version", default=None)
    ap.add_argument("--eval-version", default=None)
    ap.add_argument("--embed-model", default=None)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只输出变更计划（默认行为）")
    mode.add_argument("--apply", action="store_true", help="把批次/版本联动/变更事件追加写入台账")
    ap.add_argument("--json", action="store_true", help="输出完整计划 JSON（含文件清单）")
    args = ap.parse_args(argv)

    plan = run_update_pipeline(
        data_dir=args.data_dir,
        manifest_path=args.manifest,
        include=args.include or None,
        default_source=args.source,
        pipeline_dir=args.pipeline_dir,
        config_path=args.config or None,
        rule_version=args.rule_version,
        index_version=args.index_version,
        eval_version=args.eval_version,
        embed_model=args.embed_model,
        dry_run=not args.apply,
    )
    payload = plan if args.json else _cli_summary(plan)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
