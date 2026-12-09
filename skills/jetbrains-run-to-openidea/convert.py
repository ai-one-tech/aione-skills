#!/usr/bin/env python3
"""把 JetBrains 系 IDE 的运行配置转成 OpenIDEA 的 .openidea/run.toml。

适用 IntelliJ IDEA / PyCharm / GoLand / WebStorm / RustRover / PhpStorm / Rider / CLion 等。
各 IDE 共用同一套 XML 容器格式，只有 configuration 的 type 不同，所以脚本不区分 IDE，
按 type 分发到对应的转换函数。

用法: python3 -I convert.py --project <项目根> [--only 名称] [--jre <JAVA_HOME>] [--include-temporary] [--dry-run]

配置来源(同名时靠前者优先):
  1. .run/*.run.xml                 共享，新版推荐位置
  2. .idea/runConfigurations/*.xml  共享，旧版位置
  3. .idea/workspace.xml            本地(RunManager)；默认跳过 temporary 配置

约定:
- 已存在同名配置会跳过，不覆盖用户手建的条目。
- env 取值只写入文件，预览里只打印键名。
- 写入前先用 tomllib 校验生成内容，非法则不落盘。
"""
import argparse
import hashlib
import json
import os
import re
import shlex
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python < 3.11
    tomllib = None

SECRET = re.compile(r"(PASSWORD|SECRET|TOKEN|KEY)", re.I)
WIN_PATH = re.compile(r"^[A-Za-z]:[\\/]")
BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")
HOME = Path.home()


# ---------------------------------------------------------------- 读取 XML 的小工具
def safe_parse(path):
    """解析 XML 前拒绝含 DOCTYPE/ENTITY 的文件，杜绝实体膨胀。JetBrains 配置文件从不使用 DTD。"""
    data = Path(path).read_bytes()
    if re.search(rb"<!(DOCTYPE|ENTITY)", data, re.I):
        raise ET.ParseError(f"拒绝解析含 DOCTYPE/ENTITY 的 XML: {path}")
    return ET.ElementTree(ET.fromstring(data))


def get(cfg, name, default=None):
    """读取配置项。JetBrains 各版本/各 IDE 用三种写法之一: 子元素 / option / 属性。"""
    el = cfg.find(name)
    if el is not None and el.get("value") is not None:
        return el.get("value")
    for o in cfg.findall("option"):
        if o.get("name") == name and o.get("value") is not None:
            return o.get("value")
    if cfg.get(name) is not None:
        return cfg.get(name)
    return default


def flag(cfg, name):
    return get(cfg, name) == "true"


def split(s):
    return shlex.split(s) if s else []


class Ctx:
    """单个配置转换过程中共享的上下文: 路径展开 + 提示收集。"""

    def __init__(self, project, jdk_table, args):
        self.project = project
        self.jdk_table = jdk_table
        self.args = args
        self.notes = []

    def note(self, msg):
        self.notes.append(msg)

    def path(self, raw):
        """展开路径变量。无法在本机使用的路径(Windows 盘符)返回空串并提示。"""
        if not raw:
            return ""
        s = raw.replace("file://", "").replace("$PROJECT_DIR$", str(self.project))
        s = s.replace("$USER_HOME$", str(HOME))
        if "$" in s and re.search(r"\$[A-Z_]+\$", s):
            self.note(f"路径含未展开的变量,已丢弃: {raw}")
            return ""
        if WIN_PATH.match(s) and os.name != "nt":
            self.note(f"Windows 路径在本机不可用,已丢弃: {raw}")
            return ""
        return s

    def rel(self, abs_path):
        """项目内路径写成相对项目根，项目外保持绝对。"""
        if not abs_path:
            return ""
        p = Path(abs_path)
        try:
            r = p.resolve().relative_to(self.project)
            return str(r) if str(r) != "." else ""
        except ValueError:
            return str(p)

    def arg_path(self, abs_path, cwd_rel):
        """放进 args 的路径: 项目内的取相对运行目录的相对路径，项目外保持绝对。"""
        if abs_path and Path(abs_path).is_relative_to(self.project):
            return os.path.relpath(abs_path, self.project / cwd_rel)
        return abs_path

    def env(self, cfg):
        env = {}
        for e in cfg.findall("./envs/env"):
            if e.get("name"):
                env[e.get("name")] = (e.get("value") or "").replace("$PROJECT_DIR$", str(self.project)).replace("$USER_HOME$", str(HOME))
        return env

    def env_files(self, paths):
        out = []
        for raw in paths:
            f = self.path(raw)
            if not f:
                continue
            if not Path(f).is_file():
                sys.exit(f"env 文件不存在: {f}")
            out.append(self.rel(str(Path(f).resolve())) if Path(f).resolve().is_relative_to(self.project) else str(Path(f).resolve()))
        return out


