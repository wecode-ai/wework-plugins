# 验证记录

## 当前状态

2026-12-01：0.2.1 修复原生授权错误缺少 `hint` 的协议问题，避免宿主丢失真实原因。
用户截图及本机公开安装记录已确认 0.2.0 连接器出现，但授权仍未成功。真实端到端
验收保持未通过，不因新增提示或协议测试而标记为可用。

2026-11-30：0.2.0 已实现插件内 OAuth、原生连接器、本地 MCP 和账号 SDK 业务委托，
尚未完成 Figma 官方真实授权、原生安装后的连接状态和真实云端画布业务验收。

2026-11-26 的 0.1.0：上游 12 个工作流已迁移，源提交固定为
`981b02c0c44058b595f3b4180002c3ae3c806d40`。配置使用 Figma 官方远程 MCP 和
原生 OAuth，已移除上游 App 绑定。尚未确认 Wework 的 Figma MCP Catalog 准入。

## 公开服务探测

2026-11-26 使用无凭据请求，仅验证公开网络和 OAuth 发现协议，没有注册客户端、发起用户
授权或读取私人文件。

- `POST https://mcp.figma.com/mcp` 的 MCP initialize 返回 HTTP 401。
- `WWW-Authenticate` 指向 Figma 的 OAuth Protected Resource 元数据，scope 为
  `mcp:connect`。
- Protected Resource 元数据声明 resource 为 `https://mcp.figma.com/mcp`，授权服务
  为 `https://api.figma.com`。
- 授权服务元数据提供 Figma 官方授权、令牌和动态注册端点，支持 PKCE S256、
  authorization code 和 refresh token。

以上不证明 Wework 获得 Catalog 准入，也不证明运行时授权成功。

### 2026-12-01 实测阻塞

- 官方 discovery GET 成功。用已安装 0.2.0 的代码和临时状态目录复现注册阶段，
  `POST https://api.figma.com/v1/oauth/mcp/register` 返回 HTTP 403；没有到达浏览器
  授权阶段。额外检查确认响应经 Figma 的 CloudFront 返回，正文只给出 Forbidden，
  没有说明具体拒绝策略。官方仍要求新客户端准入，但不能把这次 403 确切归为某项
  策略，也不能通过冒用其他客户端身份绕过。
- 原插件只输出 `message`，而通用宿主的 browser_oauth 仅保留 `hint`，因此弹窗显示
  `Browser authorization did not complete`。0.2.1 为原生错误统一输出脱敏 `hint`，
  并保留注册拒绝的 HTTP 403 与错误码。
- 当前验收宿主的作者源和运行缓存是 0.2.0，但同一安装记录指向的账号可信制品仍为
  0.1.0，后者没有 connectors。健康日志明确返回 `plugin_auth_definition_mismatch`。
  需要先核对账号安装的 releaseId：若仍是旧版，走标准账号版本更新；若后台已新版，
  则重新协调设备下发。不要手改缓存、可信 store 或认证定义来绕过校验。
- “同步到当前账号”是个人插件包/安装关联，不是 OAuth 凭据同步。当前宿主对已有
  安装保留旧 release；仅发布作者源码、或重复点击此菜单，都不保证升级可信账号制品。

上述探测没有完成用户授权，没有读取私人 Figma 文件或导出已有账号凭据。

## 本地检查

0.2.1 的 34 项测试通过，新增宿主仅保留 hint 的回归覆盖、云设备提示、异常脱敏、
未登录健康提示，以及注册 403 在打开浏览器之前失败的集成测试。

0.2.0 协议测试使用合成 OAuth/MCP 服务，28 项通过。覆盖 PKCE、state/issuer 校验、
拒绝/超时、退出竞态、串行刷新和不确定刷新、官方工具 schema/文字/图片透传、SSE、
重定向隔离、稳定 stdio 工具、SDK 私有凭据 Socket、云端 Broker 身份及禁止本机回退。
这些不是 Figma 官方或 Wework 实机端到端验收。

0.2.0 源码通过 Wework 官方结构校验和 SDK vendor --check；仓库兼容性套件
12 项中 11 项通过，PowerShell 项因本机未安装而跳过。

2026-11-26 的 0.1.0 检查结果：

- Wework 官方结构校验器：源码目录与 ZIP 解包目录均通过。
- `test_wework_figma.py`：4 项通过；在解包目录再次运行同一组检查，4 项通过。
- 仓库 Windows 兼容性套件：12 项，11 项通过、1 项因本机没有 PowerShell 跳过。
- Wework 后端实际 `PluginPackageParser.parse_package`：识别 `wework-figma` 0.1.0、
  12 个 Skill、1 个 `wework_figma` 远程 MCP；OAuth 字段在解析后完整保留。
- ZIP CRC 完整、隐藏配置文件保留、包内无符号链接；Markdown 本地引用完整。

自动化检查覆盖独立身份、无 App 绑定/静态凭据、显式 OAuth、技能引用完整性和来源
摘要。它们不模拟用户授权，不替代真实端到端验收。

0.1.0 阶段曾在 Wework 开发实例打开“导入插件”并定位本地 ZIP；选包时 Mac 已锁屏，未完成
导入预览或安装。此观察不能记为安装成功。没有修改宿主代码或现有账号授权。

## 发布前必须完成的真实验收

以下完整验收尚未通过；0.2.0 的连接器显示已经由用户截图确认：

1. Wework 中导入 0.2.0，显示 `Figma（Wework）`、12 个 Skill、1 个本地 MCP 和
   `wework-figma-account` 连接器，健康状态为需登录。
2. 从 Wework 原生连接器发起授权，确认浏览器为 Figma 官方域名，回到
   Wework 显示已连接；记录所用 Wework 版本和 Figma 客户端准入状态。
3. 取消、拒绝授权和 OAuth 失败保持未连接，能够重新发起授权。
4. 授权后在 Wework 通过两个稳定 MCP 工具实际调用 `whoami`、读取有权限的文件/节点，完成设计
   上下文/截图读取；创建或修改画布需用户指定测试文件并授权，再读回验证。
5. 私有文件权限不足、文件不存在和限流的错误不会变成重复登录。
6. 授权过期、刷新及服务端撤销后状态一致，无法继续用失效凭据操作。
7. 从 Wework 断开后，刷新状态为未连接，业务调用不能沿用旧连接。
8. 安装上游 Figma 与此包时身份独立；选中此包只使用其 MCP，且无 ChatGPT/OpenAI
   Connector 业务请求。
9. 源设备原生登录后后台账号同步成功；授予云设备使用权，在截图所示云任务中实际
   完成工具发现、创建登录表单和读回。断开/撤销设备权限后不能继续调用，过期不会
   在云端发起登录或回退到本机凭据。单独记录快照更新和源设备离线时的行为。

在以上验收完成前，不将此包标记为发布就绪或完整迁移验收通过。
