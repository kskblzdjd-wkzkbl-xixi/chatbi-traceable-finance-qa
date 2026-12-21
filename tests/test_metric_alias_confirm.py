# -*- coding: utf-8 -*-
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import metric_alias

ROOT = Path(__file__).resolve().parents[1]
BASE_FILE = ROOT / "knowledge_assets" / "dim_metric_alias.json"
CONFIRM_SCRIPT = ROOT / "scripts" / "confirm_metric_alias.py"

CAND_TAG = "InvestmentOwnedAtFairValue"
CAND_DATASET = "sec_fsds"
DUP_TAG = "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"


def _run_cli(*args):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, str(CONFIRM_SCRIPT), *args],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", env=env,
    )


def _tmp_assets(tmp_path):
    alias_file = tmp_path / "dim_metric_alias.json"
    shutil.copyfile(BASE_FILE, alias_file)
    confirmed_file = tmp_path / "dim_metric_alias_confirmed.json"
    return alias_file, confirmed_file


def test_cli_lists_59_candidates_readonly_without_creating_confirmed_file(tmp_path):
    alias_file, confirmed_file = _tmp_assets(tmp_path)
    before = alias_file.read_bytes()

    r = _run_cli("--file", str(alias_file), "--confirmed-file", str(confirmed_file))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "59" in r.stdout
    assert "candidate" in r.stdout
    assert CAND_TAG in r.stdout
    assert not confirmed_file.exists()
    assert alias_file.read_bytes() == before

    r2 = _run_cli("--file", str(alias_file), "--confirmed-file", str(confirmed_file),
                  "--list", "candidate")
    assert r2.returncode == 0
    assert "59" in r2.stdout
    assert not confirmed_file.exists()

    st = metric_alias.stats(path=alias_file)
    assert st == {"total_candidates": 100, "mapped_seed": 41,
                  "candidate_manual_review": 59, "manual_confirmed": 0}


def test_write_flags_without_explicit_confirm_do_not_write(tmp_path):
    alias_file, confirmed_file = _tmp_assets(tmp_path)
    # 有 tag/alias/reviewer/note 但没有 --confirm：必须拒绝且不落盘
    r = _run_cli(
        "--file", str(alias_file), "--confirmed-file", str(confirmed_file),
        "--tag", CAND_TAG, "--dataset", CAND_DATASET,
        "--alias", "投资公允价值", "--reviewer", "tester", "--note", "人工核对",
    )
    assert r.returncode != 0
    assert "--confirm" in (r.stderr + r.stdout)
    assert not confirmed_file.exists()

    # 缺 --alias / --reviewer / --note 均不能确认
    for missing_args in (
        ["--tag", CAND_TAG, "--reviewer", "tester", "--note", "理由", "--confirm"],
        ["--tag", CAND_TAG, "--alias", "投资公允价值", "--note", "理由", "--confirm"],
        ["--tag", CAND_TAG, "--alias", "投资公允价值", "--reviewer", "tester", "--confirm"],
    ):
        r = _run_cli("--file", str(alias_file), "--confirmed-file", str(confirmed_file),
                     *missing_args)
        assert r.returncode != 0
        assert not confirmed_file.exists()


