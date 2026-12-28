# 千川五账户巡检 · 迁云部署包

把每小时巡检从这台 Mac 搬到云服务器，解决合盖睡眠 / 关机 / 断网导致推送断档的问题。

---

## 一、买什么

| 项目 | 选择 |
|---|---|
| 产品 | 腾讯云「轻量应用服务器」或阿里云「轻量应用服务器」 |
| 配置 | **2核2G**（最低档就够，跑这套东西内存占用不到 100MB） |
| 地域 | **上海** 或 **广州**（国内，连千川 API 快；不要选海外） |
| 镜像 | **Ubuntu 22.04 LTS**（不要宝塔/应用镜像，要纯净系统） |
| 带宽 | 3M 够，这套任务只走出站 HTTPS |
| 安全组 | **只开 22（SSH）**，其它端口全部不要开 |

价格参考：新用户活动价 68–99 元/年，日常价约 480 元/年。这个任务 1核1G 也能跑。

**不需要开任何 Web 端口。** 这套程序只主动往外发请求，不接受任何外部连接，安全组只留 SSH 就是最安全的状态。

---

## 二、目录结构

```
qc_deploy/
├── install.sh              一键安装（服务器上跑）
├── run_hourly.sh           每小时执行一轮（cron 调它）
├── qc/
│   ├── qc_api.py           千川 API 客户端（自动刷新 token）
│   ├── monitor_multi.py    巡检主逻辑（5 账户 + 警戒线 + 归因）
│   └── notify.py           飞书发送（纯 HTTP，替代 lark-cli）
└── config/
    ├── app.json            千川应用凭据        ← 已填好
    ├── token.json          千川 token          ← 已填好
    ├── feishu.json         飞书凭据            ← **需要你填 app_secret**
    └── wallet_base.json    示例账户D共享钱包台账   ← 已填好锚点
```

`install.sh` 会装到 `/opt/qc_monitor`，密钥文件权限设 600，只有 root 能读。

---

## 三、部署步骤

### 1. 你在飞书后台拿 App Secret

飞书开放平台 → 开发者后台 → 应用 `填这里：飞书应用 App ID（cli_ 开头）` → **凭证与基础信息** → 复制 **App Secret**。

拿到后填进 `config/feishu.json` 的 `app_secret` 字段。`open_id` 已经是你的（你的 open_id），同一个应用下不会变。

> 为什么不用 lark-cli：它的登录态存在 Mac 钥匙串里，云服务器上没有，照搬过去会直接报错。改成标准 API 后零依赖。

### 2. 服务器开通后，把包传上去

```bash
# 在你这台 Mac 上执行（把 IP 换成服务器的）
scp -r ~/开发工具/2026-10-01-00-18-45/qc_deploy root@<服务器IP>:/root/
```

### 3. 服务器上安装

```bash
ssh root@<服务器IP>
cd /root/qc_deploy
bash install.sh
```

装完会自检飞书凭据，输出 `✓ 飞书凭据通了` 和 crontab 那一行。

### 4. 手动跑一轮验证（会真的推到飞书）

```bash
/opt/qc_monitor/run_hourly.sh
tail -30 /opt/qc_monitor/logs/hourly-$(date +%Y%m%d).log
```

日志里应该看到 5 条 `[OK n] msg_n.txt -> om_xxxx`，最后 `pushed ok=5 fail=0`。飞书里会收到 5 条消息。

### 5. **停掉本机的定时任务**（关键，别漏）

部署成功并验证没问题后，在 开发工具 里删掉「千川五账户整点巡检」这个 automation。

原因：千川的 `refresh_token` 每刷新一次会**轮换**。两边都在跑就会各刷各的，把对方的凭证作废，结果两边一起失效，只能重新扫码授权。

迁移完成后，**云服务器是唯一的 token 持有者**，本机只用来手动查询。

---

## 四、跑起来之后

| 想做什么 | 命令 |
|---|---|
| 看今天的日志 | `tail -f /opt/qc_monitor/logs/hourly-$(date +%Y%m%d).log` |
| 看最近产出 | `ls -lt /opt/qc_monitor/qc/monitor/ \| head` |
| 只验发送不发 | `cd /opt/qc_monitor && python3 qc/notify.py --dry` |
| 手动补跑一轮 | `/opt/qc_monitor/run_hourly.sh` |
| 改警戒线 | 编辑 `/opt/qc_monitor/qc/monitor_multi.py` 里的 `ACCOUNTS` |
| 改推送频率 | `crontab -e`，把 `5 * * * *` 改成 `*/30 * * * *` 即每半小时 |

---

## 五、几个坑（已经处理好了，说明一下）

| 坑 | 处理方式 |
|---|---|
| 服务器默认 UTC，「今日消耗」会差 8 小时 | `install.sh` 里 `timedatectl set-timezone Asia/Shanghai`，`run_hourly.sh` 里再 `export TZ` 兜一层 |
| 上一轮没跑完下一轮又启动，共享钱包台账被重复扣减 | `flock` 全局锁 + 脚本内 900 秒锁，两层防护 |
| 本轮被锁跳过，却把上轮的旧消息又发一遍 | `notify.py` 检查消息清单 mtime，超过 15 分钟拒绝发送 |
| 飞书 token 2 小时过期 | 每轮现换 `tenant_access_token`，命中失效码自动重换重试 |
| 微信/飞书发送失败静默跳过 | 按条打印 `[FAIL n] code= msg=`，退出码 2，日志里能查到 |

---

## 六、出问题怎么办

**`✗ 飞书凭据不可用`**
App Secret 填错了，或者应用没开 `im:message:send_as_bot` 权限。去飞书开放平台检查。

**飞书收不到消息，但日志显示 OK**
机器人可能被移出了会话。在飞书里给机器人发任一条消息重新建立会话。

**日志里出现 `code=99991400` 或 `40000`**
千川接口限流，下一轮会自动恢复。连续多轮出现再找我。

**千川报 `refresh failed`**
refresh_token 失效了（超过 30 天没跑，或两边同时刷新被踢）。需要重新走一次扫码授权，把新的 token 刷进 `qc/token.json`。

**服务器重启后不推了**
`crontab` 和 `flock` 都是系统级的，正常不会丢。检查 `systemctl status cron`。

---

## 七、安全

- `app.json` / `token.json` / `feishu.json` 权限 600，仅 root 可读，`config` 目录 700
- 这套包里有真实的千川 refresh_token 和飞书 App Secret，**不要传网盘、不要进 Git 仓库、不要发群**
- 服务器安全组只开 22，程序不监听任何端口
