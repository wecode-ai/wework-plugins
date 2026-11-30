---
name: wework-figma-create-new-file
description: "**MANDATORY prerequisite** — you MUST invoke this skill BEFORE every `create_new_file` tool call. NEVER call `create_new_file` directly without loading this skill first. Trigger whenever the user wants a new blank Figma file — a new design, FigJam, or Slides file — or when you need a fresh file before calling `use_figma`. Usage — /wework-figma-create-new-file [editorType] [fileName] (e.g. /wework-figma-create-new-file figjam My Whiteboard, /wework-figma-create-new-file slides Q3 Review)"
disable-model-invocation: false
---

## Wework connection

Use only tools from this plugin's `wework_figma` local MCP. Before the first
Figma call in this workflow, read [connection and authorization](../../docs/connection.md).
First call `list_figma_tools` to discover the authorized official Figma tools and
schemas. Every Figma tool named below (such as `whoami`, `create_new_file`,
`get_design_context`, or `use_figma`) is called through `call_figma_tool` with
`name` set to that exact remote tool name and `arguments` set to its input object.
Do not look for those remote names as standalone Wework tools. The local MCP
proxies the result, including text and images, without inventing tool capabilities.

On `connector_auth_required`, preserve `pluginKey=wework-figma` and
`connectorSlug=wework-figma-account`, stop, and end the turn so Wework displays its
standard connector card. Resume only the blocked operation after login. Cloud
account errors require the source desktop connection and a device grant; never
start a browser login on the cloud worker. Do not substitute the upstream
Figma app, another plugin, a personal access token, or a desktop MCP server.
Never claim a write succeeded without a successful tool result.

# create_new_file — Create a New Figma File

**MANDATORY: load this skill before every `create_new_file` tool call.** It encodes the plan-resolution decision tree, the editor-type contract, and the post-creation handoff to `use_figma`.

Use the `create_new_file` MCP tool to create a new blank Figma file in the user's drafts folder. This is typically used before `use_figma` when you need a fresh file to work with.

## Skill Arguments

This skill accepts optional arguments: `/wework-figma-create-new-file [editorType] [fileName]`

- **editorType**: `design` (default), `figjam`, or `slides`
- **fileName**: Name for the new file (defaults to "Untitled")

Examples:
- `/wework-figma-create-new-file` — creates a design file named "Untitled"
- `/wework-figma-create-new-file figjam My Whiteboard` — creates a FigJam file named "My Whiteboard"
- `/wework-figma-create-new-file design My New Design` — creates a design file named "My New Design"
- `/wework-figma-create-new-file slides Q3 Review` — creates a Slides presentation named "Q3 Review"

Parse the arguments from the skill invocation. If editorType is not provided, default to `"design"`. If fileName is not provided, default to `"Untitled"`.

## Workflow

### Step 1: Resolve the planKey

The `create_new_file` tool requires a `planKey` parameter. Follow this decision tree:

1. **User already provided a planKey** (e.g. from a previous `whoami` call or in their prompt) → use it directly, skip to Step 2.

2. **No planKey available** → call the `whoami` tool. The response contains a `plans` array. Each plan has a `key`, `name`, `seat`, and `tier`.

   - **Single plan**: use its `key` field automatically.
   - **Multiple plans**: ask the user which team or organization they want to create the file in, then use the corresponding plan's `key`.

### Step 2: Call create_new_file

Call the `create_new_file` tool with:

| Parameter    | Required | Description |
|-------------|----------|-------------|
| `planKey`   | Yes      | The plan key from Step 1 |
| `fileName`  | Yes      | Name for the new file |
| `editorType`| Yes      | `"design"`, `"figjam"`, or `"slides"` |

Example:
```json
{
  "planKey": "team:123456",
  "fileName": "My New Design",
  "editorType": "design"
}
```

### Step 3: Use the result

The tool returns:
- `file_key` — the key of the newly created file
- `file_url` — a direct URL to open the file in Figma

Use the `file_key` for subsequent tool calls like `use_figma`.

## Important Notes

- The file is created in the user's **drafts folder** for the selected plan.
- Supported editor types are `"design"`, `"figjam"`, and `"slides"`.
- If `use_figma` is your next step, load the `wework-figma-use` skill before calling it.

## Editor-specific notes

### Slides — newly created files have an empty grid

A `slides` file produced by this tool starts with **zero rows and zero slides** — `figma.getSlideGrid()` returns `[]`, not a default first slide. The page's only child is the `SLIDE_GRID` node itself, which is empty until you create content. The first call to `figma.createSlide()` implicitly creates row 0 and inserts the new slide there.

If your follow-up `use_figma` script assumes at least one slide exists (e.g. to read theme tokens off it), guard for the empty case or call `createSlide()` first. See [wework-figma-use-slides → slide-grid](../wework-figma-use-slides/references/slide-grid.md) for full details.