def test_confirm_and_revoke_write_isolated_override_without_polluting_base(tmp_path):
    alias_file, confirmed_file = _tmp_assets(tmp_path)
    base_before = alias_file.read_bytes()

    r = _run_cli(
        "--file", str(alias_file), "--confirmed-file", str(confirmed_file),
        "--tag", CAND_TAG, "--dataset", CAND_DATASET,
        "--alias", "投资公允价值", "--reviewer", "tester",
        "--note", "人工核对报表口径", "--confirm",
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert confirmed_file.exists()
    # 基础资产完全未被修改，也没有任何 human_reviewed=true
    assert alias_file.read_bytes() == base_before
    base_payload = json.loads(alias_file.read_text(encoding="utf-8"))
    assert all(x.get("human_reviewed") is not True for x in base_payload["items"])
    assert "human_reviewed\": true" not in alias_file.read_text(encoding="utf-8").lower()

    confirmed = json.loads(confirmed_file.read_text(encoding="utf-8"))
    assert len(confirmed["confirmed"]) == 1
    entry = confirmed["confirmed"][0]
    assert entry["tag"] == CAND_TAG and entry["dataset"] == CAND_DATASET
    assert entry["alias"] == "投资公允价值"
    assert entry["reviewer"] == "tester"
    assert entry["note"] == "人工核对报表口径"
    assert entry["confirmed_at"]
    assert entry.get("human_reviewed") is not True

    # 统计保持 41/59，不被确认覆盖污染；manual_confirmed 反映人工确认数
    st = metric_alias.stats(path=alias_file)
    assert st == {"total_candidates": 100, "mapped_seed": 41,
                  "candidate_manual_review": 59, "manual_confirmed": 1}
    assert len(metric_alias.list_items("mapped", path=alias_file)) == 41
    assert len(metric_alias.list_items("candidate", path=alias_file)) == 59
    confirmed_items = metric_alias.list_items("confirmed", path=alias_file)
    assert len(confirmed_items) == 1
    assert confirmed_items[0]["tag"] == CAND_TAG
    assert confirmed_items[0]["mapped_alias_cn"] == "投资公允价值"
    assert confirmed_items[0]["human_reviewed"] is True
    assert metric_alias.resolve_alias(CAND_TAG, path=alias_file) == "投资公允价值"
    assert metric_alias.lookup(CAND_TAG, path=alias_file)["mapped_alias_cn"] == "投资公允价值"
    # 其他未确认候选仍不得进入正式口径
    assert metric_alias.resolve_alias("InvestmentOwnedAtCost", path=alias_file) == ""

    listed = _run_cli("--file", str(alias_file), "--confirmed-file", str(confirmed_file),
                      "--list", "confirmed")
    assert listed.returncode == 0
    assert CAND_TAG in listed.stdout and "tester" in listed.stdout

    # 撤销确认：恢复未确认，写入 revoked 审计留痕
    rev = _run_cli(
        "--file", str(alias_file), "--confirmed-file", str(confirmed_file),
        "--tag", CAND_TAG, "--dataset", CAND_DATASET,
        "--reviewer", "tester", "--note", "撤销：口径调整", "--revoke",
    )
    assert rev.returncode == 0, rev.stdout + rev.stderr
    after = json.loads(confirmed_file.read_text(encoding="utf-8"))
    assert after["confirmed"] == []
    assert len(after["revoked"]) == 1
    assert after["revoked"][0]["tag"] == CAND_TAG
    assert after["revoked"][0]["reviewer"] == "tester"
    assert after["revoked"][0]["note"] == "撤销：口径调整"
    assert after["revoked"][0]["revoked_at"]
    assert alias_file.read_bytes() == base_before

    st2 = metric_alias.stats(path=alias_file)
    assert st2 == {"total_candidates": 100, "mapped_seed": 41,
                   "candidate_manual_review": 59, "manual_confirmed": 0}
    assert metric_alias.resolve_alias(CAND_TAG, path=alias_file) == ""
    assert metric_alias.list_items("confirmed", path=alias_file) == []
    assert len(metric_alias.list_items("candidate", path=alias_file)) == 59


def test_confirm_validates_candidate_and_dataset_disambiguation(tmp_path):
    alias_file, confirmed_file = _tmp_assets(tmp_path)

    # 未知 tag
    r = _run_cli(
        "--file", str(alias_file), "--confirmed-file", str(confirmed_file),
        "--tag", "NoSuchTag", "--alias", "不存在", "--reviewer", "tester",
        "--note", "测试", "--confirm",
    )
    assert r.returncode != 0
    assert not confirmed_file.exists()

    # mapped_seed 不是 candidate，不能走人工确认候选流程
    r = _run_cli(
        "--file", str(alias_file), "--confirmed-file", str(confirmed_file),
        "--tag", "NetIncomeLoss", "--dataset", "sec_fsds", "--alias", "净利润",
        "--reviewer", "tester", "--note", "测试", "--confirm",
    )
    assert r.returncode != 0
    assert not confirmed_file.exists()

    # 同名 tag 跨数据集时，未指定 --dataset 必须拒绝
    r = _run_cli(
        "--file", str(alias_file), "--confirmed-file", str(confirmed_file),
        "--tag", DUP_TAG, "--alias", "所有者权益合计", "--reviewer", "tester",
        "--note", "测试", "--confirm",
    )
    assert r.returncode != 0
    assert "--dataset" in (r.stdout + r.stderr)
    assert not confirmed_file.exists()

    r = _run_cli(
        "--file", str(alias_file), "--confirmed-file", str(confirmed_file),
        "--tag", DUP_TAG, "--dataset", "sec_fsds", "--alias", "所有者权益合计",
        "--reviewer", "tester", "--note", "测试", "--confirm",
    )
    assert r.returncode == 0, r.stdout + r.stderr
    data = json.loads(confirmed_file.read_text(encoding="utf-8"))
    assert data["confirmed"][0]["dataset"] == "sec_fsds"
    assert len(data["confirmed"]) == 1


def test_revoke_nonexistent_confirmation_fails(tmp_path):
    alias_file, confirmed_file = _tmp_assets(tmp_path)
    r = _run_cli(
        "--file", str(alias_file), "--confirmed-file", str(confirmed_file),
        "--tag", CAND_TAG, "--reviewer", "tester", "--note", "撤销",
        "--revoke",
    )
    assert r.returncode != 0
    assert not confirmed_file.exists()


def test_repo_base_assets_still_41_59_and_no_auto_confirmed_file():
    st = metric_alias.stats()
    assert st["total_candidates"] == 100
    assert st["mapped_seed"] == 41
    assert st["candidate_manual_review"] == 59
    assert st["manual_confirmed"] == 0
    payload = json.loads(BASE_FILE.read_text(encoding="utf-8"))
    assert all(x.get("human_reviewed") is not True for x in payload["items"])
