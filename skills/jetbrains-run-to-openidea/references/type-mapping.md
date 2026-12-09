# 类型映射与 OpenIDEA schema 依据

脚本之外的人工判断、扩展新类型时读这份。每条结论标注依据：**真实文件**（本机 OpenIDEA 写出或用户手建的 run.toml）、**二进制**（OpenIDEA 0.1.58 可执行文件里的字符串）、**真实 XML**（本机 JetBrains 项目里的样本）、**文档**（jetbrains.com/help）、**推断**。

## 目录
1. OpenIDEA run.toml schema
2. 各 IDE 的差异
3. 逐类型 XML → run.toml
4. 扩展新类型的步骤

## 1. OpenIDEA run.toml schema

`[[configurations]]` 可用字段（二进制，`FileConfig` 共 29 个字段，其中已确认的键名）：

`id` `name` `kind` `command` `args` `cwd` `module` `env` `is-test` `debug-adapter` `allow-parallel` `params` `folder` `include-system-env` `env-files` `stdin-file` `output-file` `before-launch` `build-policy` `show-on-stdout` `show-on-stderr` `focus-tool-window` `stop-command` `target` `test-runner` `watch` `project-dir` `local` `compounds`

- `kind` 枚举（二进制）：`spring-boot`、`npm`、`cargo`、`gradle`、`maven`、`go`、`python`、`pytest`、`make`、`shell`，另有 `jar-application`、`tomcat`、`zig-application`、`cmake-application`、`docker-dockerfile`、`docker-deploy` 等。
- `id`：自动检测的配置形如 `npm:dev`、`cargo:run:app`、`application:<module>:<mainClass>`；用户配置形如 `user:<9位>`（**真实文件**）。自动检测的配置每次重新生成，用户配置才持久化在 run.toml。
- `env-files`：「`.env` 文件，相对项目根，在 `env` 之前按序加载」（二进制）。脚本对项目内文件写相对路径，项目外写绝对路径。
- `include-system-env`：默认继承系统环境；关闭时进程只拿到配置的变量。对应 JetBrains 的 `PARENT_ENVS=false`。
- `local = true`：存到 `.openidea/run.local.toml`（不共享），而不是 `run.toml`。脚本不使用。
- `params`：「该配置类型自己的表单字段，命令行由它们派生」。**只有 spring-boot 的 params 键有真实样本**：`activeProfiles classpath jre mainClass module programArgs vmOptions`。其他 kind 的 params 键未确认，脚本不写。
- `debug-adapter`：二进制里出现的适配器名：`java-debug`（真实文件）、`delve`、`debugpy`、`js-debug`、`netcoredbg`、`codelldb`（工具目录存在）。

OpenIDEA 对未知或错误字段静默忽略，所以写错不会报错，只会表现为「配置没出现」或「运行不起来」。

## 2. 各 IDE 的差异

所有 IDE 共用 `<component name="RunManager"><configuration name type factoryName>`。差异只在 type 与子元素写法，一份 XML 里三种写法并存，脚本的 `get()` 按「子元素 → `<option name>` → 属性」依次取：

| IDE | 典型 type | 字段写法 |
|---|---|---|
| IntelliJ IDEA | `SpringBootApplicationConfigurationType` `Application` `JUnit` `GradleRunConfiguration` `MavenRunConfiguration` | `<option name="X" value>` + `<module name>` |
| PyCharm | `PythonConfigurationType` `Python.DjangoServer` `Python.FlaskServer` | 全大写 `<option name="SCRIPT_NAME">`；Django/Flask 另有小写驼峰（`runNoReload`、`flaskDebug`） |
| GoLand | `GoApplicationRunConfiguration` `GoTestRunConfiguration` | 子元素 `<kind value="PACKAGE">` `<package value>` `<working_directory value>`，**不用** `<option>` |
| WebStorm | `js.build_tools.npm` `NodeJSConfigurationType` `JavascriptDebugType` | 连字符子元素 `<package-json value>` `<scripts><script value>` `<node-interpreter value>` |
| RustRover / CLion | `CargoCommandRunConfiguration` | `<option name="command" value="run --package x --bin x">` 整条命令一个字符串 |
| 通用 | `ShConfigurationType` | 全大写 option，且有 `INDEPENDENT_*` 开关决定用不用配置里的值 |

共有的陷阱：
- `default="true"` 是模板，不是真配置，必须跳过。
- `temporary="true"` 是 IDE 点三角自动生成的一次性配置（`nameIsGenerated="true"`），默认不迁移。
- `<envs><env name value/></envs>` 所有类型通用，只有 Cargo/npm 等写成空 `<envs />`。
- 路径可能是 `file://$PROJECT_DIR$/x`（Cargo）、`$PROJECT_DIR$/x`、`$USER_HOME$/x`，也可能是别人机器上的 `D:\...`。
- JDK 与 Python SDK 都在全局 `options/jdk.table.xml`，用 `<type value="JavaSDK|Python SDK">` 区分；Go SDK 在 `go.sdk.xml`，只有 URL 没有名称，脚本不读。

## 3. 逐类型 XML → run.toml

| 类型 | command | args | cwd | env-files |
|---|---|---|---|---|
| Go | `go` | `run` + `go_parameters` + 目标（PACKAGE→包路径，FILE→文件，DIRECTORY→`./目录`）+ 程序参数 | `working_directory` | 无 |
| Python | 解释器 | `INTERPRETER_OPTIONS` + 脚本（`MODULE_MODE=true` 时为 `-m 模块`）+ `PARAMETERS` | `WORKING_DIRECTORY` | `ENV_FILES`（分号分隔） |
| Django | 解释器 | `manage.py runserver host:port`（`runNoReload`→`--noreload`；`useCustomRunCommand`→自定义命令） | 同上 | 同上 |
| Flask | 解释器 | `-m flask --app <target> run [--debug]` | 同上 | 同上 |
| npm | `npm`/`pnpm`/`yarn`（取自 `package-manager`） | `run <script>`，`arguments` 放 `--` 后 | `package-json` 所在目录 | 无 |
| Cargo | `cargo` | 可选 `+nightly` 等通道 + `command` 全串（`allFeatures`→`--all-features`） | `workingDirectory` | 无 |
| Shell | `INTERPRETER_PATH` | 脚本路径 + `SCRIPT_OPTIONS`，或 `-c <SCRIPT_TEXT>` | `SCRIPT_WORKING_DIRECTORY` | 无 |

Python 解释器解析顺序：`SDK_HOME`（存在才用）→ `SDK_NAME` 查全局表 → 项目 SDK（`.idea/misc.xml` 的 `project-jdk-name`）→ 项目 `.venv`/`venv` → `python3`。`SDK_HOME` 常是坏软链（venv 指向已删除的系统 Python），所以必须检查存在性。

`RUST_BACKTRACE`：Cargo 的 `backtrace=SHORT/FULL` 映射成 `1`/`full`。

## 4. 扩展新类型的步骤

1. 在本机找真实样本，别凭文档写：
   ```
   grep -rh '<configuration ' ~/<项目>/.run ~/<项目>/.idea/workspace.xml | grep 'type="新类型"'
   ```
2. 统计该类型出现过的全部子元素/option 名，避免只照一个样本写。
3. 在 `convert.py` 里加 `@handles("新类型")` 函数，返回 `entry(...)`；不能转换的字段调 `ctx.note(...)` 说明，不要静默丢弃。
4. 对真实项目 `--dry-run`，再在临时目录实际写入一次，用 `tomllib` 解析校验。
5. 在 SKILL.md 的类型表里加一行，并如实写可信度。
