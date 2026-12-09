---
name: jetbrains-run-to-openidea
description: 把 JetBrains 系 IDE（IntelliJ IDEA、PyCharm、GoLand、WebStorm、RustRover、PhpStorm、CLion、Rider 等）的运行配置转换成 OpenIDEA 的 .openidea/run.toml。支持 Spring Boot、Go、Python/Django/Flask、npm、Cargo、Shell。用户提到把 PyCharm/GoLand/WebStorm/IDEA 的启动/运行/调试配置迁移或同步到 OpenIDEA、OpenIDEA 找不到 .run/*.run.xml 或 workspace.xml 里的配置、要生成或补全 run.toml 时，务必使用本 skill，即使用户没提 run.toml。
---

# JetBrains 运行配置 → OpenIDEA run.toml

OpenIDEA 只读 `<项目根>/.openidea/run.toml`。各 JetBrains IDE 的运行配置共用同一种 XML 容器，只有 `<configuration type="...">` 的 type 和内部字段不同，所以脚本按 type 分发，不按 IDE 分发。

## 步骤

1. **预览**（只读，不写文件）：
   ```
   python3 -I <skill目录>/convert.py --project <项目根> --dry-run
   ```
   输出每个配置的目标 kind、最终命令行、cwd、env 键名（不打印取值）、需要人工确认的提示；不支持的类型单独列在末尾。
2. **执行**：去掉 `--dry-run`。`--only "名称"` 限定配置，可多次；`--include-temporary` 同时转换临时配置。run.toml 或 `.openidea` 不存在会自动创建；同名配置跳过，不覆盖用户手建条目；写入前用 `tomllib` 校验，非法则不落盘。
3. **逐条读预览里的「提示」并告诉用户**，不要只报「转换成功」。提示里是脚本做不到、需要人判断的地方（解释器没找到、路径是 Windows 盘符、before launch 被丢弃等）。
4. **提醒用户**（每次必说）：
   - `env` 可能含手动设置的敏感值，`.openidea/.gitignore` 默认不忽略 `run.toml`，建议加 `/run.toml`。
   - 带 prod 的配置会连生产环境，转换前要用户明确要求。
   - OpenIDEA 对错误字段**静默忽略**。转换后让用户在 OpenIDEA 里实际点一次运行。

## 配置来源（同名时靠前者优先）

| 来源 | 说明 |
|---|---|
| `.run/*.run.xml` | 共享，新版位置 |
| `.idea/runConfigurations/*.xml` | 共享，旧版位置 |
| `.idea/workspace.xml` | 本地；默认跳过 `temporary="true"`（IDE 自动生成的一次性配置） |

## 支持的类型

| IDE 里的配置 | XML type | → kind | debug-adapter | 可信度 |
|---|---|---|---|---|
| Spring Boot | `SpringBootApplicationConfigurationType` | `spring-boot` | `java-debug` | 已对照真实 run.toml |
| Go Build | `GoApplicationRunConfiguration` | `go` | `delve` | kind/adapter 名来自 OpenIDEA 二进制，命令形态为推断 |
| Python | `PythonConfigurationType` | `python` | `debugpy` | 同上 |
| Django | `Python.DjangoServer` | `python` | `debugpy` | 同上 |
| Flask | `Python.FlaskServer` | `python` | `debugpy` | 同上 |
| npm | `js.build_tools.npm` | `npm` | 空 | 同上 |
| Cargo | `CargoCommandRunConfiguration` | `cargo` | 空 | adapter 标识未确认 |
| Node.js | `NodeJSConfigurationType` | `shell` | `js-debug` | kind 为推断 |
| Shell Script | `ShConfigurationType` | `shell` | 空 | 同上 |

不支持（预览末尾会列出）：Application、JUnit、Gradle、Maven、Android、Apple、Flutter、Docker、Compound、HTTP Client、JS Debug 等。不要手写凑数——OpenIDEA 对这些类型自己会检测（Maven/Gradle/npm 脚本等），或需要 IDE 专有能力。

字段映射细节、各 IDE 的差异和 OpenIDEA schema 见 `references/type-mapping.md`；输出样例见 `references/run.toml.example`。**遇到脚本没覆盖的类型或字段时先读它，不要猜字段名。**

## 限制

- 需要 Python 3.9+；3.11+ 才有写入前的 TOML 校验（更低版本会跳过校验并照常写入）。脚本只用标准库。
- 非 Java 类型的 `command`/`args` 形态是依据 JetBrains 文档与 OpenIDEA 二进制中的字段名推断的，未在真实 OpenIDEA 里逐类型验证；`kind` 取值与 `debug-adapter` 名则来自二进制里的枚举。
- `$PROJECT_DIR$`、`$USER_HOME$` 会展开；其他变量和 Windows 盘符路径丢弃并提示，不会静默写入坏路径。
- Python 的 `ADD_CONTENT_ROOTS` 以项目根近似；source roots、coverage、`Run with sudo`、`Run after build=false`、Cargo 的 `buildTarget` 等不转换，会在提示里说明。
- before launch 任务（运行另一配置、外部工具、npm 脚本等）一律不转换，仅提示。
- OpenIDEA（至少 0.1.58）自带「从 JetBrains 项目文件导入运行配置」的能力，来源包含上述三类文件。若用户只是想在 OpenIDEA 里用，可先让其试内置导入；本 skill 适合内置导入没识别到、或需要可审查、可版本化的 run.toml 时使用。
