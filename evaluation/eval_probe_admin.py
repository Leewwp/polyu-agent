#!/usr/bin/env python3
"""eval_probe_admin.py — 评测用检索漏斗端点 `/rag/eval` 的测试账号管理员权限（#580 准备）。

背景与边界
- #580 的评测集判分输入要取 `GET /rag/eval?question=` 的检索漏斗结果，而该端点在
  `SaTokenConfig.ADMIN_PATH_PATTERNS` 里，要求 `admin` 角色；门轮探针号是 `role=user`。
  维护者已同意给评测端点管理员权限，本脚本用仓库**既有**角色模型（`t_user.role` 的
  `admin`/`user`，与 `UserRole` 一致）在**本地隔离评测栈**的测试账号上做授予/回滚：
  不改生产业务权限模型、不改 Java 代码、不改 `SaTokenConfig` 管理面清单，也不建新账号。
- 只操作本地隔离评测栈容器 `polyu-pg`（仅发布在 `127.0.0.1:5434`）：脚本不接受
  host/port/DSN 参数，执行前用 `docker inspect` 核对端口绑定必须是 `127.0.0.1:5434`，
  不是就拒绝；不可能连到生产。生产库的只读通道 `scripts/local/prod-psql.sh` 不在此路径上。
- 角色每次请求由 `SaTokenStpInterfaceImpl.getRoleList` 从 `t_user` 现读（`UserContextInterceptor`
  同样现读），改完角色下一条请求即生效，无需重启实例或重新登录；若 token 已失效则重新登录。
- 不打印用户名、口令或哈希；`--probe-account-json` 只读取 `id` 字段。

用法（本地隔离评测栈）：
  python3 -I -B evaluation/eval_probe_admin.py status \\
      --probe-account-json research/longrun-20261125/notes/smoke-596/probe-account.json
  python3 -I -B evaluation/eval_probe_admin.py grant \\
      --probe-account-json research/longrun-20261125/notes/smoke-596/probe-account.json
  python3 -I -B evaluation/eval_probe_admin.py revoke \\
      --probe-account-json research/longrun-20261125/notes/smoke-596/probe-account.json
  # 也可 --user-id <t_user.id>；--dry-run 只打印将执行的 SQL（不连容器）
  python3 -I -B evaluation/eval_probe_admin.py selftest

回滚：`revoke` 把该测试账号的 `role` 改回 `user`（幂等）；或直接删除该专用测试账号。
退出码：0=成功/幂等；2=用法错误、容器不对、账号缺失/已删除或状态异常。
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

EXIT_OK = 0
EXIT_USAGE = 2

CONTAINER = "polyu-pg"
EXPECTED_HOST_IP = "127.0.0.1"
EXPECTED_HOST_PORT = "5434"
EXPECTED_PORT_KEY = "5432/tcp"
USER_ID_RE = re.compile(r"^[0-9A-Za-z_-]{1,64}$")
ROLE_USER = "user"
ROLE_ADMIN = "admin"


class AdminError(Exception):
    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


def validate_user_id(user_id):
    if not isinstance(user_id, str) or not USER_ID_RE.fullmatch(user_id):
        raise AdminError("INVALID_USER_ID")
    return user_id


def resolve_user_id(args):
    if args.user_id and args.probe_account_json:
        raise AdminError("BOTH_USER_ID_AND_JSON")
    if args.user_id:
        return validate_user_id(args.user_id)
    if args.probe_account_json:
        try:
            payload = json.loads(pathlib.Path(args.probe_account_json).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise AdminError("PROBE_ACCOUNT_JSON_UNREADABLE") from exc
        if not isinstance(payload, dict):
            raise AdminError("PROBE_ACCOUNT_JSON_INVALID")
        return validate_user_id(payload.get("id"))
    raise AdminError("NEED_USER_ID_OR_PROBE_ACCOUNT_JSON")


def is_local_eval_binding(bindings):
    """docker inspect 的 PortBindings 是否为本地隔离栈（仅发布在 127.0.0.1）。

    5432/tcp 必须非空且每个绑定都严格是 127.0.0.1:5434；其他端口绑定也必须是回环地址；
    只要存在一条非回环绑定（如 0.0.0.0 / ::）就拒绝，避免「多条绑定取其一」放过公开暴露。
    """
    if not isinstance(bindings, dict):
        return False
    entries = bindings.get(EXPECTED_PORT_KEY)
    if not isinstance(entries, list) or not entries:
        return False
    for port_key, port_entries in bindings.items():
        if not isinstance(port_entries, list) or not port_entries:
            return False
        for entry in port_entries:
            if not isinstance(entry, dict) or entry.get("HostIp") != EXPECTED_HOST_IP:
                return False
            if port_key == EXPECTED_PORT_KEY and str(entry.get("HostPort")) != EXPECTED_HOST_PORT:
                return False
    return True


def build_sql(action, user_id):
    """返回只作用于 t_user 单行的 SQL（id 走 psql 变量 `:'uid'`，不拼字符串）。"""
    validate_user_id(user_id)
    if action == "status":
        return "SELECT id || '|' || role || '|' || deleted FROM t_user WHERE id = :'uid';"
    if action in ("grant", "revoke"):
        target = ROLE_ADMIN if action == "grant" else ROLE_USER
        source = ROLE_USER if action == "grant" else ROLE_ADMIN
        return (
            "WITH cur AS (SELECT role, deleted FROM t_user WHERE id = :'uid'),\n"
            "     upd AS (\n"
            f"       UPDATE t_user SET role = '{target}', update_time = CURRENT_TIMESTAMP\n"
            "       WHERE id = :'uid' AND deleted = 0\n"
            f"         AND role = '{source}'\n"
            "       RETURNING role\n"
            "     )\n"
            "SELECT 'before=' || COALESCE((SELECT role FROM cur), 'missing')\n"
            "    || ' deleted=' || COALESCE((SELECT deleted::text FROM cur), '-')\n"
            "    || ' updated=' || (SELECT count(*) FROM upd)\n"
            "    || ' after=' || COALESCE((SELECT role FROM upd LIMIT 1),\n"
            "                             (SELECT role FROM cur), 'missing');"
        )
    raise AdminError("UNKNOWN_ACTION")


def evaluate_update(action, line):
    """解析 grant/revoke 的输出行；返回 (before, updated, after)。不合预期抛 AdminError。"""
    fields = {}
    for token in (line or "").strip().split():
        if "=" in token:
            key, value = token.split("=", 1)
            fields[key] = value
    if fields.get("before") == "missing" or "before" not in fields:
        raise AdminError("USER_NOT_FOUND")
    if fields.get("deleted") != "0":
        raise AdminError("USER_DELETED")
    if fields.get("updated") not in ("0", "1") or "after" not in fields:
        raise AdminError("UNEXPECTED_PSQL_OUTPUT")
    target = ROLE_ADMIN if action == "grant" else ROLE_USER
    source = ROLE_USER if action == "grant" else ROLE_ADMIN
    before, after = fields["before"], fields["after"]
    if before not in (source, target):
        raise AdminError("UNEXPECTED_ROLE")
    if after != target or (before == source and fields["updated"] != "1") or (
        before == target and fields["updated"] != "0"
    ):
        raise AdminError("UPDATE_NOT_APPLIED")
    return before, int(fields["updated"]), after


def guard_local_stack():
    """核对目标确实只发布在本地隔离栈 127.0.0.1:5434；否则拒绝。"""
    try:
        proc = subprocess.run(
            ["docker", "inspect", CONTAINER, "--format", "{{json .HostConfig.PortBindings}}"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise AdminError("DOCKER_UNAVAILABLE", str(exc)) from exc
    if proc.returncode != 0:
        raise AdminError("LOCAL_CONTAINER_UNAVAILABLE")
    try:
        bindings = json.loads(proc.stdout.strip() or "{}")
    except json.JSONDecodeError as exc:
        raise AdminError("DOCKER_INSPECT_UNREADABLE") from exc
    if not is_local_eval_binding(bindings):
        raise AdminError("NOT_LOCAL_EVAL_STACK")


def run_psql(sql, user_id):
    """在本地隔离栈容器内执行 SQL；不打印连接串/凭据。返回 stdout。"""
    try:
        proc = subprocess.run(
            [
                "docker", "exec", "-i", CONTAINER,
                "psql", "-U", "postgres", "-d", "ragent",
                "-v", "ON_ERROR_STOP=1", "-At",
                "-v", f"uid={user_id}",
            ],
            input=sql,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise AdminError("DOCKER_EXEC_FAILED", str(exc)) from exc
    if proc.returncode != 0:
        raise AdminError("PSQL_FAILED", f"rc={proc.returncode}")
    return proc.stdout.strip()


def cmd(args):
    action = args.action
    try:
        user_id = resolve_user_id(args)
        validate_user_id(user_id)
        sql = build_sql(action, user_id)
    except AdminError as exc:
        print(f"[probe-admin] {exc}", file=sys.stderr)
        return EXIT_USAGE
    if args.dry_run:
        print(f"[probe-admin] dry-run action={action} uid={user_id}")
        print(sql)
        return EXIT_OK
    try:
        guard_local_stack()
        output = run_psql(sql, user_id)
        if action == "status":
            if not output:
                raise AdminError("USER_NOT_FOUND")
            print(f"[probe-admin] status {output}")
            return EXIT_OK
        before, updated, after = evaluate_update(action, output)
        print(
            f"[probe-admin] {action} uid={user_id} before={before} "
            f"updated={updated} after={after}"
        )
        return EXIT_OK
    except AdminError as exc:
        print(f"[probe-admin] {exc}", file=sys.stderr)
        return EXIT_USAGE


def selftest():
    failures = []
    checks = [0]

    def check(name, cond):
        checks[0] += 1
        if not cond:
            failures.append(name)

    check("id.valid", validate_user_id("2126000795796239901") == "2126000795796239901")
    for bad in ("", "1; DROP TABLE t_user", "12 34", "x" * 65, None):
        try:
            validate_user_id(bad)
            check(f"id.invalid.{str(bad)[:8]}", False)
        except AdminError:
            check(f"id.invalid.{str(bad)[:8]}", True)
    check(
        "binding.local",
        is_local_eval_binding(
            {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5434"}]}
        ),
    )
    check(
        "binding.prod_like_refused",
        not is_local_eval_binding(
            {"5432/tcp": [{"HostIp": "0.0.0.0", "HostPort": "5434"}]}
        )
        and not is_local_eval_binding(
            {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5432"}]}
        )
        and not is_local_eval_binding(
            {
                "5432/tcp": [
                    {"HostIp": "127.0.0.1", "HostPort": "5434"},
                    {"HostIp": "0.0.0.0", "HostPort": "5434"},
                ]
            }
        )
        and not is_local_eval_binding(
            {
                "5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5434"}],
                "80/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8080"}],
            }
        )
        and not is_local_eval_binding(
            {
                "5432/tcp": [
                    {"HostIp": "127.0.0.1", "HostPort": "5434"},
                    {"HostIp": "::", "HostPort": "5434"},
                ]
            }
        )
        and not is_local_eval_binding({})
        and not is_local_eval_binding(None),
    )
    grant_sql = build_sql("grant", "1")
    revoke_sql = build_sql("revoke", "1")
    check(
        "sql.grant",
        "SET role = 'admin'" in grant_sql and "AND role = 'user'" in grant_sql,
    )
    check(
        "sql.revoke",
        "SET role = 'user'" in revoke_sql and "AND role = 'admin'" in revoke_sql,
    )
    check("sql.status", "SELECT" in build_sql("status", "1"))
    check(
        "eval.grant_new",
        evaluate_update("grant", "before=user deleted=0 updated=1 after=admin")
        == ("user", 1, "admin"),
    )
    check(
        "eval.grant_idempotent",
        evaluate_update("grant", "before=admin deleted=0 updated=0 after=admin")
        == ("admin", 0, "admin"),
    )
    check(
        "eval.revoke",
        evaluate_update("revoke", "before=admin deleted=0 updated=1 after=user")
        == ("admin", 1, "user"),
    )
    for line in (
        "before=missing deleted=- updated=0 after=missing",
        "before=user deleted=1 updated=0 after=user",
        "before=guest deleted=0 updated=0 after=guest",
    ):
        try:
            evaluate_update("grant", line)
            check(f"eval.refuse.{line[:20]}", False)
        except AdminError:
            check(f"eval.refuse.{line[:20]}", True)

    root = pathlib.Path(tempfile.mkdtemp(prefix="eval-probe-admin-selftest-"))
    try:
        meta = root / "probe-account.json"
        meta.write_text(json.dumps({"id": "2126000795796239901"}), encoding="utf-8")
        me = str(pathlib.Path(__file__).resolve())
        run = subprocess.run(
            [sys.executable, "-I", "-B", me, "grant",
             "--probe-account-json", str(meta), "--dry-run"],
            capture_output=True, text=True,
        )
        check(
            "cli.dry_run",
            run.returncode == 0
            and "dry-run action=grant uid=2126000795796239901" in run.stdout
            and "SET role = 'admin'" in run.stdout
            and "password" not in run.stdout.lower()
            and run.stderr == "",
        )
        run = subprocess.run(
            [sys.executable, "-I", "-B", me, "grant"],
            capture_output=True, text=True,
        )
        check("cli.missing_user_refused", run.returncode == 2)
    finally:
        shutil.rmtree(str(root), ignore_errors=True)

    for failure in failures[:20]:
        print(f"[selftest] FAIL {failure}")
    print(f"[selftest] eval_probe_admin: {checks[0]} checks, {len(failures)} failed")
    return EXIT_OK if not failures else 2


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="本地隔离评测栈测试账号的管理员角色（#580 评测检索漏斗端点准备）"
    )
    ap.add_argument("action", choices=("status", "grant", "revoke", "selftest"))
    ap.add_argument("--user-id", default=None)
    ap.add_argument("--probe-account-json", default=None)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    if args.action == "selftest":
        return selftest()
    return cmd(args)


if __name__ == "__main__":
    raise SystemExit(main())