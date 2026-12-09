# .tg 格式参考

来源：[aione-termgrid](https://github.com/ai-one-tech/aione-termgrid) `src/shared/schema.ts`（zod，权威）、`SettingsPanel.tsx`（布局编辑语义）、`TerminalGrid.tsx`（渲染映射）、`executionQueue.ts`（启动顺序）。README 里个别数值（如 delay 0-300）已过时，以本文件为准。

## 文件位置与命名

- 位置：工作区根目录的 `.term-grid/<name>.tg`；文件名只用小写字母、数字、连字符。
- 内容：YAML。扩展保存时用 `yaml` 库输出：2 空格缩进、**键按字母序排序**。手写时保持同样风格，diff 才干净。
- 读取时 zod 会**丢弃未知字段**，字段名拼错 = 静默丢失，下次保存就没了。

## 顶层字段

| 字段 | 类型 / 范围 | 默认 | 说明 |
|---|---|---|---|
| `name` | string 1-100 | 必填 | 配置显示名 |
| `layout` | object | 必填 | 见下 |
| `cells` | array 1-100 | 必填 | 终端格子，**按位置**映射 |
| `mergedCells` | array | `[]` | 合并区 |
| `language` | `zh` \| `en` | `zh` | 界面语言 |
| `initialDelay` | int 0-60000 ms | `2000` | 全局重启时，首个终端启动前的等待 |
| `maxOutputLines` | int 100-100000 | `5000` | 每个终端保留的输出行数 |

## layout

| 字段 | 范围 | 说明 |
|---|---|---|
| `rows` | int 1-10 | 行数 |
| `cols` | int 1-10 | 列数 |
| `colWidths` | number[] 每项 ≥ 0.1，可选 | 各列宽度比例，**长度必须 = cols**，否则被忽略 |
| `rowHeights` | number[] 每项 ≥ 0.1，可选 | 各行高度比例，**长度必须 = rows**，否则被忽略 |

改 rows/cols 后，旧的 colWidths/rowHeights 失效，应删除（界面也是这么做的）。

## cells[]

| 字段 | 类型 / 范围 | 必填 | 说明 |
|---|---|---|---|
| `id` | `^[a-z0-9-]+$`，全局唯一 | 是 | 常见 `cell-1`、`cell-0-1` |
| `title` | string 1-50 | 是 | 格子标题 |
| `cwd` | string | **是** | `.` 工作区根；`./sub` 相对工作区；`/abs` 绝对路径。目录不存在时回退到工作区根 |
| `command` | `null` 或对象 | 否 | `null`/缺省 = 只开默认 shell，不跑命令 |
| `command.default` | string | command 非 null 时必填 | 兜底命令 |
| `command.win32/darwin/linux` | string | 否 | 平台覆盖，优先于 default |
| `env` | `{字符串: 字符串}` | 否 | 值**必须是字符串**：`PORT: "3000"`，写 `PORT: 3000` 会校验失败整份配置打不开 |
| `envFiles` | string[] | 否 | `KEY=VALUE` 行格式（`#` 注释、空行忽略），相对路径基于工作区根；不存在的文件被跳过。`env` 与 envFiles 合并 |
| `order` | int ≥ 1 | 默认 1 | 启动顺序：**相同 order 并行，不同 order 按升序依次启动** |
| `delay` | int 0-60000 ms | 默认 0 | 该格子启动前再等待多久 |
| `borderColor` | `#RRGGBB` | 否 | 必须 6 位十六进制；预设：`#22c55e` 绿 `#3b82f6` 蓝 `#f59e0b` 琥珀 `#ef4444` 红 `#8b5cf6` 紫 `#06b6d4` 青 `#ec4899` 粉 `#6366f1` 靛 |
| `colSpan` / `rowSpan` | int ≥ 1 | 否 | 渲染层兼容字段；表达合并请用 `mergedCells`，不要用这两个 |

## 位置式映射（最容易出错的地方）

- 格子位置 = 数组下标：`index = row * cols + col`（行优先，行列都从 0 开始）。
- **cells 的数量应恒等于 `rows * cols`**。界面总是这样保存；少了会出现空位，多了被忽略。
- 因此「新增一个格子」= 占用一个空占位格，或增加一行/一列（会一次增加 cols/rows 个占位格）。「删除一个格子」= 把它重置为占位格，位置不会消失。占位格长这样：`{id: cell-r-c, title: "Terminal N", cwd: ".", order: N, delay: 0}`，N = `row*cols+col+1`。
- 调整 rows/cols 时，已有格子按**空间位置**保留（不是按数组顺序），新位置补占位格，越界的合并区丢弃。`tg.py resize` 已实现该语义。

## mergedCells[]

```yaml
mergedCells:
  - id: merged-1-0-1-1      # 约定：merged-{startRow}-{startCol}-{endRow}-{endCol}
    startRow: 1
    startCol: 0
    endRow: 1
    endCol: 1
```

- 坐标从 0 开始、闭区间，必须在 rows/cols 内。
- 界面只允许合并**同一行或同一列**的连续 ≥2 个格子；不同合并区不能重叠。
- 合并区显示的是**左上角格子**（`cells[startRow*cols+startCol]`）的内容；被覆盖的格子仍留在 cells 里但隐藏，保留它们的占位数据即可。
- 想让合并后的终端有内容，要改的是左上角那个格子。

## 完整示例

```yaml
cells:
  - borderColor: "#3b82f6"
    command:
      darwin: npm run dev:mac
      default: npm run dev
    cwd: ./web
    delay: 0
    env:
      NODE_ENV: development
      PORT: "3000"
    id: cell-1
    order: 1
    title: Frontend
  - command:
      default: docker compose up
    cwd: ./docker
    delay: 500
    envFiles:
      - ./env.dev
    id: cell-2
    order: 1
    title: Database
  - command:
      default: tail -f logs/app.log
    cwd: "."
    delay: 0
    id: cell-3
    order: 2
    title: Logs
  - cwd: "."
    delay: 0
    id: cell-4
    order: 4
    title: Terminal 4
initialDelay: 2000
language: zh
layout:
  cols: 2
  rows: 2
maxOutputLines: 5000
mergedCells:
  - endCol: 1
    endRow: 1
    id: merged-1-0-1-1
    startCol: 0
    startRow: 1
name: fullstack-dev
```

（`cell-3` 合并覆盖了 `(1,0)-(1,1)`，`cell-4` 是被覆盖的隐藏占位格。）
