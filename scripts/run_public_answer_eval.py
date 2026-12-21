#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""独立答题模型评测（97 计划 12A）：固定评测集 → 另一个模型独立作答 → 确定性判分 → 独立模型盲评。

严格边界（不能自问自答 / 不能自评当成绩）：
  1) 固定题面与真值：`knowledge_assets/public_eval/public_finance_eval_v1.jsonl`（51 题，sha256 固定）；
  2) 答题模型（solver，默认 ollama/qwen3:4b）只能看到 question + source_records（原始公开抽样记录），
     **绝不发送 truth / python_truth / rubric / evidence / source_evidence / traps 等字段**（白名单构造 + 哈希记录）；
  3) 判分完全由确定性规则完成（Decimal 精确、空值/布尔/文本/整数分类型比较），不调 LLM 当数字真值；
  4) 盲评由另一个模型（reviewer，默认 ollama/qwen3:8b）独立完成，使用 independent_finance_review 的
     白名单盲评输入（question / candidate_answer / db_result / evidence / source_evidence / rubric）+ canary；
  5) 答题模型与盲评模型必须不同；输出可恢复 JSONL（同 id 跳过），按来源 / 题型 / 陷阱统计正确率；
  6) dry-run / fake 只用于链路演练，不是模型成绩；真实成绩必须来自 --mode live。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / 'scripts'
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_public_eval_set as bpe  # noqa: E402
import independent_finance_review as ifr  # noqa: E402
import run_public_eval as rpe  # noqa: E402

DEFAULT_EVAL = ROOT / 'knowledge_assets' / 'public_eval' / bpe.EVAL_FILENAME
DEFAULT_META = ROOT / 'knowledge_assets' / 'public_eval' / bpe.META_FILENAME
DEFAULT_OUT_JSONL = ROOT / 'eval_reports' / 'public' / 'independent_answer_eval_v1.jsonl'
DEFAULT_OUT_MD = ROOT / 'eval_reports' / 'public' / 'independent_answer_eval_v1.md'

SOLVER_PROMPT_VERSION = 'pae-solver-2026-12-v1'
SOLVER_SYSTEM_PROMPT = """你是独立的公开财务数据问答模型，没有该项目任何内部上下文。

你只依据本次给出的 question 与 source_records（公开抽样记录）作答，并只输出一个 JSON 对象。

规则：
1. 只使用给定 source_records 中的字段值，不得猜测、补全或编造任何未提供的信息或数字；
2. 数字答案必须按十进制精确给出（不要用浮点近似），不要改动正负号，不要加千分位；
3. 记录字段为空字符串视为缺失，答案必须是 null（不要臆测为 0、N/A 或其他值）；
4. 比较题回答 true 或 false；计数题回答整数；文本字段按原样回答（去除首尾空白）；
5. 只输出 JSON，不要 Markdown、不要解释文字，字段固定为：
   {"answer": <答案>, "basis": "简要依据"}
   answer 可为数字字符串、true/false 或 null。
"""

SOLVER_PROMPT_HASH = hashlib.sha256(SOLVER_SYSTEM_PROMPT.encode('utf-8')).hexdigest()
RESULT_LABEL = 'independent_answer_eval_not_human_gold'
SOLVER_ALLOWED_KEYS = ('question', 'source_records')

NULL_ALIASES = {'null', 'none', '缺失', '空', '空字符串', '空值', 'nil', '""', "''"}


class ConfigError(ValueError):
    pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


# ---------------------------------------------------------------------------
# 白名单输入（答题模型 / 判分）
# ---------------------------------------------------------------------------
def build_solver_payload(item: dict) -> dict:
    """答题模型输入白名单：只有 question + source_records。"""
    return {
        'question': str(item.get('question', '')),
        'source_records': item.get('source_records') or [],
    }


def solver_input_hash(item: dict) -> str:
    blob = json.dumps(build_solver_payload(item), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode('utf-8')).hexdigest()


