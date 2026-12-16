# 部署与维护

[返回项目首页](../README.md) · [配置模板](../examples/config.json) · [响应示例](../examples/response.example.json)

## 1. 预检

适用于 **Debian 风格的全新安装**。假设 CPA 管理接口只在本机可达，已有 HTTPS 站点、设备 Key 和已启用的 Codex 账号。所有有效设备 Key 都能读取全部匿名额度。

在可信工作目录获取源码，已有仓库可直接进入项目根目录。先以普通用户审阅代码和模板，记录提交并运行离线测试：

```bash
git clone https://github.com/0kitasan/cpa-quota-bridge.git
cd cpa-quota-bridge
git rev-parse HEAD
/usr/bin/python3 --version
/usr/bin/python3 -B -m unittest -v
nginx -V 2>&1 | grep -F -- --with-http_auth_request_module
sudo nginx -t
```

- 检查 systemd、logrotate、Nginx worker 组和 CPA 实际端口。无凭据及无效 Bearer 访问本机 `/v1/models` 必须被拒绝。确认公网不能访问 CPA 管理路由。
- 确认 `conf.d/*.conf` 在 `http` 内加载，目标 HTTPS `server` 唯一，且没有同名 map、日志格式或 location。检查下级 location 是否覆盖 `access_log`。不要把完整 Nginx 配置发到聊天中。
- **已有安装不要重跑首次安装命令**。升级时先备份并比较差异，保留配置、凭据、HMAC 种子、状态和日志，只替换审阅过的变更文件。

## 2. 安装文件

以下命令从项目根目录用 root 的 Bash 分段执行，任何一步失败都应停止。确保新建路径没有旧文件或意外符号链接。

先将实际 CPA HTTPS 站点配置备份到 root-only 的非 Web 目录，保留实际路径。以下假定 Nginx worker 组为 `www-data`；若不同请同步修改配置、`chown`。若 CPA 端口改变，同步修改示例配置和 `nginx/site.conf` 的两个端口；若缓存和日志路径改变，同步修改 Nginx、systemd、logrotate 及配置。

```bash
test -d /etc/nginx/snippets || install -d -m 0755 /etc/nginx/snippets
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

**管理凭据只由操作者输入。** 用自己信任的 SSH 终端输入现有 CPA 管理密码（不是设备 API Key，也不是 bcrypt 哈希）。本命令从 TTY 无回显读取，不放入 argv、环境或历史；已存在的文件不会覆盖：

```bash
/usr/bin/python3 -c 'import getpass,os,sys,warnings; warnings.simplefilter("error", getpass.GetPassWarning); os.umask(0o077); p=getpass.getpass("CPA management key: "); p and p.isascii() or sys.exit("Expected a nonempty ASCII key"); f=open("/etc/cliproxyapi-quota/credentials","x"); f.write(p+"\n"); f.close()'
```

## 3. 首次采集与接入 Nginx

先在本机生成缓存，再开放路由。首次运行会向上游查询真实额度。服务是 `oneshot`，正常退出后显示 `inactive` 并不代表失败。

```bash
systemctl daemon-reload
systemctl start cpa-quota-bridge.service
systemctl show cpa-quota-bridge.service -p Result -p ExecMainStatus
python3 - <<'PY'
import json
with open('/var/lib/cliproxyapi-quota/public/quota.json') as f:
    data = json.load(f)
