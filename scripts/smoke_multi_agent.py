#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""多 Agent 复核冒烟脚本（真实/本地可选，不依赖前端）。

用途：
- mock 模式：用内置假结果 + 桩模型跑通 `multi_agent.evaluate_result` 全链路，供离线单测使用；
- live 模式：检查本地 MySQL / Ollama 可用性后，调用项目主图（graph.build_graph）生成一条真实回答，
  再交给 `multi_agent.evaluate_result` 做规划 + 多模型复核，产出结构化结果 JSON。

约束：
- 带超时；超时/失败如实记录 status=timeout/error 与错误信息，绝不伪造 live 结果；
- 结果写入 eval_reports/multi_agent/（可用 --output-dir 覆盖），不写 docs/；
- 密钥只从环境变量读取，不打印、不落盘。

用法示例：
  python scripts/smoke_multi_agent.py --mode mock
  python scripts/smoke_multi_agent.py --mode live --provider ollama --model qwen3:8b \
      --reviewers ollama/qwen3:8b,ollama/qwen3:4b --question "合同 HT-2026-001 的付款合计是多少？" --timeout 300
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_QUESTION = '合同 HT-2026-001 的付款合计是多少？'
DEFAULT_PROVIDER = 'ollama'
DEFAULT_MODEL = 'qwen3:8b'
DEFAULT_REVIEWERS = 'ollama/qwen3:8b,ollama/qwen3:4b'
DEFAULT_TIMEOUT = 300.0
DEFAULT_OUTPUT_DIR = ROOT / 'eval_reports' / 'multi_agent'
SUPPORTED_MODES = ('mock', 'live')
SUPPORTED_PROVIDERS = ('ollama', 'openai')


class _StubLLM:
    """mock 用桩模型：不访问网络，按固定载荷返回，模拟规划/复核模型输出。"""

    def __init__(self, payload: dict):
        self.payload = payload

    def invoke(self, prompt: str):
        return SimpleNamespace(content=json.dumps(self.payload, ensure_ascii=False))


def parse_reviewers(raw: str) -> list[tuple[str, str]]:
    """解析 --reviewers：`provider/model,provider/model`；省略 provider 默认 ollama。"""
    raw = (raw or '').strip()
    if not raw:
        raise ValueError('reviewers 不能为空')
    out: list[tuple[str, str]] = []
    for item in raw.split(','):
        item = item.strip()
        if not item:
            continue
        if '/' in item:
            provider, model = item.split('/', 1)
        else:
            provider, model = 'ollama', item
        provider = provider.strip().lower()
        model = model.strip()
        if provider not in SUPPORTED_PROVIDERS:
            raise ValueError(f'不支持的 reviewer provider：{provider}（仅支持 {SUPPORTED_PROVIDERS}）')
        if not model:
            raise ValueError(f'reviewer 缺少模型名：{item}')
        out.append((provider, model))
    if not out:
        raise ValueError('reviewers 不能为空')
    return out


def _check_ollama(timeout: float = 3.0) -> tuple[bool, str]:
    import settings
    base = (settings.OLLAMA_URL or '').rstrip('/')
    if not base:
        return False, 'OLLAMA_URL 未配置'
    try:
        with urllib.request.urlopen(base + '/api/tags', timeout=timeout) as r:
            data = json.loads(r.read().decode('utf-8') or '{}')
        models = [m.get('name', '') for m in data.get('models', []) if isinstance(m, dict)]
        return True, ','.join(models)
    except Exception as e:
        return False, f'{type(e).__name__}: {str(e)[:200]}'


def _check_mysql(timeout: float = 3.0) -> tuple[bool, str]:
    import pymysql
    import settings
    try:
        conn = pymysql.connect(connect_timeout=timeout, read_timeout=timeout, **settings.DB)
        conn.close()
        return True, 'ok'
    except Exception as e:
        return False, f'{type(e).__name__}: {str(e)[:200]}'


