---
id: skill-creator
name: 技能创建器
description: >-
  在工作区起草、测试、诊断、优化并原子发布可复用的个人技能（SKILL.md 及 scripts/references/assets），
  支持从零构建、将当前对话沉淀为技能（Chat-to-Skill）、以及审阅或迭代已有技能。
  Use when the user asks to create, turn a workflow into, review, migrate, or update a skill.
tags:
  - creator
  - skill
  - meta
version: 0.9.0
---

# 技能创建器

## 目标

把一个可复用的工作流程沉淀为高质量、经过实测校验的个人技能（`SKILL.md` + 可选 `scripts/`、`references/`、`assets/`），或对已有技能做质量诊断、迁移适配与迭代优化，最终通过单次 `skill_publish` 原子发布到个人技能库。

核心原则：**从模板填出来的技能比没有技能更糟**——它装出有领域知识的样子，而审阅者从外部看不出来。本技能的重点是挖出模板承载不了的领域事实与真实踩坑点，用可执行脚本与清晰步骤落地，并在发布前完成真实测试与确定性校验。

## 入口路由（先判场景，再选路径）

> **能力判断（未启用执行工具 / 沙箱时）**：`init_skill.py`、`validate_skill.py` 与脚本实测依赖隔离代码执行沙箱（`bash`/`python` 工具）。若当前会话未启用执行工具，仍可协助澄清需求并直接编写 `SKILL.md` 及配套文件的文本草稿，但必须**明确告知用户尚未执行脚本校验与实测**，并提示开启沙箱的方法（参见仓库 README 的「本地科研沙箱」一节。由部署者构建沙箱镜像，设置 `ATLAS_CONTAINER_RUNTIME=sandbox` 和独立的 `ATLAS_SANDBOX_TOKEN`，启动本地 `sandbox-runner` 后重启 API）。**不得**声称已经完成校验或实测，也**不得**绕过 `skill_publish` 审批。

| 场景 | 触发信号 | 进入路径 |
|---|---|---|
| **A · 从零构建** | 用户提出一个新领域/新工作流想做成技能 | 阶段 1A → 阶段 2–5 |
| **B · 对话沉淀（Chat-to-Skill）** | 用户说「把刚才这套流程/脚本保存成技能」 | 阶段 1B → 阶段 2–5 |
| **C · 诊断、迁移或迭代已有技能** | 用户要求审阅/改写/修 Bug/增删脚本，或迁入外平台技能 | 阶段 1C → 阶段 2–5 |

## 工作流程

### 阶段 1 · 路由与事实采集

#### 路径 A · 从零构建

按需读 `references/interview.md`。若用户尚未给清关键事实，**一次批量**发问（不搞多轮审讯）；若用户首轮已给出完整规格、样例与脚本需求，直接提炼并仅补问缺失的 Q1/Q2：

| # | 问题 | 默认 | 产出 |
|---|---|---|---|
| Q1 | **具体输入/对象**：真实文件/schema/数据规模/文献问题，以及有无已验证样例？ | 无（必答） | `## 输入与前提`、测试样例 |
| Q2 | **有能力的从业者初次做会错在哪？** 你审阅时会退回什么、输出里怎么看？ | 无（必答） | `## Why X, not Y`、防坑规则 |
| Q3 | 触发场景与 WHEN 关键词（何时自动套用、何时不该触发） | 从 Q1 推导 | `description` 的 WHEN 与边界 |
| Q4 | 读者、核心决策、必看表/图清单 | 领域科学家 + 结果表 + 报告 | `## 交付与验收` |
| Q5 | 数据/工具/包来源与许可？ | 仅 permissive；按需 `package_list` | 依赖声明与 blocker |
| Q6 | 哪些判断步可委托已有专家（仅限 `list_agents` 真实目录）？ | 无匹配专家则留主会话 | `call_agent` 步骤 |
| Q7 | 已有脚本/参考？哪些脆弱必须脚本化？ | 全新写 | 自由度三分（脚本 vs 参考 vs 正文） |
| Q8 | 有无规范原文/模板/文风需**原样保留**？ | 无 | 原样写入区 |

- 区分 `author-confirmed` 与 `agent-default`，不把默认假设伪装成作者确认。
- 用户说「你先看着办」或明确要求原型演练时：若有足够上下文可直接推进，并在正文列出 `## Unconfirmed design choices`（每项假设、对应问题及出错后果）；若完全空泛无对象，仍先简短问清 Q1/Q2。
- 追问两次仍无 Q2 → 说明该流程无隐性坑点，写更精炼谨慎的技能，绝不编造 caveat。

