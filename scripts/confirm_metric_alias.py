#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dim_metric_alias 人工确认 CLI（只写独立覆盖文件，不改基础资产）。

用法：
  1) 列出待确认 candidate（默认只读，59 条）：
       python scripts/confirm_metric_alias.py
       python scripts/confirm_metric_alias.py --list candidate
  2) 人工确认某条 candidate（必须显式提供 --confirm 与人工作者/备注/中文别名）：
       python scripts/confirm_metric_alias.py --tag NetIncomeLoss --dataset sec_fsds \
           --alias 净利润 --reviewer alice --note 核对报表口径 --confirm
  3) 撤销人工确认：
       python scripts/confirm_metric_alias.py --tag NetIncomeLoss --dataset sec_fsds \
           --reviewer alice --note 发现口径错误 --revoke

写入位置：默认 knowledge_assets/dim_metric_alias_confirmed.json（与基础资产分离）。
本脚本不会自动把任何别名标为已确认，也不会修改 knowledge_assets/dim_metric_alias.json。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ALIAS_FILE = ROOT / "knowledge_assets" / "dim_metric_alias.json"


def _configure_stdout() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def resolve_confirmed_path(alias_file: Path, confirmed_file: str | None) -> Path:
    if confirmed_file:
        return Path(confirmed_file)
    return alias_file.with_name(alias_file.stem + "_confirmed.json")