def _run_with_timeout(fn, timeout: float):
    """在守护线程中执行 fn；超时抛 TimeoutError（不阻塞进程退出）。"""
    box: dict = {}

    def target():
        try:
            box['value'] = fn()
        except BaseException as e:  # noqa: BLE001 — 交回主线程统一记录
            box['error'] = e

    t = threading.Thread(target=target, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise TimeoutError(f'执行超时（>{timeout:.1f}s）')
    if 'error' in box:
        raise box['error']
    return box.get('value')


def _new_record(mode: str, question: str, provider: str, model: str, reviewers: str,
                timeout: float) -> dict:
    return {
        'mode': mode,
        'status': 'running',
        'started_at': datetime.now().isoformat(timespec='seconds'),
        'duration_s': None,
        'question': question,
        'provider': provider,
        'model': model,
        'reviewers': reviewers,
        'timeout_s': timeout,
        'result': None,
        'multi_agent': None,
        'error': None,
        'output_file': None,
    }


def _save_record(record: dict, output_dir) -> Path:
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:-3]
    path = out_dir / f'smoke_{record["mode"]}_{stamp}.json'
    record['output_file'] = str(path)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
    return path


def run_mock(question: str, reviewers: str, *, model: str = DEFAULT_MODEL,
             timeout: float = 30.0, output_dir=None) -> dict:
    """mock 模式：不访问网络/数据库，用桩模型跑通 multi_agent 复核链路。"""
    import multi_agent

    parse_reviewers(reviewers)  # 参数非法时直接抛 ValueError
    record = _new_record('mock', question, 'mock', model, reviewers, timeout)
    t0 = time.time()
    try:
        specs = parse_reviewers(reviewers)
        result = {
            'intent': 'sql',
            'answer': '123456.78',
            'source': 'SQL查询 1 行',
            'sql': "SELECT SUM(pay_amount) AS total FROM contract_pay_stage_tb WHERE contract_no = 'HT-2026-001'",
            'sources': [],
        }
        planner = _StubLLM({
            'steps': [{'agent': 'sql_generator', 'purpose': '只读 SQL 生成与执行'}],
            'required_checks': ['db_execution_truth'],
            'risk_notes': ['mock 桩模型输出'],
        })
        reviewer_llms = [
            (f'{p}/{m}', _StubLLM({'verdict': 'pass', 'numeric_issue': False,
                                   'reasons': [], 'suggested_fix': ''}))
            for p, m in specs
        ]
        meta = _run_with_timeout(
            lambda: multi_agent.evaluate_result(question, result, planner_llm=planner,
                                                 reviewer_llms=reviewer_llms),
            timeout,
        )
        record.update({
            'status': 'ok',
            'result': result,
            'multi_agent': meta,
            'mock': True,
            'note': 'mock 模式：结果由内置假数据与桩模型产生，非真实数据库/模型执行结果',
        })
    except TimeoutError as e:
        record.update({'status': 'timeout', 'error': str(e), 'mock': True})
    except Exception as e:
        record.update({'status': 'error', 'error': f'{type(e).__name__}: {str(e)[:500]}', 'mock': True})
    record['duration_s'] = round(time.time() - t0, 3)
    if output_dir is not None:
        _save_record(record, output_dir)
    return record


