# CPA Quota Bridge

在 **CC Switch** 里直接查看 CLIProxyAPI（CPA）上各个 Codex 账号的 **5 小时和每周剩余额度**、重置时间及最后更新时间。显示的是上游订阅额度，不是按 Token 消耗推算的余额。

本项目的代码由 **OpenAI Codex** 编写。目前仅实现并测试了 **Codex 订阅额度查询**，暂不支持 CPA 接入的其他服务商。

[Agent 部署提示词](docs/agent-deploy.md) · [手动安装与回滚](docs/deployment.md) · [CC Switch 脚本](cc-switch.js) · [示例响应](examples/response.example.json)

```text
Codex 5 小时    剩余 82%    12-17 02:33 重置 · 21:33 更新
Codex 每周      剩余 64%    12-20 21:23 重置 · 21:33 更新
```

以上为展示示例，时间使用北京时间（UTC+8）。多账号按匿名 ID 排序并标为 A、B 等，账号增删后字母可能变化。

- **轻量运行**：Python 标准库 + systemd 定时任务，复用 Nginx，不新增常驻进程、监听端口或数据库。
- **按需刷新**：根据模型请求活跃度调整查询频率，空闲时暂停。CC Switch 刷新只读取缓存，不触发上游查询。
- **凭据分离**：采集器通过本机 CPA 管理接口代调，不直接读取 OAuth 文件。CC Switch 只用现有设备 API Key。

> [!IMPORTANT]
> **任一有效 CPA 设备 Key 都能查看全部已启用账号的匿名额度。** 这不是按 Key 隔离的用量统计，也不是独立的只读密钥。如果你向互不信任的用户分发 Key，请勿直接开放此接口。

## 用 Agent 部署

适用于已有 CPA 和 Nginx HTTPS 站点的 Linux 服务器。需要 Python 3.9+、systemd、logrotate、Nginx `http_auth_request_module` 及可从本机调用的 CPA 管理接口。

打开 [Agent 部署提示词](docs/agent-deploy.md)，将代码块完整复制给能通过 SSH 操作目标服务器的 Agent。首次配置管理密码时，请在自己的 SSH 终端输入，不要发给 Agent。

## 配置 CC Switch

1. 打开对应 CPA 供应商的「用量查询」，选择自定义脚本。
2. 将部署版本的 [cc-switch.js](cc-switch.js) **完整内容**粘贴进去。保留 `{{baseUrl}}` 和 `{{apiKey}}`，不要手动替换为真实密钥。
3. 建议自动查询间隔设为 **5 分钟**。测试脚本，核对两个窗口后保存。

供应商地址可填 `https://cpa.example.com` 或 `https://cpa.example.com/v1`，末尾斜杠可省略。脚本会请求 `GET /v1/quota/codex`，无需把供应商地址改成额度接口。

## 什么时候刷新？

systemd 每 5 分钟检查一次活动日志。首次部署、缓存丢失或从空闲恢复时会尝试采集；恢复使用要等到下一次检测，且受失败退避限制。

| 活跃度 | 默认条件 | 上游查询间隔 |
| --- | --- | --- |
| 高频 | 近 10 分钟至少 20 次符合条件的请求 | 5 分钟 |
| 低频 | 近 30 分钟有请求，但未达到高频 | 15 分钟 |
| 空闲 | 近 30 分钟没有请求 | 暂停 |

**页面刚刷新不代表额度刚采集。** 以每行的更新时间为准。查询失败时可显示未过期的上次成功值和失败提示；越过重置时间后隐藏旧百分比，而不是显示 0% 或 100%。失败重试从 5 分钟逐步退避，最长 60 分钟。

活动日志只记录[指定推理路径](nginx/activity.conf)上返回 2xx 的 POST 完成时间，不记录 IP、密钥或正文。SSE 结束后才计数，2xx 也不代表流内一定成功。**纯 WebSocket 流量可能被误判为空闲**，此时可按[维护指南](docs/deployment.md)手动刷新。

## 工作原理

```text
CC Switch ──设备 Key──▶ Nginx ──鉴权──▶ CPA /v1/models
                          │
                       鉴权通过后读取
                          ▼
                       quota.json ◀──原子写入── Python 定时任务
                                                  │
                                       本机 CPA 管理接口代调上游
```

[采集器](refresh.py)通过 `auth-files` 获取账号元数据，以 `auth_index` 调用 `api-call`。静态响应只含匿名账号标识、额度窗口和状态信息。配置项见 [config.json](examples/config.json)，接口示例见 [response.example.json](examples/response.example.json)。

初始源码核对基准：CPA v8.1.28（`d5c7cba`）、CPA 管理面板（`dab02725`）、CC Switch（`b19e77be`）。其他版本请先验证接口和脚本兼容性。
