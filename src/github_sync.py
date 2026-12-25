# -*- coding: utf-8 -*-
"""通过 GitHub REST API 上传快照，无需安装 git。"""
import base64
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

API = "https://api.github.com"


def _app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


SETTINGS_FILE = os.path.join(_app_dir(), "GitHub设置.json")
CACHE_FILE = os.path.join(_app_dir(), "GitHubblob缓存.json")
MAX_FILE_SIZE = 50 * 1024 * 1024   # GitHub blob 上限 100MB，留余量
MAX_TREE_ENTRIES = 900             # 单次提交树条目上限

EXCLUDE_DIRS = {
    "node_modules", ".git", "__pycache__", ".venv", "venv", "env",
    "dist", "build", "out", ".next", ".nuxt", ".cache", ".pytest_cache",
    ".mypy_cache", ".idea", ".vscode", "coverage", ".gradle", "target",
}
EXCLUDE_FILES = {".DS_Store", "Thumbs.db", "desktop.ini", "GitHub设置.json", "GitHubblob缓存.json"}


DEFAULT_SETTINGS = {"owner": "", "repo": "", "token": "", "branch": "", "private": True}


def load_config():
    """返回 {"defaults": 账号级默认, "repos": {项目路径: 该项目仓库设置}}。"""
    data = {"defaults": dict(DEFAULT_SETTINGS), "repos": {}}
    if os.path.isfile(SETTINGS_FILE):
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                if "defaults" in loaded or "repos" in loaded:
                    d = loaded.get("defaults")
                    if isinstance(d, dict):
                        for k in DEFAULT_SETTINGS:
                            v = d.get(k)
                            if isinstance(v, str):
                                data["defaults"][k] = v.strip()
                            elif k == "private" and isinstance(v, bool):
                                data["defaults"][k] = v
                    r = loaded.get("repos")
                    if isinstance(r, dict):
                        for k, v in r.items():
                            if isinstance(k, str) and isinstance(v, dict):
                                data["repos"][os.path.abspath(k)] = v
                else:
                    # 兼容旧的单仓库格式：只迁移账号信息，不迁移仓库名
                    for k in DEFAULT_SETTINGS:
                        if k == "repo":
                            continue
                        v = loaded.get(k)
                        if isinstance(v, str):
                            data["defaults"][k] = v.strip()
                        elif k == "private" and isinstance(v, bool):
                            data["defaults"][k] = v
        except Exception:
            pass
    return data


def save_config(config):
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def load_settings(project=None):
    """读取某个项目的 GitHub 设置；项目未单独配置时继承账号级默认，但仓库名不继承。"""
    cfg = load_config()
    s = dict(cfg["defaults"])
    if project:
        repo_cfg = cfg["repos"].get(os.path.abspath(project))
        if isinstance(repo_cfg, dict):
            for k in DEFAULT_SETTINGS:
                if k in repo_cfg:
                    s[k] = repo_cfg[k]
            if "repo" not in repo_cfg:
                s["repo"] = ""
    return s


def save_settings(settings, project=None):
    """保存设置；同时把用户名/令牌/可见性记为新项目的默认值。"""
    cfg = load_config()
    if project:
        cfg["repos"][os.path.abspath(project)] = dict(settings)
    for k in ("owner", "token", "private"):
        if k in settings:
            cfg["defaults"][k] = settings[k]
    save_config(cfg)


def load_account():
    """读取全局 GitHub 账号信息。"""
    d = load_config()["defaults"]
    return {"owner": d.get("owner", ""), "token": d.get("token", "")}


def save_account(owner, token):
    """只保存全局 GitHub 账号信息，不碰各项目的仓库设置。"""
    cfg = load_config()
    cfg["defaults"]["owner"] = owner.strip()
    cfg["defaults"]["token"] = token.strip()
    save_config(cfg)


def verify_account(settings):
    """仅验证令牌与账号，返回 (是否成功, 说明)。"""
    if not settings.get("token"):
        return False, "请先填写私人令牌。"
    status, user = api("GET", "/user", settings["token"])
    if status != 200:
        return False, _err(status, user)
    return True, f"已登录 GitHub：{user.get('login')}（令牌有效）"


