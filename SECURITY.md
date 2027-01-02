# 安全策略 · Security Policy

## 1. 报告漏洞

- **邮箱**：youufis@sina.com（标题加 `[SECURITY]`）
- **请勿**在 GitHub Issue、Discussion 或社交平台公开披露
- 请提供：版本号、部署方式、复现步骤、影响范围、PoC（如有）

我们会在 **3 个工作日内**确认收到；确认成立后，高危问题 **7 天内**给出修复计划与时间表。
本项目为个人维护，暂无漏洞赏金计划，但会在修复说明中致谢（如果你愿意署名）。

## 2. 支持范围

| 版本 | 安全修复 |
| --- | --- |
| 9.4.x（当前） | ✅ |
| 9.0 – 9.3 | ⚠️ 仅高危 |
| < 9.0 | ❌ 建议升级 |

## 3. 部署方自查清单

部署到生产环境前，请至少完成以下各项：

- [ ] 修改默认管理员密码（`root`），并删除或停用不再需要的账号；
- [ ] 通过环境变量设置 `JWT_SECRET_KEY`——代码中的默认值是公开的，任何人都能看到；
- [ ] 代码练习的「运行调试 / 提交评分」在 OS 级沙箱里执行学生提交的 Python 代码（Windows AppContainer / Linux bubblewrap；探测不到沙箱后端的机器上这些接口直接 503，不会裸跑）；
      部署后请确认 `GET /api/code/languages` 返回的 `sandbox.ready` 为 `true`；若为 `false`，按 `sandbox.detail` 处理（Linux 装 bubblewrap；Windows 确认解释器目录可被 AppContainer 读取）；
- [ ] 不要把 `8086` 端口直接暴露到公网；如必须对外，请用反向代理 + HTTPS；
- [ ] 限制数据库文件、`system_config.json`、`LogFiles` 的访问权限；
- [ ] 配置每日备份，并验证过一次恢复流程；
- [ ] 学生个人信息（姓名、成绩、作品）的导出与留存遵循学校规定；
- [ ] 定期执行升级，关注 release 说明中的安全相关条目。

## 4. 不在受理范围

- 需要物理接触服务器、或已取得管理员权限后的攻击；
- 第三方依赖自身的漏洞（请报告给上游项目，我们会协助跟进升级）；
- 社会工程学、钓鱼；
- 未授权渗透测试造成的服务中断。

## 5. 披露流程

1. 你私信报告 → 2. 我们确认并复现 → 3. 修复并发布 → 4. 与你商定公开说明的时间（通常修复发布后 7 天）。

## 6. 安全致谢 · Security Acknowledgments

感谢以下研究者负责任地私下披露、并在修复期间配合保密与协调公开时间。修复发布后在此署名。

| 披露日期 | 问题 | 影响 | 报告者 | 修复 |
| --- | --- | --- | --- | --- |
| 2026-12-21 | **S-REDOS**：`_strip_unknown_commands()` 固定点循环的二次方复杂度（CWE-407），叠加 Word 导出端点在 `async def` 里同步生成文档，单请求可冻结事件循环数十秒 | 中危（需教师/管理员账号，非匿名可利用） | Siwen Jin、Jiahao Zeng、Yanwei Sun、Zifeng Kang（Beijing University of Posts and Telecommunications, BUPT） | `backend/paper_generator.py` 改为单趟 O(n) 帧栈扫描；`backend/api/paper_router.py` 三个导出端点移入线程池；回归用例 `tests/test_paper_strip_redos.py` |
| 2026-12-22 | **考试解析泄漏**：`GET /api/exams/{exam_id}` 的学生分支只去掉了 `correct_answer`、没去 `explanation`，学生开考 / 交卷前就能读到每题解析（解析通常直接写明正确选项）；同源旁路 `GET /api/exams/attempt/{attempt_id}/exam/{exam_id}` 不校验答卷状态，`in_progress` 的答卷同样可读全卷答案 + 解析 | 中危（需学生账号；影响考试公平性） | Magrisya | `28fee971`：`get_exam` 学生分支同时去掉 `correct_answer` 与 `explanation`（v9.5 重打包 build 20270101.0755）；`2565dc74`：`get_my_attempt_detail` 限学生仅 `submitted` 答卷可见（其余 403）；回归用例 `tests/test_exam_attempt_detail_gate.py` |
| 2026-12-25 | **代码运行沙箱绕过（RCE）**：`code_runner` 只靠静态黑名单（Python AST / JavaScript 正则），`asyncio.create_subprocess_exec`、`pathlib` / `_io.open`、`require('child_'+'process')` 等均可绕过 —— 任意已登录账号（含学生）可在宿主机执行任意命令、读任意文件 | 高危（需登录，学生账号亦可；可及数据库、`system_config.json` 与 API Key） | Kashish Kanojia (cyberfascinate)<br>[GitHub](https://github.com/cyberfascinate)<br>[LinkedIn](https://www.linkedin.com/in/cyberfascinate) | `2565dc74` 过渡期止血（总闸默认关）；**最终修复**：`backend/code_sandbox.py` —— Windows AppContainer（0 capability 无网络 + AC SID 的 ACL 只授解释器目录与本轮临时目录 + Job Object 限额）/ Linux bubblewrap（`--unshare-all`、只读绑定解释器、只 bind 本轮 tmpdir），探测不到后端一律 503 不回退，原 `CODE_RUNNER_ENABLED` 开关已删除；`e93f669e` 下线 JavaScript 路径（只剩 Python）；回归 `tests/test_code_sandbox_gate.py` |

CVE：S-REDOS 报告方拟通过 CNA 申请编号（引用修复 commit `fb7a8da1`），编号分配后在此补记；2026-12-25 的代码运行沙箱绕过报告，报告方已回信确认提交 CVE 申请（引用修复 commit `2565dc74`，厂商联系人 youufis@sina.com，描述停在影响层面），编号分配后在此补记。

署名口径（姓名 / 单位 / 个人主页）以报告者本人确认为准。Kashish Kanojia 已回信确认署名：`Kashish Kanojia (cyberfascinate)` · [GitHub](https://github.com/cyberfascinate) · [LinkedIn](https://www.linkedin.com/in/cyberfascinate)（2026-12-25 条，按其后续来信写法）；Magrisya 已回信确认署名用 `Magrisya`（2026-12-22 条；来信署名 riki13371337）。
若你曾向我们报告问题但未出现在上表，请邮件提醒补录。
