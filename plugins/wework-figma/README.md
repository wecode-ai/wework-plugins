# Figma（Wework）

`wework-figma` 将上游 Figma 工作流迁移为独立 Wework 插件。插件身份、MCP
服务名和 Skill 名称均与上游分开，通过 `https://mcp.figma.com/mcp` 访问 Figma。
移除了上游 ChatGPT App 绑定，0.2.0 补齐插件内 OAuth、原生连接器及本地 MCP。
0.2.1 修复原生授权失败的 `hint` 输出；注册 403 和云设备限制等错误可以保留到宿主界面。

本版本是**已实现连接器、待真实授权验收的测试包**。Figma 官方要求新 MCP 客户端获得 Catalog
准入；仅安装插件不代表 Wework 已获得准入。当前未验证 Wework 中的真实授权和业务
调用，也不承诺全部上游工具已向 Wework 开放。

## 工作流

保留上游 12 个 Skill，并统一使用 `wework-figma-` 前缀：

- `design-to-code`：读取设计上下文并实现项目代码。
- `code-connect`：创建和维护 Code Connect 模板。
- `create-new-file`：创建 Design、FigJam 或 Slides 文件。
- `generate-design`、`generate-library`：构建界面和设计系统。
- `generate-diagram`：生成 FigJam 图表。
- `use`、`use-figjam`、`use-slides`：按编辑器类型操作画布。
- `use-motion`、`implement-motion`：编辑动效、将动效实现为代码。
- `swiftui`：SwiftUI 与 Figma 的双向工作流。

工具由 Figma 服务发现，不在插件中伪造工具实现。具体功能取决于服务端向客户端
开放的工具、用户权限、计划、席位和额度。创建或修改文件必须符合用户的任务授权。

## 安装和连接

将此目录打包导入 Wework。执行设备需要 Node.js 和 Python 3.10+；Windows 支持
`py -3`。插件中包含公共账号认证 SDK，不需要读取 Wegent 开发仓库。

在插件详情的连接器模块连接 `wework-figma-account`，通过系统浏览器完成 Figma
官方授权。未登录时，本地 MCP 仍有工具可调用，会返回精确的 `connector_auth_required`
身份，交由 Wework 通用授权卡处理。健康检查、取消和退出使用标准 `localAuth`。

本包不包含 Client ID、Client Secret、个人令牌或账号凭据。动态客户端注册、state、
PKCE、本机回调、令牌保存和刷新由插件实现，凭据保存在用户私有目录，不写入插件包。
Figma REST OAuth App 的 Client ID 和 scopes 不能直接用于解锁 MCP。

本地 MCP 提供 `list_figma_tools` 和 `call_figma_tool` 两个稳定入口。前者获取官方
实际工具及 schema，后者调用相应工具并保留文字、图像等结果。不会伪造上游工具。
输入最多 16 KiB，业务输出最多约 900 KB；较大的脚本和节点需要拆分。

## 云端设备

本机连接后，宿主通过 `accountAuth` 同步 Access Token 快照，并按账号连接的设备
权限提供给云端业务。每次 MCP 业务调用均先经过 SDK，云端不读取本机认证文件，也不
启动浏览器。Refresh Token 和动态客户端秘密始终留在源设备，不上传、不进入模型。

源设备是唯一刷新方。快照过期后，需要源设备刷新并由宿主重新同步；本版本不支持
源设备离线时由云端自动续期。真实自动同步、设备授权和云端画布写入仍待实机验收。
不应将 SDK 接入或协议测试通过记作云端业务验收通过。

详细步骤和错误边界见 [连接说明](docs/connection.md)，验收状态见
[验证记录](docs/verification.md)。

## 来源和许可

源自 `openai/plugins` 的 `plugins/figma`，固定提交
`981b02c0c44058b595f3b4180002c3ae3c806d40`（上游插件版本 `2.0.20`）。
迁移保留技能、引用、脚本示例及图标，排除上游 App 绑定、过期 lock、示例 hooks、
agents、commands 和静态 UI。完整文件来源和迁移后摘要见
[upstream-source.json](upstream-source.json)。

Figma 材料继续适用 [LICENSE.txt](LICENSE.txt) 中的 Figma Developer Terms，
不改为本仓库根目录的 Apache-2.0。Wework 适配不表示 Figma 官方背书。

官方参考：[远程 MCP](https://developers.figma.com/docs/figma-mcp-server/remote-server-installation/)、
[支持的客户端](https://developers.figma.com/docs/figma-mcp-server/mcp-clients-issues/)、
[REST scopes 与 MCP 的区别](https://developers.figma.com/docs/rest-api/scopes/)。