def run_live(question: str, *, provider: str = DEFAULT_PROVIDER, model: str = DEFAULT_MODEL,
             reviewers: str = DEFAULT_REVIEWERS, timeout: float = DEFAULT_TIMEOUT,
             output_dir=None, use_planner: bool = True,
             planner_model: str = '', supervisor_model: str = '',
             max_rounds: int = 2, kind: str = 'chat') -> dict:
    """live 模式：真实调用主图 + 多模型复核；失败/超时如实记录。

    kind=chat：走 graph 主图（sql/rag/rule/chat 自动路由）；kind=agent：走合同审查 Agent。
    """
    record = _new_record('live', question, provider, model, reviewers, timeout)
    record['kind'] = kind
    t0 = time.time()
    deadline = t0 + max(1.0, float(timeout))
    try:
        if provider not in SUPPORTED_PROVIDERS:
            raise ValueError(f'不支持的 provider：{provider}（仅支持 {SUPPORTED_PROVIDERS}）')
        specs = parse_reviewers(reviewers)
        record['reviewer_specs'] = [f'{p}/{m}' for p, m in specs]

        if provider == 'ollama':
            ok, detail = _check_ollama(timeout=min(5.0, max(1.0, deadline - time.time())))
            record['ollama'] = {'ok': ok, 'detail': detail}
            if not ok:
                raise RuntimeError(f'Ollama 不可用（{detail}）')
            missing = [m for _, m in specs if m not in detail.split(',')]
            if missing:
                record['missing_models'] = missing

        ok, detail = _check_mysql(timeout=min(5.0, max(1.0, deadline - time.time())))
        record['mysql'] = {'ok': ok, 'detail': detail}
        if not ok:
            raise RuntimeError(f'MySQL 不可用（{detail}）')

        def remaining() -> float:
            left = deadline - time.time()
            if left <= 0:
                raise TimeoutError(f'执行超时（>{timeout:.1f}s）')
            return left

        import graph
        import multi_agent
        import security
        import settings

        if kind == 'agent':
            import contract_agent
            out = _run_with_timeout(lambda: contract_agent.run_review(question, use_llm=False),
                                    remaining())
            intent = out.get('intent', 'agent')
            result = {
                'answer': security.sanitize_output(out.get('answer', '')),
                'source': out.get('source', '合同审查Agent'),
                'intent': intent,
                'sql': '',
                'sources': [],
                'report': out.get('report', {}),
                'trace': out.get('trace', []),
            }
        else:
            app_graph = _run_with_timeout(graph.build_graph, remaining())
            out = _run_with_timeout(
                lambda: app_graph.invoke({'question': question},
                                         {'configurable': {'thread_id': 'smoke-' + datetime.now().strftime('%H%M%S')}}),
                remaining(),
            )
            intent = out.get('intent', '')
            result = {
                'answer': security.sanitize_output(out.get('answer', '')),
                'source': out.get('source', ''),
                'intent': intent,
                'sql': (out.get('sql') or '') if intent == 'sql' else '',
                'sources': (out.get('sources') or []) if intent == 'rag' else [],
                # SQL 执行结果行预览 → 多 Agent 复核的数字真值证据
                'db_rows': (out.get('sql_rows') or []) if intent == 'sql' else [],
                'db_columns': (out.get('sql_columns') or []) if intent == 'sql' else [],
                'db_row_count': int(out.get('sql_row_count') or 0) if intent == 'sql' else 0,
            }
        record['result'] = result

        planner_spec = parse_reviewers(planner_model)[0] if planner_model else multi_agent.planner_spec()
        planner_llm = multi_agent.build_llm(*planner_spec) if use_planner else None
        supervisor_spec = parse_reviewers(supervisor_model)[0] if supervisor_model else multi_agent.supervisor_spec()
        supervisor_llm = (f'{supervisor_spec[0]}/{supervisor_spec[1]}',
                          multi_agent.build_llm(*supervisor_spec))
        reviewer_llms = [(f'{p}/{m}', multi_agent.build_llm(p, m)) for p, m in specs]
        model_info = {
            'planner': f'{planner_spec[0]}/{planner_spec[1]}' if planner_llm else '',
            'executors': [f'{p}/{m}' for p, m in specs],
            'supervisor': f'{supervisor_spec[0]}/{supervisor_spec[1]}',
        }
        meta = _run_with_timeout(
            lambda: multi_agent.evaluate_result(question, result, planner_llm=planner_llm,
                                                 reviewer_llms=reviewer_llms,
                                                 supervisor_llm=supervisor_llm,
                                                 max_rounds=max_rounds,
                                                 model_info=model_info),
            remaining(),
        )
        record.update({
            'status': 'ok',
            'multi_agent': meta,
            'config_snapshot': {
                'ollama_url': getattr(settings, 'OLLAMA_URL', ''),
                'llm_provider': getattr(settings, 'LLM_PROVIDER', ''),
                'multi_agent_enabled': getattr(settings, 'MULTI_AGENT_ENABLED', False),
                'planner_model': model_info['planner'],
                'supervisor_model': model_info['supervisor'],
                'executors': model_info['executors'],
            },
        })
    except TimeoutError as e:
        record.update({'status': 'timeout', 'error': str(e)})
    except Exception as e:
        record.update({'status': 'error', 'error': f'{type(e).__name__}: {str(e)[:500]}'})
    record['duration_s'] = round(time.time() - t0, 3)
    if output_dir is not None:
        _save_record(record, output_dir)
    return record


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description='CHATBI 多 Agent 复核冒烟（mock 离线 / live 真实）')
    p.add_argument('--mode', choices=SUPPORTED_MODES, default='live', help='mock=离线桩模型；live=真实链路')
    p.add_argument('--provider', default=DEFAULT_PROVIDER, help='主模型/规划模型 provider：ollama|openai')
    p.add_argument('--model', default=DEFAULT_MODEL, help='主模型/规划模型名称，默认 qwen3:8b')
    p.add_argument('--reviewers', default=DEFAULT_REVIEWERS,
                   help='复核模型列表，如 ollama/qwen3:8b,ollama/qwen3:4b')
    p.add_argument('--question', default=DEFAULT_QUESTION, help='冒烟问题')
    p.add_argument('--timeout', type=float, default=DEFAULT_TIMEOUT, help='整体超时秒数（默认 300）')
    p.add_argument('--output-dir', default=str(DEFAULT_OUTPUT_DIR), help='结果 JSON 输出目录')
    p.add_argument('--no-planner', action='store_true', help='live 模式跳过 LLM 规划（退回模板计划）')
    p.add_argument('--planner-model', default='',
                   help='live 规划/审查模型，如 openai/deepseek-flash；默认取 MULTI_AGENT_PLANNER_MODEL/OPENAI_MODEL')
    p.add_argument('--supervisor-model', default='',
                   help='live 最终审查模型，如 openai/deepseek-flash；默认同规划模型')
    p.add_argument('--max-rounds', type=int, default=2, help='复核不通过最大回炉轮次（默认 2）')
    p.add_argument('--kind', choices=('chat', 'agent'), default='chat',
                   help='live 主链路：chat=graph 主图（sql/rag/rule 自动路由）；agent=合同审查 Agent')
    return p


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        print(json.dumps({'status': 'error', 'error': '--timeout 必须大于 0'}, ensure_ascii=False))
        return 3
    if not (args.question or '').strip():
        print(json.dumps({'status': 'error', 'error': '--question 不能为空'}, ensure_ascii=False))
        return 3
    try:
        parse_reviewers(args.reviewers)
    except ValueError as e:
        print(json.dumps({'status': 'error', 'error': str(e)}, ensure_ascii=False))
        return 3
    if args.mode == 'mock':
        record = run_mock(args.question.strip(), args.reviewers, model=args.model,
                          timeout=args.timeout, output_dir=args.output_dir)
    else:
        if args.provider not in SUPPORTED_PROVIDERS:
            print(json.dumps({'status': 'error',
                              'error': f'不支持的 provider：{args.provider}（仅支持 {SUPPORTED_PROVIDERS}）'},
                             ensure_ascii=False))
            return 3
        record = run_live(args.question.strip(), provider=args.provider, model=args.model,
                          reviewers=args.reviewers, timeout=args.timeout,
                          output_dir=args.output_dir, use_planner=not args.no_planner,
                          planner_model=args.planner_model,
                          supervisor_model=args.supervisor_model,
                          max_rounds=args.max_rounds,
                          kind=args.kind)
    print(json.dumps(record, ensure_ascii=False, indent=2))
    if record['status'] == 'ok':
        return 0
    if record['status'] == 'timeout':
        return 2
    return 1


if __name__ == '__main__':
    sys.exit(main())
