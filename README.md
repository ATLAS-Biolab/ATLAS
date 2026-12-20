<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="web/public/logo-dark.png" />
  <source media="(prefers-color-scheme: light)" srcset="web/public/logo.png" />
  <img alt="ATLAS" src="web/public/logo.png" width="220" />
</picture>

<h3>面向科学研究的开源智能体平台</h3>

<p>
  <strong>把项目文件、隔离科研沙箱、Skills 方法学、MCP 连接器、SSH / HPC 异构算力与自主接入的多厂商大模型，收敛进同一个可追溯、可扩展的开放工作台。让每一个实验室，都能拥有自己的 AI 科研平台。</strong>
</p>

<p>
  <img alt="License" src="https://img.shields.io/badge/License-Apache_2.0-1f6feb?style=flat-square" />
  <img alt="Python" src="https://img.shields.io/badge/Python-3.12%20%7C%203.13-3776ab?style=flat-square" />
  <img alt="Frontend" src="https://img.shields.io/badge/Web-Vue_3_%2B_TypeScript-42b883?style=flat-square" />
  <img alt="Backend" src="https://img.shields.io/badge/Backend-FastAPI_%2B_SSE-009688?style=flat-square" />
  <img alt="Architecture" src="https://img.shields.io/badge/Architecture-Hexagonal_%2B_Contract--First-0f5d57?style=flat-square" />
  <img alt="Extensibility" src="https://img.shields.io/badge/Extensions-Skills_%7C_MCP_%7C_SSH_%7C_HPC-6e40c9?style=flat-square" />
</p>

<p>
  <a href="#为什么需要-atlas">为什么需要 ATLAS</a> ·
  <a href="#核心能力全景">核心能力全景</a> ·
  <a href="#实战演示以药物研发垂直场景为例">实战演示</a> ·
  <a href="#系统架构与目录概览">系统架构</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#完整使用指南">使用指南</a> ·
  <a href="#扩展与二次开发">扩展开发</a> ·
  <a href="#默认配置与安全基线">安全基线</a>
</p>

</div>

---

> **开源定位与开放架构**：ATLAS 是一个**学科中立、可完全自托管**的开源科研智能体平台，无论是 **Biotech 公司内部研发平台、高校与科研院所私有化部署平台**，还是独立的跨学科课题组，都可以将它完整运行在自有服务器或内网环境中。团队可**自主接入 10+ 主流大模型厂商、私有模型网关或个人 API Key（BYOK）**，按需装配隔离沙箱、MCP 服务、自有 SSH GPU 主机、HPC 集群与领域扩展能力，数据与凭据全程可控。

---

## 为什么需要 ATLAS？

过去十年，科学研究的瓶颈早已从“能否获取信息”转移到了“**如何把分散的知识、数据、脚本、算力与实验判断组织成一条可验证、可复现的闭环工作流**”。

通用聊天机器人擅长回答单轮问题，但真正进入科研现场，几乎每个课题组都会撞上五堵结构性高墙：

| 科研现场的真实痛点 | 传统工具 / 通用聊天框的局限 | ATLAS 的系统解法 |
|---|---|---|
| **数据、文献、代码与结论彼此割裂** | 原始数据躺在本地目录、文献散在浏览器、脚本跑在终端、讨论留在聊天软件，回看一份图表或结论时，很难找回当时的输入文件与分析过程 | **项目制科研工作台**：以课题为单位统一管理研究对话、原始数据、脚本、团队共享区与可复现快照；在对话中用 `@` 直接指定分析材料，分屏对照数据与报告，每一步结论皆有源可查 |
| **复杂科研任务链条长、越分析越跑偏** | 多轮读表、清洗、建模、画图之后，普通对话助手容易忘记早期约束、遗漏关键中间结果，想换一种假设对比也只能推倒重来 | **长程科研编排引擎**：自动压缩历史上下文并完整留档长输出结果，支持从任意节点开启对话分支、修改输入原位重跑，让多步骤深度分析连贯可控、不同实验方案一目了然 |
| **多用户代码执行与凭据高危** | 直接在宿主机裸跑脚本或把 API Token 暴露给执行环境，一次越权或异常命令即可危及整机 | **科研级隔离沙箱 + 凭据代理机制**：每次脚本执行都在独立的受控科研容器中运行，与宿主机及其他成员工作区严格隔离；外部服务凭据在容器外动态注入，密钥始终不进入执行环境 |
| **课题组方法学随人流失** | 资深研究者积累的数据质控标准、绘图规范与分析 SOP 停留在口耳相传，难以复用和审查 | **内置 Skills 技能系统**：将课题组的分析规范、质控标准与成熟脚本沉淀为可版本管理的技能包，支持按需加载、跨项目复用与从探索对话一键提炼，让科研方法学持续积累传承 |
| **工具、模型与算力彼此孤岛** | 实验室 GPU 工作站、Slurm/HPC 集群、MCP 外部数据库、企业知识库与不同大模型厂商各自为战 | **统一协议扩展底座**：原生支持 MCP、标准化插件包、自有 SSH 算力主机、可插拔 HPC 接口与多厂商大模型路由 / BYOK |

**ATLAS 的目标不是再造一个聊天界面，而是为 Biotech 研发团队、高校重点实验室、科研院所与每一位研究者，交付一套可以装进自己服务器、按学科自由生长的开源科研智能体平台。**

---

## 核心能力全景

ATLAS 由八个正交、可按需组合的核心能力模块构成，兼顾开箱即用与面向不同学科的深度扩展。