def load_cache():
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_cache(cache):
    try:
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False)
    except Exception:
        pass


def api(method, path, token, body=None, timeout=45):
    """调用 GitHub API，返回 (状态码, 解析后的 JSON 或文本)。"""
    url = API + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "User-Agent": "my-code-backup-app",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, _parse(raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        return e.code, _parse(raw)
    except urllib.error.URLError as e:
        return 0, {"message": f"连接不到 GitHub：{e.reason}"}
    except Exception as e:
        return 0, {"message": str(e)}


def _parse(raw):
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        return {"message": raw[:300]}


def _err(status, data):
    msg = data.get("message", "") if isinstance(data, dict) else str(data)
    if status == 401:
        return "令牌无效或已过期，请重新生成私人令牌。"
    if status == 403:
        return "GitHub 拒绝访问（可能是令牌权限不足、请求太频繁或触发限流）。"
    if status == 404:
        return f"找不到仓库或没有权限：{msg}"
    return f"GitHub 返回错误 {status}：{msg}"


def repo_path(settings):
    return "/repos/{}/{}".format(
        urllib.parse.quote(settings["owner"], safe=""),
        urllib.parse.quote(settings["repo"], safe=""),
    )


def check_connection(settings, project=None):
    """验证令牌与仓库，返回 (是否成功, 说明, 仓库信息)。"""
    if not settings.get("token"):
        return False, "请先点右上角「GitHub 全局设定」登录。", None
    if not settings.get("repo"):
        return False, "还没有设置仓库名，点「一键建私有仓库」即可自动建好。", None
    status, user = api("GET", "/user", settings["token"])
    if status != 200:
        return False, _err(status, user), None
    status, repo = api("GET", repo_path(settings), settings["token"])
    if status != 200:
        return False, _err(status, repo), None
    branch = repo.get("default_branch") or "main"
    settings["branch"] = branch
    if isinstance(repo.get("private"), bool):
        settings["private"] = repo["private"]
    save_settings(settings, project)
    vis = "私人" if settings["private"] else "公开"
    return True, f"连接成功！账号 {user.get('login')}，仓库 {repo.get('full_name')}（{vis}，分支 {branch}）", repo


def create_repo(settings, project=None):
    """在当前账号下按所选可见性创建仓库；未填仓库名时自动起一个。"""
    if not settings.get("token"):
        return False, "请先点右上角「GitHub 全局设定」登录。", None
    base = settings.get("repo", "").strip() or (suggest_repo_name(project) if project else "")
    if not base:
        return False, "请先填一个仓库名。", None
    status, data = 0, {}
    for attempt in range(6):
        name = base if attempt == 0 else f"{base}-{attempt + 1}"
        status, data = api("POST", "/user/repos", settings["token"], {
            "name": name,
            "private": bool(settings.get("private", True)),
            "auto_init": True,
            "description": "代码备份工具自动备份",
        })
        if status in (200, 201):
            settings["repo"] = name
            break
        # 名字重复时换一个后缀继续试
        if status == 422 and "already exists" in str(data.get("message", "")).lower():
            continue
        break
    if status not in (200, 201):
        return False, _err(status, data), None
    settings["branch"] = data.get("default_branch") or "main"
    settings["private"] = bool(data.get("private", True))
    save_settings(settings, project)
    return True, f"已创建{'私人' if settings['private'] else '公开'}仓库：{data.get('full_name')}", data


def suggest_repo_name(project):
    """根据项目文件夹名生成一个 GitHub 可用的英文仓库名。"""
    name = os.path.basename(os.path.normpath(project or "")) or "code-backup"
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-._").lower()
    if not slug:
        slug = "code-backup"
    return slug if slug.endswith("-backup") else f"{slug}-backup"


def set_visibility(settings, private, project=None):
    """修改已有仓库的公开/私人属性（需要管理员权限）。"""
    if not all(settings.get(k) for k in ("owner", "repo", "token")):
        return False, "请先填写 GitHub 用户名、仓库名和私人令牌。", None
    status, data = api("PATCH", repo_path(settings), settings["token"],
                       {"private": bool(private)})
    if status != 200:
        return False, _err(status, data), None
    settings["private"] = bool(data.get("private", private))
    save_settings(settings, project)
    return True, f"仓库已设为{'私人' if settings['private'] else '公开'}：{data.get('full_name')}", data


def collect_files(snapshot_dir):
    """收集快照内可上传的文件：(相对路径, 绝对路径)。"""
    result = []
    for root, dirs, files in os.walk(snapshot_dir):
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
        for name in files:
            if name in EXCLUDE_FILES:
                continue
            full = os.path.join(root, name)
            rel = os.path.relpath(full, snapshot_dir).replace(os.sep, "/")
            try:
                if os.path.getsize(full) > MAX_FILE_SIZE:
                    continue
                result.append((rel, full))
            except OSError:
                continue
    result.sort(key=lambda x: x[0])
    return result


def blob_sha(content):
    return hashlib.sha1(b"blob " + str(len(content)).encode("ascii") + b"\0" + content).hexdigest()


def upload_snapshot(snapshot_dir, snapshot_name, settings, progress=None, label=""):
    """把快照作为一次 Git 提交，仓库根目录直接等于该快照的项目文件。"""
    token = settings["token"]
    rp = repo_path(settings)
    status, repo = api("GET", rp, token)
    if status != 200:
        return False, _err(status, repo), None
    branch = settings.get("branch") or repo.get("default_branch") or "main"
    ref_path = f"{rp}/git/ref/heads/{urllib.parse.quote(branch, safe='')}"
    status, ref = api("GET", ref_path, token)
    parent_sha = None
    if status == 200:
        parent_sha = ref["object"]["sha"]
    elif status != 404:
        return False, _err(status, ref), None

    files = collect_files(snapshot_dir)
    if len(files) > MAX_TREE_ENTRIES:
        return False, f"这次快照有 {len(files)} 个文件，超过单次上传上限（{MAX_TREE_ENTRIES}），请拆分项目后重试。", None

    cache = load_cache()
    cache_key = f"{settings['owner']}/{settings['repo']}"
    known = set(cache.get(cache_key, []))
    entries = []
    skipped = 0
    for i, (rel, full) in enumerate(files, 1):
        try:
            with open(full, "rb") as f:
                content = f.read()
        except OSError:
            skipped += 1
            continue
        sha = blob_sha(content)
        if sha not in known:
            st, blob = api("POST", f"{rp}/git/blobs", token, {
                "content": base64.b64encode(content).decode("ascii"),
                "encoding": "base64",
            })
            if st not in (200, 201):
                return False, _err(st, blob), None
            known.add(sha)
        entries.append({
            "path": rel,
            "mode": "100644",
            "type": "blob",
            "sha": sha,
        })
        if progress:
            progress(i, len(files), rel)
    cache[cache_key] = sorted(known)[-20000:]  # 限制缓存大小
    save_cache(cache)

    # 不传 base_tree：仓库根目录完整替换成这次快照，删掉的文件也会同步移除
    st, tree = api("POST", f"{rp}/git/trees", token, {"tree": entries})
    if st not in (200, 201):
        return False, _err(st, tree), None

    commit_body = {
        "message": (
            (f"备份代码（{label}）" if label else "备份代码")
            + f"\n\n快照：{snapshot_name}\n分支：{label or '主线'}"
            + f"\n时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
        ),
        "tree": tree["sha"],
    }
    if parent_sha:
        commit_body["parents"] = [parent_sha]
    st, new_commit = api("POST", f"{rp}/git/commits", token, commit_body)
    if st not in (200, 201):
        return False, _err(st, new_commit), None

    # 更新引用必须用复数 /git/refs/...（查询单个引用才是 /git/ref/...）
    update_ref_path = f"{rp}/git/refs/heads/{urllib.parse.quote(branch, safe='')}"
    st, _ref = api("PATCH", update_ref_path, token, {"sha": new_commit["sha"], "force": False})
    if st != 200:
        return False, _err(st, _ref), None

    url = f"https://github.com/{settings['owner']}/{settings['repo']}/commit/{new_commit['sha']}"
    extra = f"（跳过 {skipped} 个读不出的文件）" if skipped else ""
    return True, f"已上传 {len(entries)} 个文件到 GitHub{extra}", url
