#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""采集公开、可复核的企业财务数据（SEC EDGAR）。

用途：为 CHATBI 数据层升级提供真实公开企业财务语料/结构化数据，用于
Spark 规模验证、数据画像和字段规律归纳。只下载 SEC 官方公开数据，
不抓取企业内部数据、不绕过登录或付费墙；下载目录在仓库外。

数据源与许可/校验/清洗说明见 docs/data_sources_public.md：
- 本脚本负责 SEC Financial Statement Data Sets、companyfacts、submissions；
- USAspending Contracts/Assistance Delta 等补充公开数据登记在同一数据目录的
  manifest.jsonl / manifest.json（含 URL、许可、字节数、sha256）；
- 清洗与规则预标注见 scripts/clean_label_finance_data.py，标签是 rule_preselected，不是人工金标。

示例：
  python scripts/collect_public_finance_data.py --dry-run --target-gb 1
  python scripts/collect_public_finance_data.py --target-gb 1 --sources sec_financial_statements
  python scripts/collect_public_finance_data.py --target-gb 10 --sources all

SEC 要求 User-Agent 带联系方式；可设置环境变量 SEC_USER_AGENT。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

GB = 1024 ** 3
DEFAULT_OUT = Path(os.environ.get("CHATBI_PUBLIC_DATA", r"C:\Users\26647\Desktop\chatbi_public_data"))
USER_AGENT = os.environ.get(
    "SEC_USER_AGENT",
    "chatbi-research/1.0 (educational project; contact: local-user@example.com)",
)
SEC_HEADERS = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
SEC_FSDS_BASE = "https://www.sec.gov/files/dera/data/financial-statement-data-sets"
SEC_BULK = {
    "sec_companyfacts": "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip",
    "sec_submissions": "https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip",
}
SEC_LICENSE = "SEC public data / public filings; verify SEC website terms before redistribution"


def build_sec_fsds(start_year: int = 2009, end_year: int | None = None) -> list[dict]:
    """SEC Financial Statement Data Sets：按季度发布的 XBRL 财报结构化数据。"""
    if end_year is None:
        end_year = datetime.now(timezone.utc).year
    items = []
    # 新数据优先，方便小目标试点先落最新数据。
    for year in range(end_year, start_year - 1, -1):
        for q in (4, 3, 2, 1):
            items.append(
                {
                    "dataset": "sec_financial_statements",
                    "name": f"sec_fsds_{year}q{q}",
                    "url": f"{SEC_FSDS_BASE}/{year}q{q}.zip",
                    "license": SEC_LICENSE,
                    "description": f"SEC Financial Statement Data Sets {year}Q{q} (XBRL company facts/statements)",
                    "rel_path": f"raw/sec/financial_statement_data_sets/{year}q{q}.zip",
                    "kind": "zip",
                }
            )
    return items


def build_bulk_sources() -> list[dict]:
    return [
        {
            "dataset": "sec_companyfacts",
            "name": "sec_companyfacts",
            "url": SEC_BULK["sec_companyfacts"],
            "license": SEC_LICENSE,
            "description": "SEC XBRL companyfacts bulk archive",
            "rel_path": "raw/sec/companyfacts.zip",
            "kind": "zip",
        },
        {
            "dataset": "sec_submissions",
            "name": "sec_submissions",
            "url": SEC_BULK["sec_submissions"],
            "license": SEC_LICENSE,
            "description": "SEC EDGAR submissions bulk archive",
            "rel_path": "raw/sec/submissions.zip",
            "kind": "zip",
        },
    ]


def all_sources(selected: str) -> list[dict]:
    sources = {
        "sec_financial_statements": build_sec_fsds(),
        "sec_companyfacts": build_bulk_sources()[:1],
        "sec_submissions": build_bulk_sources()[1:],
    }
    if selected == "all":
        # 大包优先：先快速补齐规模，再下载季度包，避免 10GB 目标被慢速季度包拖住。
        return sources["sec_companyfacts"] + sources["sec_submissions"] + sources["sec_financial_statements"]
    out = []
    for name in selected.split(","):
        name = name.strip()
        if name not in sources:
            raise SystemExit(f"未知数据源: {name}; 可选: all,{','.join(sources)}")
        out.extend(sources[name])
    return out


