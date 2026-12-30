# aliyun-ddns

阿里云云解析 DNS 动态域名（DDNS）工具，Docker 部署。

定时检测本机公网 IPv4，发生变化时调用阿里云 DNS API 更新域名的 A 记录，并可通过云湖机器人推送变更通知。

## 特性

- **零第三方依赖**：仅用 Python 标准库实现阿里云 RPC 签名（HMAC-SHA1）
- **幂等更新**：公网 IP 未变化时不调用 API，节省调用配额
- **多源取 IP**：4 个公网 IP 回显服务多数投票，避免单一来源误判
- **自动创建/更新**：解析记录不存在时自动新增，存在时按需更新
- **容器化**：python:3.12-alpine，非 root 运行，资源限制，健康检查，异常自动重启
- **通知可选**：云湖机器人推送，发送失败不影响主流程
- **日志轮转**：5 MB × 4 份，自动清理历史

## 快速开始

```bash
git clone https://github.com/yimu56/aliyun-ddns.git
cd aliyun-ddns

# 挂载目录必须先存在且属主与容器运行用户一致
mkdir -p logs data

cp .env.example .env
# 编辑 .env，填入 AccessKey 与域名

docker compose up -d --build
```

首次启动后查看日志：

```bash
docker compose logs -f
tail -f logs/ddns.log
```

## 配置项

配置写在 `.env` 文件，修改后执行 `docker compose up -d --force-recreate` 生效。

| 变量 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `ALIYUN_AK_ID` | 是 | - | 阿里云 AccessKey ID |
| `ALIYUN_AK_SECRET` | 是 | - | 阿里云 AccessKey Secret |
| `DDNS_DOMAIN` | 是 | - | 主域名，例如 `example.com` |
| `DDNS_RR` | 否 | `@` | 主机记录，`@` 表示主域名本身，`www` 表示 `www.example.com` |
| `DDNS_TTL` | 否 | `600` | 解析记录 TTL，单位秒 |
| `DDNS_INTERVAL` | 否 | `300` | 检查间隔，单位秒 |
| `DDNS_NOTIFY_ENABLED` | 否 | `false` | 是否启用云湖机器人通知 |
| `DDNS_WEBHOOK` | 否 | - | 云湖机器人 Webhook 地址 |
| `DDNS_RECV_ID` | 否 | - | 接收方 ID |
| `DDNS_RECV_TYPE` | 否 | `user` | 接收方类型：`user` 或 `group` |

容器内以 `user: "1000:1000"` 运行。宿主机运行用户 uid 不是 1000 时，需将 `docker-compose.yml` 中的 `user` 改为对应值，或对 `logs/`、`data/` 执行 `chown`。

## 工作方式

1. `runner.py` 启动后立即执行一次，之后按 `DDNS_INTERVAL` 周期调度，并扣除单次执行耗时
2. `ddns.py` 通过 4 个回显服务获取公网 IPv4，按多数投票取值
3. 调用 `DescribeDomainRecords` 查询目标主机记录的当前值
4. 值一致则记录日志后退出，不调用写接口
5. 值不一致则调用 `UpdateDomainRecord` 更新，记录不存在则调用 `AddDomainRecord` 新增
6. 结果写入 `data/last_ip`，并按配置推送云湖通知

## 目录结构

```
.
├── app/
│   ├── ddns.py            # 主逻辑：取 IP、查记录、更新、通知
│   └── runner.py          # 容器入口：循环调度
├── Dockerfile
├── docker-compose.yml
├── .env.example
├── .gitignore
├── LICENSE
└── README.md
```

运行时由 Docker 挂载以下目录：

| 挂载点 | 容器内路径 | 说明 |
| --- | --- | --- |
| `./logs` | `/logs` | 日志文件 `ddns.log` |
| `./data` | `/data` | 最近一次写入的 IP 状态 `last_ip` |

## 常用命令

```bash
docker compose ps                         # 容器状态
docker compose logs -f --tail=50          # 容器日志
tail -f logs/ddns.log                     # 文件日志
docker compose restart                    # 立即执行一轮
docker compose up -d --force-recreate     # 修改 .env 后重建
docker compose down                       # 停止并移除

# 修改代码后重建镜像
docker compose build --no-cache && docker compose up -d
```

## 阿里云授权

建议在 RAM 控制台创建子账号，仅授予 `AliyunDNSFullAccess` 权限，使用子账号的 AccessKey，不要使用主账号 AccessKey。

如需更小权限，可创建自定义策略，仅允许对目标域名调用云解析接口。

## 前置条件

- 域名已托管在阿里云云解析 DNS
- 机器具有动态公网 IPv4 地址
- 机器位于 NAT 之后时，域名解析指向的是出口路由器的公网 IP；如需从公网访问内网服务，还需在出口路由器配置端口映射

## 验证

```bash
dig +short example.com A @223.5.5.5
```

返回机器当前公网 IP 即生效。

## 故障排查

| 现象 | 可能原因 | 处理方式 |
| --- | --- | --- |
| 日志目录无文件 | 挂载目录属主与容器运行用户不一致 | 调整 `docker-compose.yml` 的 `user` 或对目录 `chown` |
| `InvalidTimeStamp.Format` | 系统时间偏差 | 校准宿主机时间 |
| `SignatureDoesNotMatch` | AccessKey 错误或时钟偏差 | 核对 `.env` 中的 AccessKey，检查时间同步 |
| 获取公网 IP 失败 | 容器网络不通或 DNS 异常 | 检查容器 DNS 与出网策略 |
| 解析未更新 | 域名未托管在阿里云云解析 | 在阿里云控制台确认域名归属 |

## 许可

[MIT](LICENSE) © yimu56