### 1. 智能体编排底座与可嵌入运行时

面向长程科研任务设计的多轮推理与执行内核，让智能体真正具备“规划—执行—验证—迭代”的闭环能力：
- **可控的多轮工具协作**：读操作自动并发提速，写文件与外部提交按序执行并配合角色权限与人工审批确认，关键科研决策始终掌握在研究者手中。
- **长程上下文稳态治理**：对话变长时自动压缩历史并保留工具调用逻辑完整，超大执行日志自动落盘留档以防冲爆上下文；支持从任意节点创建**会话分支**或修改输入**原位重跑**，方便对比不同实验假设。
- **专家子代理分工与异步唤醒**：可将资料调研、数据分析、结果复核等子任务委托给独立配置的专家角色；提交耗时远端计算后无需干等，任务完成自动唤醒原会话续推分析。
- **无头嵌入式运行时**：无需启动 Web 服务，即可在自有 Python 脚本、批量评测流水线或机构内部应用中直接嵌入同一套智能体内核。

### 2. 科研级隔离沙箱与凭据代理

专为多用户科研代码执行与外部连接器设计的安全运行环境：
- **多用户强隔离**：所有代码与分析脚本默认在独立、资源受限的隔离科研容器中运行，Web 服务与容器引擎解耦，保护宿主机及各成员工作区数据互不越权；无 Docker 环境下亦可按需切换轻量模式顺畅使用对话与文件管理。
- **开箱可用的基础科研环境**：统一沙箱镜像预置 Python 3.13（含常用数值计算、数据分析、统计建模与科研绘图库）与 Node.js 22，并支持团队按学科自行扩展专用科学包。
- **容器外凭据保护机制**：当连接器脚本访问飞书等外部服务时，执行容器内仅持有占位符，由容器外的凭据代理校验目标主机后动态注入真实授权令牌，防止敏感密钥在代码执行层泄露。

### 3. MCP 协议与标准化插件包

开放的工具与外部系统连接层，让实验室已有工具链快速融入智能体工作流：
- **原生支持 MCP 生态**：通过资源中心即可接入远端 HTTP / SSE MCP 服务（如文献数据库、实验记录系统、数据仓库与仪器接口），并支持运维白名单放行的本地 MCP 进程。
- **海量工具按需发现**：面对数十个外部服务与上百个工具，智能体按当前问题动态检索并调用，既能持续拓展能力边界，又不浪费大模型上下文。
- **可移植插件包**：将外部服务的接口定义、鉴权表单、使用说明与配套脚本打包成单一可审计单元；开箱预置 **飞书** 与 **ima** 连接器，由用户按需授权开启。

### 4. 自有 SSH GPU 主机与可插拔 HPC 集群

打通本地交互探索与重型算力集群之间的最后一公里：
- **直连实验室自有算力（BYO SSH）**：在网页「主机」页绑定课题组已有的 Linux 工作站、GPU 服务器或 Slurm 登录节点（凭据加密保存、支持内网网段白名单），智能体即可自主完成大文件同步、远程执行、异步作业提交与结果回拉。
- **面向机构超算的可插拔 HPC 接口**：提供标准化计算服务接入协议，无需改动平台内核即可对接 Slurm / K8s 或机构自建计算门户，并在左侧计算面板实时巡检作业概览、日志与输出文件。

### 5. Skills 渐进式技能系统

让科研方法学、数据质控规则与团队分析规范变成可复用的组织资产：
- **结构化封装与按需加载**：每个 Skill 以易读的 Markdown 指南为核心，可附带分析脚本、参考标准与报告模板；仅在命中对应研究任务时按需载入，兼顾高一致性与低 Token 消耗。
- **多层级管理与版本追溯**：支持平台内置、个人私有与项目共享等多层技能管理，保留完整修订历史与一键回滚能力。
- **从对话直接沉淀技能**：内置技能创建助手，当你在项目中跑通一套数据分析或图表生成流程后，在输入框通过 `@` 呼出即可将其提炼、校验并发布为长期复用的个人或团队技能。

### 6. 多模型路由枢纽与个人密钥（BYOK）

统一、稳健且完全自主可控的大模型接入中心：
- **自主接入主流厂商与私有网关**：原生适配 DeepSeek、Kimi、Qwen、Doubao、MiMo、Tencent、MiniMax 以及 OpenAI、Anthropic、Google Gemini 等主流生态，并支持通过自定义服务地址无缝指向企业或高校自建模型网关。
- **团队共享与个人密钥并存**：既支持管理员统一提供团队模型，也支持开启个人密钥（BYOK），让每位研究者在个人页加密配置自己的 API Key、互不干扰。
- **稳健路由与用量审计**：提供单会话模型锁定、故障自动降级、原生图文多模态分析（支持为纯文本模型配置辅助视觉理解）、可选生图接入以及透明可核对的 Token 用量统计。

### 7. 个人科研助手与 Dream 后台整理

面向多课题并行的跨项目科研总管与受控长期记忆：
- **跨项目全局复盘**：在个人助手页汇总多条研究线进展、回查历史讨论与原始依据，并可在人工逐项确认后直接新建项目或向指定项目派发新研究任务。
- **Dream 后台整理引擎**：按需在后台静默整合长期科研偏好与未闭环实验线索，主动推送带溯源链接的跨项目提醒，每次记忆更新前均自动备份并支持随时在设置中启停。

### 8. 项目制科研工作台、多模态专业预览与治理后台

