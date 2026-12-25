# -*- coding: utf-8 -*-
"""bench-v2.2 新留出集（30 题，封存；不用于开发调参）

设计：
  - 全部题目从 v1 主集、v2.1 留出集未使用的事实段落新出；
  - 不复用 v1 题库、不复用 v2.1 的 10 题；
  - 每题冻结证据段、要点（must_facts / any_of）与必要 forbid；
  - 只做开发前结构 + 检索可解性检查；冻结后跑一次正式验收，之后不再据此改规格。
"""
from __future__ import annotations


import os as _os, sys as _sys
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)

HOLDOUT_VERSION = 'bench-v2.2-holdout-30'

HOLDOUT_ITEMS = [
    {
        'id': 'ho-11', 'split': 'holdout',
        'question': '项目正式启动的标志是什么？',
        'evidence_chunk_ids': [43],
        'must_facts': [
            {'id': 'f1', 'any_of': ['项目立项成功', '立项成功'], 'evidence_chunk_ids': [43]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-12', 'split': 'holdout',
        'question': '商机立项完成后项目状态是什么？',
        'evidence_chunk_ids': [37],
        'must_facts': [
            {'id': 'f1', 'any_of': ['提前立项'], 'evidence_chunk_ids': [37]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-13', 'split': 'holdout',
        'question': '商机与商机立项是什么关系？',
        'evidence_chunk_ids': [40],
        'must_facts': [
            {'id': 'f1', 'any_of': ['1对1', '一对一'], 'evidence_chunk_ids': [40]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-14', 'split': 'holdout',
        'question': '商机立项、立项申请支持销售清单从哪复制？',
        'evidence_chunk_ids': [39],
        'must_facts': [
            {'id': 'f1', 'any_of': ['EXCEL'], 'evidence_chunk_ids': [39]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-15', 'split': 'holdout',
        'question': '项目云中，销售订单到合同立项通过什么规则流转？',
        'evidence_chunk_ids': [42],
        'must_facts': [
            {'id': 'f1', 'any_of': ['单据转换规则'], 'evidence_chunk_ids': [42]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-16', 'split': 'holdout',
        'question': '项目登记后创建了什么？',
        'evidence_chunk_ids': [44],
        'must_facts': [
            {'id': 'f1', 'any_of': ['项目档案'], 'evidence_chunk_ids': [44]},
            {'id': 'f2', 'any_of': ['项目信息'], 'evidence_chunk_ids': [44]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-17', 'split': 'holdout',
        'question': '项目阶段完成判定类型为单据审核通过时，系统会自动带出什么？',
        'evidence_chunk_ids': [65],
        'must_facts': [
            {'id': 'f1', 'any_of': ['对应的单据', '对应单据'], 'evidence_chunk_ids': [65]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-18', 'split': 'holdout',
        'question': '项目阶段完成判定类型为成果物审核通过时，系统会自动带出什么？',
        'evidence_chunk_ids': [65],
        'must_facts': [
            {'id': 'f1', 'any_of': ['阶段关联的成果物', '成果物'], 'evidence_chunk_ids': [65]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-19', 'split': 'holdout',
        'question': '项目建设看板支持监控哪些项目？',
        'evidence_chunk_ids': [72],
        'must_facts': [
            {'id': 'f1', 'any_of': ['状态发生变更', '项目状态发生变更'], 'evidence_chunk_ids': [72]},
            {'id': 'f2', 'any_of': ['重点项目', '关键指标'], 'evidence_chunk_ids': [72]},
            {'id': 'f3', 'any_of': ['延期项目'], 'evidence_chunk_ids': [72]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-20', 'split': 'holdout',
        'question': '项目中心移动端支持统计哪些履约数据？',
        'evidence_chunk_ids': [74],
        'must_facts': [
            {'id': 'f1', 'any_of': ['项目销售'], 'evidence_chunk_ids': [74]},
            {'id': 'f2', 'any_of': ['项目采购'], 'evidence_chunk_ids': [74]},
            {'id': 'f3', 'any_of': ['项目预算'], 'evidence_chunk_ids': [74]},
            {'id': 'f4', 'any_of': ['项目工时'], 'evidence_chunk_ids': [74]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-21', 'split': 'holdout',
        'question': '企业级负面清单支持哪些操作？',
        'evidence_chunk_ids': [76],
        'must_facts': [
            {'id': 'f1', 'any_of': ['停用'], 'evidence_chunk_ids': [76]},
            {'id': 'f2', 'any_of': ['启用'], 'evidence_chunk_ids': [76]},
        ],
        'forbid': ['不支持停用', '不能停用', '不可停用'],
    },
    {
        'id': 'ho-22', 'split': 'holdout',
        'question': '项目登记会创建什么状态的项目？',
        'evidence_chunk_ids': [77],
        'must_facts': [
            {'id': 'f1', 'any_of': ['备案状态'], 'evidence_chunk_ids': [77]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-23', 'split': 'holdout',
        'question': '投资项目业务流程从什么开始？',
        'evidence_chunk_ids': [79],
        'must_facts': [
            {'id': 'f1', 'any_of': ['投资请示'], 'evidence_chunk_ids': [79]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-24', 'split': 'holdout',
        'question': '投资项目决策通过代表什么？',
        'evidence_chunk_ids': [81],
        'must_facts': [
            {'id': 'f1', 'any_of': ['公司层面'], 'evidence_chunk_ids': [81]},
            {'id': 'f2', 'any_of': ['正式立项'], 'evidence_chunk_ids': [81]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-25', 'split': 'holdout',
        'question': '投资项目决策支持参照什么生成项目信息？',
        'evidence_chunk_ids': [81],
        'must_facts': [
            {'id': 'f1', 'any_of': ['项目登记'], 'evidence_chunk_ids': [81]},
            {'id': 'f2', 'any_of': ['投资请示'], 'evidence_chunk_ids': [81]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-26', 'split': 'holdout',
        'question': '归集单据设置默认预置了什么单据？',
        'evidence_chunk_ids': [82],
        'must_facts': [
            {'id': 'f1', 'any_of': ['项目云的核心单据', '项目云核心单据'], 'evidence_chunk_ids': [82]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-27', 'split': 'holdout',
        'question': '项目上有价值的经验教训和管理模板可以怎样处理？',
        'evidence_chunk_ids': [84],
        'must_facts': [
            {'id': 'f1', 'any_of': ['经验教训'], 'evidence_chunk_ids': [84]},
            {'id': 'f2', 'any_of': ['管理模板'], 'evidence_chunk_ids': [84]},
            {'id': 'f3', 'any_of': ['组织知识库'], 'evidence_chunk_ids': [84]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-28', 'split': 'holdout',
        'question': '风险监控的风险管理要求及监控规则由谁制定？',
        'evidence_chunk_ids': [88],
        'must_facts': [
            {'id': 'f1', 'any_of': ['项目管理办公室', '企业'], 'evidence_chunk_ids': [88]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-29', 'split': 'holdout',
        'question': '风险项识别后需要指定什么？',
        'evidence_chunk_ids': [88],
        'must_facts': [
            {'id': 'f1', 'any_of': ['责任人'], 'evidence_chunk_ids': [88]},
            {'id': 'f2', 'any_of': ['应对策略'], 'evidence_chunk_ids': [88]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-30', 'split': 'holdout',
        'question': '风险管理缺乏可操作性的表现有哪些？',
        'evidence_chunk_ids': [93],
        'must_facts': [
            {'id': 'f1', 'any_of': ['风险分类无标准', '风险分类'], 'evidence_chunk_ids': [93]},
            {'id': 'f2', 'any_of': ['风险影响不明确', '风险影响'], 'evidence_chunk_ids': [93]},
            {'id': 'f3', 'any_of': ['加强沟通'], 'evidence_chunk_ids': [93]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-31', 'split': 'holdout',
        'question': '项目智能助理如何增强合规与可审计？',
        'evidence_chunk_ids': [100],
        'must_facts': [
            {'id': 'f1', 'any_of': ['关键记录'], 'evidence_chunk_ids': [100]},
            {'id': 'f2', 'any_of': ['决策依据'], 'evidence_chunk_ids': [100]},
            {'id': 'f3', 'any_of': ['状态快照'], 'evidence_chunk_ids': [100]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-32', 'split': 'holdout',
        'question': '采购直运时采购订单交易类型应选择什么？',
        'evidence_chunk_ids': [104],
        'must_facts': [
            {'id': 'f1', 'any_of': ['费用性采购'], 'evidence_chunk_ids': [104]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-33', 'split': 'holdout',
        'question': '计划模板支持维护哪个维度的会计主体？',
        'evidence_chunk_ids': [107],
        'must_facts': [
            {'id': 'f1', 'any_of': ['WBS'], 'evidence_chunk_ids': [107]},
            {'id': 'f2', 'any_of': ['会计主体'], 'evidence_chunk_ids': [107]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-34', 'split': 'holdout',
        'question': '项目计划里的活动是如何定义的？',
        'evidence_chunk_ids': [108],
        'must_facts': [
            {'id': 'f1', 'any_of': ['工作任务'], 'evidence_chunk_ids': [108]},
            {'id': 'f2', 'any_of': ['工作包的组成部分', '工作包'], 'evidence_chunk_ids': [108]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-35', 'split': 'holdout',
        'question': '项目计划制定难度高，在项目活动方面有哪些表现？',
        'evidence_chunk_ids': [109],
        'must_facts': [
            {'id': 'f1', 'any_of': ['活动关系难梳理'], 'evidence_chunk_ids': [109]},
            {'id': 'f2', 'any_of': ['项目工期难确定', '工期难确定'], 'evidence_chunk_ids': [109]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-36', 'split': 'holdout',
        'question': '预采物资在正式需求下达后可以怎么处理？',
        'evidence_chunk_ids': [110],
        'must_facts': [
            {'id': 'f1', 'any_of': ['下推请购单'], 'evidence_chunk_ids': [110]},
            {'id': 'f2', 'any_of': ['冲销'], 'evidence_chunk_ids': [110]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-37', 'split': 'holdout',
        'question': '项目资源管理的主体和客体分别是什么？',
        'evidence_chunk_ids': [111],
        'must_facts': [
            {'id': 'f1', 'any_of': ['项目经理部'], 'evidence_chunk_ids': [111]},
            {'id': 'f2', 'any_of': ['各生产要素', '生产要素'], 'evidence_chunk_ids': [111]},
        ],
        'forbid': [],
    },
    {
        'id': 'ho-38', 'split': 'holdout',
        'question': '工时周期支持哪些控制方式？',
        'evidence_chunk_ids': [114],
        'must_facts': [
            {'id': 'f1', 'any_of': ['按周控制', '按周'], 'evidence_chunk_ids': [114]},
            {'id': 'f2', 'any_of': ['按月控制', '按月'], 'evidence_chunk_ids': [114]},
        ],
        'forbid': ['不支持按周', '不支持按月', '不能按周', '不能按月'],
    },
    {
        'id': 'ho-39', 'split': 'holdout',
        'question': '项目经理在工时审核过程中有什么权限？',
        'evidence_chunk_ids': [115],
        'must_facts': [
            {'id': 'f1', 'any_of': ['调整员工工时'], 'evidence_chunk_ids': [115]},
            {'id': 'f2', 'any_of': ['最终员工投入工时'], 'evidence_chunk_ids': [115]},
        ],
        'forbid': ['无权调整', '不能调整员工工时', '不可调整员工工时'],
    },
    {
        'id': 'ho-40', 'split': 'holdout',
        'question': '资源模型2支持哪些功能？',
        'evidence_chunk_ids': [116],
        'must_facts': [
            {'id': 'f1', 'any_of': ['新增人工需求计划'], 'evidence_chunk_ids': [116]},
            {'id': 'f2', 'any_of': ['审批流'], 'evidence_chunk_ids': [116]},
            {'id': 'f3', 'any_of': ['版本管理'], 'evidence_chunk_ids': [116]},
            {'id': 'f4', 'any_of': ['修改变更'], 'evidence_chunk_ids': [116]},
        ],
        'forbid': [],
    },
]
