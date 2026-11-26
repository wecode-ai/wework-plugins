# Figma（Wework）

`wework-figma` 将上游 Figma 工作流迁移为独立 Wework 插件。插件身份、MCP
服务名和 Skill 名称均与上游分开，通过 `https://mcp.figma.com/mcp` 访问 Figma。
移除了上游 ChatGPT App 绑定，MCP 显式声明 `auth: "oauth"`。

本版本是**待真实授权验收的迁移包**。Figma 官方要求新 MCP 客户端获得 Catalog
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

将此目录打包导入 Wework，或通过已发布的 Wework 插件市场安装。
在支持原生远程 MCP OAuth 的 Wework 运行时中，连接本插件的 `wework_figma` MCP，
通过系统浏览器完成 Figma 官方授权。若当前运行时没有远程 MCP 授权入口，记录为
宿主通用能力缺口；本包不会用 ChatGPT App 或本机凭据脚本绕过。

本包不包含 Client ID、Client Secret、个人令牌或账号凭据。OAuth 客户端注册、
state、PKCE、令牌保存和刷新由运行时的标准 MCP OAuth 客户端处理。
Figma REST OAuth App 的 Client ID 和 scopes 不能直接用于解锁 MCP。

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