def entry(name, kind, command, args, **kw):
    e = {"name": name, "kind": kind, "command": command, "args": args,
         "cwd": "", "module": "", "env": {}, "env_files": [], "include_system_env": True,
         "stdin_file": "", "debug_adapter": "", "params": None}
    e.update(kw)
    return e


# ---------------------------------------------------------------- JDK / Python SDK 解析
def load_sdk_table():
    """读 IDE 全局 jdk.table.xml，返回 {(type, 名称): homePath}。Java 与 Python SDK 都在这张表里。"""
    roots = [HOME / "Library/Application Support/JetBrains", HOME / ".config/JetBrains"]
    table = {}
    for root in roots:
        for f in sorted(root.glob("*/options/jdk.table.xml")):
            try:
                tree = safe_parse(f).getroot()
            except ET.ParseError:
                continue
            for jdk in tree.iter("jdk"):
                n, h, t = jdk.find("name"), jdk.find("homePath"), jdk.find("type")
                if n is not None and h is not None:
                    table[(t.get("value") if t is not None else "", n.get("value"))] = h.get("value").replace("$USER_HOME$", str(HOME))
    return table


def project_sdk_name(project):
    misc = project / ".idea" / "misc.xml"
    if not misc.is_file():
        return None
    try:
        for c in safe_parse(misc).getroot().iter("component"):
            if c.get("name") == "ProjectRootManager":
                return c.get("project-jdk-name")
    except ET.ParseError:
        pass
    return None


def resolve_jre(ref, table, project):
    if not ref:
        return ""
    if "/" in ref or "$" in ref:
        return ref.replace("$USER_HOME$", str(HOME)).replace("$PROJECT_DIR$", str(project)).rstrip("/")
    return table.get(("JavaSDK", ref), "").rstrip("/")


def resolve_python(ctx, cfg):
    """解释器优先级: SDK_HOME > SDK_NAME(全局表) > 项目 SDK(misc.xml) > 项目 venv > python3。"""
    home_raw = get(cfg, "SDK_HOME") or ""
    home = ctx.path(home_raw)
    if home:
        if Path(home).is_file() and os.access(home, os.X_OK):
            return home
        ctx.note(f"配置的解释器不可用(不存在、坏软链或不可执行): {home_raw}")
    for name in (get(cfg, "SDK_NAME"), project_sdk_name(ctx.project)):
        found = name and ctx.jdk_table.get(("Python SDK", name))
        if found and Path(found.replace("$USER_HOME$", str(HOME))).exists():
            return found
    for cand in (".venv/bin/python", "venv/bin/python"):
        if (ctx.project / cand).is_file():
            return str(ctx.project / cand)
    ctx.note("未找到配置的 Python 解释器,使用 PATH 上的 python3")
    return "python3"


# ---------------------------------------------------------------- 各类型转换
HANDLERS = {}


def handles(*types):
    def deco(fn):
        for t in types:
            HANDLERS[t] = fn
        return fn
    return deco