def http_head(url: str, timeout: int = 30) -> tuple[int, int | None]:
    req = urllib.request.Request(url, method="HEAD", headers=SEC_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            length = resp.headers.get("Content-Length")
            return resp.status, int(length) if length and length.isdigit() else None
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception:
        return 0, None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def append_manifest(manifest_path: Path, entry: dict) -> None:
    with manifest_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def load_manifest(manifest_path: Path) -> dict[str, dict]:
    done: dict[str, dict] = {}
    if not manifest_path.exists():
        return done
    for line in manifest_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if e.get("status") == "completed" and e.get("url"):
            done[e["url"]] = e
    return done


def download_file(url: str, dest: Path, expected: int | None, retries: int = 3) -> int:
    """使用 curl.exe 流式断点续传；避免 urllib 大文件读挂死后一直不返回。"""
    import subprocess

    dest.parent.mkdir(parents=True, exist_ok=True)
    part = Path(str(dest) + ".part")
    if dest.exists() and (expected is None or dest.stat().st_size == expected):
        return dest.stat().st_size

    for attempt in range(1, retries + 1):
        try:
            cmd = [
                "curl.exe", "-L", "--fail", "--retry", "3", "--retry-delay", "2",
                "--connect-timeout", "30", "--max-time", "1800",
                "-A", SEC_HEADERS.get("User-Agent", "CHATBI-public-data-collector"),
                "-C", "-", "-o", str(part), url,
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1900)
            if proc.returncode != 0:
                # 416 通常是旧 .part 与服务器不一致，删掉后从头重试
                if part.exists():
                    part.unlink(missing_ok=True)
                raise RuntimeError((proc.stderr or proc.stdout or "curl failed")[-500:])
            size = part.stat().st_size
            if expected is not None and size != expected:
                part.unlink(missing_ok=True)
                raise RuntimeError(f"大小不符: got {size}, expected {expected}")
            part.replace(dest)
            print(f"    完成 {dest.name}: {size / 1024 / 1024:.1f} MiB", flush=True)
            return size
        except Exception as e:
            print(f"    第 {attempt} 次下载失败: {e}", flush=True)
            if attempt == retries:
                raise
            time.sleep(2 * attempt)
    raise RuntimeError("unreachable")


def write_readme(out_dir: Path, summary: dict) -> None:
    lines = [
        "# CHATBI 公开企业财务数据",
        "",
        "本目录由 `scripts/collect_public_finance_data.py` 自动采集，只包含 SEC 官方公开数据。",
        "不是任何企业内部数据，也不能冒充中国企业内部合同/付款台账。",
        "",
        f"- 目标大小：{summary['target_bytes'] / GB:.2f} GiB",
        f"- 已采集大小：{summary['total_bytes'] / GB:.2f} GiB",
        f"- 完成文件数：{summary['files']}",
        f"- 生成时间：{summary['generated_at']}",
        "",
        "## 数据源",
        "",
        "- SEC Financial Statement Data Sets（季度 ZIP，XBRL 财报数据）",
        "- SEC companyfacts / submissions 全量归档（大文件）",
        "",
        "## 目录",
        "",
        "- `raw/sec/`：原始 ZIP 文件",
        "- `manifest.jsonl`：每个文件的 URL、许可证、大小、sha256、采集时间",
        "- `manifest.json`：汇总",
        "",
        "## 使用注意",
        "",
        "- 采集和再分发前核对 SEC 官网条款；保留来源、许可证和 sha256。",
        "- 不要把原始数据提交到 Git；不要把 SEC 数据误称为客户真实业务数据。",
        "- 下一步可用数据画像脚本扫描 ZIP，生成字段分布/质量摘要后再对接 CHATBI schema。",
    ]
    (out_dir / "README.md").write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="采集公开企业财务数据（SEC EDGAR）")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="输出目录（仓库外）")
    parser.add_argument("--target-gb", type=float, default=1.0, help="目标大小（GiB），默认 1")
    parser.add_argument("--sources", default="all", help="all 或 sec_financial_statements,sec_companyfacts,sec_submissions")
    parser.add_argument("--dry-run", action="store_true", help="只探测可用来源和大小，不下载")
    parser.add_argument("--max-files", type=int, default=0, help="最多下载文件数，0 表示不限制")
    parser.add_argument("--skip-integrity", action="store_true", help="跳过 zip 完整性检查")
    args = parser.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "manifest.jsonl"
    done = load_manifest(manifest_path)
    target_bytes = int(args.target_gb * GB)
    total_bytes = sum(int(e.get("bytes", 0)) for e in done.values())
    print(f"输出目录: {out_dir}")
    print(f"已有完成文件: {len(done)}，已有字节: {total_bytes / GB:.2f} GiB；目标: {args.target_gb:.2f} GiB")

    sources = all_sources(args.sources)
    print(f"待检查来源条目: {len(sources)}")
    downloaded_count = 0
    for idx, item in enumerate(sources, 1):
        if total_bytes >= target_bytes:
            break
        if args.max_files and downloaded_count >= args.max_files:
            break
        url = item["url"]
        rel = item["rel_path"]
        dest = out_dir / rel
        if url in done:
            continue

        status, size = http_head(url)
        if status != 200:
            # 未发布的季度（如明年季度）直接跳过，不当作错误
            if status == 404:
                continue
            print(f"[{idx}/{len(sources)}] HEAD 失败 {status}: {url}", flush=True)
            time.sleep(1)
            continue
        print(f"[{idx}/{len(sources)}] {item['name']} {((size or 0) / 1024 / 1024):.1f} MiB", flush=True)
        if args.dry_run:
            total_bytes += size or 0
            continue

        try:
            got = download_file(url, dest, size)
        except Exception as e:
            print(f"  跳过（下载失败）: {e}", flush=True)
            continue

        if not args.skip_integrity and item.get("kind") == "zip":
            if not zipfile.is_zipfile(dest):
                print(f"  ZIP 校验失败，移出: {dest}", flush=True)
                dest.replace(dest.with_suffix(".bad"))
                continue

        entry = {
            **item,
            "status": "completed",
            "bytes": got,
            "sha256": sha256_file(dest),
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
        }
        append_manifest(manifest_path, entry)
        done[url] = entry
        total_bytes += got
        downloaded_count += 1
        print(f"  完成 {got / 1024 / 1024:.1f} MiB，累计 {total_bytes / GB:.2f} GiB", flush=True)
        time.sleep(0.2)

    summary = {
        "target_bytes": target_bytes,
        "total_bytes": total_bytes,
        "files": len(done),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "sources": sorted({e.get("dataset", "") for e in done.values()}),
    }
    (out_dir / "manifest.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if not args.dry_run:
        write_readme(out_dir, summary)
    print(f"完成：{len(done)} 个文件，{total_bytes / GB:.2f} GiB")
    print(f"manifest: {manifest_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
