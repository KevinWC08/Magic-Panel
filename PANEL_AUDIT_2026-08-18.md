# Panel 运行审计（2026-08-18）

范围：生产机当前运行状态、Panel 源码、部署代理、systemd 单元和首次安装脚本。本文不包含任何密码、域名、IP 或证书内容。

## 当前确认可用的链路

- `trojan-panel.service`、`trojan-panel-deploy.service`、`magic-panel-trojan.service` 均为 active 且 enabled。
- Panel 监听 `0.0.0.0:8000`；Trojan-Go 监听 `443`，本地管理 API 监听 `127.0.0.1:10000`。
- 旧 `trojan-go.service` 为 inactive + disabled。当前代理二进制和配置分别为 `/usr/local/bin/trojan-go`、`/etc/trojan-go/config.json`。
- Panel 的用户同步日志在本次开机后没有新的异常。

## 本次已修复（2026-08-18）

- 日志页改为读取 `magic-panel-trojan` 的 systemd journal，不再依赖虚假的日志文件路径。
- 服务器重启改由既有 root 部署代理执行，不再依赖缺失的 reboot socket/service。
- TLS 状态直接从当前 Trojan-Go 配置与证书文件计算，不再依赖未写入的状态文件。
- 安装脚本与 README 统一到 `magic-panel-trojan.service`、`/usr/local/bin/trojan-go`、`/etc/trojan-go/config.json`。
- 安装脚本与部署代理都会创建 Certbot deploy hook，在续期后重启 `magic-panel-trojan`。
- setup 脚本与部署代理都会创建 `/var/lib/trojan-go`，确保 systemd 的 WorkingDirectory 存在。

## 产品调整（2026-08-19）

- 已移除 Panel 中的部署中心入口与页面；首次安装、证书申请、Trojan-Go 下载、配置和自启统一由交互式 `install.sh` 完成。
- 已删除遗留的部署预检、部署任务、全局部署配置和管理状态 API，以及对应的无路由页面模板；不再保留可被调用但没有产品入口的部署后端。
- README 不再提供会漏启 `magic-panel-trojan` 的首次手动安装分支；首次安装仅使用 `install.sh`，已安装机器的手动说明只覆盖 Panel 更新与 Trojan-Go 服务恢复。

## 必修问题

### 1. Panel 日志页面没有数据

- 根因：Panel API `/api/logs` 只读取 `TROJAN_LOG` 指向的文件；当前配置指向 `/var/log/trojan-go/trojan-go.log`，但 `/var/log/trojan-go/` 不存在。
- 实际日志：Trojan-Go 当前只写入 systemd journal。
- 修复方向：日志 API 改为通过受控代理读取 `journalctl -u magic-panel-trojan`，或在 Trojan-Go 服务中明确配置并创建日志文件。二者只能保留一种作为唯一事实来源。
- setup 脚本：不得再默认写一个未创建、未被服务使用的 `TROJAN_LOG` 路径。

### 2. “重启服务器”按钮必然失效

- 根因：Panel 调用 `/run/trojan-panel-reboot.sock`，但 `trojan-panel-reboot.socket`、`trojan-panel-reboot.service` 和该 socket 都不存在。
- 修复方向：将重启动作并入现有 `trojan-panel-deploy` root 代理，或随安装脚本完整安装并启用专用 reboot 单元；不要保留半套 socket 设计。
- setup 脚本：若保留按钮，就必须安装其服务单元并验证 socket 存在；否则从页面和路由删除。

### 3. TLS 状态页会误报

- 根因：Panel 和部署代理读取 `/var/lib/trojan-panel/trojan-go-tls.json`，但部署流程从不写这个文件。
- 影响：证书/预检页面可能显示“未找到证书”，即使 Trojan-Go 正在使用有效证书。
- 修复方向：直接读取 `/etc/trojan-go/config.json` 与证书文件存在性，或在每次部署后原子写入该状态文件；只能选择一份状态来源。

### 4. 首次安装说明仍引用旧布局

- `README.md` 仍写入/展示 `trojan-go.service` 与 `/root/trojan-go/config.json`。
- 实际新布局是 `magic-panel-trojan.service`、`/usr/local/bin/trojan-go`、`/etc/trojan-go/config.json`。
- 修复方向：README、setup 脚本、systemd 模板、Panel 文案必须同一次修改，禁止再出现两套路径。

### 5. 证书自动续期不会通知 Trojan-Go

- `certbot.timer` 已启用，但未发现任何 renewal deploy hook。
- 影响：证书续期后 Trojan-Go 进程不会自动重新加载新证书。
- 修复方向：安装一个 deploy hook，仅执行 `systemctl restart magic-panel-trojan`。

### 6. 部署代理权限模型与 Panel 逻辑不统一

- Panel 以 `trojan-panel` 用户运行；部署代理以 root 运行。
- 代理 socket 当前为 `0666`，任意本机用户都可请求部署或重启；这是功能上能跑、权限边界上不清晰的临时方案。
- 修复方向：用专用 group/socket mode 或让 Panel 仅通过一个窄动作集调用代理。不要再让 Panel 直接试图调用 root-only systemctl/文件。

## 次要问题与清理项

- `/root/trojan-go/` 与旧 `trojan-go.service` 仍保留，是历史遗留；当前不参与启动，但会继续制造“旧密码/旧配置仍可用”的误解。完成稳定运行验证后再做一次显式归档或删除，不应由 setup 脚本继续创建。
- `/manage` 页面遗留一套旧的“服务操作”UI，前端调用 `/api/manage/service`，但当前服务端没有对应 POST 路由；页面虽不在主导航，仍是死代码。
- 部署代理在下载 Trojan-Go 时只在二进制不存在时下载，没有版本记录、升级路径或下载失败清理。
- 部署代理的任务记录与 Panel 旧任务记录有两种字段结构（`steps` 与 `details`），应统一为一种。
- 部署任务写入 root 拥有的运行文件，Panel 读取依赖目录权限；应统一所有权与文件模式。
- Panel 的 8000 端口按当前需求暴露公网且使用 HTTP；这是已接受的产品决定，但 setup 脚本和 README 应明确这一事实，避免误以为它被 443 保护。

## setup 脚本重写的验收标准

1. 只生成一种路径布局：二进制 `/usr/local/bin/trojan-go`，配置 `/etc/trojan-go/config.json`，服务 `magic-panel-trojan.service`。
2. 安装后仅启用 Panel 和部署代理；用户完成面板部署后才启用 Trojan-Go 服务。
3. 由部署代理一次性完成：下载、配置、证书、API 启用、TLS 状态写入、服务启用、443/API/Panel 健康检查。
4. 日志、重启服务器、重启 Trojan-Go 都走同一个 root 代理，不保留失效 socket 或直接 systemctl 调用。
5. Certbot deploy hook 随安装创建并验证。
6. setup 结束时执行真实检查：Panel `/healthz`、服务 enabled 状态、代理 socket、目录与文件权限；部署完成时追加 443、10000、证书和 API 检查。
7. README 与脚本中的路径、服务名和手动运维命令必须一致。