@handles("SpringBootApplicationConfigurationType")
def conv_spring_boot(cfg, ctx):
    name = cfg.get("name")
    main = get(cfg, "SPRING_BOOT_MAIN_CLASS") or ""
    profile = get(cfg, "ACTIVE_PROFILES") or ""
    vm, prog = get(cfg, "VM_PARAMETERS") or "", get(cfg, "PROGRAM_PARAMETERS") or ""
    module = cfg.find("module")
    module = module.get("name") if module is not None else ""
    alt = get(cfg, "ALTERNATIVE_JRE_PATH") if flag(cfg, "ALTERNATIVE_JRE_PATH_ENABLED") else None
    if ctx.args.jre:
        jre, src = ctx.args.jre.rstrip("/"), "--jre"
    elif resolve_jre(alt, ctx.jdk_table, ctx.project):
        jre, src = resolve_jre(alt, ctx.jdk_table, ctx.project), "run.xml"
    elif resolve_jre(project_sdk_name(ctx.project), ctx.jdk_table, ctx.project):
        jre, src = resolve_jre(project_sdk_name(ctx.project), ctx.jdk_table, ctx.project), "项目SDK"
    else:
        jre, src = "", "未找到,留空"
        ctx.note("未找到 JRE,command 与 params.jre 留空,需在 OpenIDEA 里补全")
    ctx.note(f"JRE 来源: {src}")
    args = [*split(vm), "-cp", "${classpath}", main]
    if profile:
        args.append(f"--spring.profiles.active={profile}")
    args.extend(split(prog))
    files = [o.get("value") for o in cfg.findall("./option[@name='envFilePaths']/option")]
    e = entry(name, "spring-boot", f"{jre}/bin/java" if jre else "", args, module=module,
              env=ctx.env(cfg), env_files=ctx.env_files(files), debug_adapter="java-debug")
    e["params"] = {"activeProfiles": profile, "classpath": "${classpath}", "jre": jre, "mainClass": main,
                   "module": module, "programArgs": prog, "vmOptions": vm}
    e["profile"] = profile
    return e


@handles("GoApplicationRunConfiguration")
def conv_go(cfg, ctx):
    gokind = (get(cfg, "kind") or "PACKAGE").upper()
    cwd = ctx.rel(ctx.path(get(cfg, "working_directory") or ""))
    if gokind == "PACKAGE":
        targets = [get(cfg, "package") or "."]
    elif gokind == "FILE":
        targets = [ctx.arg_path(ctx.path(p), cwd) for p in (get(cfg, "filePath") or "").split("|") if p]
    else:
        d = ctx.arg_path(ctx.path(get(cfg, "directory") or ""), cwd)
        targets = ["./" + d if d and d != "." and not os.path.isabs(d) else d or "."]
    args = ["run", *split(get(cfg, "go_parameters")), *targets, *split(get(cfg, "parameters"))]
    if get(cfg, "run_after_build") == "false":
        ctx.note("原配置 Run after build 关闭(仅编译),已转成 go run,语义不同")
    return entry(cfg.get("name"), "go", "go", args, cwd=cwd, env=ctx.env(cfg), debug_adapter="delve")


def _python_common(cfg, ctx, name):
    interp = resolve_python(ctx, cfg)
    cwd = ctx.rel(ctx.path(get(cfg, "WORKING_DIRECTORY") or ""))
    env = ctx.env(cfg)
    if flag(cfg, "ADD_CONTENT_ROOTS") and "PYTHONPATH" not in env:
        env["PYTHONPATH"] = str(ctx.project)
        ctx.note("ADD_CONTENT_ROOTS: 以项目根近似 content roots 写入 PYTHONPATH(source roots 无法推断)")
    e = entry(name, "python", interp, [*split(get(cfg, "INTERPRETER_OPTIONS"))], cwd=cwd, env=env,
              env_files=ctx.env_files([p for p in (get(cfg, "ENV_FILES") or "").split(";") if p]),
              include_system_env=get(cfg, "PARENT_ENVS") != "false", debug_adapter="debugpy")
    if flag(cfg, "REDIRECT_INPUT") and get(cfg, "INPUT_FILE"):
        e["stdin_file"] = ctx.path(get(cfg, "INPUT_FILE"))
    return e, cwd


@handles("PythonConfigurationType")
def conv_python(cfg, ctx):
    e, cwd = _python_common(cfg, ctx, cfg.get("name"))
    script = ctx.path(get(cfg, "SCRIPT_NAME") or "")
    if flag(cfg, "MODULE_MODE"):
        e["args"] += ["-m", get(cfg, "SCRIPT_NAME") or ""]
    else:
        e["args"].append(ctx.arg_path(script, cwd))
    e["args"] += split(get(cfg, "PARAMETERS"))
    return e