#### 路径 B · 对话沉淀（Chat-to-Skill）

1. 直接回溯当前对话与 `/workspace` 里已验证的命令、脚本、输入输出和踩坑修正，不重复拷问已经做过的事。
2. 仅简短确认 3 件事：展示名 `name`、自动触发范围（WHEN）、以及是否需要把本次具体文件参数泛化为通用 CLI 参数。

#### 路径 C · 诊断、迁移或迭代已有技能

1. **只读检查**：若目标已在技能库，调用 `skill_get` 取得精确 `skill_id`、`skill_root` 与伴生文件列表并完整阅读；若目标来自用户上传或外平台目录，静态读取其 `SKILL.md` 及伴生文件（发现疑似秘密、恶意命令或越权逻辑时绝不运行，直接指出风险位置与类型）。
2. **输出诊断清单**（按需）：指出结构与触发描述问题（缺 WHAT/WHEN、超长、正文引用断链）、不适配写法（外平台无效键 `context: fork`/`allowed-tools`/`hooks`、宿主机路径、虚构工具或专家 ID）、冗余或高风险脚本，以及拟改动范围。
3. **确认再改**：用户只要审阅意见时只交报告/修改稿；确认需要应用修改后再进入阶段 2。若目标在平台或社区层（只读），提醒用户先 Fork 到个人层再更新。

---

### 阶段 2 · 在 `/workspace/skills/<slug>/` 建立工作区目录

技能创作与修改一律在 `/workspace/skills/<slug>/` 完成（`/skills/**` 为只读挂载）。

- **新建（路径 A / B）**：运行初始化脚本生成干净骨架（默认拒绝覆盖已有同名目录，切勿默认加 `--force`；`<creator_root>` 为本技能 `skill_root`，通常为 `/skills/platform/skill-creator`）：
  ```bash
  python /skills/platform/skill-creator/scripts/init_skill.py <slug> \
    --path /workspace/skills \
    --name "<可读展示名>" \
    --resources scripts,references
  ```
  - `<slug>` 用简短具体的 kebab-case（如 `motif-scanner`、`deseq2-qc`），仅作工作区目录名，禁用 `helper` / `utils` / `misc` / `test`。
  - `--resources` 只建真正需要的子目录（`scripts`、`references`、`assets`、`templates`、`examples`），不留空目录，不建 `README.md` / `CHANGELOG.md`。
- **迭代已有个人技能（路径 C）**：**严禁**默认删除已有目录（如 `rm -rf`）或使用 `--force`，以免丢失尚未发布的修改。先检查目标工作目录是否已存在草稿：若已有草稿则保留并比较差异；确需干净副本时，复制到新的未占用目录。
  ```bash
  if [ -e /workspace/skills/<slug> ]; then
    echo "目标工作目录已存在草稿，已保留原文件；请先比较差异或改用新的未占用目录名："
    diff -ru /skills/user/<skill_id> /workspace/skills/<slug> || true
    # 如需全新干净副本，例如：cp -r /skills/user/<skill_id> /workspace/skills/<slug>-clean
  else
    cp -r /skills/user/<skill_id> /workspace/skills/<slug>
  fi
  ```
  修改后仍沿用原有 `skill_publish` 审批与版本递增流程。

---

### 阶段 3 · 原地编写与真实测试

写作细节、五种模式、自由度三分与反模式见 `references/patterns.md`；数据源许可见 `references/licensing.md`。

1. **逐文件编写**：在 `/workspace/skills/<slug>/` 下逐个编写 `scripts/`、`references/`、`assets/` 和 `SKILL.md`（一次 `file_write` 只写一个文件；长文件分段 `file_edit` 续写）。
   - 脚本定位同包文件时统一用 `Path(__file__).resolve().parent.parent`，不要硬编码工作目录或 `/skills/user/<id>`，保证工作区测试与发布后只读运行行为一致。
   - 技能正文聚焦本流程独有的方法、工具步骤、输入输出与验收标准，不重复平台通用说明；若含领域判断委托，仅点名 `list_agents` 中真实存在的专家。