def load_alias_payload(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"别名基础资产不存在: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def load_confirmed_payload(path: Path) -> dict:
    if not path.exists():
        return {"schema_version": "dim_metric_alias_confirmed_v1", "confirmed": [], "revoked": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        data = {"confirmed": data, "revoked": []}
    if not isinstance(data, dict):
        data = {"confirmed": [], "revoked": []}
    data.setdefault("schema_version", "dim_metric_alias_confirmed_v1")
    data.setdefault("confirmed", [])
    data.setdefault("revoked", [])
    return data


def save_confirmed_payload(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload["updated_at"] = _now()
    payload["note"] = (
        "人工确认覆盖文件：仅由 scripts/confirm_metric_alias.py 在人工显式 --confirm/--revoke 时写入；"
        "不修改基础资产 dim_metric_alias.json，不影响 41 个 mapped_seed / 59 个 candidate 的统计"
    )
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _list_items(alias_payload: dict, confirmed_payload: dict, status: str) -> None:
    items = alias_payload.get("items", [])
    st = (status or "candidate").lower()
    if st == "confirmed":
        confirmed = confirmed_payload.get("confirmed", [])
        print(f"人工确认 {len(confirmed)} 条（来自覆盖文件，不改变基础 41/59 统计）")
        for i, x in enumerate(confirmed, 1):
            print(
                f"{i:>3}. [{x.get('dataset', '')}] {x.get('tag', '')} -> "
                f"{x.get('alias') or x.get('mapped_alias_cn', '')}  "
                f"(reviewer={x.get('reviewer', '')}, confirmed_at={x.get('confirmed_at', '')})"
            )
        return
    if st == "mapped":
        rows = [x for x in items if x.get("mapping_status") == "mapped_seed"]
    elif st == "candidate":
        rows = [x for x in items if x.get("mapping_status") == "candidate_manual_review"]
    else:
        rows = items
    label = {"mapped": "mapped_seed", "candidate": "candidate_manual_review", "all": "全部"}[st]
    print(f"{label} 共 {len(rows)} 条（candidate 未经人工确认不得并入正式口径）")
    for i, x in enumerate(rows, 1):
        alias = x.get("mapped_alias_cn") or "(待人工填写)"
        rows_count = x.get("rows", "")
        print(
            f"{i:>3}. [{x.get('dataset', '')}] {x.get('tag', '')} -> {alias}  "
            f"rows={rows_count} status={x.get('mapping_status', '')} "
            f"human_reviewed={x.get('human_reviewed', False)}"
        )


def _require(value: str | None, flag: str) -> str:
    text = (value or "").strip()
    if not text:
        raise ValueError(f"缺少必填参数 {flag}（不能为空）")
    return text


def _match_candidates(alias_payload: dict, tag: str, dataset: str | None) -> list[dict]:
    rows = [
        x for x in alias_payload.get("items", [])
        if x.get("mapping_status") == "candidate_manual_review" and x.get("tag") == tag
    ]
    if dataset:
        rows = [x for x in rows if x.get("dataset") == dataset]
    return rows


def confirm_alias(alias_path: Path, confirmed_path: Path, tag: str, alias: str,
                  reviewer: str, note: str, dataset: str | None = None) -> int:
    alias_payload = load_alias_payload(alias_path)
    matches = _match_candidates(alias_payload, tag, dataset)
    if not matches:
        print(f"[error] 未找到可确认的 candidate tag={tag!r} dataset={dataset!r}（只能确认 candidate_manual_review）")
        return 2
    if len(matches) > 1:
        ds = ", ".join(sorted(str(x.get("dataset", "")) for x in matches))
        print(f"[error] tag={tag!r} 在多个数据集中存在，请用 --dataset 指定其一: {ds}")
        return 2
    target = matches[0]
    confirmed_payload = load_confirmed_payload(confirmed_path)
    entries = confirmed_payload.get("confirmed", [])
    entries = [
        e for e in entries
        if not (isinstance(e, dict) and e.get("tag") == target.get("tag")
                and e.get("dataset", "") == target.get("dataset", ""))
    ]
    entry = {
        "dataset": target.get("dataset", ""),
        "tag": target.get("tag", ""),
        "alias": alias,
        "mapped_alias_cn": alias,
        "reviewer": reviewer,
        "note": note,
        "confirmed_at": _now(),
        "previous_mapping_status": target.get("mapping_status", ""),
    }
    entries.append(entry)
    confirmed_payload["confirmed"] = entries
    save_confirmed_payload(confirmed_path, confirmed_payload)
    print(
        f"[ok] 已人工确认 [{entry['dataset']}] {entry['tag']} -> {alias} "
        f"(reviewer={reviewer}) -> {confirmed_path}"
    )
    print("[note] 基础资产 dim_metric_alias.json 未被修改；41/59 基础统计保持不变")
    return 0


def revoke_alias(alias_path: Path, confirmed_path: Path, tag: str,
                 reviewer: str, note: str, dataset: str | None = None) -> int:
    # 仍然校验基础资产存在，避免在错误路径上写文件
    load_alias_payload(alias_path)
    confirmed_payload = load_confirmed_payload(confirmed_path)
    entries = confirmed_payload.get("confirmed", [])
    matched_indices = [
        i for i, e in enumerate(entries)
        if isinstance(e, dict) and e.get("tag") == tag and (not dataset or e.get("dataset") == dataset)
    ]
    if not matched_indices:
        print(f"[error] 未找到已确认记录 tag={tag!r} dataset={dataset!r}，无可撤销项")
        return 2
    if len(matched_indices) > 1 and not dataset:
        ds = ", ".join(sorted(str(entries[i].get("dataset", "")) for i in matched_indices))
        print(f"[error] tag={tag!r} 存在多条已确认记录，请用 --dataset 指定: {ds}")
        return 2
    idx = matched_indices[0]
    removed = entries.pop(idx)
    revoked = confirmed_payload.get("revoked", [])
    revoked.append({
        "dataset": removed.get("dataset", ""),
        "tag": removed.get("tag", ""),
        "alias": removed.get("alias") or removed.get("mapped_alias_cn", ""),
        "reviewer": reviewer,
        "note": note,
        "revoked_at": _now(),
        "original_reviewer": removed.get("reviewer", ""),
        "original_confirmed_at": removed.get("confirmed_at", ""),
    })
    confirmed_payload["confirmed"] = entries
    confirmed_payload["revoked"] = revoked
    save_confirmed_payload(confirmed_path, confirmed_payload)
    print(
        f"[ok] 已撤销人工确认 [{removed.get('dataset', '')}] {removed.get('tag', '')} "
        f"(reviewer={reviewer}) -> {confirmed_path}"
    )
    print("[note] 该候选恢复为未确认状态，基础资产未被修改")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="dim_metric_alias 人工确认 CLI（默认只读列出候选；确认/撤销必须显式 --confirm/--revoke）"
    )
    parser.add_argument("--file", default=str(DEFAULT_ALIAS_FILE), help="别名基础资产 JSON 路径")
    parser.add_argument("--confirmed-file", default=None, help="人工确认覆盖文件路径（默认与基础资产同目录）")
    parser.add_argument("--list", nargs="?", const="candidate",
                        choices=["all", "mapped", "candidate", "confirmed"],
                        default=None, help="只读列出某状态（默认 candidate）")
    parser.add_argument("--tag", help="要确认/撤销的科目 tag")
    parser.add_argument("--dataset", help="可选：限定数据集（同名 tag 跨数据集时必填）")
    parser.add_argument("--alias", help="人工确认后的中文别名（仅 --confirm）")
    parser.add_argument("--reviewer", help="人工确认/撤销的操作者")
    parser.add_argument("--note", help="人工确认/撤销的备注/依据")
    parser.add_argument("--confirm", action="store_true", help="显式确认开关（必须由人工显式传入）")
    parser.add_argument("--revoke", action="store_true", help="显式撤销确认开关")
    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    alias_path = Path(args.file)
    confirmed_path = resolve_confirmed_path(alias_path, args.confirmed_file)

    if args.confirm and args.revoke:
        parser.error("--confirm 与 --revoke 不能同时使用")
    if args.revoke and args.alias:
        parser.error("--revoke 不接受 --alias")

    write_flags_used = bool(args.tag or args.dataset or args.alias or args.reviewer or args.note)
    if not args.confirm and not args.revoke:
        if write_flags_used:
            parser.error("确认/撤销必须显式传入 --confirm 或 --revoke；脚本不会默认批量确认")
        try:
            alias_payload = load_alias_payload(alias_path)
            confirmed_payload = load_confirmed_payload(confirmed_path)
        except FileNotFoundError as exc:
            print(f"[error] {exc}")
            return 2
        _list_items(alias_payload, confirmed_payload, args.list or "candidate")
        return 0

    try:
        if args.confirm:
            tag = _require(args.tag, "--tag")
            alias = _require(args.alias, "--alias")
            reviewer = _require(args.reviewer, "--reviewer")
            note = _require(args.note, "--note")
            return confirm_alias(alias_path, confirmed_path, tag, alias, reviewer, note, args.dataset)
        tag = _require(args.tag, "--tag")
        reviewer = _require(args.reviewer, "--reviewer")
        note = _require(args.note, "--note")
        return revoke_alias(alias_path, confirmed_path, tag, reviewer, note, args.dataset)
    except FileNotFoundError as exc:
        print(f"[error] {exc}")
        return 2
    except ValueError as exc:
        print(f"[error] {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