@handles("Python.DjangoServer")
def conv_django(cfg, ctx):
    e, cwd = _python_common(cfg, ctx, cfg.get("name"))
    base = ctx.project / cwd if cwd else ctx.project
    manage = base / "manage.py"
    if not manage.is_file():
        ctx.note(f"未找到 {manage},manage.py 路径需手动确认")
    sub = ["runserver", f"{get(cfg, 'host') or '127.0.0.1'}:{get(cfg, 'port') or '8000'}"]
    if flag(cfg, "useCustomRunCommand") and get(cfg, "customRunCommand"):
        sub = split(get(cfg, "customRunCommand"))
    elif flag(cfg, "runNoReload"):
        sub.append("--noreload")
    e["args"] += ["manage.py", *sub, *split(get(cfg, "additionalOptions"))]
    return e


@handles("Python.FlaskServer")
def conv_flask(cfg, ctx):
    e, _ = _python_common(cfg, ctx, cfg.get("name"))
    target = get(cfg, "target") or ""
    if (get(cfg, "targetType") or "PATH") == "PATH":
        target = ctx.rel(ctx.path(target)) or target
    e["args"] += ["-m", "flask", "--app", target, "run"]
    if flag(cfg, "flaskDebug"):
        e["args"].append("--debug")
    e["args"] += split(get(cfg, "additionalOptions"))
    return e


CARGO_CHANNELS = {"STABLE": "+stable", "BETA": "+beta", "NIGHTLY": "+nightly"}
CARGO_FEATURE_CMDS = {"run", "build", "test", "check", "clippy", "bench", "doc"}


@handles("CargoCommandRunConfiguration")
def conv_cargo(cfg, ctx):
    words = split(get(cfg, "command"))
    if not words:
        raise ValueError("cargo 命令为空")
    if flag(cfg, "allFeatures") and words[0] in CARGO_FEATURE_CMDS and "--all-features" not in words:
        words.insert(1, "--all-features")
    chan = CARGO_CHANNELS.get(get(cfg, "channel") or "DEFAULT")
    env = ctx.env(cfg)
    bt = {"SHORT": "1", "FULL": "full"}.get(get(cfg, "backtrace") or "")
    if bt and "RUST_BACKTRACE" not in env:
        env["RUST_BACKTRACE"] = bt
    if flag(cfg, "withSudo"):
        ctx.note("原配置 Run with sudo 未转换")
    e = entry(cfg.get("name"), "cargo", "cargo", ([chan] if chan else []) + words,
              cwd=ctx.rel(ctx.path(get(cfg, "workingDirectory") or "")), env=env)
    if flag(cfg, "isRedirectInput") and get(cfg, "redirectInputPath"):
        e["stdin_file"] = ctx.path(get(cfg, "redirectInputPath"))
    ctx.note("debug-adapter 留空: cargo 的调试适配器标识未在 OpenIDEA 中确认")
    return e


@handles("js.build_tools.npm")
def conv_npm(cfg, ctx):
    pkg_json = ctx.path(get(cfg, "package-json") or "")
    scripts = [s.get("value") for s in cfg.findall("./scripts/script")]
    sub = get(cfg, "command") or "run"
    pm = Path((get(cfg, "package-manager") or "npm").replace("$USER_HOME$", str(HOME))).name
    pm = next((x for x in ("pnpm", "yarn", "npm") if x in pm), "npm")
    args = [sub]
    if sub == "run":
        if not scripts:
            raise ValueError("npm run 未指定 script")
        if len(scripts) > 1:
            ctx.note(f"原配置含多个 script {scripts},仅转换第一个")
        args.append(scripts[0])
    extra = split(get(cfg, "arguments"))
    if extra:
        args += ["--", *extra]
    interp = get(cfg, "node-interpreter")
    if interp and interp != "project":
        ctx.note(f"node-interpreter={interp} 未固定,OpenIDEA 使用 PATH 上的 node")
    return entry(cfg.get("name"), "npm", pm, args, cwd=ctx.rel(str(Path(pkg_json).parent)) if pkg_json else "",
                 env=ctx.env(cfg))


