---
name: termgrid-tg
description: 生成、修改 TermGrid（VS Code 插件 TermGrid AiOne）的 .tg 终端网格配置文件：新建 .tg、新增/修改/删除网格里的终端格子（grid/cell）、调整行列布局、合并单元格、设置启动命令/环境变量/工作目录/启动顺序/边框颜色。用户提到 .tg 文件、.term-grid 目录、TermGrid、终端网格、多终端批量启动配置，或想把一组服务/命令排进多终端面板时，务必使用本 skill，即使用户没有说出 "tg" 这个词。
---

# TermGrid .tg 配置

插件仓库：<https://github.com/ai-one-tech/aione-termgrid>。字段语义以该仓库的 schema 源码为准。

`.tg` 是 YAML，放在工作区的 `.term-grid/<name>.tg`。扩展用 zod 严格校验：**字段写错会被静默丢弃，类型写错整份配置打不开**。所以所有改动都走 `scripts/tg.py`，它按插件源码的 schema 校验，校验不过就不写文件。

## 工作流程

1. **定位文件**：`ls .term-grid/*.tg`（工作区根目录下）。新建时目录不存在没关系，脚本会创建。
2. **先看现状**：已有文件先 `python3 scripts/tg.py show FILE` 看网格与位置；不要凭想象改。
3. **用脚本改**（见下表），一次改动一条命令；每条命令写入前都会校验。
4. **收尾**：`python3 scripts/tg.py validate FILE`，把 `show` 的结果告诉用户。

`scripts/` 相对本 skill 目录；零依赖，Python 3.8+。

## 命令

```bash
# 新建（所有格子先是占位格）
tg.py new .term-grid/dev.tg --name "全栈开发" --rows 2 --cols 2

# 修改某个格子：用 --id / --pos 行,列 / --index N 三选一定位（行列从 0 开始）
tg.py set-cell FILE --pos 0,0 --title Frontend --command "npm run dev" \
    --command-win32 "npm run dev:win" --cwd ./web \
    --env NODE_ENV=development --env PORT=3000 --env-file ./env.dev \
    --order 1 --delay 0 --border-color '#3b82f6'

# 新增一个终端：自动占用第一个空占位格，没有空位就增加一行
tg.py add-cell FILE --title DB --command "docker compose up" --cwd ./docker --delay 500

# 删除一个终端：网格是矩形，只能清空为占位格
tg.py remove-cell FILE --id cell-2

# 调整布局：已有格子按空间位置保留，越界合并区被丢弃，colWidths/rowHeights 清除
tg.py resize FILE --rows 3 --cols 2

# 合并 / 取消合并（只能同一行或同一列的连续格子）
tg.py merge FILE --from 1,0 --to 1,1
tg.py unmerge FILE --id merged-1-0-1-1

tg.py show FILE        # 网格预览
tg.py validate FILE    # 校验，失败退出码 1
```

`set-cell`/`add-cell` 其他选项：`--clear-command`（command 置 null）、`--unset-env KEY`、`--clear-env-files`、`--clear-border`、`--new-id`（改 id）。

## 必须遵守的约定

这些是脚本会拦、手工编辑时最容易踩的坑，理由都来自插件源码：

- **cells 按位置映射**：`index = row*cols + col`，数量应等于 `rows*cols`。所以「加一个格子」实际是占空位或加行列，「删一个格子」是重置成占位格。这也是为什么不要手工 append/delete cells 数组项——会让后面所有格子错位。
- **`env` 的值必须是字符串**：`PORT: "3000"`。插件 schema 是 `record<string,string>`，写成数字整份配置读取失败。脚本的 `--env` 一律按字符串写入。
- **`cwd` 必填**（`.` = 工作区根）；`command` 可为 `null`（只开 shell）；有 command 时 `default` 必填，平台键只有 `win32/darwin/linux`。
- **`id` 只能 `[a-z0-9-]`**，全局唯一；**`borderColor` 必须 `#RRGGBB`**；`title` 1-50 字符。
- **启动顺序**：相同 `order` 并行，不同 `order` 升序依次启动；`delay` 是该格子启动前的额外等待（0-60000 ms）。有依赖关系的服务（如先数据库后后端）要用不同的 order，别只靠 delay。
- **合并用 `mergedCells`**，不用 `colSpan/rowSpan`；合并区显示左上角格子，所以要把内容放在左上角那格。

## 把需求转成网格

用户描述一组命令时，先决定布局再填格子：N 个终端取最小的 `rows*cols ≥ N`，优先 2 列（`2x2`、`2x3`…），多余位置留占位格或用 `merge` 让重要终端（如日志）占更宽区域。每个格子给有意义的 `title`，依赖关系映射成 `order`，端口等写进 `env`（字符串）。需要敏感值（密钥、密码）时用 `--env-file` 指向不入库的 env 文件，不要把密钥写进 .tg——该文件通常会提交到仓库。

字段完整定义、范围与完整示例见 `references/format.md`；需要手工处理脚本不覆盖的情形（如批量改写）时先读它。手工改完务必再跑一次 `validate`。
