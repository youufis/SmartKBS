# 平台向导（小K）语料与目录

## 文件说明

| 文件 | 作用 |
| --- | --- |
| catalog.json | 功能目录：路由、角色、菜单层级、别名、深链 |
| guides/*.md | 使用指南：一条回答一个问题，带 feature 外键 |
| synonyms.json | 同义词组：点名/考勤、组卷/出卷等口语映射 |
| usage.json | 按功能补“这一页能做什么 / 常用动作 / 前置条件”，不把 catalog 改胖 |
| golden_set.json | 70 条黄金问题，用于检索回归 |
| eval_set.json | 75 条按角色写的真实说法，独立于黄金集做回归 |

## 加一个功能入口

1. 在 catalog.json 的 features 里加一条，至少填 id/path/roles/title/summary/aliases；
2. 二级功能加 parent，path 可带 ?tab= 深链，ui_text 写页面上可见的标签文字；
3. 跑 python scripts/gen_guide_catalog.py --check 校验路由与父子关系；
4. 跑 python scripts/lint_guide.py 校验语料外键与角色。

## 加一条使用指南

在 guides/ 新建 md，front-matter 必填：

```yaml
id: exam.student-cannot-see
feature: exam.list        # 必须是 catalog 里存在的 id
type: troubleshooting     # task | troubleshooting | concept | permission
roles: [teacher]
title: 学生说看不到考试怎么办
version: 9.4.0
updated: 2026-12-06
aliases: [看不到考试, 学生没收到]
```

正文用 **一句话** + 编号步骤 + - 开头的排查项；一条只回答一个问题。

## 回归

```bash
python scripts/gen_guide_catalog.py --check
python scripts/lint_guide.py
python scripts/check_retrieval.py
python scripts/check_guide_eval.py
```

门槛：黄金集 Top-1 ≥ 70%，MRR@3 ≥ 0.85，零结果 < 10%；独立 eval Top-1 ≥ 85%。

> 说明：scripts/ 与 tests/ 按仓库策略不入库；这些脚本是本地维护工具，
> 数据文件（catalog / guides / synonyms / usage / golden_set / eval_set）全部随 backend 一起入库。