@handles("NodeJSConfigurationType")
def conv_node(cfg, ctx):
    js = ctx.path(get(cfg, "path-to-js-file") or "")
    if not js:
        raise ValueError("Node.js 配置未指定入口文件")
    cwd = ctx.rel(ctx.path(get(cfg, "working-dir") or ""))
    node = ctx.path(get(cfg, "path-to-node") or "")
    if node and not (Path(node).is_file() and os.access(node, os.X_OK)):
        ctx.note(f"配置的 node 不可执行,改用 PATH 上的 node: {node}")
        node = ""
    cmd = node or "node"
    arg_js = ctx.arg_path(js, cwd)
    ctx.note("kind=shell 为推断值: OpenIDEA 没有专用的 node kind")
    return entry(cfg.get("name"), "shell", cmd,
                 [*split(get(cfg, "node-parameters")), arg_js, *split(get(cfg, "application-parameters"))],
                 cwd=cwd, env=ctx.env(cfg), debug_adapter="js-debug")


@handles("ShConfigurationType")
def conv_shell(cfg, ctx):
    interp = get(cfg, "INTERPRETER_PATH") if flag(cfg, "INDEPENDENT_INTERPRETER_PATH") else None
    interp = ctx.path(interp or "") or "/bin/sh"
    cwd = ctx.rel(ctx.path(get(cfg, "SCRIPT_WORKING_DIRECTORY") or "")) if flag(cfg, "INDEPENDENT_SCRIPT_WORKING_DIRECTORY") else ""
    args = split(get(cfg, "INTERPRETER_OPTIONS"))
    if flag(cfg, "EXECUTE_SCRIPT_FILE"):
        script = ctx.path(get(cfg, "SCRIPT_PATH") or "")
        if not script:
            raise ValueError("Shell 配置未指定脚本路径")
        args += [ctx.arg_path(script, cwd), *split(get(cfg, "SCRIPT_OPTIONS"))]
    else:
        args += ["-c", get(cfg, "SCRIPT_TEXT") or ""]
    return entry(cfg.get("name"), "shell", interp, args, cwd=cwd, env=ctx.env(cfg))


# ---------------------------------------------------------------- 发现配置
def discover(project, include_temporary):
    """返回 [(configuration 元素, 来源描述)]；同名时先出现者优先。"""
    found, seen = [], set()

    def add(cfg, src):
        if cfg.get("default") == "true" or not cfg.get("name"):
            return
        if cfg.get("temporary") == "true" and not include_temporary:
            return
        if cfg.get("name") in seen:
            return
        seen.add(cfg.get("name"))
        found.append((cfg, src))

    def load(path):
        try:
            return safe_parse(path).getroot()
        except ET.ParseError as ex:
            print(f"跳过无法解析的文件 {path}: {ex}", file=sys.stderr)
            return None

    for f in sorted((project / ".run").glob("*.run.xml")):
        if (root := load(f)) is not None:
            for c in root.iter("configuration"):
                add(c, f".run/{f.name}")
    for f in sorted((project / ".idea" / "runConfigurations").glob("*.xml")):
        if (root := load(f)) is not None:
            for c in root.iter("configuration"):
                add(c, f".idea/runConfigurations/{f.name}")
    ws = project / ".idea" / "workspace.xml"
    if ws.is_file() and (root := load(ws)) is not None:
        for comp in root.iter("component"):
            if comp.get("name") == "RunManager":
                for c in comp.findall("configuration"):
                    add(c, ".idea/workspace.xml")
    return found


# ---------------------------------------------------------------- 渲染
def q(s):
    return json.dumps(s, ensure_ascii=False)


def key(k):
    return k if BARE_KEY.match(k) else q(k)


def table(d):
    if not d:
        return "{}"
    return "{ " + ", ".join(f"{key(k)} = {q(v)}" for k, v in sorted(d.items())) + " }"


