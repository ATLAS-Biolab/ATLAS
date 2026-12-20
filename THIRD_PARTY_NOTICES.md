# 第三方声明（Third-Party Notices）

本项目源代码按根目录 [LICENSE](LICENSE)（Apache-2.0）发布。下列第三方品牌素材与依赖组件的商标权、著作权与许可均归各自权利人所有。

## 1. 第三方品牌图标与商标

以下图标仅用于界面识别对应的模型服务商或连接器，**不适用**本仓库的 Apache-2.0 授权，其商标与著作权归各自品牌方所有：

- `web/public/model-logos/*.svg` — 各大模型厂商展示图标
- `plugins/official-connectors/feishu/icon.png` — 飞书连接器图标
- `plugins/official-connectors/ima/icon.svg` — ima 连接器图标（上游来源见同目录 `UPSTREAM.md`）

## 2. 开源依赖许可

完整依赖清单与版本见 `pyproject.toml`、`uv.lock`、`web/package-lock.json` 与 `deploy/sandbox/requirements.lock`。主要依赖采用 MIT / BSD / Apache-2.0 / ISC / PSF 许可；其中需注意的弱 Copyleft 依赖（均以标准包形式引用，未修改上游源码）：

- `asyncssh`（可选远程 SSH 能力）：EPL-2.0 OR GPL-2.0-or-later
- `elkjs`（前端 Mermaid 布局传递依赖）：EPL-2.0
- `certifi`：MPL-2.0

## 3. 按需加载的外部组件（未随源码分发）

- **EPAM Ketcher**：由用户按需运行 `scripts/fetch-ketcher.sh` 自行下载（含 SHA-256 校验），未打包进源码。
- **Mol***：仅在打开三维分子结构文件时按需从公开 CDN 加载。