2. **原地实测脚本（先测通再发布）**：
   - 凡含可执行脚本，直接在工作区运行实测（`python /workspace/skills/<slug>/scripts/<name>.py ...`），至少覆盖 1 组真实或最小合成样例 + 1 组边界/异常输入，核对产物与退出码。
   - **测试输出隔离**：所有自测与样例输出一律写入 `/workspace/skills_test/<slug>/`（如 `--out /workspace/skills_test/<slug>/case_a`），**严禁写入 `/workspace/results/`**（该目录仅保留给技能正式运行时交付用户业务产物），也不要写入 `/workspace/skills/<slug>/`（避免被 `skill_publish` 打包进技能包）。
   - 发现 Bug 直接在 `/workspace/skills/<slug>/` 内修改重测至通过——不要发布后再反复覆写试错，也不要在工作区其他目录重写第二份脚本。
3. **定稿后打磨 `description`**：
   - 第三人称，建议 `<500` 字符（硬上限 `1024`），核心动词与任务对象放**前 200 字符**。
   - 写清 **WHAT（做什么/产什么）+ WHEN（具体触发短语与常见同义表达）+ 必要排除边界**，防止欠触发与误触发。
4. **控制篇幅与渐进披露**：
   - `SKILL.md` 正文控制在 `<500` 行；确定性重复逻辑放 `scripts/`，长规范与参考表放 `references/`，且正文对伴生文件只做**一层引用**。
   - 用户给的规范原文/模板/文风**原样写入**；意图描述转化为可执行步骤。

---

### 阶段 4 · 本地确定性校验（不通过不发布）

运行本技能自带的校验脚本：

```bash
python /skills/platform/skill-creator/scripts/validate_skill.py /workspace/skills/<slug>
```

- 校验项：YAML frontmatter、`name`/`description` 必填与预算、残留 `TODO`/占位符、Windows 或宿主机路径泄漏、正文引用伴生文件存在性、所有 `.py` 文件语法、外平台无效字段及基础安全模式。
- 退出码非 0（存在 `ERROR`）时逐条修复并重跑直到返回 0；`WARN` 尽量消除。
- **确认时机**：覆盖更新已有个人技能（路径 C）或含关键未确认假设时，先向用户展示改动摘要并获确认；用户明确要求直接新建安装且校验全绿时，直接进入阶段 5。

---

### 阶段 5 · 单次原子发布与同回合验收

1. **调用一次 `skill_publish`**：
   - **新建**：`skill_publish(source_dir="/workspace/skills/<slug>")`（不传 `skill_id`，系统自动签发不可变 `sk_<12>` 并写入唯一初始版本 `0.1.0`；个人库 `name` 唯一）。
   - **更新**：`skill_publish(source_dir="/workspace/skills/<slug>", skill_id="<已有 skill_id>", version_bump="patch", note="<一句话变更说明>")`（内容未变自动返回 `unchanged=true` 不涨版本；有增删改则整包原子替换并只涨一次版本；功能变更或破坏性修改可传 `minor` / `major`）。
2. **同回合烟测**：
   - 紧接着 `skill_get(skill_id="<返回的 skill_id>")`，确认 `name`、`description`、`skill_root`（`/skills/user/<skill_id>`）与 `companions` 完整一致。
   - 若含脚本，可在 `/skills/user/<skill_id>/` 下跑一次最小烟测（产物统一写入 `/workspace/skills_test/<slug>/smoke/`，**严禁写入 `/workspace/results/`**），确认只读运行环境无路径问题。
3. **清晰交付**：
   - 汇报技能名称 `name`、`skill_id`、版本号、已发布文件清单、校验与烟测结果、测试产物目录 `/workspace/skills_test/<slug>/`（如有）、保留的工作区源码目录 `/workspace/skills/<slug>`（便于后续继续修改并通过 `skill_publish(..., skill_id=...)` 迭代），以及使用方式（Composer `@技能名` 或自然语言自动触发）。

## 伴生文件

| 用途 | 文件 |
|---|---|
| 初始化工作区技能目录与骨架 | `scripts/init_skill.py` |
| 发布前本地确定性校验（结构/语法/引用/安全） | `scripts/validate_skill.py` |
| 访谈追问、停止规则与 `decision_source` 格式 | `references/interview.md` |
| 写作规范、`description` 触发优化、五种模式与反模式 | `references/patterns.md` |
| 依赖许可与数据来源核对 | `references/licensing.md` |
