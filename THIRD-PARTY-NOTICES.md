# THIRD-PARTY-NOTICES · 第三方组件与服务声明

本项目的自有代码以 AGPL-3.0 发布（见 LICENSE）。本文件列明仓库中随包分发、或运行时对接的第三方组件及其许可条件。**这些组件不适用本项目的 AGPL 授权，按其各自条款分发与使用。**

Our own code is released under AGPL-3.0 (see LICENSE). The third-party components bundled with, or called by, this repository are listed below and **remain governed by their own licence terms; the AGPL grant does not cover them.**

---

## 1. 随包分发的组件 / Bundled components

| 组件 | 用途 | 许可 | 合规说明 |
| --- | --- | --- | --- |
| **tldraw SDK 5.1.1** | 协作白板 / 探索画布 | tldraw Inc. source-available 商业许可（**非开源**） | 生产环境使用需 License Key，由部署方依其条款自行取得（安装包不内置；开发/测试场景留空时画布照常显示其自带提示）。本项目完整保留其水印与授权校验，不作任何遮蔽；许可原文随包：`frontend/public/THIRD-PARTY-NOTICES/tldraw-LICENSE.md`、`frontend/dist/THIRD-PARTY-NOTICES/tldraw-LICENSE.md`。条款页：https://tldraw.dev/license |
| **three.js** | AI 生成的 3D 互动场景 | MIT | 许可随包：`frontend/dist/THIRD-PARTY-NOTICES/three-LICENSE.md` |
| 前端其余 npm 依赖（react、react-dom、react-router-dom、antd、@ant-design/icons、@ant-design/colors、monaco-editor、@monaco-editor/react、katex、rehype-katex、rehype-raw、remark-gfm、remark-math、react-markdown、recharts、zustand、axios、i18next、react-i18next、i18next-browser-languagedetector、i18next-http-backend） | UI / 渲染 / 状态 | MIT 或 BSD-3-Clause | 与 AGPL-3.0 兼容；版本清单见 `frontend/package.json` 与 `frontend/package-lock.json` |
| 后端 Python 依赖（fastapi、starlette、uvicorn、websockets、httpx、requests、PyJWT、bcrypt、python-dotenv、python-multipart、PyPDF2、python-docx、openpyxl、latex2mathml、mathml2omml、matplotlib、pillow、feedparser、dashscope、chromadb 等） | 服务端能力 | MIT / BSD / Apache-2.0 / PSF 系宽松许可 | 版本约束见 `requirements.txt`，以各包 PyPI 声明为准 |
| └ 特别注明：**resvg_py** | SVG 栅格化（试卷/题库导出的配图 → PNG，2026-12-23 起） | 绑定层 **MIT**；内置 resvg/usvg 为 Apache-2.0 OR MIT，tiny-skia 为 BSD-3-Clause | 以 pip 轮子（resvg-py）安装，Rust 侧静态编入单个扩展模块，未拷贝其源码；缺失时自动降级到 svglib（BSD 类许可） |
| └ 特别注明：**Python 3.11.9 embeddable**（桌面版内置解释器） | 桌面版「代码练习」的 Python 运行时（`resources\python-embed\`） | **PSF License Agreement（PSF-2.0）** | 官方原版二进制随桌面安装包分发，未修改其代码；仅裁去 ssl / sqlite / decimal 等本应用用不到的扩展文件。许可：https://docs.python.org/3/license.html |

## 2. 运行时服务依赖（不随包分发任何代码）/ Runtime services (no code redistributed)

- **OpenMAIC** — 清华大学 THU-MAIC 团队项目（https://github.com/THU-MAIC/OpenMAIC ，**MIT License**）。
  「互动课堂」外部引擎插件仅凭访问码调用其官方云端接口（https://open.maic.chat ）；插件默认关闭，关闭态不发出任何外部请求，日额度与并发对齐上游政策。**本仓库不包含、也不再分发 OpenMAIC 的任何源码或构建产物**；云端生成的课堂正文/课件的导入与使用遵循上游服务条款，产物权属按上游条款约定。
- **阿里云 DashScope、DeepSeek 开放平台、本地 Ollama** — 仅作 API 服务或本地引擎在运行时调用，不捆绑其代码。

## 3. 历史组件 / Historical

- **twemoji**（代码 MIT；表情图案为 Twitter, Inc. 作品，**CC-BY 4.0**）— v9.4.0 起已从依赖中移除；此前版本经 CDN 渲染的表情图案版权归 Twitter, Inc.，依 CC-BY 4.0 署名。
- **cairosvg**（**LGPL-3.0-or-later**，依赖 reportlab/svglib BSD 类许可）— 曾用于试卷导出 SVG 栅格化；2026-12-23 起已从依赖中移除并改用 resvg_py（它在 Windows 上还要系统 libcairo-2.dll，源码部署缺此 DLL 会让导出 500）。历史版本以 pip 独立库动态导入、未拷贝其源码。

## 4. 素材与数据 / Content and data

- 本仓库**不含任何教材、课件、图书、音视频等第三方内容**。知识库文件（kb_files/）、题库配图（question_media/）、对话附件（chat_assets/）、云端课堂归档（openmaic_assets/）等均为部署方自有的运行数据，已列入 .gitignore，不随仓库分发，其版权与合规由部署方负责。

---

如本清单有遗漏或上游条款变更，以各组件官方发布的许可文本为准。欢迎开 Issue 指正。
