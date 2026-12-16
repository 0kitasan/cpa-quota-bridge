# cpa-quota-bridge

把 CPA 的 Codex 订阅额度渲染成受 CPA API Key 保护的静态 JSON，供 CC Switch 读取。无需额外依赖、常驻服务、容器或数据库。依赖 Linux、Python 3.9+、systemd、带 http_auth_request_module 的 Nginx、logrotate 和启用了本机管理接口的 CPA。源码核对基准：CPA v8.1.28 `d5c7cba`（`server_routes.go`、`management/api_tools.go`、`management/auth_files.go`）、官方管理面板 `dab02725`（`src/features/quota/providers/codex/data.ts`）、CC Switch `b19e77be`（`src-tauri/src/usage_script.rs`、中文用量查询文档）。

## 原理与限制

- 脚本仅连回环 CPA：GET `auth-files` 获取 Codex 账号元数据，然后通过 POST `api-call` 让 CPA 将 `$TOKEN$` 替换为上游凭据，读取 WHAM usage。桥接不打开 OAuth 文件，不复制 OAuth Token；已解析的账号 ID 仅用于组装请求头，不写盘。`auth_index` 用私有 HMAC 种子生成稳定匿名 ID；重新导入账号或更换种子可能改变编号。
- HTTPS GET `/v1/quota/codex` 先经内部子请求调用本机 `/v1/models` 验证 Bearer Key，再读取静态文件。请求隔离，不触发管理 API 或推理；任一有效设备 Key 均可看所有已启用 Codex 账号的匿名额度。拒绝时不返回缓存。
- timer 每五分钟评估；近 10 分钟完成的成功请求至少 20 次则 5 分钟一查，未达高频但近 30 分钟有活动则 15 分钟一查，否则暂停。首次查询、缓存缺失或重新检测到活动时刷新；自动恢复遵守失败退避，手动 `--force` 可绕过。退避从 5 分钟指数增长至 60 分钟，在活跃时评估重试。超出单次预算的未尝试账号后续分批处理。
- Nginx 先筛选推理 POST 路径和 2xx，再只写 `$msec`。SSE 在连接结束时才记一条，2xx 不保证流内生成成功；`GET /v1/responses`、`GET /backend-api/codex/responses` 等 WebSocket 的帧不可从 HTTP access log 观察，101 不计。纯 WS 使用可能显示空闲。可在客户端支持时改用 HTTP/SSE、手动刷新，或另接上游应用完成事件；不自动改固定轮询，也不解密或记录帧。
- 活动日志按 inode/offset 读取，跟踪当前文件和四个未压缩轮转文件。各文件每次最多读 `log_read_limit` 字节；积压截断时响应标记 `activity_log_limited`。轮转频率取决于系统 logrotate 调度，`maxsize` 不是实时硬上限。
- 时间戳均为 Unix 秒。缺失窗口的数字是 `null`；越过重置时间的旧数字在下次 timer 渲染时清除，CC Switch 同时按当前时间立即抑制过期数字。其他 HTTP 客户端也必须判断 `reset_at`，不要在两次渲染之间把过期数字当当前值。短期查询失败保留未过期的上次成功值，并明确标记，只有真实 100% 已用才是耗尽。只识别 18000 秒和 604800 秒窗口，不拿月度窗口冒充每周。

## 安装（Debian 风格路径，root 执行）

先将实际 CPA HTTPS 站点配置备份到 root-only 的非 Web 目录，保留实际路径。以下假定 Nginx worker 组为 `www-data`；若不同请同步修改配置、`chown`。若 CPA 端口改变，同步修改示例配置和 `nginx/site.conf` 的两个端口；若缓存和日志路径改变，同步修改 Nginx、systemd、logrotate 及配置。

```bash
install -d -m 0700 /etc/cliproxyapi-quota /var/lib/cliproxyapi-quota/{private,public}
chmod 0711 /var/lib/cliproxyapi-quota
chown root:www-data /var/lib/cliproxyapi-quota/public
chmod 0750 /var/lib/cliproxyapi-quota/public
install -m 0600 examples/config.json /etc/cliproxyapi-quota/config.json
(umask 077; set -C; python3 -c 'import secrets; print(secrets.token_hex(32))' > /etc/cliproxyapi-quota/account-hmac-secret)
install -D -m 0750 refresh.py /usr/local/libexec/cpa-quota-bridge.py
install -m 0644 systemd/cpa-quota-bridge.{service,timer} /etc/systemd/system/
install -m 0644 logrotate/cpa-quota-activity /etc/logrotate.d/cpa-quota-activity
install -m 0600 /dev/null /var/log/nginx/cpa-quota-activity   # 仅首次安装
install -m 0644 nginx/activity.conf /etc/nginx/conf.d/cpa-quota-activity.conf
install -m 0644 nginx/site.conf /etc/nginx/snippets/cpa-quota-site.conf
```

用自己信任的 SSH 终端输入现有 CPA 管理密码（不是设备 API Key，也不是 bcrypt 哈希）。本命令从 TTY 无回显读取，不放入 argv、环境或历史；已存在的文件不会覆盖：

