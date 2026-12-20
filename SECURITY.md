# 安全政策

## 报告漏洞

请**不要**在公开 Issue、讨论区或 Pull Request 中披露疑似安全漏洞、利用细节或泄露的凭据。

请通过邮件私下向维护者报告安全问题：[`1046040786@qq.com`](mailto:1046040786@qq.com)。

提交报告时，建议包含：

- 影响范围（接口、组件、配置条件）与复现步骤（请使用合成数据，勿附带真实密钥或用户数据）。
- 预期行为与实际行为、潜在安全影响。
- 如已定位原因或有修复建议，欢迎一并说明。

## 部署安全基线

- 使用强随机生成的 `ATLAS_ENCRYPTION_KEY`（≥16 字符，建议 ≥32 字符）、`ATLAS_AUTH_CSRF_SECRET`（≥32 字符）与独立的 `ATLAS_SANDBOX_TOKEN`（启用沙箱时必填）。
- 生产环境务必启用 HTTPS 并将 `ATLAS_AUTH_COOKIE_SECURE=true`。
- 如不希望匿名用户访问已发布的快照链接 `/s/<token>`，设置 `ATLAS_AUTH_ALLOW_PUBLIC_SNAPSHOTS=false`。
- 默认使用 `sandbox` 模式；若未独立部署并审计隔离的 `sandbox-runner` 侧车，请显式设为 `ATLAS_CONTAINER_RUNTIME=disabled`。
- 定期以管理员身份检查 `GET /api/system/security-audit`。
