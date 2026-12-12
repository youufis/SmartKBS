# 贡献指南 · Contributing

感谢你愿意为 SmartKBS 出力。提交之前，请花两分钟看完第 1 节——它决定你的贡献能不能被合并。

---

## 1. 贡献授权条款（CLA-lite，必读）

本项目采用 **AGPL-3.0 + 商业许可**双轨授权（见 [LICENSING.md](LICENSING.md)）。为了让双许可持续可行，**所有贡献都必须允许著作权人再许可**。

当你以任何形式向本项目提交贡献——包括但不限于 Pull Request、补丁文件、代码片段、文档、设计稿，以及 Issue 中可直接使用的代码——即表示你确认并同意：

1. 你拥有该贡献的著作权，或已取得权利人的充分授权；
2. 授予著作权人 **youufis (UNET)** 一项**永久、不可撤销、全球范围、免费、非独占、可再许可**的许可，允许其以**任何许可方式**（包括 AGPL-3.0-or-later 与商业许可）使用、复制、修改、分发与再许可该贡献；
3. 该贡献不包含第三方专有代码或受限许可代码（引用他人代码须注明来源与许可）；
4. 该贡献不附带任何额外条款。

**不同意上述条款请勿提交代码。** 你可以改为提交 Issue，说明需求或实现思路，由作者自行实现——这同样是有价值的贡献。

*English — By submitting a contribution you grant the copyright holder a perpetual, irrevocable, worldwide, royalty-free, non-exclusive, sublicensable licence to use, modify, distribute and relicense it under any terms, including proprietary/commercial ones. Do not submit code if you do not agree.*

---

## 2. 欢迎的贡献

| 类型 | 要求 |
| --- | --- |
| Bug 报告 | 版本号、部署方式（源码/桌面/容器）、复现步骤、相关日志。**不要贴学生姓名、成绩、截图中的真实班级等个人信息** |
| 功能建议 | 说明使用场景与预期效果，不必写代码 |
| 文档修正 | 错别字、过时描述、失效链接 |
| 代码补丁 | 见第 3 节 |

---

## 3. 代码补丁规范

- **一个 PR 只做一件事**，便于审查与回滚；
- 不提交密钥、数据库、上传文件、`system_config.json`（`.gitignore` 已覆盖，请勿强制添加）；
- **不要改动 `LICENSE` / `NOTICE.md` 的许可条款**；
- 引入新的第三方依赖时，请在 PR 中说明其许可证，并确认与 AGPL 兼容；
- 提交前至少保证：后端能正常 `import`、前端 `npm run build` 能通过（见 README 开发章节）；
- 涉及数据库结构的改动，请附带迁移说明。

提交信息建议使用前缀：`fix:` / `feat:` / `docs:` / `refactor:` / `perf:`。

---

## 4. 不会被合并的 PR

- 试图把项目改成非开源/限制性许可的；
- 移除或遮蔽第三方组件（如 tldraw）水印与授权校验的；
- 大范围格式化导致的"全文件改动"（请只改必要行）；
- 包含明显 AI 生成但未经运行验证的代码。