```bash
sudo /usr/bin/python3 -c 'import getpass,os; os.umask(0o077); p=getpass.getpass("CPA management key: "); assert p and p.isascii(); f=open("/etc/cliproxyapi-quota/credentials","x"); f.write(p+"\n"); f.close()'
```

将 `include /etc/nginx/snippets/cpa-quota-site.conf;` 放在 CPA HTTPS `server` 内，替换该站点原有的 `access_log off;`，不要加到别的站点。确认未另设可读取缓存目录的 root/alias；不要启用 auth 子请求 debug 日志。执行：

```bash
nginx -t && systemctl reload nginx
systemctl daemon-reload
systemctl start cpa-quota-bridge.service
systemctl enable --now cpa-quota-bridge.timer
```

服务运行身份为 root，systemd 限制写入状态目录、联网到 loopback；凭据目录和私有状态目录 `0700`，凭据、种子和状态 `0600`，缓存目录 `0750 root:www-data`、JSON `0640 root:www-data`。不要把项目、备份或缓存目录置于站点文档根中。

## 参数和维护

`examples/config.json` 为运行配置示例。`cpa_port`、`nginx_group`、`activity_log`、`state_dir` 分别控制 CPA 端口、缓存读权限组、日志和状态目录。`high_window`、`high_threshold`、`idle_window` 定义活动分类，`high_interval`、`low_interval` 控制查询节奏，推荐使用 timer 五分钟节拍的整数倍。`retry_base`、`retry_max` 定义退避；`network_timeout`、`run_budget` 定义网络与软执行限制，systemd `TimeoutStartSec` 是额外硬限制。数值时间参数单位均为秒。

```bash
systemctl list-timers cpa-quota-bridge.timer --no-pager
journalctl -u cpa-quota-bridge.service -n 30 --no-pager
sudo systemctl start cpa-quota-bridge.service  # 正常按策略评估
sudo /usr/bin/python3 -I /usr/local/libexec/cpa-quota-bridge.py --force  # 一次真实查询
sudo logrotate --debug /etc/logrotate.conf     # 只读检查，无轮转
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v  # 模拟测试，无网络
```

并发时第二次运行直接退出；等当前执行结束再手动刷新。没有账号时看 `no_accounts`，凭据未放置时看 `credentials_missing`，管理认证错误看 journal（只输出状态码）。检查静态结果可用 `sudo python3 -m json.tool /var/lib/cliproxyapi-quota/public/quota.json`。避免反复手动刷新；有效 Key 应返回 200 与 `Cache-Control: no-store`，错误 Key 不得返回缓存。若业务主要用 WS，不应把无活动解释为没有推理。

CC Switch 在对应供应商的「用量查询」选择自定义，粘贴 `cc-switch.js`，沿用 `{{baseUrl}}`、`{{apiKey}}`，建议自动刷新 5 分钟。`examples/response.example.json` 仅为合成数据，不是在线账号响应。

- 单账号套餐名为「Codex 5 小时」和「Codex 每周」。多账号按稳定匿名 ID 排序后显示「Codex 5 小时 A」「Codex 每周 A」「Codex 5 小时 B」「Codex 每周 B」等，不显示 ID；响应顺序变化不会影响字母，账号增删或匿名 ID 变化时可能重新分配。
- 时间按北京时间（固定 UTC+8）展示。重置始终显示 `MM-DD HH:mm`；最后成功更新时间与当前北京时间同日时显示 `HH:mm`，否则显示 `MM-DD HH:mm`。例如 `12-17 02:33 重置 · 21:33 更新 · 空闲`。
- 正常活跃时不追加状态。未过期的上次成功值可与「查询失败」同时显示；缓存过期或缺少必要字段时不显示百分比进度条。

## 卸载与回滚

先停本项目 timer/service。把备份复制回实际站点配置路径；如果部署后另有站点改动，则只还原本项目的 include/日志指令，不覆盖后续改动。确认 `nginx -t` 通过再 reload。用 `set -e` 或逐行执行并检查结果；替换下例的站点路径及备份占位值。

```bash
systemctl disable --now cpa-quota-bridge.timer
systemctl stop cpa-quota-bridge.service
cp -a /root/backup/cpa-site /etc/nginx/sites-available/cpa-site
rm -f /etc/nginx/conf.d/cpa-quota-activity.conf /etc/nginx/snippets/cpa-quota-site.conf
nginx -t && systemctl reload nginx
# 确认 reload 成功再清理：
rm -f /etc/systemd/system/cpa-quota-bridge.{service,timer} /usr/local/libexec/cpa-quota-bridge.py /etc/logrotate.d/cpa-quota-activity
systemctl daemon-reload
rm -rf /etc/cliproxyapi-quota /var/lib/cliproxyapi-quota
rm -f /var/log/nginx/cpa-quota-activity{,.1,.2,.3,.4} /var/lib/systemd/timers/stamp-cpa-quota-bridge.timer
```

最后可选择删除本项目源码和归档；不要删除 CPA OAuth 文件、Compose、TLS 配置或其他服务配置。