print('status:', data['query_status'], 'accounts:', len(data['accounts']))
print('windows:', [[w['status'] for w in a['windows'].values()] for a in data['accounts']])
PY
```

**不要只看退出码。** 确认存在预期账号和有效窗口；`partial` 需核对缺失窗口是否符合套餐实际情况。若没有有效数据，先排障，不要继续开放路由。

将 `include /etc/nginx/snippets/cpa-quota-site.conf;` 放在 CPA HTTPS `server` 内，替换该站点原有的 `access_log off;`，不要加到别的站点。确认未另设可读取缓存目录的 root/alias；不要启用 auth 子请求 debug 日志。如已有自定义访问日志，应保留原有日志并检查继承规则。`nginx/activity.conf` 只在 `http` 层加载一次。

```bash
logrotate --debug /etc/logrotate.conf
nginx -t && systemctl reload nginx
```

确认重载成功后再启用定时器：

```bash
systemctl enable --now cpa-quota-bridge.timer
systemctl list-timers cpa-quota-bridge.timer --no-pager
```

服务运行身份为 root，systemd 限制写入状态目录、联网到 loopback；凭据目录和私有状态目录 `0700`，凭据、种子和状态 `0600`，缓存目录 `0750 root:www-data`、JSON `0640 root:www-data`。不要把项目、备份或缓存目录置于站点文档根中。

## 4. 验收

使用真实 HTTPS 域名，不跳过 TLS 校验。只在自己的终端或 CC Switch 中填写有效设备 Key，勿把它拼进 URL、命令行或聊天。

| 检查 | 预期 |
| --- | --- |
| 无 Key / 错误 Key 请求 `GET /v1/quota/codex` | 401 或 403，不返回缓存 |
| 使用正确设备 Key 查询 | 200，JSON，`Cache-Control: no-store`；在 CC Switch 中核对窗口、数值与重置时间 |
| `POST /v1/quota/codex` | 405 |
| 公网请求 `/_cpa_quota_auth`、管理路由 | 内部鉴权路径不可直连，管理接口仍不可达 |
| 原有 `/v1/models` 与已有业务 | 行为不变；未经同意不发起计费推理 |
| 已完成的正常推理 POST | 时间戳日志增长，下一次定时评估识别活动；额度查询自身不计入 |

若关键鉴权检查失败，立即撤回本次公网路由，按下文回滚。有效 Key 仅由用户掌握时，将正向测试明确标为待用户验证。

## 5. 参数与维护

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

### 日志与数据边界

- 脚本仅连回环 CPA：GET `auth-files` 获取 Codex 账号元数据，然后通过 POST `api-call` 让 CPA 将 `$TOKEN$` 替换为上游凭据，读取 WHAM usage。桥接不打开 OAuth 文件，不复制 OAuth Token；已解析的账号 ID 仅用于组装请求头，不写盘。`auth_index` 用私有 HMAC 种子生成稳定匿名 ID；重新导入账号或更换种子可能改变编号。
- 活动日志按 inode/offset 读取，跟踪当前文件和四个未压缩轮转文件。各文件每次最多读 `log_read_limit` 字节；积压截断时响应标记 `activity_log_limited`。轮转频率取决于系统 logrotate 调度，`maxsize` 不是实时硬上限。
- 时间戳均为 Unix 秒。缺失窗口的数字是 `null`；越过重置时间的旧数字在下次 timer 渲染时清除，CC Switch 同时按当前时间立即抑制过期数字。其他 HTTP 客户端也必须判断 `reset_at`，不要在两次渲染之间把过期数字当当前值。短期查询失败保留未过期的上次成功值，并明确标记，只有真实 100% 已用才是耗尽。只识别 18000 秒和 604800 秒窗口，不拿月度窗口冒充每周。

## 6. 回滚与卸载

1. 停止本项目任务：`systemctl disable --now cpa-quota-bridge.timer`，再执行 `systemctl stop cpa-quota-bridge.service`。
2. 恢复备份中的站点配置。若后来有其他改动，只撤销本项目的 include 和日志变更。将本次新增的 `cpa-quota-activity.conf` 和 `cpa-quota-site.conf` 移至非 Web、非 Nginx 加载目录；如原先存在则恢复旧版。
3. 执行 `nginx -t && systemctl reload nginx`。若检查失败，不要重启 Nginx，先修正配置。验证额度路由已撤销，原有模型 API 和管理边界正常。
4. 仅清理本次新增的 systemd 单元、采集脚本与 logrotate 规则，执行 `systemctl daemon-reload`。升级回滚应恢复原文件及原 timer 状态，而非卸载。
5. 默认保留 `/etc/cliproxyapi-quota`、`/var/lib/cliproxyapi-quota` 和活动日志，按需另行安全清理。删除 HMAC 种子后匿名编号会变化。不要删除 CPA 凭据、Compose、TLS 或其他服务文件。
