# -*- coding: utf-8 -*-
"""bench-v2 新留出集（封存；不用于开发调参）

规则：
  - 10 道全新 RAG 题，取自语料中 v1 评测未覆盖的事实段落；不复用旧闭卷 45 题；
  - 每题的要点 / 同义表述 / 证据段均已冻结；
  - 开发阶段只做结构校验，不跑模型；代码与规格冻结后再用于验收跑一次。
"""
from __future__ import annotations


import os as _os, sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)

HOLDOUT_ITEMS = [
    {
        'id': 'ho-01', 'split': 'holdout',
        'question': '结算方式编码为 2 代表哪种结算方式？',
        'evidence_chunk_ids': [29],
        'must_facts': [{'id': 'f1', 'any_of': ['转账支票'], 'evidence_chunk_ids': [29]}],
        'forbid': [],
    },
    {
        'id': 'ho-02', 'split': 'holdout',
        'question': '什么是预算零启动？',
        'evidence_chunk_ids': [47],
        'must_facts': [
            {'id': 'f1', 'any_of': ['没有生效项目预算', '没有生效的预算', '无生效预算'],
             'evidence_chunk_ids': [47]},
            {'id': 'f2', 'any_of': ['不允许发生', '都不允许发生', '不允许'],
             'evidence_chunk_ids': [47]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-03', 'split': 'holdout',
        'question': '项目预算控制是按期间拆分还是按项目累计成本控制？',
        'evidence_chunk_ids': [51],
        'must_facts': [
            {'id': 'f1', 'any_of': ['按项目累计成本控制', '项目累计成本控制'],
             'evidence_chunk_ids': [51]},
        ],
        'forbid': ['不按项目累计成本控制', '不按项目累计成本'],
    },
    {
        'id': 'ho-04', 'split': 'holdout',
        'question': '服务交付明细物料行价格标识值为空时，默认按什么规则进行价税分离？',
        'evidence_chunk_ids': [60],
        'must_facts': [{'id': 'f1', 'any_of': ['含税优先'], 'evidence_chunk_ids': [60]}],
        'forbid': ['不含税优先'],
    },
    {
        'id': 'ho-05', 'split': 'holdout',
        'question': '项目转资调整支持依据采购订单的什么金额做转资调整？',
        'evidence_chunk_ids': [64],
        'must_facts': [
            {'id': 'f1', 'any_of': ['采购订单的变更金额', '变更金额'],
             'evidence_chunk_ids': [64]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-06', 'split': 'holdout',
        'question': '投资项目决策过程需要记录哪些论证材料？',
        'evidence_chunk_ids': [78, 80],
        'must_facts': [
            {'id': 'f1', 'any_of': ['项目建议书'], 'evidence_chunk_ids': [78, 80]},
            {'id': 'f2', 'any_of': ['可行性研究报告'], 'evidence_chunk_ids': [78, 80]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-07', 'split': 'holdout',
        'question': '风险应对策略为强控类型时，关闭前必须完成什么？',
        'evidence_chunk_ids': [90],
        'must_facts': [
            {'id': 'f1', 'any_of': ['策略需要确认的风险事件', '确认的风险事件'],
             'evidence_chunk_ids': [90]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-08', 'split': 'holdout',
        'question': '项目计划支持哪些版本相关能力？',
        'evidence_chunk_ids': [105, 106],
        'must_facts': [
            {'id': 'f1', 'any_of': ['多版本'], 'evidence_chunk_ids': [105, 106]},
            {'id': 'f2', 'any_of': ['版本对比'], 'evidence_chunk_ids': [105, 106]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-09', 'split': 'holdout',
        'question': '工时填报时选择了项目活动，系统会校验什么？',
        'evidence_chunk_ids': [112],
        'must_facts': [
            {'id': 'f1', 'any_of': ['不可超活动计划时长', '不可超活动计划投入时长'],
             'evidence_chunk_ids': [112]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-10', 'split': 'holdout',
        'question': '项目进度汇报中选择WBS和项目活动可以带出什么？',
        'evidence_chunk_ids': [55],
        'must_facts': [
            {'id': 'f1', 'any_of': ['已完成比例'], 'evidence_chunk_ids': [55]},
        ],
        'forbid': [],
    },
]
