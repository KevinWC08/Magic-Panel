# Trojan-Go Insight

一个面向个人服务器的一键 Trojan-Go 部署、用户管理和流量观察面板。

## 功能

- 域名与证书邮箱的简化配置
- 一键准备 Trojan-Go、Certbot、TLS 证书与 systemd 服务
- 部署进度与失败原因展示
- Trojan 用户、限速、在线 IP、流量周期和实时趋势
- 日常服务状态与重新配置入口

## 运行时数据

仓库刻意不包含任何实例数据。启动前复制 `.env.example` 到受保护的运行配置文件，并为每个实例独立生成密码与会话密钥。

以下内容不得提交：

- Panel 登录密码、会话密钥
- Trojan 用户密码及 `users.json`
- Trojan-Go `config.json`
- Let’s Encrypt 证书和私钥
- 数据库、日志、部署任务、备份、下载的二进制
- 真实域名、IP、邮箱（公开仓库请使用示例值）

## 部署结构

- `app/`：Panel 后端与统计存储
- `static/`：浏览器页面
- `agent/`：一键部署执行器
- `systemd/`：不含实例值的服务模板

运行时路径与服务账户请按你的服务器环境设置。