把讨论、数据、计算与成果展示融合为一体的现代科研协作空间：
- **清晰的项目协作边界**：每个项目拥有成员独立工作区与团队共享发布区，支持角色权限邀请、大文件断点续传与目录一键打包下载。
- **原生科研多模态分屏预览**：右侧对话与中间多标签预览同屏联动，原生覆盖 Markdown（含数学公式、Mermaid 流程图与一键导出 PDF）、沙箱化交互式 HTML 图表、3D 分子结构（Mol\*）、可选 2D 化学编辑器（Ketcher）、生物序列、数据表格、PDF、Office 文档与代码高清预览。
- **可复现分享与团队运维后台**：支持将关键分析过程冻结为只读对话快照分享给合作者或审稿人；内置管理后台可在线配置注册审批、默认模型、存储配额、运行监控与安全基线检查。

---

## 实战演示：以药物研发垂直场景为例

> **关于演示场景的说明**：ATLAS 开源内核保持完全学科中立。下面六组均录制自**真实运行的 ATLAS 实例**，从通用平台底座出发，完整呈现挂载科研沙箱、结构化预览扩展、预置插件连接器与可插拔 HPC 后端后，平台在**计算药物研发（EGFR 酪氨酸激酶抑制剂发现，基于公开 PDB `1M17` 与已上市参考化合物集）**中的端到端实战体验。同一套底座机制无需修改平台内核，即可迁移至材料科学、地球物理、生物信息、金融量化或任意数据密集型科研领域。
>
> **开源版开箱边界与按学科定制说明**（部署前请知悉）：
> - **HPC 后端与学科资源目录需按需接入**：开源版内置 `HpcClient` 扩展协议、作业巡检面板、自动唤醒机制与资源目录框架，**不含**演示中的 `Fpocket+P2RANK`、`ADMET-AI` 等药物研发具体计算服务与私有生物数据库目录；团队需结合自身集群（Slurm / K8s / 自建计算服务）通过 `atlas.hpc_clients` 与资源目录 YAML 自行实现和装配（已有 SSH GPU / Slurm 节点也可直接使用内置「**主机**」功能免开发直连）。
> - **科研沙箱镜像支持按学科定制**：默认镜像（`deploy/sandbox/Dockerfile`）内置通用 Python 3.13 科学栈与 Node.js 22；演示中的 RDKit 等垂直学科库，可按「[指南 2](#指南-2检查与扩展科研沙箱环境)」加入依赖清单后重新构建镜像。
> - **2D 化学编辑器按需拉取**：3D 结构预览（Mol\*）开箱即用；演示中的 Ketcher 2D 化学编辑器与输入框快捷入口属于可选组件，可按「[指南 6](#指南-6可选化学编辑器ketcher-2d与模型高级配置)」一行脚本拉取并启用。
> - **模型与外部连接器自主接入**：预置 10+ 大模型厂商适配、联网搜索适配及飞书 / ima 插件包框架，由团队在 `.env` 或研究者在「模型 → 配置个人模型」/「插件」页填入自有密钥与授权后启用。

### 1. 通用科研工作台全景（项目 · `@` 引用 · Skills · 资源 · BYO SSH · 多模型）

> **解决什么问题**：展示药物研发之外的**通用科研基础设施全貌**——从多项目管理、输入框 `@` 实时检索并引用工作区文件与技能、**Skills 技能中心**（内置技能创建助手与自定义科研 SOP）、**科学资源与工具目录**、**直连实验室自有 SSH GPU 集群**，到支持多厂商路由与个人密钥（BYOK）的**统一模型枢纽**。

<div align="center">
  <img src="docs/assets/demo-platform-capabilities.gif" alt="ATLAS 通用科研工作台全景：项目管理、@引用、Skills、资源中心、BYO SSH 主机与多模型配置" width="920" />
</div>

### 2. 自主科研分析、绘图与交互式报告交付

> **解决什么问题**：把“跑完实验脚本”到“拿出可直接汇报或归档的科研交付物”之间的数小时手工排版压缩为一次闭环会话。智能体在隔离沙箱中读取真实计算产物，自动绘制出版级多子图化学空间与 ADMET 帕累托前沿分析图，并在工作台内直接交付带 **KPI 指标卡、实时交互式 Chart.js 雷达图与风险柱状图**的沙箱化 HTML 评估报告，以及带 **Mermaid 计算流程图、LaTeX 公式与一键导出 PDF** 的 Markdown 技术报告。

<div align="center">
  <img src="docs/assets/demo-report-generation.gif" alt="ATLAS 自主科研绘图、Chart.js 交互式 HTML 报告与 Markdown/Mermaid 报告预览演示" width="920" />
</div>

### 3. HPC 计算任务调度、作业详情巡检与结果追踪

> **解决什么问题**：无需手写集群作业脚本或手动轮询状态。研究者只需用自然语言提出科学问题，智能体自主在沙箱完成受体结构预处理，并并行调度云端 `Fpocket+P2RANK` 与 `ADMET-AI` 任务；左侧「**计算 → HPC**」面板实时追踪异步作业状态，点击任意作业卡片即可弹出详情视图逐一巡检 **概览参数、运行日志与产物文件**；作业完成后由后台自动唤醒机制触发智能体拉回原始结果，分屏核验 `predictions.csv` 预测表并联动三维复合物视图完成评估。

<div align="center">
  <img src="docs/assets/demo-hpc-compute.gif" alt="ATLAS 云端 HPC 算力调度、作业概览/日志/文件详情巡检与 ADMET-AI、Fpocket+P2RANK 联合评估演示" width="920" />
</div>

### 4. 专业分子结构可视化（Mol\*）、RDKit 卡片与 2D 化学编辑（Ketcher）

> **解决什么问题**：告别在 PyMOL、ChemDraw、Jupyter 与聊天窗口之间反复切屏。ATLAS 在同一分屏工作台中整合了 **Mol\* 三维分子结构渲染**（支持轨道旋转、ATP 结合口袋缩放、氨基酸序列轨联动与结构面板切换）、**沙箱 Python / RDKit 出版级 2D 构效关系卡片生成**，以及可选的 **Ketcher 2D 化学结构编辑器**（直接打开 `.mol` / `.sdf` 编辑分子结构并一键发送回对话继续迭代）。

<div align="center">
  <img src="docs/assets/demo-molecule-workbench.gif" alt="ATLAS Mol* 3D 结构交互、RDKit 分子网格与 Ketcher 2D 化学编辑器演示" width="920" />
</div>

### 5. 飞书与外部知识库连接（插件脚本 + 容器外凭据代理）

> **解决什么问题**：打通外部团队知识库与科研工作台的“最后一公里”，同时守住**凭据绝不进入执行容器**的安全红线。在「**插件**」中心授权并启用预置 **飞书** 插件包后，智能体自动加载配套技能并在隔离沙箱内执行封装脚本（外部请求经凭据代理在容器外校验并注入 OAuth 令牌），读取课题组周会纪要与成药性筛选 SOP，交叉核验本地工作区 HPC 预测结果，再将结构化达标核查报告一键回写生成飞书云文档并在右侧分屏同步预览。

<div align="center">
  <img src="docs/assets/demo-plugin-feishu.gif" alt="ATLAS 飞书插件授权配置、沙箱脚本调用凭据代理读写飞书云文档与本地工作区联动演示" width="920" />
</div>

### 6. 个人科研助手与 Dream 后台整理：跨项目总结、主动洞察与审批建项

> **解决什么问题**：解决多课题并行时“进展分散、经验失联、重复踩坑”的长期记忆困境。后台 **Dream** 整理机制静默梳理多个项目的历史记录，沉淀个人科研记忆与未闭环事项，在侧边栏「**助手**」点亮未读红点并主动推送带可点击溯源链接的跨项目风险洞察；研究者可在助手页一键汇总全部项目进展，并在**人机协同审批抽屉**中逐项确认新建项目与派发首轮研究任务，同时可在「设置 → 通用 → 助手后台整理（Dream）」随时自主启停。

<div align="center">
  <img src="docs/assets/demo-assistant-dream.gif" alt="ATLAS 个人科研助手与 Dream 主动洞察、跨项目总结、审批新建项目并派发任务及 Dream 设置演示" width="920" />
</div>

---

## 系统架构与目录概览

ATLAS 采用清晰分层的六边形架构，将前端工作台、Web 服务、核心智能体引擎与外部模型/算力边界解耦，便于独立演进与按需扩展：

```mermaid
flowchart TB
    subgraph Entry["1. 交互与接入层"]
        Web["Web 科研工作台（项目管理 · 多模态预览 · 个人助手 · 治理后台）"]
        SDK["Headless Runtime（嵌入式 Python 运行时）"]
    end

    subgraph Service["2. 服务与安全边界层"]
        Gateway["API 网关与实时事件流"]
        Guard["多用户鉴权 · 角色权限 · 人工审批 · 凭据加密"]
    end

    subgraph Kernel["3. 智能体领域内核"]
        Orch["多轮编排与子代理协作引擎"]
        Memory["长会话治理 · 分支重跑 · Dream 记忆"]
        Registry["统一能力层（工具 · Skills · MCP · 插件 · 角色）"]
    end

    subgraph Infra["4. 可插拔基础设施层"]
        Model["大模型与多模态（多厂商 / 私有网关 / BYOK）"]
        Compute["执行与算力（隔离沙箱与凭据代理 / SSH / HPC）"]
        Ecosystem["外部生态（MCP 服务 / 知识库插件 / 联网检索）"]
        Storage["数据与存储（关系数据库 / 项目工作区 / 可选缓存）"]
    end

    Web --> Service
    Service --> Kernel
    SDK --> Kernel
    Kernel --> Infra
```

### 仓库结构速览

| 路径 | 职责 |
|---|---|
| `core/` | 独立于 Web 框架的智能体领域内核（编排、消息与压缩、工具、权限、认证、项目、会话、存储与迁移、Skills、资源、插件、Dream 记忆与 Headless 运行时） |
| `apps/web_api/` | FastAPI 后端服务层（REST 接口、SSE 实时事件流、会话鉴权与依赖装配） |
| `apps/sandbox_runner/` | 本地隔离科研沙箱调度服务与容器外凭据代理 |
| `deploy/`、`Dockerfile`、`docker-compose.yml` | 全套容器编排（`api` / `sandbox-runner` / `web`）、Nginx 反代配置与统一科研沙箱镜像构建文件（Python 3.13 + Node.js 22） |
| `web/` | Vue 3 / Pinia / Vite / TypeScript 前端科研工作台与专业预览组件 |
| `contracts/` | 覆盖前后端 API、事件流、资源与插件包的 JSON Schema 契约定义 |
| `config/` | 默认配置、多厂商模型目录、生图目录与沙箱科学包清单 |
| `plugins/official-connectors/` | 预置的飞书与 ima 插件连接器包及配套脚本 |
| `scripts/` | 管理员初始化、密钥轮换、契约与国际化校验、Ketcher 拉取等运维脚本 |
| `tests/` | 单元测试、场景集成测试、契约校验与安全回归测试套件 |

---

## 快速开始

所有命令均在仓库根目录执行。提供**两种启动方式**：
- **方式一 · Docker Compose 一键启动（推荐）**：完整支持 **Linux / macOS / Windows（Docker Desktop）**，无需在本机手动配置 Python 或 Node.js 环境。
- **方式二 · 源码本地运行（适合二次开发）**：支持 **Linux / macOS**；**Windows 请在 WSL2（Ubuntu）+ Docker Desktop 中运行**（后端文件隔离机制依赖 POSIX 内核原语，请勿在原生 Windows PowerShell / CMD 中直接运行后端 Python）。

---

### 方式一：Docker Compose 一键启动（推荐 · Linux / macOS / Windows）

只需安装 **Docker Engine + Compose v2（Linux）** 或 **Docker Desktop（macOS / Windows）**，一条编排命令自动构建并串联科研沙箱镜像、`sandbox-runner`、后端 `api` 与 Nginx 前端 `web`（数据持久化在独立卷 `atlas_data` 中，升级重建不丢数据）。

#### 第 1 步：生成 `.env` 密钥并按需配置大模型

仅首次安装运行，自动为 `ATLAS_ENCRYPTION_KEY`、`ATLAS_AUTH_CSRF_SECRET`、`ATLAS_SANDBOX_TOKEN` 生成 3 段互不相同的 64 位随机密钥（不会覆盖已有 `.env`）：

**Linux / macOS / WSL2：**

```bash
umask 077
python3 - <<'PY'
from pathlib import Path
import secrets

text = Path(".env.example").read_text(encoding="utf-8")
for key in ("ATLAS_ENCRYPTION_KEY", "ATLAS_AUTH_CSRF_SECRET", "ATLAS_SANDBOX_TOKEN"):
    line = key + "=\n"
    assert text.count(line) == 1
    text = text.replace(line, key + "=" + secrets.token_hex(32) + "\n")
with open(".env", "x", encoding="utf-8") as f:
    f.write(text)
PY
```

**Windows PowerShell（无需安装 Python，直接生成无 BOM UTF-8 `.env`）：**

```powershell
if (Test-Path .env) { throw ".env already exists" }
$t = Get-Content .env.example -Raw
foreach ($k in 'ATLAS_ENCRYPTION_KEY','ATLAS_AUTH_CSRF_SECRET','ATLAS_SANDBOX_TOKEN') {
  $b = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
  $hex = ([BitConverter]::ToString($b) -replace '-','').ToLower()
  $t = $t -replace "(?m)^$k=\r?$", "$k=$hex"
}
[IO.File]::WriteAllText((Join-Path $PWD '.env'), $t, [Text.UTF8Encoding]::new($false))
```

接着按需在 `.env` 中接入大模型（两种方式可二选一或同时启用）：
- **方式 A · 团队 / 平台共享模型**：在 `.env` 中默认已启用的 7 家厂商之一（`ATLAS_LLM_DEEPSEEK_API_KEY`、`ATLAS_LLM_KIMI_API_KEY`、`ATLAS_LLM_QWEN_API_KEY`、`ATLAS_LLM_DOUBAO_API_KEY`、`ATLAS_LLM_MIMO_API_KEY`、`ATLAS_LLM_TENCENT_API_KEY`、`ATLAS_LLM_MINIMAX_API_KEY`）的 `=` 后直接填入 API Key；如需接入企业/高校私有模型网关，同步设置对应的 `ATLAS_LLM_<ID>_BASE_URL`。
- **方式 B · 个人自主配置密钥（BYOK）**：保持 `.env` 中模型 Key 留空即可直接启动，登录后每位成员可在网页「**模型 → 配置个人模型**」中加密保存本人 API Key。

#### 第 2 步：构建并启动全部服务

```bash
docker compose up -d --build
```

> - **国内网络加速**：可在命令前加 `USE_CN_MIRROR=1`（PowerShell 先执行 `$env:USE_CN_MIRROR="1"`）自动使用国内镜像源；如需在镜像中顺带拉取 Ketcher 2D 化学编辑器，加 `FETCH_KETCHER=1`。
> - **自定义访问端口**：默认监听 `8080`，如需修改（例如 `3000`），设置环境变量 `ATLAS_WEB_PORT=3000`。

#### 第 3 步：初始化首位管理员并访问

```bash
docker compose exec api python scripts/ensure_admin.py
```

完成后：
- 浏览器访问 **<http://127.0.0.1:8080>**，使用刚创建的管理员账号登录即可开始科研协作。
- 访问 **<http://127.0.0.1:8080/readyz>**，应返回 `200 OK`（`database: ok`、`sandbox: ok`）。
- 常用维护命令：查看日志 `docker compose logs -f api`；停止服务 `docker compose down`（不删数据卷）；更新代码后重建 `docker compose up -d --build`。

---

### 方式二：源码本地运行（适合二次开发 · Linux / macOS / Windows WSL2）

> **系统说明**：源码本地运行支持 **Linux 与 macOS**；**Windows 请在 WSL2（Ubuntu）+ Docker Desktop 中运行**。默认使用全新 SQLite 数据库与本地 Docker 隔离沙箱（无 Docker 环境的轻量启动方式见下方折叠说明）。

#### 环境准备

- **Python `3.12` 或 `3.13`**、**Node.js `22` 或 `24`**（附带 npm）
- **Docker Engine / Docker Desktop**（默认模式运行代码与插件脚本需要；仅体验对话和文件管理可跳过）
- 可选安装 `uv` 以通过 `uv.lock` 精确复现依赖

#### 第 1 步：安装后端依赖并构建科研沙箱镜像

```bash
# 确保 python3 为 3.12 或 3.13（可用 python3 --version 确认）
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[web-api,sandbox-runner]'

# 如需同时启用外部 MCP 或 PostgreSQL，可改为：
# python -m pip install -e '.[web-api,sandbox-runner,mcp,postgres]'

# 构建统一科研沙箱镜像（内置 Python 3.13 + Node.js 22）
docker build -t atlas-sandbox:latest -f deploy/sandbox/Dockerfile .
```

#### 第 2 步：生成 `.env` 密钥并配置大模型

执行上方「方式一 · 第 1 步」的 Linux / macOS / WSL2 命令生成 `.env`（如已生成则跳过），并按需在 `.env` 中填入大模型 Key 或留空使用网页端个人密钥（BYOK）。

#### 第 3 步：初始化管理员并启动全部服务

**终端 1 — 初始化数据库与首位管理员，随后启动沙箱侧车（`127.0.0.1:8010`）：**

```bash
source .venv/bin/activate
python scripts/ensure_admin.py
python -m uvicorn apps.sandbox_runner.app:create_app --factory --host 127.0.0.1 --port 8010
```

> Linux 裸机以非 root 普通用户直接启动 `sandbox-runner` 时，如遇容器内工作区写入权限受限，可在启动命令前加上 `ATLAS_SANDBOX_UID=$(id -u) ATLAS_SANDBOX_GID=$(id -g)`。

**终端 2 — 启动后端 API（`127.0.0.1:8000`）：**

```bash
source .venv/bin/activate
python -m uvicorn apps.web_api.app_factory:create_app --factory --host 127.0.0.1 --port 8000
```

**终端 3 — 启动前端工作台（`127.0.0.1:5173`）：**

```bash
cd web
npm ci
npm run dev -- --host 127.0.0.1 --strictPort
```

全部启动后：
- 浏览器访问 **<http://127.0.0.1:5173>**，使用刚创建的管理员账号登录即可开始科研协作。
- 访问 **<http://127.0.0.1:8000/readyz>**，应返回 `200 OK`（`database: ok`、`sandbox: ok`）。

<details>
<summary><strong>没有 Docker？点击查看轻量模式快速启动（纯对话与文件管理）</strong></summary>

如果本机暂未安装 Docker，只需安装核心依赖，**仍需先执行上方「第 1 步」生成 `.env` 密钥并配置模型接入**，再关闭沙箱即可直接运行（此时 `/readyz` 同样返回就绪状态）：

```bash
# 1. 创建虚拟环境并仅安装核心后端依赖（跳过 docker build 与 sandbox-runner）
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[web-api]'

# 2. 先按上方命令生成 .env（确保已写入 ATLAS_ENCRYPTION_KEY 与 ATLAS_AUTH_CSRF_SECRET），
#    并将 .env 中的 ATLAS_CONTAINER_RUNTIME=sandbox 改为 disabled（或下方启动时前缀覆盖）：
# ATLAS_CONTAINER_RUNTIME=disabled

# 3. 初始化管理员并直接启动 API
python scripts/ensure_admin.py
ATLAS_CONTAINER_RUNTIME=disabled python -m uvicorn apps.web_api.app_factory:create_app --factory --host 127.0.0.1 --port 8000
```

随后按上方终端 3 启动前端即可访问 `http://127.0.0.1:5173`。如需使用全新 PostgreSQL，请参见 [配置说明](docs/CONFIGURATION.md#postgresql-初始化)。

</details>

---

## 完整使用指南

启动服务并登录后，推荐按以下六个循序渐进的实践路径，逐步解锁 ATLAS 的全部科研生产力：

### 指南 1：创建科研项目、管理资料并用 `@` 精准引用

1. 在左侧导航进入「**项目**」，点击右上角「**+ 新建项目**」，按具体研究课题创建独立工作空间。
2. 进入项目工作台后，点击左侧「**上传文件**」上传实验数据表（CSV / XLSX）、文献笔记（Markdown / PDF）、结构文件（PDB / CIF / SDF）或代码脚本（支持大文件分片上传）。
3. 在底部对话输入框中输入 **`@`**，即可统一模糊检索并引用当前工作区的文件、目录、已启用的技能、科学资源或专家子代理，插入结构化引用胶囊。智能体将严格基于你引用的原始材料开展分析，并在回复中保留可点击核对的溯源信息。
4. 点击工作区任意文件即可在中间分屏舞台实时预览；重要阶段性对话可通过右上角分享按钮生成**只读对话快照（`/s/<token>`）**发给合作者复核。

### 指南 2：检查与扩展科研沙箱环境

完成“快速开始”后，智能体即可通过 `python`、`bash` 与 `package_list` 工具在隔离容器中执行分析或运行连接器脚本：
- 运行分析前，可让智能体调用 `package_list` 核对当前沙箱内的 Python 包清单与版本。
- 如需限制计算容器完全断网，可在 `.env` 中设置 `ATLAS_SANDBOX_NETWORK_MODE=none`（注意：依赖外网的插件连接器需要保持默认 `bridge` 网络）。
- 如需补充学科专用库（如 RDKit、BioPython、PyTorch CPU 等），更新 `deploy/sandbox/Dockerfile`、`config/runtime-python-packages.yaml` 与 `deploy/sandbox/requirements.lock` 后重新执行 `docker build` 即可生效。

### 指南 3：沉淀与复用科研方法学（Skills 技能系统）

1. **把一次成功探索固化成团队 SOP**：在项目工作台里跑通一套数据分析、图表绘制或评审流程后，在输入框键入 **`@skill-creator`**（或输入 `@` 选择「技能创建器」），告诉智能体希望固化哪些步骤、参数与输出规范。智能体会自动起草 `SKILL.md` 与配套脚本、执行格式与安全校验，并原子发布到你的个人技能库。
2. **跨项目调用与版本管理**：进入左侧「**技能**」页，可随时启停、查看正文、对比历史版本或从本地导入标准 Markdown 技能包；在其他项目会话中输入 **`@`** 选择对应技能即可立即启用，也可让智能体在合适任务中自动发现加载。

### 指南 4：接入 MCP 外部服务与飞书 / ima 知识库连接器

- **接入远端 MCP 服务**：
  1. 在后端虚拟环境安装 MCP 支持：`python -m pip install -e '.[mcp]'` 并重启 API。
  2. 进入左侧「**资源**」页添加远端 HTTP / SSE MCP 服务（填写服务地址与 API Key / OAuth 配置，凭据加密存储）；如需在受控内网访问私有 MCP 地址，请在 `.env` 显式配置 `ATLAS_MCP_ALLOW_PRIVATE_URLS=true`。
  3. 绑定后，智能体即可动态检索并安全调用远端工具。
- **启用预置连接器（飞书 / ima）**：
  1. 仓库默认预置 `feishu` 与 `ima` 插件包，启动后自动出现在左侧「**插件**」页（默认关闭）。
  2. 确保本地 `sandbox-runner` 已启动（凭据出站代理默认开启），在「**插件**」页按指引完成授权或凭据填写并打开开关，即可在对话中使用飞书与 ima 能力。
  3. 如不希望启动时自动同步预置插件包，可在 `.env` 中设置 `ATLAS_PLUGINS_SEED_DIR=none`。

### 指南 5：绑定自有 GPU 服务器 / Slurm 集群（BYO SSH 远程算力）

1. 远程算力默认已开启（`ATLAS_REMOTE_COMPUTE_ENABLED=true`），可直接绑定公网可达的 SSH 主机；如需连接校内/实验室**私网主机**，在 `.env` 中按网段放行并重启 API：
   ```env
   ATLAS_REMOTE_COMPUTE_ENABLED=true
   # 如连接校内/实验室私网主机，推荐按精确网段放行：
   ATLAS_REMOTE_COMPUTE_ALLOW_PRIVATE_HOSTS=true
   ATLAS_REMOTE_COMPUTE_ALLOWED_CIDRS=192.0.2.0/24,203.0.113.0/24
   ```
2. 进入左侧「**主机**」页，点击「**+ 新增主机**」，填写主机名、端口、登录用户名、工作目录、调度器类型（直连 / Slurm）以及 SSH 私钥或密码（支持页内生成密钥对并测试连通性）。
3. 配置完成后，你在项目对话中即可直接要求智能体“把当前工作区的脚本和输入文件同步到 `Lab-GPU-Cluster-A100` 提交训练/仿真任务，完成后把日志和结果拉回工作区”。

### 指南 6：可选化学编辑器（Ketcher 2D）与模型高级配置

- **本地安装 Ketcher 2D 化学编辑器**：前端原生支持预览 `.pdb` / `.cif` / `.sdf` / `.mol` 等结构文件；如需在独立标签页中交互编辑 2D 分子结构，在仓库根目录运行自带 SHA-256 完整性校验的拉取脚本即可：
  ```bash
  sh scripts/fetch-ketcher.sh web/public/vendor/ketcher
  ```
  > 如需同时在对话输入框左侧显示分子编辑器快捷按钮，可在 `web/src/extensions/pharma/index.ts` 中取消 `registerComposerToolbarItem` 注释。3D 结构预览会在打开 `.pdb` / `.cif` / `.sdf` 等文件时按需加载 Mol\*；在纯内网离线部署环境下，其余文档、代码、图表、Markdown、HTML 与本地 Ketcher 预览均可完整使用。
- **启用更多模型厂商与治理策略**：OpenAI、Anthropic、Google AI Studio / Vertex AI 等已在模型目录中完整适配，管理员填入 `.env` 密钥后在 `/admin` 模型管理页启用即可；全局默认模型、存储配额、注册审批与邮件通知均可在 `/admin` 后台实时修改。

---

## 扩展与二次开发

ATLAS 开源内核与具体学科解耦。课题组、实验室或企业团队可以通过五条标准扩展路径，在不修改平台核心代码的前提下构建自己的垂直科研平台：

| 扩展目标 | 推荐扩展面 | 交付形态 | 核心入口 |
|---|---|---|---|
| **构建学科专属专家角色** | `AgentProfile` | 管理后台 / `POST /api/agents` / Headless 传入 | `core.agents.models.AgentProfile` |
| **沉淀领域知识与分析 SOP** | Agent Skill | `SKILL.md` + `scripts/` + `references/` | 个人/项目技能目录或 `skills/agents/` |
| **封装外部科研系统连接器** | Plugin Pack | `plugin.json` + `mcp.json` + `skills/` | `contracts/plugins/mcp_skill_pack.plugin.schema.json` |
| **注册进程内原生工具 / 基础设施** | Python Entry Points | 标准 Python 包（`pyproject.toml`） | `atlas.tools` / `atlas.providers`（需 `ATLAS_PROVIDER_EXTENSIONS_ENABLED=true`） |
| **对接自建超算 / 集群调度系统** | HPC Entry Point | 标准 Python 包实现 `HpcClient` | `atlas.hpc_clients` + `ATLAS_HPC_ENABLED=true` |

### 在自己的 Python 代码中嵌入无头 ATLAS 运行时

```python
import asyncio
import os
from core.llm.credentials import ProviderCredentials
from core.providers.llm_clients.openai_compat import OpenAiCompatClient
from core.runtime.headless import create_headless_runtime

async def main() -> None:
    # 使用自带的 OpenAiCompatClient 接入任意 OpenAI 兼容服务或私有网关
    # （本地离线单测可直接替换为 tests.fixtures.llm_stack.ScriptedStreamClient）
    llm = OpenAiCompatClient(
        credentials=ProviderCredentials(api_key=os.environ["LLM_API_KEY"]),
        default_base_url="https://api.deepseek.com/v1",
    )
    async with await create_headless_runtime(
        llm=llm,
        model="deepseek-chat",
        storage_dir="./data/headless-run",
        # 可按需注入 extra_tools、agents、hpc_client、sandbox_runtime、mcp_invoker 等
    ) as rt:
        handle = await rt.submit_turn(
            session_id="web_exp001",  # 会话 ID 须以 web_ 开头
            content="汇总工作区中实验日志的异常指标并给出下一步排查建议。",
        )
        await handle.wait()
        snapshot, _ = await rt.build_snapshot("web_exp001")
        print(snapshot.type, len(snapshot.payload.get("messages", [])))

asyncio.run(main())
```

---

## 默认配置与安全基线

面向 Biotech 研发团队、高校与科研院所的私有化部署要求，ATLAS 开箱遵循“**模型与算力自主接入、默认最小权限、能力按需装配**”的工程安全基线：

| 能力模块 | 默认配置 | 说明与扩展方式 |
|---|---|---|
| **数据库与工作区存储** | SQLite + `./data/workspace` | 零外部依赖开箱即用；多用户私有化部署可通过 `ATLAS_DATABASE_URL` 平滑切换至 PostgreSQL |
| **大模型与生图接入** | 自主接入（平台共享 / 私有网关 / 个人 BYOK） | 支持通过 `.env` 接入 10+ 主流厂商与自定义 `BASE_URL` 内网模型网关，并支持研究者在网页端加密配置个人密钥（BYOK） |
| **内置平台技能** | `skill-creator`（1 项） | 开箱支持在工作区交互式起草、校验并发布个人或课题组科研 SOP 技能 |
| **预置插件包** | 内置 `feishu`、`ima` 连接器 | 目录可见、由用户按需授权启用；脚本运行依托隔离沙箱与容器外凭据代理 |
| **领域资源目录与角色** | 开箱提供通用科研助手，可按学科扩展 | 支持通过管理后台、`ATLAS_RESOURCES_CATALOG` / `ATLAS_RESOURCES_LOCAL` 或插件包自由装配专属学科角色与数据目录 |
| **代码执行沙箱** | 默认开启（`sandbox` 隔离容器） | 基于 `deploy/sandbox/Dockerfile` 隔离容器执行；无 Docker 轻量场景可设为 `ATLAS_CONTAINER_RUNTIME=disabled` |
| **自有 SSH 远程算力** | 默认开启（`ATLAS_REMOTE_COMPUTE_ENABLED=true`） | 凭据静态加密，SSRF 防护默认拒绝私网/回环 IP；内网主机可按精确 CIDR 放行 |
| **MCP / HPC / Redis** | 按需开启 | 均配备网段/SSRF 防护与静态加密凭据存储；完整环境变量清单见 [配置说明](docs/CONFIGURATION.md) |
| **团队私有化上线建议** | 本地开发默认回环监听 | 面向企业内网或高校公共平台部署时，建议启用 HTTPS、`ATLAS_AUTH_COOKIE_SECURE=true`、注册审批与定期备份（数据库 + 工作区 + `ATLAS_ENCRYPTION_KEY`） |

---

## 本地验证与质量门禁

在后端虚拟环境内即可运行完整的契约、国际化、安全与回归测试（默认基于临时 SQLite 与脚本化模型替身，**无需真实大模型密钥即可全部通过**）：

```bash
# 安装开发测试依赖
python -m pip install -e '.[dev,web-api]'

# 1. JSON Schema 契约校验 & 前后端双语 i18n 一致性校验
python scripts/validate_contracts.py
python scripts/check_i18n.py

# 2. 架构依赖边界检查 & 代码风格检查
lint-imports
ruff check core apps tests

# 3. 后端单元测试、场景集成与安全回归套件
python -m pytest -q

# 4. 前端单元测试与生产构建验证
cd web
npm test
npm run build
```

---

## 文档导航与开源协议

- [配置说明 (`docs/CONFIGURATION.md`)](docs/CONFIGURATION.md) — 5 组核心 `.env` 配置、模型目录、PostgreSQL 初始化、备份恢复与高级参数参考
- [安全反馈 (`SECURITY.md`)](SECURITY.md) — 漏洞披露通道与安全边界说明
- [第三方声明 (`THIRD_PARTY_NOTICES.md`)](THIRD_PARTY_NOTICES.md) — 第三方品牌图标商标声明与开源依赖许可说明
- **开源协议**：本项目采用 **Apache-2.0** 许可证，详见根目录 [LICENSE](LICENSE)。