def render(e):
    cid = "user:" + hashlib.md5(e["name"].encode()).hexdigest()[:9]
    lines = ["", "[[configurations]]", f"id = {q(cid)}", f"name = {q(e['name'])}", f"kind = {q(e['kind'])}",
             f"command = {q(e['command'])}", "args = [" + ", ".join(q(a) for a in e["args"]) + "]"]
    if e["module"]:
        lines.append(f"module = {q(e['module'])}")
    if e["cwd"]:
        lines.append(f"cwd = {q(e['cwd'])}")
    lines.append(f"env = {table(e['env'])}")
    if not e["include_system_env"]:
        lines.append("include-system-env = false")
    if e["env_files"]:
        lines.append("env-files = [" + ", ".join(q(f) for f in e["env_files"]) + "]")
    if e["stdin_file"]:
        lines.append(f"stdin-file = {q(e['stdin_file'])}")
    if e.get("allow_parallel"):
        lines.append("allow-parallel = true")
    if e.get("folder"):
        lines.append(f"folder = {q(e['folder'])}")
    if e["debug_adapter"]:
        lines.append(f"debug-adapter = {q(e['debug_adapter'])}")
    if e["params"] is not None:
        lines.append("params = " + table(e["params"]))
    return "\n".join(lines) + "\n"


def convert_one(cfg, ctx):
    e = HANDLERS[cfg.get("type")](cfg, ctx)
    e["allow_parallel"] = cfg.get("singleton") == "false"
    e["folder"] = cfg.get("folderName") or ""
    ignored = {o.get("name") for o in cfg.findall("./method/option") if o.get("enabled") == "true"}
    ignored |= {o.get("name") for o in cfg.findall("./method/*") if o.tag != "option"}
    ignored = {n for n in ignored if n and n != "Make" and "BUILD_TASK_PROVIDER" not in n and n != "ReactNativePackager"}
    if ignored:
        ctx.note(f"before launch 未转换: {sorted(ignored)}")
    return e


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--jre", help="显式指定 JAVA_HOME(仅对 Spring Boot 生效)；默认从 IDE 配置读取")
    ap.add_argument("--only", action="append", help="只转换指定名称，可多次")
    ap.add_argument("--include-temporary", action="store_true", help="同时转换 workspace.xml 里的 temporary 配置")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    project = Path(a.project).resolve()
    target = project / ".openidea" / "run.toml"
    existing = target.read_text(encoding="utf-8") if target.exists() else ""
    if tomllib and existing:
        exist_names = {c.get("name") for c in tomllib.loads(existing).get("configurations", [])}
    else:
        exist_names = set(re.findall(r'^name = "(.*)"$', existing, re.M))

    table_ = load_sdk_table()
    out, report, unsupported = "", [], []
    for cfg, src in discover(project, a.include_temporary):
        name, typ = cfg.get("name"), cfg.get("type")
        if name.lower().startswith("template") or (a.only and name not in a.only):
            continue
        if typ not in HANDLERS:
            unsupported.append(f"{name} [{typ}] ({src})")
            continue
        if name in exist_names:
            report.append(f"跳过(已存在): {name}")
            continue
        ctx = Ctx(project, table_, a)
        try:
            e = convert_one(cfg, ctx)
        except ValueError as ex:
            report.append(f"失败: {name} [{typ}] {ex}")
            continue
        out += render(e)
        secrets = [k for k in e["env"] if SECRET.search(k)]
        report.append(f"转换: {name} [{typ} -> {e['kind']}] 来源={src}\n"
                      f"    命令: {e['command']} {' '.join(shlex.quote(x) for x in e['args'])}\n"
                      f"    cwd={e['cwd'] or '(项目根)'} env键={sorted(e['env'])} env-files={e['env_files']} 含敏感键={secrets}"
                      + "".join(f"\n    提示: {n}" for n in ctx.notes))

    print("\n".join(report) or "没有可转换的配置")
    if unsupported:
        print("\n不支持的类型(未转换):\n  " + "\n  ".join(unsupported))
    if out and tomllib:
        try:
            tomllib.loads(existing + out)
        except tomllib.TOMLDecodeError as ex:
            sys.exit(f"生成内容不是合法 TOML,已中止写入: {ex}")
    if out and not target.exists():
        print(f"{target} 不存在，{'dry-run 不会实际新建' if a.dry_run else '将新建'}（.openidea 与 .run 同级）")
    if out and not a.dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)
        sep = "" if not existing or existing.endswith("\n") else "\n"
        target.write_text(existing + sep + out, encoding="utf-8")
        print(f"已写入 {target}")


main()
