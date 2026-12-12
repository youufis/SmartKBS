# NOTICE · 权属、双许可与商标说明

> 本文件是 [LICENSE](LICENSE)（GNU AGPL-3.0-or-later）的配套说明。
> 它**不修改**许可证条款，只说明四件事：著作权归属、双许可安排、商标保留、第三方组件范围。

---

## 1. 著作权归属

**SmartKBS 智慧教学平台（SmartKBS Teaching Platform）** 的著作权归 **youufis (UNET)** 所有。

- 邮箱：youufis@sina.com
- GitHub：<https://github.com/youufis>（User ID 52397655）

署名背后的真实身份不在公开文件中披露，而由以下四重依据绑定（缺一即可质疑，齐备即可采信）：

1. **署名 / 网名**：youufis (UNET)，自 2026-05-26 起在本仓库连续使用；
2. **可信时间戳平台的实名注册主体**（由平台完成实名核验，证书上载明）；
3. **著作权人邮箱**：youufis@sina.com；
4. **时间戳证书编号**（登记于《权属声明书》，随每个版本递增串联）。

*English — Copyright (C) 2026 youufis (UNET). The real identity behind the handle is bound by four
cross-checks: the handle used continuously since 2026-05-26, the real-name-verified account holder at the
trusted-timestamp issuer, the copyright holder e-mail above, and the timestamp certificate serial chained
release by release in the out-of-repo Copyright Statement.*

---

## 2. 双许可（Dual Licensing）

`LICENSE` 是自由软件基金会（FSF）发布的 **AGPL-3.0 原文，逐字未改**（含前言与附录）。

| 许可 | 适用 | 说明 |
| --- | --- | --- |
| **AGPL-3.0-or-later** | 默认 | 见 [LICENSE](LICENSE)。校内自行部署、修改、分发均自由 |
| **商业许可** | 按需 | 在「不开源」前提下商用部署（校内以外的销售、集成、SaaS 交付）时，须向著作权人取得 |

- 著作权人本人不受 AGPL 条款约束，可同时向不同主体分别授予开源许可或商业许可；
- 商业许可的具体权益（版本范围、内容包、升级、支持）以双方签署的授权书与服务协议为准。

---

## 3. 商标与名称（不在 AGPL 授权范围内）

「SmartKBS」「智慧教学平台」的名称、Logo、图标及相关视觉标识，**不属于** AGPL-3.0 所授予的权利范围。
**AGPL 授权的是代码，不授权商标。**

- 修改版或衍生分发**不得**继续使用 SmartKBS 名称与标识对外宣传、销售或交付，应改用自有名称，并在显著位置声明「基于 SmartKBS 修改」；
- 需要保留品牌进行商业交付的，须取得著作权人的书面授权（属于商业许可的一部分）；
- 本条款**不影响** AGPL 赋予你的代码使用、修改与再分发权利，仅约束名称与标识的使用。

*English — The names "SmartKBS" / "SmartKBS Teaching Platform", its logo and visual identity are **not**
licensed under AGPL-3.0. Forks and derivative distributions must use their own name and state that they are
based on SmartKBS. This clause does not restrict any right granted by the AGPL over the code itself.*

---

## 4. 第三方组件

随包分发或运行时对接的第三方组件**不适用**本项目的 AGPL 授权，按各自条款分发与使用。
完整清单与合规说明见 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)，典型包括：

- **tldraw SDK**：source-available 商业许可（**非开源**）。生产环境须由部署方自行取得 License Key；水印与授权校验不得遮蔽。
- **three.js**：MIT。
- 其余 npm / PyPI 依赖：MIT、BSD、Apache-2.0、PSF 等宽松许可。

---

## 5. 变更记录

- **2026-12-12（第二次）**：`LICENSE` 全文替换为 FSF 官方 AGPL-3.0 原文（661 行）。此前版本中的许可文本存在改写——前言、第 14 节与附录被改写，章节编号被 Markdown 格式化器全部改成 `1.`——没有任何人有权修改许可证正文，故一并更正。条款实质不变，此后以官方原文为准。
- **2026-12-12**：本文件从 `LICENSE` 中拆出。`LICENSE` 回归纯 AGPL 正文，使 GitHub 能正确识别为 `AGPL-3.0`；权属叙事与商标条款移入本文件，条款内容未变。
