# 钉钉插件

该插件将 DingTalk Workspace CLI 的完整 DWS 单体技能资料适配为
Wegent/WeWork 可发布的 Codex 插件。

0.3.11 修复云端 `run-dws.sh` 和 `run-dws.ps1` 调用 `chat message download-media`
返回 `plugin_auth_execution_failed` 的问题。包装器沿用当前账号，通过
`chat +messages-resource-download` 下载一次。可以省略 `--output`，也可指定
当前工作目录下的文件名，如 `--output ./photo.png`。不会覆盖已有文件或返回签名链接。
本机 DWS 用法不变。

0.3.10 云端通过 `chat +messages-resource-download` 下载聊天图片，默认保存在
当前工作目录，返回 `localPath` 和 `sizeBytes`。托管连接读取原图时，复用 DWS
的地址校验，在请求前将受信任的公网 OSS 签名地址升级到 HTTPS。已有账号无需重新授权。

0.3.9 支持通过 WeWork 托管的钉钉连接读取聊天原图。需要配套的执行器支持
`dingtalk-access` 下载原图。WeWork 1.3.1 原版执行器只允许旧连接 `dingtalk`
执行此操作，单独升级插件或本机 DWS 无法解除这一限制。现有登录方式和账号标识保持不变。

0.3.8 云端快照到期或剩余有效期不超过 30 秒时，通知支持恢复的宿主向来源设备请求同步。
不传输刷新令牌，不自动重试原操作。本机 DWS 登录和刷新方式保持不变。

0.3.5 包含云端授权能力清单读取修复：优先读取 `manifest-v2.json`，保留旧宿主
`manifest.json` 支持及现有本地登录流程。发布校验见[仓库清单](../../README.md#cloud-authentication-fix-versions)。

## 运行方式

- 本机 DWS 保管刷新凭据，WeWork 通过 `dingtalk-access` 向云端同步短期访问凭据。
- 首次使用时，Skill 通过 `scripts/ensure-dws-ready.*` 检查本机 CLI。
- 如果 PATH 中没有可用的 `dws`，脚本会把经过 SHA-256 校验的官方
  DWS CLI 1.0.58 安装到当前用户目录：
  - macOS/Linux：`~/.wegent-executor/tools/dws/1.0.58/<platform>/dws`
  - Windows：`%LOCALAPPDATA%\Wegent\tools\dws\1.0.58\win32-x64\dws.exe`
- 如果尚未登录，脚本执行 `dws auth login --format json`，打开本机浏览器完成
  OAuth 回调，并在回调成功后最多用 30 秒确认本机登录态可用。状态检查会重试
  DWS 凭据落盘期间的瞬态空输出、无效 JSON 或尚未包含认证字段的 JSON。推荐 PAT 权限属于具体操作，
  不在安装弹框中预先申请，避免 OAuth 已成功后仍因第二段权限轮询而持续等待。
  Windows 上即使 DWS 登录进程在凭据落盘后仍未退出，插件也会以已持久化状态为准，
  从登录命令输出确认成功、清理残留进程释放凭据锁，再验证本机状态并完成授权。
  每次状态检查都有独立超时，不会因为凭据锁或 CLI 异常而无限阻塞。凭据和自动刷新状态由 DWS 在本机管理。
- 准备脚本不会只相信 `auth status` 的退出码（该命令在未登录时也可能返回
  0）；它会解析 `authenticated` 字段，并用 `contact user get-self` 做一次
  不修改数据的鉴权探针。只有明确的认证错误才会触发重新登录。
- 后续业务请求通过 `scripts/run-dws.*` 调用 CLI。技能自带的复合 Python
  脚本通过 `scripts/run-python.*` 执行，以便自动注入本地 DWS 路径。
- Windows PowerShell 5.1 下所有原生命令统一通过兼容边界执行：正常写入 stderr
  的授权进度不会触发终止错误，最终结果始终以原生退出码判定。

发布包内置各平台的原生账号适配器，不含用户凭据。本机 CLI 的下载地址和 SHA-256
来自官方 DWS CLI 1.0.58 GitHub Release。

## 本地验证

```bash
sh scripts/test-local-auth.sh
```

Windows PowerShell 5.1：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/test-local-auth.ps1
```

## 来源与许可

`skills/dws/` 基于 DingTalk Workspace CLI 发行的 Apache-2.0 Skill 资料，
为适配 Wegent 本地安装和认证流程修改了 `SKILL.md`。原始 `LICENSE` 和
`NOTICE` 均保留在该目录。
