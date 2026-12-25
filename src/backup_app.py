# -*- coding: utf-8 -*-
"""我的代码备份：不用 git，多项目卡片管理，一键快照，随时恢复任意历史版本。"""
import json
import os
import re
import shutil
import stat
import sys
import threading
import webbrowser
from datetime import datetime
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
import github_sync

APP_TITLE = "我的代码备份"
DEFAULT_BACKUP_ROOT = r"D:\代码备份"
MAIN_BRANCH = "主线"


def app_dir():
    """源码运行时取脚本目录；打包成 exe 后取 exe 所在目录。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


CONFIG_FILE = os.path.join(app_dir(), "项目列表.json")
STAMP_FORMAT = "%Y-%m-%d_%H-%M-%S"
SNAPSHOT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}__.+")

# 这些文件夹通常很大或是临时缓存，备份时自动跳过
EXCLUDE_DIRS = {
    "node_modules", ".git", "__pycache__", ".venv", "venv", "env",
    "dist", "build", "out", ".next", ".nuxt", ".cache", ".pytest_cache",
    ".mypy_cache", ".idea", ".vscode", "coverage", ".gradle", "target",
}
EXCLUDE_FILES = {".DS_Store", "Thumbs.db", "desktop.ini", "GitHub设置.json", "GitHubblob缓存.json"}


# ---- 备份核心逻辑 ----

def is_inside(child, parent):
    """判断 child 是否位于 parent 内部（含自身）。"""
    try:
        a, b = os.path.abspath(child), os.path.abspath(parent)
        return os.path.commonpath([a, b]) == b
    except ValueError:
        return False


def safe_note(note):
    return re.sub(r'[<>:"/\\|?*\r\n\t]', "_", note.strip())[:40] or "备份"


def make_snapshot_name(folder, note):
    stamp = datetime.now().strftime(STAMP_FORMAT)
    base = f"{stamp}__{safe_note(note)}"
    name, i = base, 2
    while os.path.exists(os.path.join(folder, name)):
        name = f"{base}_{i}"
        i += 1
    return name


def ignore_rules(directory, names):
    return {n for n in names if n in EXCLUDE_DIRS or n in EXCLUDE_FILES}


def create_snapshot(project, backup_dir, note="手动备份"):
    """把项目完整复制成一个带时间戳的快照文件夹。"""
    name = make_snapshot_name(backup_dir, note)
    dest = os.path.join(backup_dir, name)
    shutil.copytree(project, dest, ignore=ignore_rules, symlinks=False)
    return dest


def list_snapshots(backup_dir):
    """按时间从新到旧列出所有快照。"""
    items = []
    if not os.path.isdir(backup_dir):
        return items
    for entry in os.scandir(backup_dir):
        if entry.is_dir() and SNAPSHOT_RE.match(entry.name):
            stamp, note = entry.name.split("__", 1)
            items.append({
                "name": entry.name,
                "stamp": stamp.replace("_", " "),
                "note": note,
                "path": entry.path,
            })
    items.sort(key=lambda x: x["name"], reverse=True)
    return items


def count_files(path):
    total = 0
    for _root, _dirs, files in os.walk(path):
        total += len(files)
    return total


def force_remove(path):
    if os.path.isdir(path) and not os.path.islink(path):
        for root, _dirs, files in os.walk(path):
            for f in files:
                p = os.path.join(root, f)
                try:
                    os.chmod(p, stat.S_IWRITE)
                except OSError:
                    pass
        shutil.rmtree(path)
    else:
        try:
            os.chmod(path, stat.S_IWRITE)
        except OSError:
            pass
        os.remove(path)


def restore_snapshot(project, snapshot_dir):
    """清空项目目录并写入指定快照内容（调用前须已自动备份当前状态）。"""
    for entry in os.scandir(project):
        force_remove(entry.path)
    for entry in os.scandir(snapshot_dir):
        target = os.path.join(project, entry.name)
        if entry.is_dir(follow_symlinks=False):
            shutil.copytree(entry.path, target, symlinks=False)
        else:
            shutil.copy2(entry.path, target)


def target_dir_for(project, backup_root):
    name = os.path.basename(os.path.normpath(project))
    return os.path.join(backup_root, name) if name else ""


def branch_dir(project_backup_dir, branch):
    """主线直接用项目备份根目录（兼容已有快照），其他分支用同名子文件夹。"""
    return project_backup_dir if branch == MAIN_BRANCH else os.path.join(project_backup_dir, branch)


def list_branches(project_backup_dir):
    """列出所有分支：主线 + 备份目录下的分支子文件夹。"""
    branches = [MAIN_BRANCH]
    if os.path.isdir(project_backup_dir):
        for entry in os.scandir(project_backup_dir):
            if entry.is_dir() and not SNAPSHOT_RE.match(entry.name):
                branches.append(entry.name)
    branches.sort(key=lambda x: (x != MAIN_BRANCH, x.lower()))
    return branches


def restore_with_backup(project, target, snapshot_dir):
    """先自动备份当前状态，再把项目恢复成指定快照。"""
    os.makedirs(target, exist_ok=True)
    create_snapshot(project, target, "恢复前自动备份")
    restore_snapshot(project, snapshot_dir)


def list_tree_entries(base, rel_dir=""):
    """列出某个目录下可显示的文件夹与文件（相对路径用 / 分隔）。"""
    full = os.path.join(base, rel_dir) if rel_dir else base
    dirs, files = [], []
    try:
        with os.scandir(full) as it:
            for entry in it:
                name = entry.name
                if name in EXCLUDE_DIRS or name in EXCLUDE_FILES:
                    continue
                rel = f"{rel_dir}/{name}" if rel_dir else name
                if entry.is_dir(follow_symlinks=False):
                    dirs.append((name, rel, True))
                elif entry.is_file(follow_symlinks=False):
                    files.append((name, rel, False))
    except OSError:
        return []
    dirs.sort(key=lambda x: x[0].lower())
    files.sort(key=lambda x: x[0].lower())
    return dirs + files


# ---- 配置持久化 ----

def load_config():
    data = {"projects": [], "aliases": {}, "branches": {}, "backup_root": DEFAULT_BACKUP_ROOT}
    if os.path.isfile(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                aliases = loaded.get("aliases")
                if isinstance(aliases, dict):
                    data["aliases"] = {
                        os.path.abspath(k): v.strip()
                        for k, v in aliases.items()
                        if isinstance(k, str) and isinstance(v, str) and v.strip()
                    }
                for item in loaded.get("projects", []):
                    if isinstance(item, str):
                        p, name, branch = os.path.abspath(item), "", MAIN_BRANCH
                    elif isinstance(item, dict) and isinstance(item.get("path"), str):
                        p = os.path.abspath(item["path"])
                        name = item.get("name", "")
                        name = name.strip() if isinstance(name, str) else ""
                        branch = item.get("branch", "")
                        branch = branch.strip() if isinstance(branch, str) else ""
                        branch = branch or MAIN_BRANCH
                    else:
                        continue
                    if p not in data["projects"]:
                        data["projects"].append(p)
                    if name:
                        data["aliases"][p] = name
                    data["branches"][p] = branch
                root = loaded.get("backup_root")
                if isinstance(root, str) and root.strip():
                    data["backup_root"] = os.path.abspath(root)
        except Exception:
            pass
    return data


def save_config(projects, backup_root, aliases=None, branches=None):
    aliases = aliases or {}
    branches = branches or {}
    payload = {
        "projects": [
            {"path": p, "name": aliases.get(p, ""), "branch": branches.get(p, MAIN_BRANCH)}
            for p in projects
        ],
        "backup_root": backup_root,
    }
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


# ---- 历史版本窗口 ----

class HistoryWindow(tk.Toplevel):
    def __init__(self, master, project, backup_root, on_changed, display_name=None, branch=MAIN_BRANCH, app=None):
        super().__init__(master)
        self.app = app
        self.project = project
        self.backup_root = backup_root
        self.on_changed = on_changed
        self.display_name = display_name or os.path.basename(project)
        self.branch = branch
        self.items = []
        self.file_count_cache = {}
        self.busy = False

        self.title(f"历史版本 — {self.display_name}（{self.branch}）")
        self.geometry("680x460")
        self.minsize(560, 360)
        self.transient(master)

        self.status_var = tk.StringVar(value="点选一个版本，再点「恢复到选中的版本」。")
        self._build_ui()
        self.refresh()

    @property
    def target(self):
        return branch_dir(target_dir_for(self.project, self.backup_root), self.branch)

    def _build_ui(self):
        frame = ttk.Frame(self, padding=(16, 14, 16, 12))
        frame.pack(fill="both", expand=True)

        self.name_label = ttk.Label(frame, text=self.display_name,
                                    font=("Microsoft YaHei UI", 13, "bold"))
        self.name_label.pack(anchor="w")
        ttk.Label(frame, text="恢复前会自动把当前代码存成一个新版本，所以不会丢。",
                  font=("Microsoft YaHei UI", 9), foreground="#666666").pack(anchor="w", pady=(2, 10))

        list_frame = ttk.Frame(frame)
        list_frame.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(list_frame, columns=("time", "note", "count"),
                                 show="headings", height=10, selectmode="browse")
        self.tree.heading("time", text="备份时间")
        self.tree.heading("note", text="版本说明")
        self.tree.heading("count", text="文件数")
        self.tree.column("time", width=175, anchor="w")
        self.tree.column("note", width=320, anchor="w")
        self.tree.column("count", width=70, anchor="e")
        scroll = ttk.Scrollbar(list_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self.on_select)

        bottom = ttk.Frame(frame)
        bottom.pack(fill="x", pady=(10, 0))
        self.restore_btn = ttk.Button(bottom, text="↩ 恢复到选中的版本", command=self.on_restore)
        self.restore_btn.pack(side="left", padx=(0, 8))
        ttk.Button(bottom, text="打开备份文件夹", command=self.open_folder).pack(side="left", padx=(0, 8))
        ttk.Button(bottom, text="关闭", command=self.destroy).pack(side="left")
        ttk.Label(bottom, textvariable=self.status_var,
                  font=("Microsoft YaHei UI", 9), foreground="#555555").pack(side="left", fill="x", expand=True, padx=(8, 0))

    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        self.items = list_snapshots(self.target)
        self.restore_btn.state(["disabled"])
        for s in self.items:
            key = s["path"]
            if key not in self.file_count_cache:
                self.file_count_cache[key] = count_files(s["path"])
            self.tree.insert("", "end", iid=s["name"],
                             values=(s["stamp"], s["note"], str(self.file_count_cache[key])))
        self.status_var.set(f"共 {len(self.items)} 个历史版本" if self.items else "还没有备份记录。")

    def refresh_title(self, display_name, branch=None):
        self.display_name = display_name
        if branch:
            self.branch = branch
        self.title(f"历史版本 — {display_name}（{self.branch}）")
        self.name_label.config(text=display_name)

    def on_select(self, _event=None):
        if self.tree.selection() and not self.busy:
            self.restore_btn.state(["!disabled"])

    def set_busy(self, busy, text=None):
        self.busy = busy
        self.restore_btn.state(["disabled"] if busy else
                               (["!disabled"] if self.tree.selection() else ["disabled"]))
        if text:
            self.status_var.set(text)

    def on_restore(self):
        sel = self.tree.selection()
        if not sel or self.busy:
            return
        if self.project in getattr(self.app, "busy_projects", set()):
            messagebox.showwarning("正在备份中", "这个项目正在备份，请等备份完成后再恢复。", parent=self)
            return
        chosen = sel[0]
        if not os.path.isdir(self.project):
            messagebox.showerror("找不到项目文件夹", f"项目文件夹不存在了：\n{self.project}")
            return
        ok = messagebox.askokcancel(
            "确认恢复",
            f"要把「{self.display_name}」恢复到这个版本吗？\n\n"
            f"版本：{chosen}\n\n"
            "恢复前会先把「当前状态」自动存成一个新版本，\n"
            "所以就算恢复错了，也随时能切回来。",
            parent=self,
        )
        if not ok:
            return
        self.set_busy(True, "正在恢复，请稍候...")
        snapshot = os.path.join(self.target, chosen)

        def work():
            try:
                restore_with_backup(self.project, self.target, snapshot)
                self.after(0, lambda: self._done(chosen))
            except Exception as e:
                self.after(0, lambda: self._failed(e))

        threading.Thread(target=work, daemon=True).start()

    def _done(self, chosen):
        self.refresh()
        self.set_busy(False, f"已恢复到：{chosen}")
        if hasattr(self.app, "set_branch"):
            self.app.set_branch(self.project, self.branch)
        self.on_changed()
        messagebox.showinfo("恢复完成", f"已恢复到版本：\n{chosen}\n\n恢复前的代码也已自动存成一个历史版本，不会丢。",
                            parent=self)

    def _failed(self, error):
        self.set_busy(False, f"恢复失败：{error}")
        messagebox.showerror("恢复失败", f"出错了：{error}\n\n如果涉及文件被占用，请关闭正在打开代码的编辑器后重试。",
                             parent=self)

    def open_folder(self):
        os.makedirs(self.target, exist_ok=True)
        os.startfile(self.target)


# ---- 代码树窗口 ----

class CodeTreeWindow(tk.Toplevel):
    MAX_PREVIEW = 200 * 1024

    def __init__(self, master, project, backup_root, on_changed, display_name=None, branch=MAIN_BRANCH, app=None):
        super().__init__(master)
        self.app = app
        self.project = project
        self.backup_root = backup_root
        self.on_changed = on_changed
        self.display_name = display_name or os.path.basename(project)
        self.branch = branch
        self.busy = False
        self.loaded_dirs = set()
        self.version_var = tk.StringVar(value="当前代码")
        self.status_var = tk.StringVar(value="点左侧文件夹展开，点文件查看内容。")
        self.title(f"代码树 — {self.display_name}（{self.branch}）")
        self.geometry("960x600")
        self.minsize(720, 460)
        self.transient(master)
        self._build_ui()
        self.reload_tree()

    @property
    def target(self):
        return branch_dir(target_dir_for(self.project, self.backup_root), self.branch)

    @property
    def base_path(self):
        choice = self.version_var.get()
        return self.project if choice == "当前代码" else os.path.join(self.target, choice)

    def _build_ui(self):
        top = ttk.Frame(self, padding=(14, 10, 14, 4))
        top.pack(fill="x")
        self.name_label = ttk.Label(top, text=self.display_name,
                                    font=("Microsoft YaHei UI", 13, "bold"))
        self.name_label.pack(side="left", padx=(0, 12))
        ttk.Label(top, text="查看版本：").pack(side="left")
        self.version_box = ttk.Combobox(top, textvariable=self.version_var, state="readonly", width=42)
        self.version_box.pack(side="left", padx=(4, 8))
        self.version_box.bind("<<ComboboxSelected>>", lambda _e: self.reload_tree())
        self.restore_btn = ttk.Button(top, text="↩ 恢复到此版本", command=self.on_restore)
        self.restore_btn.pack(side="left", padx=(0, 8))
        ttk.Button(top, text="关闭", command=self.destroy).pack(side="left")

        pane = ttk.PanedWindow(self, orient="horizontal")
        pane.pack(fill="both", expand=True, padx=(14, 14), pady=(6, 6))
        left = ttk.Frame(pane, width=320)
        right = ttk.Frame(pane, width=560)
        pane.add(left, weight=1)
        pane.add(right, weight=2)

        ttk.Label(left, text="文件与文件夹（自动隐藏缓存目录）",
                  font=("Microsoft YaHei UI", 9), foreground="#666666").pack(anchor="w", pady=(0, 4))
        tree_frame = ttk.Frame(left)
        tree_frame.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(tree_frame, show="tree", selectmode="browse")
        sb = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewOpen>>", self.on_open)
        self.tree.bind("<<TreeviewSelect>>", self.on_select)

        self.file_label = ttk.Label(right, text="点一个文件查看内容",
                                    font=("Microsoft YaHei UI", 9), foreground="#555555")
        self.file_label.pack(anchor="w", pady=(0, 4))
        text_frame = ttk.Frame(right)
        text_frame.pack(fill="both", expand=True)
        self.text = tk.Text(text_frame, wrap="none", font=("Consolas", 10), state="disabled",
                            bg="#ffffff", relief="solid", borderwidth=1)
        vsb = ttk.Scrollbar(text_frame, orient="vertical", command=self.text.yview)
        hsb = ttk.Scrollbar(text_frame, orient="horizontal", command=self.text.xview)
        self.text.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.text.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        text_frame.rowconfigure(0, weight=1)
        text_frame.columnconfigure(0, weight=1)

        bottom = ttk.Frame(self, padding=(14, 0, 14, 10))
        bottom.pack(fill="x")
        ttk.Label(bottom, textvariable=self.status_var,
                  font=("Microsoft YaHei UI", 9), foreground="#555555").pack(anchor="w")

    def refresh_versions(self):
        snaps = list_snapshots(self.target)
        current = self.version_var.get()
        values = ["当前代码"] + [s["name"] for s in snaps]
        self.version_box["values"] = values
        if current not in values:
            current = "当前代码"
        self.version_var.set(current)
        self.restore_btn.state(["disabled"] if current == "当前代码" else ["!disabled"])

    def refresh_title(self, display_name, branch=None):
        self.display_name = display_name
        if branch:
            self.branch = branch
        self.title(f"代码树 — {display_name}（{self.branch}）")
        self.name_label.config(text=display_name)

    def reload_tree(self):
        self.refresh_versions()
        self.tree.delete(*self.tree.get_children())
        self.loaded_dirs.clear()
        self._show_empty_text("点一个文件查看内容")
        base = self.base_path
        if not os.path.isdir(base):
            self.status_var.set("找不到这个版本对应的文件夹。")
            return
        self.tree.insert("", "end", iid="__root__", text="📁 " + os.path.basename(base), open=True)
        self._load_children("__root__")
        self.status_var.set(
            "当前显示：" + ("项目现在的样子" if self.version_var.get() == "当前代码" else self.version_var.get())
        )

    def _load_children(self, node_id):
        if node_id in self.loaded_dirs:
            return
        rel_dir = "" if node_id == "__root__" else node_id
        for name, rel, is_dir in list_tree_entries(self.base_path, rel_dir):
            if not self.tree.exists(rel):
                self.tree.insert(node_id, "end", iid=rel, text=("📁 " if is_dir else "📄 ") + name)
        self.loaded_dirs.add(node_id)

    def on_open(self, _event=None):
        node_id = self.tree.focus()
        if node_id and node_id not in self.loaded_dirs:
            self._load_children(node_id)

    def on_select(self, _event=None):
        sel = self.tree.selection()
        if not sel:
            return
        rel = sel[0]
        full = os.path.join(self.base_path, rel.replace("/", os.sep))
        if rel == "__root__" or not os.path.isfile(full):
            if rel != "__root__":
                self._load_children(rel)
                self.tree.item(rel, open=True)
            rel_dir = "" if rel == "__root__" else rel
            entries = list_tree_entries(self.base_path, rel_dir)
            dirs = [n for n, _r, is_dir in entries if is_dir]
            files = [n for n, _r, is_dir in entries if not is_dir]
            header = "文件夹：" + ("（项目根目录）" if rel == "__root__" else rel)
            lines = [header, ""]
            if dirs:
                lines.append(f"子文件夹（{len(dirs)} 个）：")
                lines.extend("  📁 " + n for n in dirs)
            if files:
                lines.append("")
                lines.append(f"文件（{len(files)} 个）：")
                lines.extend("  📄 " + n for n in files)
            if not entries:
                lines.append("（这个文件夹里没有可显示的文件）")
            self.file_label.config(text=f"{header}　·　{len(dirs)} 个子文件夹，{len(files)} 个文件")
            self._set_text("\n".join(lines))
            return
        size = os.path.getsize(full)
        self.file_label.config(text=f"{rel}　（{size} 字节）")
        if size > self.MAX_PREVIEW:
            self._set_text("文件太大（超过 200 KB），这里只做快速预览。\n请用编辑器打开项目查看完整内容。")
            return
        try:
            with open(full, "r", encoding="utf-8") as f:
                content = f.read()
        except UnicodeDecodeError:
            self._set_text("这是二进制文件，无法以文本预览。")
        except OSError as e:
            self._set_text(f"读取失败：{e}")
        else:
            self._set_text(content)

    def _show_empty_text(self, hint):
        self.file_label.config(text=hint)
        self._set_text("")

    def _set_text(self, content):
        self.text.config(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", content)
        self.text.config(state="disabled")

    def on_restore(self):
        if self.busy:
            return
        choice = self.version_var.get()
        if choice == "当前代码":
            return
        if self.project in getattr(self.app, "busy_projects", set()):
            messagebox.showwarning("正在备份中", "这个项目正在备份，请等备份完成后再恢复。", parent=self)
            return
        ok = messagebox.askokcancel(
            "确认恢复",
            f"要把「{self.display_name}」恢复到这个版本吗？\n\n"
            f"版本：{choice}\n\n"
            "恢复前会先把「当前状态」自动存成一个新版本，所以不会丢。",
            parent=self,
        )
        if not ok:
            return
        self.busy = True
        self.restore_btn.state(["disabled"])
        self.status_var.set("正在恢复，请稍候...")
        snapshot = os.path.join(self.target, choice)

        def work():
            try:
                restore_with_backup(self.project, self.target, snapshot)
                self.after(0, lambda: self._restore_done(choice))
            except Exception as e:
                self.after(0, lambda: self._restore_failed(e))

        threading.Thread(target=work, daemon=True).start()

    def _restore_done(self, choice):
        self.busy = False
        self.version_var.set("当前代码")
        self.reload_tree()
        self.status_var.set(f"已恢复到：{choice}（恢复前的内容也已备份）")
        if hasattr(self.app, "set_branch"):
            self.app.set_branch(self.project, self.branch)
        self.on_changed()
        messagebox.showinfo("恢复完成", f"已恢复到版本：\n{choice}\n\n恢复前的代码也已自动存成一个历史版本。", parent=self)

    def _restore_failed(self, error):
        self.busy = False
        self.status_var.set(f"恢复失败：{error}")
        self.restore_btn.state(["!disabled"])
        messagebox.showerror("恢复失败", f"出错了：{error}\n\n如果涉及文件被占用，请关闭正在打开代码的编辑器后重试。", parent=self)


# ---- 主窗口：项目卡片墙 ----

class BranchWindow(tk.Toplevel):
    def __init__(self, master, project, backup_root, display_name, on_changed, app=None):
        super().__init__(master)
        self.app = app
        self.project = project
        self.backup_root = backup_root
        self.display_name = display_name
        self.on_changed = on_changed
        self.title(f"分支管理 — {display_name}")
        self.geometry("680x440")
        self.minsize(560, 360)
        self.transient(master)
        self.status_var = tk.StringVar(value="不同分支各自保存快照、互不干扰；切换前会自动备份当前代码。")
        self._build_ui()
        self.refresh()

    @property
    def project_backup_dir(self):
        return target_dir_for(self.project, self.backup_root)

    def _build_ui(self):
        frame = ttk.Frame(self, padding=(16, 14, 16, 12))
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=self.display_name,
                  font=("Microsoft YaHei UI", 13, "bold")).pack(anchor="w")
        ttk.Label(frame, text="不同分支各自保存快照、互不干扰；切换前会自动备份当前代码。",
                  font=("Microsoft YaHei UI", 9), foreground="#666666").pack(anchor="w", pady=(2, 10))

        list_frame = ttk.Frame(frame)
        list_frame.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(list_frame, columns=("branch", "count", "recent", "current"),
                                 show="headings", height=8, selectmode="browse")
        self.tree.heading("branch", text="分支")
        self.tree.heading("count", text="版本数")
        self.tree.heading("recent", text="最近备份")
        self.tree.heading("current", text="状态")
        self.tree.column("branch", width=180, anchor="w")
        self.tree.column("count", width=70, anchor="e")
        self.tree.column("recent", width=210, anchor="w")
        self.tree.column("current", width=80, anchor="w")
        scroll = ttk.Scrollbar(list_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self.on_select)

        bottom = ttk.Frame(frame)
        bottom.pack(fill="x", pady=(10, 0))
        self.new_btn = ttk.Button(bottom, text="＋ 新建分支", command=self.on_new_branch)
        self.new_btn.pack(side="left", padx=(0, 6))
        self.switch_btn = ttk.Button(bottom, text="切换到选中分支", command=self.on_switch)
        self.switch_btn.pack(side="left", padx=(0, 6))
        ttk.Button(bottom, text="查看代码树", command=self.on_code_tree).pack(side="left", padx=(0, 6))
        ttk.Button(bottom, text="历史版本", command=self.on_history).pack(side="left", padx=(0, 6))
        ttk.Button(bottom, text="关闭", command=self.destroy).pack(side="left")

        ttk.Label(frame, textvariable=self.status_var,
                  font=("Microsoft YaHei UI", 9), foreground="#555555").pack(anchor="w", pady=(8, 0))

    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        current = self.app.current_branch(self.project)
        for name in list_branches(self.project_backup_dir):
            snaps = list_snapshots(branch_dir(self.project_backup_dir, name))
            recent = snaps[0]["stamp"].replace("_", " ") if snaps else "（还没有快照）"
            self.tree.insert("", "end", iid=name,
                             values=(name, str(len(snaps)), recent, "✔ 当前" if name == current else ""))
        if current in self.tree.get_children():
            self.tree.selection_set(current)
        self.on_select()

    def on_select(self, _event=None):
        sel = self.tree.selection()
        busy = getattr(self.app, "busy_projects", set())
        self.switch_btn.state(["disabled"] if (not sel or self.project in busy) else ["!disabled"])
        if sel:
            self.status_var.set(f"已选中分支：{sel[0]}")

    def on_new_branch(self):
        name = simpledialog.askstring(
            "新建分支",
            "给新分支起个名字（例如：试做登录）：\n\n"
            "会从当前代码开一条新线，原来的分支不受影响。",
            parent=self,
        )
        if name is None:
            return
        name = name.strip()[:30]
        if not name:
            return
        if name == MAIN_BRANCH or re.search(r'[<>:"/\\|?*]', name):
            messagebox.showerror("名字不能用", "请换一个名字，不要用「主线」或 < > : \" / \\ | ? * 这些符号。", parent=self)
            return
        if name in list_branches(self.project_backup_dir):
            messagebox.showerror("分支已存在", f"已经有一条叫「{name}」的分支了。", parent=self)
            return
        self.app.create_branch(self.project, name, self.refresh)

    def on_switch(self):
        sel = self.tree.selection()
        if not sel:
            return
        self.app.switch_branch(self.project, sel[0], self.refresh)

    def on_code_tree(self):
        sel = self.tree.selection()
        if sel:
            self.app.open_code_tree(self.project, branch=sel[0])

    def on_history(self):
        sel = self.tree.selection()
        if sel:
            self.app.open_history(self.project, branch=sel[0])


class GitHubGlobalSettingsWindow(tk.Toplevel):
    """全局 GitHub 登录设定：只管用户名与私人令牌，不涉及仓库。"""
    def __init__(self, master, on_saved=None):
        super().__init__(master)
        self.on_saved = on_saved
        account = github_sync.load_account()
        self.title("GitHub 全局设定")
        self.geometry("620x400")
        self.minsize(540, 360)
        self.transient(master)
        self.owner_var = tk.StringVar(value=account.get("owner", ""))
        self.token_var = tk.StringVar(value=account.get("token", ""))
        self.show_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="登录一次即可，所有项目共用这个 GitHub 账号；各项目的仓库单独设置。")
        self._build_ui()

    def _build_ui(self):
        f = ttk.Frame(self, padding=(18, 14))
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="GitHub 全局设定",
                  font=("Microsoft YaHei UI", 13, "bold")).pack(anchor="w")
        ttk.Label(f, text="在这里登录 GitHub；每个项目的仓库名在项目卡片上单独设置。",
                  font=("Microsoft YaHei UI", 9), foreground="#666666").pack(anchor="w", pady=(2, 10))

        def field(label, var, show=None):
            row = ttk.Frame(f)
            row.pack(fill="x", pady=(0, 6))
            ttk.Label(row, text=label).pack(anchor="w")
            ent = ttk.Entry(row, textvariable=var, show=show)
            ent.pack(fill="x", pady=(2, 0))
            return ent

        field("GitHub 用户名：", self.owner_var)
        self.token_entry = field("私人令牌（Personal Access Token）：", self.token_var, show="*")
        ttk.Checkbutton(f, text="显示令牌", variable=self.show_var,
                        command=lambda: self.token_entry.config(show="" if self.show_var.get() else "*")).pack(anchor="w")

        row = ttk.Frame(f)
        row.pack(fill="x", pady=(12, 2))
        ttk.Button(row, text="打开 GitHub 生成令牌", command=self.open_token_page).pack(side="left", padx=(0, 6))
        ttk.Button(row, text="测试登录", command=self.test_login).pack(side="left", padx=(0, 6))
        ttk.Button(row, text="保存登录信息", style="Big.TButton", command=self.save).pack(side="left")

        ttk.Label(f, text=(
            "① 点「打开 GitHub 生成令牌」，登录后勾选 repo 权限，生成并复制那串字符。\n"
            "   若用新版 Fine-grained token，请给仓库 Contents 读写权限。\n"
            "② 填好用户名和令牌后点「测试登录」，成功后点「保存登录信息」。\n"
            "③ 令牌只保存在本机 GitHub设置.json，不会发给任何第三方。"
        ), font=("Microsoft YaHei UI", 9), foreground="#555555", justify="left").pack(anchor="w", pady=(10, 0))
        ttk.Label(f, textvariable=self.status_var,
                  font=("Microsoft YaHei UI", 9), foreground="#006600").pack(anchor="w", pady=(6, 0))

    def open_token_page(self):
        webbrowser.open("https://github.com/settings/tokens/new?scopes=repo&description=CodeBackup")

    def test_login(self):
        s = {"owner": self.owner_var.get().strip(), "token": self.token_var.get().strip()}
        if not s["token"]:
            messagebox.showwarning("还没填令牌", "请先填写私人令牌。", parent=self)
            return
        self.status_var.set("正在验证 GitHub 账号，请稍候...")

        def work():
            ok, msg = github_sync.verify_account(s)
            self.after(0, lambda: self._result(ok, msg, s))

        threading.Thread(target=work, daemon=True).start()

    def _result(self, ok, msg, s):
        self.status_var.set(("成功：" if ok else "失败：") + msg)
        if ok:
            github_sync.save_account(s["owner"], s["token"])
        messagebox.showinfo("GitHub 登录成功" if ok else "GitHub 登录失败", msg, parent=self)

    def save(self):
        s = {"owner": self.owner_var.get().strip(), "token": self.token_var.get().strip()}
        if not s["token"]:
            messagebox.showwarning("还没填完整", "请填写 GitHub 用户名和私人令牌。", parent=self)
            return
        github_sync.save_account(s["owner"], s["token"])
        if self.on_saved:
            self.on_saved(s)
        self.destroy()


class GitHubSettingsWindow(tk.Toplevel):
    """单个项目的 GitHub 仓库设定：仓库名、公开/私人、同步全部历史。"""
    def __init__(self, master, project, settings, on_saved=None, app=None):
        super().__init__(master)
        self.app = app
        self.project = project
        self.settings = dict(settings)
        self.on_saved = on_saved
        self.title(f"GitHub 项目设定 — {os.path.basename(self.project)}")
        self.geometry("640x540")
        self.minsize(560, 480)
        self.transient(master)
        self.repo_var = tk.StringVar(value=self.settings.get("repo", ""))
        self.private_var = tk.BooleanVar(value=bool(self.settings.get("private", True)))
        self.status_var = tk.StringVar(value="这里只设置本项目的仓库；登录信息在右上角「GitHub 全局设定」。")
        self._build_ui()

    def _build_ui(self):
        f = ttk.Frame(self, padding=(18, 14))
        f.pack(fill="both", expand=True)
        ttk.Label(f, text=f"GitHub 项目设定 — {os.path.basename(self.project)}",
                  font=("Microsoft YaHei UI", 13, "bold")).pack(anchor="w")
        ttk.Label(f, text="这个仓库只给当前项目用，其他项目可以各设各的仓库；不用安装 git。",
                  font=("Microsoft YaHei UI", 9), foreground="#666666").pack(anchor="w", pady=(2, 10))

        def field(label, var, show=None):
            row = ttk.Frame(f)
            row.pack(fill="x", pady=(0, 6))
            ttk.Label(row, text=label).pack(anchor="w")
            ent = ttk.Entry(row, textvariable=var, show=show)
            ent.pack(fill="x", pady=(2, 0))
            return ent

        account = github_sync.load_account()
        who = account.get("owner") or "未登录"
        ttk.Label(f, text=f"当前 GitHub 账号：{who}　（可在右上角「GitHub 全局设定」更换）",
                  font=("Microsoft YaHei UI", 9), foreground="#555555").pack(anchor="w", pady=(0, 8))
        field("本项目的仓库名：", self.repo_var)

        vis = ttk.LabelFrame(f, text="仓库可见性", padding=(10, 6))
        vis.pack(fill="x", pady=(8, 2))
        ttk.Radiobutton(vis, text="私人（只有自己能看到，推荐）", variable=self.private_var, value=True).pack(anchor="w")
        ttk.Radiobutton(vis, text="公开（任何人都能看到）", variable=self.private_var, value=False).pack(anchor="w")

        row1 = ttk.Frame(f)
        row1.pack(fill="x", pady=(10, 2))
        ttk.Button(row1, text="✨ 一键建私有仓库", style="Big.TButton",
                   command=self.create_repo).pack(side="left", padx=(0, 6))
        ttk.Button(row1, text="测试连接", command=self.test_connection).pack(side="left", padx=(0, 6))
        ttk.Button(row1, text="同步全部历史和分支", command=self.sync_all).pack(side="left", padx=(0, 6))
        row2 = ttk.Frame(f)
        row2.pack(fill="x", pady=(2, 2))
        ttk.Button(row2, text="按选项创建仓库", command=self.create_repo).pack(side="left", padx=(0, 6))
        ttk.Button(row2, text="修改已有仓库可见性", command=self.change_visibility).pack(side="left", padx=(0, 6))
        ttk.Button(row2, text="保存设置", style="Big.TButton", command=self.save).pack(side="left")

        ttk.Label(f, text=(
            "① 先点右上角「GitHub 全局设定」登录一次；这里只填本项目专属的仓库名。\n"
            "② 不想起名字？直接点「✨ 一键建私有仓库」，会自动建好并填好仓库名。\n"
            "   想自己定名字就填上面的仓库名，再点「按选项创建仓库」或「测试连接」。\n"
            "   改已有仓库的公开/私人，点「修改已有仓库可见性」（需管理员权限）。\n"
            "③「备份到 GitHub」只上传当前这一版；点「同步全部历史和分支」可把本地所有旧版本补齐。"
        ), font=("Microsoft YaHei UI", 9), foreground="#555555", justify="left").pack(anchor="w", pady=(10, 0))
        ttk.Label(f, textvariable=self.status_var,
                  font=("Microsoft YaHei UI", 9), foreground="#006600").pack(anchor="w", pady=(6, 0))

    def current_settings(self):
        account = github_sync.load_account()
        return {
            "owner": account.get("owner", ""),
            "repo": self.repo_var.get().strip(),
            "token": account.get("token", ""),
            "branch": self.settings.get("branch", ""),
            "private": bool(self.private_var.get()),
        }

    def _run(self, func):
        s = self.current_settings()
        self.status_var.set("正在连接 GitHub，请稍候...")

        def work():
            ok, msg, repo = func(s, self.project)
            self.after(0, lambda: self._result(ok, msg, repo))

        threading.Thread(target=work, daemon=True).start()

    def _result(self, ok, msg, repo=None):
        if ok and isinstance(repo, dict):
            if isinstance(repo.get("name"), str):
                self.repo_var.set(repo["name"])
            if isinstance(repo.get("private"), bool):
                self.private_var.set(repo["private"])
        self.status_var.set(("成功：" if ok else "失败：") + msg)
        messagebox.showinfo("GitHub 连接成功" if ok else "GitHub 连接失败", msg, parent=self)

    def test_connection(self):
        self._run(github_sync.check_connection)

    def create_repo(self):
        self._run(github_sync.create_repo)

    def change_visibility(self):
        s = self.current_settings()
        if not s["token"]:
            messagebox.showwarning("还没登录 GitHub", "请先点右上角「GitHub 全局设定」登录。", parent=self)
            return
        if not s["repo"]:
            messagebox.showwarning("还没填仓库名", "请先填写本项目的仓库名。", parent=self)
            return
        private = bool(self.private_var.get())
        target = "私人" if private else "公开"
        ok = messagebox.askokcancel(
            "确认修改仓库可见性",
            f"要把仓库 {s['owner']}/{s['repo']} 改成「{target}」吗？\n\n"
            + ("改成公开后，任何人都能看到这个仓库里的备份代码。"
               if not private else "改成私人后，只有你自己能看到这个仓库。"),
            parent=self,
        )
        if ok:
            self._run(lambda st, proj, p=private: github_sync.set_visibility(st, p, proj))

    def sync_all(self):
        if self.app is not None:
            self.app.sync_all_to_github(self.project, self.current_settings(), self.refresh)

    def save(self):
        s = self.current_settings()
        if not s["token"]:
            messagebox.showwarning("还没登录 GitHub", "请先点右上角「GitHub 全局设定」登录。", parent=self)
            return
        if not s["repo"]:
            messagebox.showwarning("还没填仓库名", "请填写本项目的仓库名。", parent=self)
            return
        github_sync.save_settings(s, self.project)
        if self.on_saved:
            self.on_saved(s)
        self.destroy()


class App:
    def __init__(self, root):
        self.root = root
        cfg = load_config()
        self.projects = cfg["projects"]
        self.aliases = cfg["aliases"]
        self.branches = cfg["branches"]
        self.backup_root_var = tk.StringVar(value=cfg["backup_root"])
        self.status_var = tk.StringVar(value="点「+ 添加项目」把你的代码文件夹加进来，然后一键备份。")
        self.busy_projects = set()
        self.history_windows = {}
        self.code_windows = {}
        self.branch_windows = {}
        self.note_var = tk.StringVar()
        self.last_columns = 0

        root.title(APP_TITLE)
        root.geometry("920x640")
        root.minsize(760, 520)

        self._build_ui()
        root.bind("<Configure>", self._on_window_resize)
        self.backup_root_var.trace_add("write", lambda *_: self._on_root_changed())
        self.refresh_all()

    def display_name(self, project):
        return self.aliases.get(project, "").strip() or os.path.basename(project)

    def current_branch(self, project):
        return self.branches.get(project, MAIN_BRANCH)

    def set_branch(self, project, branch):
        self.branches[project] = branch
        self.save()
        for win in list(self.history_windows.values()) + list(self.code_windows.values()):
            win.pinned_branch = None

    def snapshot_dir_for(self, project):
        return branch_dir(target_dir_for(project, self.backup_root_var.get().strip()),
                          self.current_branch(project))

    def _build_ui(self):
        style = ttk.Style()
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure("Big.TButton", font=("Microsoft YaHei UI", 9, "bold"), padding=(7, 4))
        style.configure("Toolbar.TButton", font=("Microsoft YaHei UI", 8), padding=(5, 4))
        style.configure("Card.TButton", font=("Microsoft YaHei UI", 8), padding=(3, 2))
        style.configure("Small.TButton", font=("Microsoft YaHei UI", 7), padding=(1, 1))
        style.configure("TButton", font=("Microsoft YaHei UI", 9), padding=(6, 4))
        style.configure("TLabel", font=("Microsoft YaHei UI", 9))
        style.configure("Header.TLabel", font=("Microsoft YaHei UI", 16, "bold"))
        style.configure("Sub.TLabel", font=("Microsoft YaHei UI", 9), foreground="#666666")
        style.configure("CardTitle.TLabel", font=("Microsoft YaHei UI", 11, "bold"))
        style.configure("CardInfo.TLabel", font=("Microsoft YaHei UI", 9), foreground="#555555")

        outer = ttk.Frame(self.root, padding=(18, 14, 18, 10))
        outer.pack(fill="both", expand=True)

        ttk.Label(outer, text="我的代码备份", style="Header.TLabel").pack(anchor="w")
        ttk.Label(outer, text="每个项目一张卡片，不用 git；点一下存快照，历史里点任意版本就能恢复。",
                  style="Sub.TLabel").pack(anchor="w", pady=(2, 10))

        toolbar = ttk.Frame(outer)
        toolbar.pack(fill="x", pady=(0, 10))
        ttk.Button(toolbar, text="＋ 添加项目", style="Toolbar.TButton", command=self.add_project).pack(side="left", padx=(0, 6))
        self.all_btn = ttk.Button(toolbar, text="📦 全部备份", style="Big.TButton", command=self.backup_all)
        self.all_btn.pack(side="left", padx=(0, 6))
        ttk.Label(toolbar, text="备份存在：").pack(side="left", padx=(4, 2))
        ttk.Entry(toolbar, textvariable=self.backup_root_var, width=22).pack(side="left", padx=(0, 6))
        ttk.Button(toolbar, text="更改...", style="Toolbar.TButton", command=self.choose_backup_root).pack(side="left")
        ttk.Button(toolbar, text="GitHub 全局设定", style="Toolbar.TButton",
                   command=self.open_github_global_settings).pack(side="left", padx=(8, 0))

        # 可滚动的卡片区域
        canvas_frame = ttk.Frame(outer)
        canvas_frame.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(canvas_frame, highlightthickness=0, bg="#f2f2f2")
        self.scrollbar = ttk.Scrollbar(canvas_frame, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.cards = ttk.Frame(self.canvas, padding=(2, 2, 8, 8))
        self.canvas_window = self.canvas.create_window((0, 0), window=self.cards, anchor="nw")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollbar.pack(side="right", fill="y")
        self.cards.bind("<Configure>", self._on_cards_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind_all("<MouseWheel>", self._on_mousewheel)

        bottom = ttk.Frame(outer)
        bottom.pack(fill="x", pady=(8, 0))
        ttk.Label(bottom, textvariable=self.status_var, style="Sub.TLabel").pack(side="left", fill="x", expand=True)

    def _on_cards_configure(self, _event):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas_configure(self, event):
        self.canvas.itemconfigure(self.canvas_window, width=event.width)

    def _on_window_resize(self, event):
        if event.widget is not self.root:
            return
        cols = 2 if self.root.winfo_width() >= 860 else 1
        if cols != self.last_columns:
            self.last_columns = cols
            self.refresh_all()

    def _on_mousewheel(self, event):
        x1, y1 = self.canvas.winfo_rootx(), self.canvas.winfo_rooty()
        x2, y2 = x1 + self.canvas.winfo_width(), y1 + self.canvas.winfo_height()
        if not (x1 <= event.x_root <= x2 and y1 <= event.y_root <= y2):
            return
        self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _on_root_changed(self):
        root = self.backup_root_var.get().strip()
        save_config(self.projects, root, self.aliases, self.branches)
        for win in list(self.history_windows.values()):
            try:
                win.backup_root = root
                win.refresh()
            except tk.TclError:
                pass
        for win in list(self.code_windows.values()):
            try:
                win.backup_root = root
                win.reload_tree()
            except tk.TclError:
                pass

    def save(self):
        save_config(self.projects, self.backup_root_var.get().strip(), self.aliases, self.branches)

    def refresh_all(self):
        for widget in self.cards.winfo_children():
            widget.destroy()
        self.all_btn.state(["disabled"] if (not self.projects or self.busy_projects) else ["!disabled"])

        root = self.backup_root_var.get().strip()
        if not self.projects:
            empty = tk.Frame(self.cards, bg="#f2f2f2")
            empty.grid(row=0, column=0, sticky="w", padx=12, pady=24)
            ttk.Label(empty, text="还没有项目。点左上角「＋ 添加项目」，选一个你的代码文件夹吧。",
                      style="CardTitle.TLabel").pack()
            return

        columns = 2 if self.root.winfo_width() >= 860 else 1
        self.last_columns = columns
        for idx, project in enumerate(self.projects):
            card = self._make_card(project, root)
            card.grid(row=idx // columns, column=idx % columns, sticky="nsew", padx=(0, 10), pady=(0, 10))
            self.cards.columnconfigure(idx % columns, weight=1)

    def _make_card(self, project, backup_root):
        card = tk.Frame(self.cards, bg="#ffffff", highlightbackground="#d5d5d5", highlightthickness=1, padx=14, pady=12)
        exists = os.path.isdir(project)
        branch = self.current_branch(project)
        target = branch_dir(target_dir_for(project, backup_root), branch)
        snaps = list_snapshots(target) if exists and target else []
        busy = project in self.busy_projects

        title_row = ttk.Frame(card)
        title_row.pack(fill="x")
        ttk.Button(title_row, text="改名", style="Small.TButton",
                   command=lambda: self.rename_project(project)).pack(side="right", padx=(1, 0))
        ttk.Button(title_row, text="分支", style="Small.TButton",
                   command=lambda: self.open_branch_manager(project)).pack(side="right", padx=(1, 0))
        ttk.Button(title_row, text="GitHub 设定", style="Small.TButton",
                   command=lambda: self.open_github_repo_settings(project)).pack(side="right", padx=(1, 0))
        ttk.Button(title_row, text="移除", style="Small.TButton",
                   command=lambda: self.remove_project(project)).pack(side="right", padx=(1, 0))
        title = self.display_name(project) + ("" if exists else "  ⚠ 文件夹不存在")
        title_label = ttk.Label(title_row, text=title, style="CardTitle.TLabel", background="#ffffff", cursor="hand2")
        title_label.pack(side="left", fill="x")
        if exists:
            title_label.bind("<Button-1>", lambda _e: self.open_code_tree(project))
        ttk.Label(card, text=project, style="Sub.TLabel", background="#ffffff").pack(anchor="w", pady=(2, 6))

        if not exists:
            info = "找不到这个文件夹，可点「移除」把它从列表里去掉"
        elif snaps:
            info = f"当前分支：{branch} · {len(snaps)} 个历史版本 · 最近备份 {snaps[0]['stamp'].replace('_', ' ')}"
        else:
            info = f"当前分支：{branch} · 还没有备份 · 点「立即备份」创建第一个版本"
        ttk.Label(card, text=info, style="CardInfo.TLabel", background="#ffffff").pack(anchor="w", pady=(0, 10))

        btns = ttk.Frame(card)
        btns.pack(fill="x")
        state = ["disabled"] if (busy or not exists) else ["!disabled"]
        b1 = ttk.Button(btns, text="立即备份", style="Card.TButton", command=lambda: self.backup_project(project))
        b1.state(state)
        b1.pack(side="left", padx=(0, 2))
        b_gh = ttk.Button(btns, text="☁ GitHub", style="Card.TButton", command=lambda: self.backup_to_github(project))
        b_gh.state(state)
        b_gh.pack(side="left", padx=(0, 2))
        b2 = ttk.Button(btns, text="历史/恢复", style="Card.TButton", command=lambda: self.open_history(project))
        b2.state(["disabled"] if busy else ["!disabled"])
        b2.pack(side="left", padx=(0, 2))
        ttk.Button(btns, text="代码树", style="Card.TButton",
                   command=lambda: self.open_code_tree(project)).pack(side="left", padx=(0, 2))
        return card

    def add_project(self):
        path = filedialog.askdirectory(title="选择要管理的代码文件夹")
        if not path:
            return
        path = os.path.abspath(path)
        if path in self.projects:
            self.status_var.set(f"这个项目已经在列表里了：{path}")
            return
        self.projects.append(path)
        self.save()
        self.refresh_all()
        self.status_var.set(f"已添加项目：{self.display_name(path)}")

    def rename_project(self, project):
        new = simpledialog.askstring(
            "给项目改个名字",
            "输入你想在卡片上显示的名字（留空则恢复成文件夹名）：\n\n"
            "只改显示的名字，不会改动电脑里的文件夹和备份。",
            initialvalue=self.aliases.get(project, ""),
            parent=self.root,
        )
        if new is None:
            return
        new = new.strip()[:40]
        if new:
            self.aliases[project] = new
        else:
            self.aliases.pop(project, None)
        self.save()
        self.refresh_all()
        self._refresh_child_windows()
        self.status_var.set(f"项目显示名已改为：{self.display_name(project)}（文件夹和备份都没动）")

    def choose_backup_root(self):
        path = filedialog.askdirectory(title="选择备份总文件夹")
        if path:
            self.backup_root_var.set(os.path.abspath(path))

    def remove_project(self, project):
        name = self.display_name(project)
        ok = messagebox.askokcancel(
            "从列表移除",
            f"要把「{name}」从主页移除吗？\n\n"
            "只会移除这个卡片，已经备份的历史版本不会删除。",
        )
        if not ok:
            return
        self.projects = [p for p in self.projects if p != project]
        self.aliases.pop(project, None)
        self.branches.pop(project, None)
        self._close_branch_manager(project)
        win = self.history_windows.pop(project, None)
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass
        self._close_code_tree(project)
        self.save()
        self.refresh_all()
        self.status_var.set(f"已从主页移除：{name}（备份文件仍在）")

    def validate_project(self, project):
        if not os.path.isdir(project):
            messagebox.showwarning("找不到项目文件夹", f"这个文件夹不存在了：\n{project}")
            return None
        root = self.backup_root_var.get().strip()
        if not root:
            messagebox.showwarning("还没选备份位置", "请设置备份存放位置。")
            return None
        target = target_dir_for(project, root)
        if is_inside(target, project):
            messagebox.showerror(
                "备份位置不能放在代码文件夹里面",
                "否则每次备份都会把上一次的备份再复制一遍，会越变越大。\n\n"
                f"请把「备份存在」改到代码文件夹外面，例如 {DEFAULT_BACKUP_ROOT}。",
            )
            return None
        return target

    def backup_project(self, project, note="手动备份", on_done=None):
        if project in self.busy_projects:
            self.status_var.set(f"「{self.display_name(project)}」正在备份中，请稍候...")
            return
        target = self.validate_project(project)
        if not target:
            return
        snap_dir = branch_dir(target, self.current_branch(project))
        self.busy_projects.add(project)
        self.refresh_all()
        self.status_var.set(f"正在备份：{self.display_name(project)}（{self.current_branch(project)}）...")

        def work():
            try:
                os.makedirs(snap_dir, exist_ok=True)
                dest = create_snapshot(project, snap_dir, note)
                self.root.after(0, lambda: self._backup_done(project, dest, on_done))
            except Exception as e:
                self.root.after(0, lambda: self._backup_failed(project, e, on_done))

        threading.Thread(target=work, daemon=True).start()

    def _backup_done(self, project, dest, on_done):
        self.busy_projects.discard(project)
        self.refresh_all()
        self.status_var.set(f"备份完成：{self.display_name(project)} → {os.path.basename(dest)}")
        self._refresh_child_windows()
        if on_done:
            on_done(True)

    def _backup_failed(self, project, error, on_done):
        self.busy_projects.discard(project)
        self.refresh_all()
        self.status_var.set(f"备份失败：{self.display_name(project)} → {error}")
        messagebox.showerror("备份失败", f"「{self.display_name(project)}」备份出错：{error}")
        if on_done:
            on_done(False)

    def backup_all(self):
        todo = [p for p in self.projects if os.path.isdir(p) and p not in self.busy_projects]
        if not todo:
            self.status_var.set("没有可备份的项目，或项目正在备份中。")
            return
        state = {"ok": 0, "fail": 0, "total": len(todo)}

        def one_done(success):
            state["ok" if success else "fail"] += 1
            if state["ok"] + state["fail"] == state["total"]:
                self.status_var.set(
                    f"全部备份完成：成功 {state['ok']} 个"
                    + (f"，失败 {state['fail']} 个" if state["fail"] else "")
                )

        for project in todo:
            self.backup_project(project, "手动备份", one_done)

    def open_github_global_settings(self):
        GitHubGlobalSettingsWindow(
            self.root,
            lambda _s: self.status_var.set("GitHub 登录信息已保存，现在可以给每个项目设置各自的仓库了。"),
        )

    def open_github_repo_settings(self, project):
        if not github_sync.load_account().get("token"):
            messagebox.showinfo("先登录 GitHub", "请先在右上角「GitHub 全局设定」里登录一次。")
            self.open_github_global_settings()
            return
        GitHubSettingsWindow(self.root, project, github_sync.load_settings(project),
                             lambda _s: self.status_var.set(
                                 f"已保存「{self.display_name(project)}」的 GitHub 仓库设置。"), app=self)

    def backup_to_github(self, project):
        if project in self.busy_projects:
            self.status_var.set(f"「{self.display_name(project)}」正在操作中，请稍候...")
            return
        if not github_sync.load_account().get("token"):
            messagebox.showinfo("先登录 GitHub", "请先在右上角「GitHub 全局设定」里登录一次。")
            self.open_github_global_settings()
            return
        settings = github_sync.load_settings(project)
        if not settings.get("repo"):
            messagebox.showinfo(
                "先设置这个项目的仓库",
                f"请给「{self.display_name(project)}」设置它专属的 GitHub 仓库名。",
            )
            self.open_github_repo_settings(project)
            return
        if not os.path.isdir(project):
            messagebox.showwarning("找不到项目文件夹", f"这个文件夹不存在了：\n{project}")
            return
        if not self.validate_project(project):
            return
        branch = self.current_branch(project)
        self.busy_projects.add(project)
        self.refresh_all()
        self.status_var.set(f"正在准备上传到 GitHub：{self.display_name(project)} ...")

        def work():
            try:
                snap_dir = self.snapshot_dir_for(project)
                os.makedirs(snap_dir, exist_ok=True)
                dest = create_snapshot(project, snap_dir, "GitHub备份")
                ok, msg, url = github_sync.upload_snapshot(
                    dest, os.path.basename(dest), settings,
                    progress=lambda i, n, rel: self.root.after(
                        0, lambda: self.status_var.set(f"正在上传 GitHub：{i}/{n}　{rel}")),
                    label=branch,
                )
                self.root.after(0, lambda: self._github_done(project, ok, msg, url, os.path.basename(dest)))
            except Exception as e:
                self.root.after(0, lambda: self._github_done(project, False, str(e), None, ""))

        threading.Thread(target=work, daemon=True).start()

    def sync_all_to_github(self, project, settings, on_done=None):
        """把该项目所有分支的本地历史快照按旧到新顺序上传到 GitHub。"""
        if project in self.busy_projects:
            self.status_var.set(f"「{self.display_name(project)}」正在操作中，请稍候...")
            return
        root_dir = self.validate_project(project)
        if not root_dir:
            return
        plan = []
        for branch in list_branches(root_dir):
            snaps = list_snapshots(branch_dir(root_dir, branch))
            snaps.sort(key=lambda x: x["name"])
            for s in snaps:
                plan.append((branch, s))
        if not plan:
            messagebox.showinfo("还没有本地历史", "先点「立即备份」保存至少一个版本吧。")
            return
        ok = messagebox.askokcancel(
            "同步全部历史和分支",
            f"要把「{self.display_name(project)}」本地的 {len(plan)} 个历史版本"
            f"（含 {len(list_branches(root_dir))} 条分支）全部上传到 GitHub 吗？\n\n"
            "每个版本会作为一次提交，仓库根目录始终是该版本的项目文件，可在提交历史里回看。",
        )
        if not ok:
            return
        self.busy_projects.add(project)
        self.refresh_all()
        self.status_var.set(f"正在同步全部历史到 GitHub：0/{len(plan)} ...")

        def work():
            try:
                done, last_url = 0, None
                for branch, snap in plan:
                    ok2, msg, url = github_sync.upload_snapshot(
                        snap["path"], snap["name"], settings, label=branch)
                    if not ok2:
                        self.root.after(0, lambda: self._github_done(
                            project, False, f"同步到「{branch}/{snap['name']}」时出错：{msg}", None,
                            f"已同步 {done}/{len(plan)} 个版本"))
                        return
                    done += 1
                    last_url = url
                    self.root.after(0, lambda d=done: self.status_var.set(
                        f"正在同步全部历史到 GitHub：{d}/{len(plan)} ..."))
                self.root.after(0, lambda: self._github_done(
                    project, True, f"已同步 {done} 个历史版本（含所有分支）到 GitHub", last_url, ""))
            except Exception as e:
                self.root.after(0, lambda: self._github_done(project, False, str(e), None, ""))

        threading.Thread(target=work, daemon=True).start()

    def _github_done(self, project, ok, msg, url, note):
        self.busy_projects.discard(project)
        self.refresh_all()
        self._refresh_child_windows()
        if ok:
            self.status_var.set(f"GitHub 备份成功：{self.display_name(project)}")
            if url and messagebox.askyesno("GitHub 备份成功", f"{msg}\n\n{url}\n\n要现在在浏览器打开吗？"):
                webbrowser.open(url)
        else:
            self.status_var.set(f"GitHub 操作失败：{msg}")
            extra = f"\n\n{note}" if note else ""
            messagebox.showerror("GitHub 操作失败", f"{msg}{extra}\n\n本地备份都还在，没有丢。")

    def open_branch_manager(self, project):
        win = self.branch_windows.get(project)
        if win is not None:
            try:
                win.lift()
                win.refresh()
                return
            except tk.TclError:
                self.branch_windows.pop(project, None)
        win = BranchWindow(self.root, project, self.backup_root_var.get().strip(),
                           self.display_name(project),
                           lambda: (self.refresh_all(), self._refresh_child_windows()), app=self)
        win.protocol("WM_DELETE_WINDOW", lambda: self._close_branch_manager(project))
        self.branch_windows[project] = win

    def _close_branch_manager(self, project):
        win = self.branch_windows.pop(project, None)
        if win is not None:
            win.destroy()

    def create_branch(self, project, branch, on_done=None):
        if project in self.busy_projects:
            self.status_var.set(f"「{self.display_name(project)}」正在操作中，请稍候...")
            return
        root_dir = self.validate_project(project)
        if not root_dir:
            return
        old_branch = self.current_branch(project)
        old_snap_dir = branch_dir(root_dir, old_branch)
        new_snap_dir = branch_dir(root_dir, branch)
        self.busy_projects.add(project)
        self.refresh_all()
        self.status_var.set(f"正在新建分支「{branch}」...")

        def work():
            try:
                os.makedirs(old_snap_dir, exist_ok=True)
                os.makedirs(new_snap_dir, exist_ok=True)
                create_snapshot(project, old_snap_dir, "新建分支前自动备份")
                create_snapshot(project, new_snap_dir, f"从{old_branch}新建")
                self.root.after(0, lambda: self._branch_done(
                    project, branch, f"已新建并切换到分支：{branch}", on_done))
            except Exception as e:
                self.root.after(0, lambda: self._branch_failed(project, f"新建分支失败：{e}", on_done))

        threading.Thread(target=work, daemon=True).start()

    def switch_branch(self, project, branch, on_done=None):
        if project in self.busy_projects:
            self.status_var.set(f"「{self.display_name(project)}」正在操作中，请稍候...")
            return
        root_dir = self.validate_project(project)
        if not root_dir:
            return
        old_branch = self.current_branch(project)
        if branch == old_branch:
            self.status_var.set(f"当前已经在「{branch}」分支了。")
            return
        old_snap_dir = branch_dir(root_dir, old_branch)
        new_snap_dir = branch_dir(root_dir, branch)
        snaps = list_snapshots(new_snap_dir)
        if not snaps:
            messagebox.showwarning("该分支没有快照", f"「{branch}」分支还没有保存过版本，无法切换。")
            return
        ok = messagebox.askokcancel(
            "切换分支",
            f"要从「{old_branch}」切换到「{branch}」吗？\n\n"
            f"当前代码会先自动存到「{old_branch}」分支的历史里，\n"
            f"然后换成「{branch}」分支的最新版本。",
        )
        if not ok:
            return
        latest = snaps[0]["path"]
        self.busy_projects.add(project)
        self.refresh_all()
        self.status_var.set(f"正在切换到分支「{branch}」...")

        def work():
            try:
                os.makedirs(old_snap_dir, exist_ok=True)
                create_snapshot(project, old_snap_dir, f"切换到{branch}前自动备份")
                restore_snapshot(project, latest)
                self.root.after(0, lambda: self._branch_done(
                    project, branch, f"已切换到分支：{branch}", on_done))
            except Exception as e:
                self.root.after(0, lambda: self._branch_failed(project, f"切换分支失败：{e}", on_done))

        threading.Thread(target=work, daemon=True).start()

    def _branch_done(self, project, branch, message, on_done):
        self.busy_projects.discard(project)
        self.set_branch(project, branch)
        self.refresh_all()
        self._refresh_child_windows()
        self.status_var.set(message)
        win = self.branch_windows.get(project)
        if win is not None:
            try:
                win.refresh()
            except tk.TclError:
                pass
        if on_done:
            on_done()

    def _branch_failed(self, project, message, on_done):
        self.busy_projects.discard(project)
        self.refresh_all()
        self.status_var.set(message)
        messagebox.showerror("操作失败", message)
        if on_done:
            on_done()

    def open_history(self, project, branch=None):
        branch = branch or self.current_branch(project)
        win = self.history_windows.get(project)
        if win is not None:
            try:
                win.pinned_branch = branch if branch != self.current_branch(project) else None
                win.backup_root = self.backup_root_var.get().strip()
                win.refresh_title(self.display_name(project), branch)
                win.refresh()
                win.lift()
                return
            except tk.TclError:
                self.history_windows.pop(project, None)
        win = HistoryWindow(self.root, project, self.backup_root_var.get().strip(),
                            lambda: (self.refresh_all(), self._refresh_child_windows()),
                            display_name=self.display_name(project), branch=branch, app=self)
        win.pinned_branch = branch if branch != self.current_branch(project) else None
        win.protocol("WM_DELETE_WINDOW", lambda: self._close_history(project))
        self.history_windows[project] = win

    def _close_history(self, project):
        win = self.history_windows.pop(project, None)
        if win is not None:
            win.destroy()

    def open_code_tree(self, project, branch=None):
        if not os.path.isdir(project):
            messagebox.showwarning("找不到项目文件夹", f"这个文件夹不存在了：\n{project}")
            return
        branch = branch or self.current_branch(project)
        win = self.code_windows.get(project)
        if win is not None:
            try:
                win.pinned_branch = branch if branch != self.current_branch(project) else None
                win.backup_root = self.backup_root_var.get().strip()
                win.refresh_title(self.display_name(project), branch)
                win.reload_tree()
                win.lift()
                return
            except tk.TclError:
                self.code_windows.pop(project, None)
        win = CodeTreeWindow(self.root, project, self.backup_root_var.get().strip(),
                             lambda: (self.refresh_all(), self._refresh_child_windows()),
                             display_name=self.display_name(project), branch=branch, app=self)
        win.pinned_branch = branch if branch != self.current_branch(project) else None
        win.protocol("WM_DELETE_WINDOW", lambda: self._close_code_tree(project))
        self.code_windows[project] = win

    def _close_code_tree(self, project):
        win = self.code_windows.pop(project, None)
        if win is not None:
            win.destroy()

    def _refresh_child_windows(self):
        for p, win in list(self.history_windows.items()):
            try:
                b = getattr(win, "pinned_branch", None) or self.current_branch(p)
                win.refresh_title(self.display_name(p), b)
                win.backup_root = self.backup_root_var.get().strip()
                win.refresh()
            except tk.TclError:
                self.history_windows.pop(p, None)
        for p, win in list(self.code_windows.items()):
            try:
                b = getattr(win, "pinned_branch", None) or self.current_branch(p)
                win.refresh_title(self.display_name(p), b)
                win.backup_root = self.backup_root_var.get().strip()
                win.reload_tree()
            except tk.TclError:
                self.code_windows.pop(p, None)
        for p, win in list(self.branch_windows.items()):
            try:
                win.refresh()
            except tk.TclError:
                self.branch_windows.pop(p, None)


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