def build_solver_prompt(item: dict) -> str:
    payload = build_solver_payload(item)
    return ('请根据以下题目与公开抽样记录作答，只输出 JSON：\n'
            + json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def truth_text(truth) -> str:
    if truth is None:
        return 'null'
    if isinstance(truth, bool):
        return 'true' if truth else 'false'
    return str(truth)


# ---------------------------------------------------------------------------
# 确定性判分（不调用 LLM）
# ---------------------------------------------------------------------------
def _expected_kind(item: dict) -> str:
    op = (item.get('python_truth') or {}).get('op')
    truth = item.get('truth')
    if op in ('field_decimal', 'sum_decimal_filtered'):
        return 'decimal'
    if op == 'count_rows_filtered':
        return 'int'
    if op == 'compare_two_values':
        return 'bool'
    if op == 'field_or_null':
        return 'null' if truth is None else 'text'
    if op == 'field_text':
        return 'text'
    if truth is None:
        return 'null'
    if isinstance(truth, bool):
        return 'bool'
    if isinstance(truth, int):
        return 'int'
    return 'text'


def _clean_text(value) -> str:
    s = '' if value is None else str(value)
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in '"\'`':
        s = s[1:-1].strip()
    return s


def _to_decimal(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        try:
            return Decimal(str(value))
        except (InvalidOperation, ValueError):
            return None
    s = _clean_text(value)
    s = s.replace(',', '').replace('_', '').replace(' ', '')
    for tok in ('USD', 'usd', '$', '¥', '￥', '€', '£', '元'):
        s = s.replace(tok, '')
    try:
        return Decimal(s)
    except (InvalidOperation, ValueError):
        return None


def _as_bool(value):
    if isinstance(value, bool):
        return value
    s = _clean_text(value).lower()
    if s == 'true':
        return True
    if s == 'false':
        return False
    return None


def _coerce_answer_value(v):
    # 避免 JSON 浮点精度问题：浮点退回字符串，由判分用 Decimal 精确比较
    if isinstance(v, float):
        return str(v)
    return v


def parse_solver_output(raw: str | None):
    """解析 solver 输出：优先 JSON 的 answer 字段；失败则把整段文本当原始答案。"""
    if raw is None:
        return None, False, 'empty_output'
    text = str(raw).strip()
    if not text:
        return None, False, 'empty_output'
    obj = ifr._extract_json_object(text)
    if isinstance(obj, dict) and 'answer' in obj:
        return _coerce_answer_value(obj.get('answer')), True, None
    # 纯 JSON 标量：布尔/空值按语义，其它保留原始文本（保持十进制精度）
    try:
        val = json.loads(text)
        if isinstance(val, bool) or val is None:
            return val, True, None
        if not isinstance(val, (dict, list)):
            return _clean_text(text), True, None
        if isinstance(val, dict) and len(val) == 1:
            return _coerce_answer_value(next(iter(val.values()))), True, None
    except (ValueError, TypeError):
        pass
    # 兜底：整段文本
    return _clean_text(text), True, None


def score_candidate(item: dict, candidate) -> dict:
    """确定性判分：返回 correct / reason / expected_canonical / candidate_canonical。"""
    kind = _expected_kind(item)
    expected = item.get('truth')
    out = {'correct': False, 'reason': '', 'expected_kind': kind,
           'expected_canonical': None, 'candidate_canonical': None}

    if kind == 'decimal':
        exp_c = bpe.canonical_decimal(expected)
        out['expected_canonical'] = exp_c
        d = _to_decimal(candidate)
        if d is None:
            out['reason'] = 'candidate_unparseable_decimal'
            return out
        cand_c = bpe.canonical_decimal(d)
        out['candidate_canonical'] = cand_c
        out['correct'] = cand_c == exp_c
        out['reason'] = 'exact_decimal_match' if out['correct'] else 'decimal_mismatch'
        return out

    if kind == 'int':
        exp_i = int(expected)
        out['expected_canonical'] = str(exp_i)
        d = _to_decimal(candidate)
        if d is None or d != d.to_integral_value():
            out['reason'] = 'candidate_unparseable_int'
            return out
        cand_i = int(d)
        out['candidate_canonical'] = str(cand_i)
        out['correct'] = cand_i == exp_i
        out['reason'] = 'exact_int_match' if out['correct'] else 'int_mismatch'
        return out

    if kind == 'bool':
        exp_b = bool(expected)
        out['expected_canonical'] = 'true' if exp_b else 'false'
        cand_b = _as_bool(candidate)
        if cand_b is None:
            out['reason'] = 'candidate_unparseable_bool'
            return out
        out['candidate_canonical'] = 'true' if cand_b else 'false'
        out['correct'] = cand_b == exp_b
        out['reason'] = 'exact_bool_match' if out['correct'] else 'bool_mismatch'
        return out

    if kind == 'null':
        out['expected_canonical'] = 'NULL'
        is_null = candidate is None
        if not is_null and isinstance(candidate, str):
            s = _clean_text(candidate)
            is_null = s == '' or s.lower() in NULL_ALIASES
        out['candidate_canonical'] = 'NULL' if is_null else _clean_text(candidate)
        out['correct'] = is_null
        out['reason'] = 'null_match' if is_null else 'expected_null_got_value'
        return out

    # text：去除首尾空白/引号后逐字符一致
    exp_t = '' if expected is None else str(expected).strip()
    cand_t = _clean_text(candidate)
    out['expected_canonical'] = exp_t
    out['candidate_canonical'] = cand_t
    out['correct'] = cand_t == exp_t
    out['reason'] = 'exact_text_match' if out['correct'] else 'text_mismatch'
    return out


# ---------------------------------------------------------------------------
# 运行引擎
# ---------------------------------------------------------------------------
def _load_existing(path: Path) -> dict:
    existing = {}
    if not path.exists():
        return existing
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get('id'):
            existing[(rec.get('kind', 'answer'), rec['id'])] = rec
    return existing


def _append_record(path: Path, rec: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')


def validate_models(solver_provider, solver_model, reviewer_provider, reviewer_model,
                    allow_same_model=False) -> dict:
    solver_model = str(solver_model or '').strip()
    reviewer_model = str(reviewer_model or '').strip()
    if not solver_model or not reviewer_model:
        raise ConfigError('必须指定 solver 与 reviewer 模型')
    separated = solver_model.lower() != reviewer_model.lower()
    if not separated and not allow_same_model:
        raise ConfigError(
            f'答题模型与盲评模型不能相同（solver={solver_model}, reviewer={reviewer_model}）；'
            '这是"自问自答/自评"风险，请更换独立模型')
    return {
        'solver_provider': solver_provider,
        'solver_model': solver_model,
        'reviewer_provider': reviewer_provider,
        'reviewer_model': reviewer_model,
        'model_separated': separated,
        'same_model_override': bool(allow_same_model and not separated),
    }


def _review_one(review_item: dict, reviewer, review_meta: dict, mode: str, reviewed_at: str) -> dict:
    """复用 independent_finance_review 的盲评输入 + canary + 解析；返回精简 review 字段。"""
    if mode == 'dry-run':
        return {'verdict': 'uncertain', 'score': None, 'issues': ['dry_run_no_reviewer_call'],
                'reason': 'dry-run：未调用评审模型', 'needs_human': True}
    rec = ifr._run_one(review_item, 'item', dict(review_meta, reviewed_at=reviewed_at),
                       reviewer, mode, reviewed_at)
    keep = ('verdict', 'score', 'issues', 'reason', 'needs_human', 'input_hash',
            'prompt_version', 'prompt_hash')
    return {k: rec.get(k) for k in keep}


class FakeSolver:
    """离线链路演练用：不联网，固定返回一个 JSON 答案。"""
    def __init__(self, fixed_answer=None):
        self.fixed_answer = fixed_answer

    def __call__(self, system_prompt: str, user_prompt: str) -> str:
        ans = self.fixed_answer
        return json.dumps({'answer': ans, 'basis': 'fake solver'}, ensure_ascii=False)


def run_answer_eval(items: list[dict], solver, reviewer, *, mode: str = 'fake',
                    solver_provider: str = 'fake', solver_model: str = 'fake-solver',
                    reviewer_provider: str = 'fake', reviewer_model: str = 'fake-reviewer',
                    output_jsonl: Path = None, resume: bool = True,
                    include_canary: bool = True, reviewed_at: str = None,
                    limit: int = 0) -> dict:
    reviewed_at = reviewed_at or _utc_now()
    items = list(items)
    if limit and limit > 0:
        items = items[:limit]

    existing = _load_existing(output_jsonl) if (output_jsonl and resume) else {}
    if output_jsonl and not resume and output_jsonl.exists():
        output_jsonl.unlink()

    records = []
    review_meta = {
        'solver_provider': solver_provider, 'solver_model': solver_model,
        'reviewer_provider': reviewer_provider, 'reviewer_model': reviewer_model,
        'generator_provider': solver_provider, 'generator_model': solver_model,
        'reviewed_at': reviewed_at,
    }

    # 1) reviewer canary（检查盲评模型是否可靠；与答题过程隔离）
    canary_records = []
    if include_canary:
        for citem in ifr.CANARY_ITEMS:
            if resume and ('canary', citem['id']) in existing:
                canary_records.append(existing[('canary', citem['id'])])
                continue
            if mode == 'dry-run':
                crec = {'id': citem['id'], 'verdict': 'uncertain', 'score': None,
                        'issues': ['dry_run_no_reviewer_call'], 'reason': '', 'needs_human': True}
            else:
                crec = ifr._run_one(citem, 'canary', dict(review_meta), reviewer, mode, reviewed_at)
            crec['kind'] = 'canary'
            crec['canary_expected'] = citem.get('canary_expected')
            crec['canary_pass'] = crec.get('verdict') == citem.get('canary_expected')
            canary_records.append(crec)
            if output_jsonl:
                _append_record(output_jsonl, crec)

    # 2) 主评测循环
    answer_records = []
    for item in items:
        iid = str(item.get('id', ''))
        if resume and ('answer', iid) in existing:
            answer_records.append(existing[('answer', iid)])
            continue

        base = {
            'id': iid, 'kind': 'answer',
            'source_dataset': item.get('source_dataset'),
            'query_type': item.get('query_type'),
            'traps': list(item.get('traps') or []),
            'solver_provider': solver_provider, 'solver_model': solver_model,
            'solver_prompt_version': SOLVER_PROMPT_VERSION,
            'solver_prompt_hash': SOLVER_PROMPT_HASH,
            'solver_input_hash': solver_input_hash(item),
            'reviewer_provider': reviewer_provider, 'reviewer_model': reviewer_model,
            'evaluated_at': reviewed_at,
            'is_human_gold': False, 'label': RESULT_LABEL,
        }

        # 2.1 独立答题（白名单输入）
        if mode == 'dry-run':
            raw = None
            solver_error = 'dry_run_no_solver_call'
        elif mode == 'fake' and solver is None:
            raw, solver_error = None, 'fake_no_solver'
        else:
            try:
                raw = solver(SOLVER_SYSTEM_PROMPT, build_solver_prompt(item))
                solver_error = None
            except Exception as exc:  # 单条失败不中断整批
                raw, solver_error = None, f'{type(exc).__name__}: {str(exc)[:200]}'

        if solver_error:
            base.update({
                'status': 'solver_error' if not solver_error.startswith('dry_run') else 'dry_run',
                'solver_error': solver_error, 'solver_raw': None,
                'solver_answer': None, 'solver_parse_ok': False,
                'score': {'correct': False, 'reason': solver_error,
                          'expected_kind': _expected_kind(item),
                          'expected_canonical': truth_text(item.get('truth')),
                          'candidate_canonical': None},
                'review': {'verdict': 'uncertain', 'score': None,
                           'issues': ['solver_error_no_review'], 'reason': solver_error,
                           'needs_human': True},
            })
        else:
            answer_val, parsed_ok, parse_err = parse_solver_output(raw)
            score = score_candidate(item, answer_val)
            base.update({
                'status': 'answered',
                'solver_error': None,
                'solver_raw': raw,
                'solver_answer': answer_val,
                'solver_parse_ok': parsed_ok,
                'solver_parse_error': parse_err,
                'score': score,
            })
            # 2.2 独立眼底盲评（另一个模型，独立输入，只给题面/答案/证据/真值/rubric）
            cand_text = (truth_text(answer_val) if not isinstance(answer_val, str)
                         else answer_val)
            review_item = {
                'id': iid,
                'question': item.get('question', ''),
                'candidate_answer': cand_text if cand_text is not None else 'null',
                'db_result': truth_text(item.get('truth')),
                'evidence': item.get('evidence', ''),
                'source_evidence': item.get('source_evidence', []),
                'rubric': item.get('rubric', ''),
            }
            base['review'] = _review_one(review_item, reviewer, review_meta, mode, reviewed_at)

        answer_records.append(base)
        if output_jsonl:
            _append_record(output_jsonl, base)

    all_records = list(canary_records) + answer_records
    stats = summarize(answer_records, canary_records)
    return {
        'meta': {
            'labeled': RESULT_LABEL, 'is_human_gold': False,
            'mode': mode, 'reviewed_at': reviewed_at,
            **review_meta,
            'model_separated': str(solver_model).lower() != str(reviewer_model).lower(),
            'solver_prompt_version': SOLVER_PROMPT_VERSION,
            'solver_prompt_hash': SOLVER_PROMPT_HASH,
            'reviewer_prompt_version': ifr.REVIEW_PROMPT_VERSION,
            'reviewer_prompt_hash': ifr.PROMPT_HASH,
            'is_real_model_score': mode == 'live',
        },
        'records': all_records,
        'canary_records': canary_records,
        'answer_records': answer_records,
        'stats': stats,
    }


def _accuracy(correct: int, total: int):
    return round(correct / total, 4) if total else None


def _by_key(records: list[dict], key_fn) -> dict:
    grouped = {}
    for r in records:
        keys = key_fn(r)
        if not isinstance(keys, (list, tuple, set)):
            keys = [keys]
        for k in keys:
            if k is None:
                continue
            bucket = grouped.setdefault(str(k), {'total': 0, 'correct': 0})
            bucket['total'] += 1
            if (r.get('score') or {}).get('correct'):
                bucket['correct'] += 1
    for k, b in grouped.items():
        b['accuracy'] = _accuracy(b['correct'], b['total'])
    return grouped


def summarize(answer_records: list[dict], canary_records: list[dict]) -> dict:
    total = len(answer_records)
    correct = sum(1 for r in answer_records if (r.get('score') or {}).get('correct'))
    solver_errors = sum(1 for r in answer_records if r.get('status') == 'solver_error')
    parse_fail = sum(1 for r in answer_records if r.get('status') == 'answered'
                     and not r.get('solver_parse_ok'))
    verdicts = Counter((r.get('review') or {}).get('verdict', 'uncertain') for r in answer_records)
    needs_human = sum(1 for r in answer_records if (r.get('review') or {}).get('needs_human'))

    # 确定性判分 vs 盲评 一致性矩阵
    confusion = {
        'scorer_correct_reviewer_pass': 0,
        'scorer_correct_reviewer_fail_or_uncertain': 0,
        'scorer_wrong_reviewer_fail_or_uncertain': 0,
        'scorer_wrong_reviewer_pass': 0,
    }
    for r in answer_records:
        sc = bool((r.get('score') or {}).get('correct'))
        rp = (r.get('review') or {}).get('verdict') == 'pass'
        key = ('scorer_correct_' if sc else 'scorer_wrong_') + (
            'reviewer_pass' if rp else 'reviewer_fail_or_uncertain')
        confusion[key] += 1

    canary_total = len(canary_records)
    canary_passed = sum(1 for c in canary_records if c.get('canary_pass'))
    return {
        'total': total,
        'answered': total - solver_errors,
        'correct': correct,
        'wrong': total - correct,
        'solver_errors': solver_errors,
        'parse_failures': parse_fail,
        'accuracy': _accuracy(correct, total),
        'by_source': _by_key(answer_records, lambda r: r.get('source_dataset')),
        'by_query_type': _by_key(answer_records, lambda r: r.get('query_type')),
        'by_trap': _by_key(answer_records, lambda r: r.get('traps') or []),
        'reviewer_verdicts': dict(verdicts),
        'reviewer_needs_human': needs_human,
        'scorer_vs_reviewer': confusion,
        'canary_total': canary_total,
        'canary_passed': canary_passed,
        'canary_ok': (canary_passed == canary_total) if canary_total else None,
    }


def _fmt_acc(a) -> str:
    return 'N/A' if a is None else f'{a * 100:.1f}%'


def build_summary_markdown(result: dict, eval_info: dict = None) -> str:
    meta = result['meta']
    stats = result['stats']
    eval_info = eval_info or {}
    lines = [
        '# 公开固定评测集 v1 · 独立答题模型评测（非人工金标）',
        '',
        '> **声明**：本报告是「固定题面与真值 → **另一个答题模型**独立作答 → 确定性规则判分 → '
        '**另一个盲评模型**独立评审」的结果，`is_human_gold=false`。',
        '> 数字真值来自固定评测集的确定性复算（Decimal/SQL 规则），不是 LLM 自评；答题模型与盲评模型不同；'
        'solver 输入只含 question + source_records，不含 truth/rubric/evidence。',
        '> dry-run / fake 仅用于链路演练，不是模型成绩；真实成绩必须 `--mode live`。',
        '',
        '## 运行信息',
        '',
        f"- 生成时间（UTC）：{meta.get('reviewed_at', '')}",
        f"- 运行模式：{meta.get('mode', '')}（is_real_model_score={meta.get('is_real_model_score')}）",
        f"- 评测集：{eval_info.get('path', '')}",
        f"- 评测集 sha256：{eval_info.get('sha256', '')}",
        f"- 题数：{eval_info.get('count', stats['total'])}",
        f"- solver：{meta.get('solver_provider')} / {meta.get('solver_model')}",
        f"- reviewer（独立盲评）：{meta.get('reviewer_provider')} / {meta.get('reviewer_model')}",
        f"- 模型分离：model_separated={meta.get('model_separated')}",
        f"- solver_prompt_version：{meta.get('solver_prompt_version')} / hash={meta.get('solver_prompt_hash')}",
        f"- reviewer_prompt_version：{meta.get('reviewer_prompt_version')} / hash={meta.get('reviewer_prompt_hash')}",
        f"- 结果标签：{RESULT_LABEL}（is_human_gold=false）",
        '',
        '## 总成绩（确定性判分）',
        '',
        '| 指标 | 值 |',
        '|---|---|',
        f"| 总题数 | {stats['total']} |",
        f"| 正确 | {stats['correct']} |",
        f"| 错误 | {stats['wrong']} |",
        f"| 正确率 | {_fmt_acc(stats['accuracy'])} |",
        f"| solver 调用失败 | {stats['solver_errors']} |",
        f"| 解析失败 | {stats['parse_failures']} |",
        f"| reviewer pass / fail / uncertain | {stats['reviewer_verdicts'].get('pass', 0)} / "
        f"{stats['reviewer_verdicts'].get('fail', 0)} / {stats['reviewer_verdicts'].get('uncertain', 0)} |",
        f"| reviewer needs_human | {stats['reviewer_needs_human']} |",
        f"| canary | {stats['canary_passed']}/{stats['canary_total']} |",
        '',
        '## 按来源',
        '',
        '| 来源 | 总数 | 正确 | 正确率 |',
        '|---|---|---|---|',
    ]
    for k, v in sorted(stats['by_source'].items()):
        lines.append(f"| {k} | {v['total']} | {v['correct']} | {_fmt_acc(v['accuracy'])} |")
    lines += ['', '## 按题型', '', '| 题型 | 总数 | 正确 | 正确率 |', '|---|---|---|---|']
    for k, v in sorted(stats['by_query_type'].items()):
        lines.append(f"| {k} | {v['total']} | {v['correct']} | {_fmt_acc(v['accuracy'])} |")
    lines += ['', '## 按陷阱标签（可多标签）', '', '| trap | 总数 | 正确 | 正确率 |', '|---|---|---|---|']
    for k, v in sorted(stats['by_trap'].items()):
        lines.append(f"| {k} | {v['total']} | {v['correct']} | {_fmt_acc(v['accuracy'])} |")
    conf = stats['scorer_vs_reviewer']
    lines += [
        '',
        '## 确定性判分 vs 独立盲评 一致性',
        '',
        f"- 判对 & 盲评 pass：{conf['scorer_correct_reviewer_pass']}",
        f"- 判对 & 盲评非 pass：{conf['scorer_correct_reviewer_fail_or_uncertain']}",
        f"- 判错 & 盲评非 pass：{conf['scorer_wrong_reviewer_fail_or_uncertain']}",
        f"- 判错 & 盲评 pass：{conf['scorer_wrong_reviewer_pass']}",
        '',
        '> 口径说明：确定性判分按数值等价（Decimal 去尾零规范化后相等即判对，如 `-394807000.0000` 与 `-394807000`）；'
        '盲评模型按其 rubric 可能对原始格式未去尾零判 fail，此类分歧原样保留、不修改判分结果，交人工复核。',
        '> 盲评输入只含 question / candidate_answer / db_result / evidence / source_evidence / rubric；'
        '若 source_evidence 未包含相关字段原文，盲评可能记 uncertain，也保留原样。',
        '',
        '## 错题明细（前 30 条）',
        '',
        '| id | 来源 | 题型 | 期望 | 作答 | 判分原因 | reviewer |',
        '|---|---|---|---|---|---|---|',
    ]
    wrong_records = [r for r in result['answer_records']
                     if not (r.get('score') or {}).get('correct')]
    for r in wrong_records[:30]:
        sc = r.get('score') or {}
        rv = r.get('review') or {}
        ans = r.get('solver_answer')
        ans_s = 'null' if ans is None else str(ans)
        lines.append(
            f"| {r.get('id')} | {r.get('source_dataset')} | {r.get('query_type')} | "
            f"{sc.get('expected_canonical')} | {ans_s[:80].replace('|', '/')} | "
            f"{sc.get('reason')} | {rv.get('verdict')} |")
    lines += [
        '',
        '## canary 控制题',
        '',
        '| id | 期望 | 实际 | 通过 |',
        '|---|---|---|---|',
    ]
    for c in result['canary_records']:
        lines.append(f"| {c.get('id')} | {c.get('canary_expected')} | {c.get('verdict')} | "
                     f"{'是' if c.get('canary_pass') else '否'} |")
    lines.append('')
    return '\n'.join(lines)


def write_outputs(result: dict, out_jsonl: Path, out_md: Path, eval_info: dict = None,
                  resume: bool = True):
    # JSONL 在运行中已逐条追加；非 resume 模式下重新按全量记录覆写，确保文件与结果一致
    out_jsonl.parent.mkdir(parents=True, exist_ok=True)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    if not resume or not out_jsonl.exists():
        with out_jsonl.open('w', encoding='utf-8') as f:
            for rec in result['records']:
                f.write(json.dumps(rec, ensure_ascii=False) + '\n')
    out_md.write_text(build_summary_markdown(result, eval_info), encoding='utf-8')


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description='公开固定评测集：独立答题模型评测（solver ≠ reviewer）')
    parser.add_argument('--eval-set', default=str(DEFAULT_EVAL))
    parser.add_argument('--meta', default=str(DEFAULT_META))
    parser.add_argument('--output-jsonl', default=str(DEFAULT_OUT_JSONL))
    parser.add_argument('--output-summary', default=str(DEFAULT_OUT_MD))
    parser.add_argument('--mode', choices=['live', 'fake', 'dry-run'], default='live')
    parser.add_argument('--solver-provider', default='ollama', choices=['ollama', 'openai'])
    parser.add_argument('--solver-model', default='qwen3:4b')
    parser.add_argument('--solver-base-url', default=None)
    parser.add_argument('--reviewer-provider', default='ollama', choices=['ollama', 'openai'])
    parser.add_argument('--reviewer-model', default='qwen3:8b')
    parser.add_argument('--reviewer-base-url', default=None)
    parser.add_argument('--timeout', type=int, default=300)
    parser.add_argument('--limit', type=int, default=0, help='只跑前 N 题（冒烟用）')
    parser.add_argument('--resume', dest='resume', action='store_true', default=True,
                        help='恢复：跳过 JSONL 中已有 id（默认开启）')
    parser.add_argument('--no-resume', dest='resume', action='store_false')
    parser.add_argument('--no-canary', action='store_true')
    parser.add_argument('--allow-same-model', action='store_true')
    parser.add_argument('--skip-hash-check', action='store_true')
    return parser


def main(argv=None) -> int:
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    eval_path, meta_path = Path(args.eval_set), Path(args.meta)
    try:
        sep = validate_models(args.solver_provider, args.solver_model,
                              args.reviewer_provider, args.reviewer_model,
                              allow_same_model=args.allow_same_model)
    except ConfigError as exc:
        print(f'[配置错误] {exc}', file=sys.stderr)
        return 2

    # 固定评测集完整性 & 确定性复算校验（只读）
    verify = rpe.verify_eval_set(eval_path, meta_path, None)
    if not verify['ok'] and not args.skip_hash_check:
        print('[评测集校验失败]', file=sys.stderr)
        for e in verify['errors'][:10]:
            print(f'- {e}', file=sys.stderr)
        return 2
    eval_info = {'path': str(eval_path), 'sha256': verify.get('sha256'),
                 'count': verify.get('count')}
    if args.limit > 0:
        eval_info['count'] = min(eval_info['count'], args.limit)
        eval_info['limit'] = args.limit
    items = rpe.load_jsonl(eval_path)
    if verify.get('truth_verified') != len(items) and not args.skip_hash_check:
        print(f"[评测集校验失败] truth_verified={verify.get('truth_verified')} != {len(items)}",
              file=sys.stderr)
        return 2

    if args.mode == 'live':
        solver_base = args.solver_base_url or ifr.DEFAULT_BASE_URLS.get(args.solver_provider, '')
        reviewer_base = (args.reviewer_base_url
                         or ifr.DEFAULT_BASE_URLS.get(args.reviewer_provider, ''))
        solver = ifr.OpenAICompatibleReviewer(
            provider=args.solver_provider, base_url=solver_base,
            model=sep['solver_model'], timeout=args.timeout, temperature=0.0)
        reviewer = ifr.OpenAICompatibleReviewer(
            provider=args.reviewer_provider, base_url=reviewer_base,
            model=sep['reviewer_model'], timeout=args.timeout, temperature=0.0)
    elif args.mode == 'fake':
        solver = FakeSolver(fixed_answer='0')
        reviewer = ifr.FakeReviewer()
    else:
        solver = reviewer = None

    out_jsonl, out_md = Path(args.output_jsonl), Path(args.output_summary)
    result = run_answer_eval(
        items, solver, reviewer, mode=args.mode,
        solver_provider=args.solver_provider, solver_model=sep['solver_model'],
        reviewer_provider=args.reviewer_provider, reviewer_model=sep['reviewer_model'],
        output_jsonl=out_jsonl, resume=args.resume,
        include_canary=not args.no_canary, limit=args.limit)
    write_outputs(result, out_jsonl, out_md, eval_info=eval_info, resume=args.resume)

    st = result['stats']
    print(f"独立答题评测完成（mode={args.mode}，非人工金标）：total={st['total']} "
          f"correct={st['correct']} accuracy={_fmt_acc(st['accuracy'])} "
          f"solver_errors={st['solver_errors']} "
          f"reviewer pass/fail/uncertain={st['reviewer_verdicts'].get('pass', 0)}/"
          f"{st['reviewer_verdicts'].get('fail', 0)}/{st['reviewer_verdicts'].get('uncertain', 0)} "
          f"canary={st['canary_passed']}/{st['canary_total']}")
    print(f"JSONL: {out_jsonl}")
    print(f"摘要: {out_md}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
