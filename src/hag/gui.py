"""Desktop interface for people who are not driving an agent.

The GUI is a thin shell over the same functions the MCP server exposes. It
holds no rules of its own: every validation, every refusal and every page
count comes from the library, so the desktop and the agent cannot drift apart.

Generation runs on a worker thread. A long project takes minutes, and blocking
the event loop would freeze the window with no sign of progress — the
complaint that usually follows is "it hung", not "it is working".
"""

from __future__ import annotations

import json
from dataclasses import asdict
import queue
import threading
import tkinter as tk
from dataclasses import dataclass, field
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

from .build import DEFAULT_OUTPUT_DIRNAME
from .discovery import local_directory
from .layout import MANUAL_REQUIRED_CHAPTERS
from .manual_editor import ManualEditor
from .server import (
    check_environment, check_fields, estimate_material, export_manual,
    generate_materials, inspect_project, probe_output_directory, verify_materials,
)

WINDOW_TITLE = "软著申请材料生成软件 — by heyuan"
WINDOW_MIN_SIZE = (820, 640)


@dataclass
class FormState:
    """Values bound to the widgets, kept separate so the logic stays testable."""

    project_root: str = ""
    software_name: str = ""
    version: str = "V1.0"
    output_dir: str = ""
    owner: str = ""
    owner_category: str = "法人"
    development_completed: str = ""
    dev_os: str = ""
    dev_ide: str = ""
    purpose: str = ""
    domain: str = ""
    main_functions: str = ""
    source_line_count: str = ""
    published: bool = False
    first_publication_date: str = ""
    first_publication_place: str = ""

    def to_fields(self) -> dict[str, Any]:
        """Shape the values the way the generation call expects them."""
        payload: dict[str, Any] = {
            "owner": self.owner,
            "owner_category": self.owner_category,
            "development_completed": self.development_completed,
            "dev_os": self.dev_os,
            "dev_ide": self.dev_ide,
            "purpose": self.purpose,
            "domain": self.domain,
            "main_functions": self.main_functions,
            "source_line_count": self.source_line_count,
            "publication_status": "已发表" if self.published else "未发表",
        }
        if self.published:
            payload["first_publication_date"] = self.first_publication_date
            payload["first_publication_place"] = self.first_publication_place
        return payload

    def missing_required(self) -> list[str]:
        """Fields the user must fill before a run is worth starting."""
        missing: list[str] = []
        if not self.project_root.strip():
            missing.append("项目目录")
        if not self.software_name.strip():
            missing.append("软件全称")
        if not self.version.strip():
            missing.append("版本号")
        if not self.owner.strip():
            missing.append("著作权人")
        if not self.development_completed.strip():
            missing.append("开发完成日期")
        if self.published:
            if not self.first_publication_date.strip():
                missing.append("首次发表日期")
            if not self.first_publication_place.strip():
                missing.append("首次发表地点")
        return missing


@dataclass
class RunOutcome:
    ok: bool
    summary: str
    blocking: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    output_dir: str = ""


def summarize_inspection(result: dict[str, Any]) -> str:
    """Short human summary of a project scan."""
    if not result.get("ok"):
        return f"扫描失败：{result.get('error', '未知原因')}"

    lines = [
        f"发现 {result.get('source_files', 0)} 个源文件",
        f"合计 {result.get('total_bytes', 0) / 1024:.0f} KB",
    ]
    by_suffix = result.get("by_suffix") or []
    if by_suffix:
        top = "、".join(
            f"{item['suffix']} {item['files']} 个" for item in by_suffix[:5]
        )
        lines.append(f"主要类型：{top}")
    skipped = result.get("skipped_count", 0)
    if skipped:
        lines.append(f"已跳过 {skipped} 项（依赖、构建产物、二进制等）")
    return "；".join(lines)


def interpret_result(result: dict[str, Any]) -> RunOutcome:
    """Turn the generation response into something a person can act on."""
    if not result.get("ok"):
        blocking = [
            f"{item.get('name', '')}：{item.get('detail', '')}".strip("：")
            + (f"。{item['fix']}" if item.get("fix") else "")
            for item in result.get("blocking", [])
        ]
        if not blocking and result.get("error"):
            blocking = [result["error"]] + ([result["hint"]] if result.get("hint") else [])
        return RunOutcome(
            ok=False,
            summary="材料未通过校验，请按下列提示修改后重试。",
            blocking=blocking,
            warnings=[
                f"{item.get('name', '')}：{item.get('detail', '')}".strip("：")
                for item in result.get("warnings", [])
            ],
            output_dir=result.get("output_dir", ""),
        )

    pages = result.get("rendered_pages", 0)
    return RunOutcome(
        ok=True,
        summary=(
            f"已生成 {pages} 页代码材料，位于：{result.get('output_dir', '')}。"
            "\n请先点「复核材料」，核对 PDF 和「申请表信息.txt」。"
            "申请表需本人签章后扫描上传，程序不会代填或代签。"
        ),
        warnings=[
            f"{item.get('name', '')}：{item.get('detail', '')}".strip("：")
            for item in result.get("warnings", [])
        ],
        output_dir=result.get("output_dir", ""),
    )


class App:
    """The main window."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.state = FormState()
        self.queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.worker: threading.Thread | None = None

        root.title(WINDOW_TITLE)
        root.minsize(*WINDOW_MIN_SIZE)
        root.geometry("924x720")
        root.protocol("WM_DELETE_WINDOW", self._on_close)

        self._build_ui()
        self.root.after(120, self._drain_queue)

    # --- construction -------------------------------------------------------

    def _build_ui(self) -> None:
        # Author and version sit at the top, above everything else: the window
        # is the first thing a buyer sees, and a product without an author on
        # it looks anonymous.
        from . import __author__, __version__

        header = ttk.Frame(self.root, padding=(12, 10, 12, 0))
        header.pack(fill="x")
        ttk.Label(
            header,
            text="软著申请材料生成软件",
            font=("Microsoft YaHei UI", 13, "bold"),
        ).pack(side="left")
        ttk.Label(
            header,
            text=f"v{__version__}　作者：{__author__}",
            foreground="#666666",
        ).pack(side="left", padx=(12, 0))

        self.progress = ttk.Progressbar(header, mode="indeterminate", length=128)
        self.save_button = ttk.Button(header, text="保存配置", command=self._save_profile)
        self.save_button.pack(side="right")
        self.load_button = ttk.Button(header, text="读取配置", command=self._load_profile)
        self.load_button.pack(side="right", padx=6)

        outer = ttk.Frame(self.root, padding=(12, 6, 12, 10))
        outer.pack(fill="both", expand=True)
        self._build_project_section(outer)
        self._build_output(outer)
        self._build_actions(outer)
        self._build_details_section(outer)

    def _build_project_section(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="项目与输出", padding=(10, 4))
        box.pack(fill="x")
        box.columnconfigure(1, weight=1)

        ttk.Label(box, text="项目目录").grid(row=0, column=0, sticky="w", pady=4)
        self.project_var = tk.StringVar()
        ttk.Entry(box, textvariable=self.project_var).grid(
            row=0, column=1, sticky="ew", padx=6
        )
        ttk.Button(box, text="浏览…", command=self._choose_project).grid(row=0, column=2)

        ttk.Label(box, text="输出目录").grid(row=1, column=0, sticky="w", pady=4)
        self.output_var = tk.StringVar()
        ttk.Entry(box, textvariable=self.output_var).grid(
            row=1, column=1, sticky="ew", padx=6
        )
        ttk.Button(box, text="浏览…", command=self._choose_output).grid(row=1, column=2)

        ttk.Label(
            box,
            text="留空则输出到项目目录下的「软件著作权申请资料」。",
            foreground="#666666",
        ).grid(row=2, column=1, sticky="w", padx=6)

    def _build_details_section(self, parent: ttk.Frame) -> None:
        notebook = ttk.Notebook(parent)
        notebook.pack(fill="both", expand=True, pady=(8, 0))
        self.notebook = notebook

        basics = ttk.Frame(notebook, padding=(10, 6))
        notebook.add(basics, text="软件与著作权人")
        self._build_basics(basics)

        env = ttk.Frame(notebook, padding=10)
        notebook.add(env, text="环境与功能")
        self._build_environment(env)

        self.manual = ManualEditor(notebook, self._on_export_manual)
        notebook.add(self.manual, text="操作手册")

    def _build_basics(self, box: ttk.Frame) -> None:
        box.columnconfigure(1, weight=1)

        self.name_var = tk.StringVar()
        self.version_var = tk.StringVar(value="V1.0")
        self.owner_var = tk.StringVar()
        self.owner_category_var = tk.StringVar(value="法人")
        self.completed_var = tk.StringVar()

        rows = [
            ("软件全称", self.name_var, "写入每页页眉，请与申请表保持一致"),
            ("版本号", self.version_var, "例如 V1.0，请保留相同前缀"),
            ("著作权人", self.owner_var, "请按真实申请人信息填写"),
        ]
        for row, (label, var, hint) in enumerate(rows):
            ttk.Label(box, text=label).grid(row=row, column=0, sticky="w", pady=4)
            ttk.Entry(box, textvariable=var).grid(row=row, column=1, sticky="ew", padx=8)
            ttk.Label(box, text=hint, foreground="#666666").grid(row=row, column=2, sticky="w")

        ttk.Label(box, text="著作权人类型").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Combobox(
            box, textvariable=self.owner_category_var,
            values=["自然人", "法人", "非法人组织", "其他"], state="readonly",
        ).grid(row=3, column=1, sticky="w", padx=8)
        ttk.Label(box, text="开发完成日期").grid(row=4, column=0, sticky="w", pady=4)
        ttk.Entry(box, textvariable=self.completed_var).grid(row=4, column=1, sticky="ew", padx=8)
        ttk.Label(box, text="YYYY-MM-DD", foreground="#666666").grid(row=4, column=2, sticky="w")

        self.published_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            box, text="软件已发表，需填写首次发表日期和地点",
            variable=self.published_var, command=self._toggle_publication,
        ).grid(row=5, column=1, columnspan=2, padx=8, sticky="w", pady=4)
        self.pub_date_var = tk.StringVar()
        self.pub_place_var = tk.StringVar()
        self.pub_date_entry = ttk.Entry(box, textvariable=self.pub_date_var, state="disabled")
        self.pub_place_entry = ttk.Entry(box, textvariable=self.pub_place_var, state="disabled")
        ttk.Label(box, text="首次发表日期").grid(row=6, column=0, sticky="w", pady=4)
        self.pub_date_entry.grid(row=6, column=1, sticky="ew", padx=8)
        ttk.Label(box, text="首次发表地点").grid(row=7, column=0, sticky="w", pady=4)
        self.pub_place_entry.grid(row=7, column=1, sticky="ew", padx=8)
        ttk.Label(box, text="YYYY-MM-DD", foreground="#666666").grid(row=6, column=2, sticky="w")

    def _build_environment(self, box: ttk.Frame) -> None:
        box.columnconfigure(1, weight=1)

        self.os_var = tk.StringVar()
        self.ide_var = tk.StringVar()
        self.purpose_var = tk.StringVar()
        self.domain_var = tk.StringVar()
        self.lines_var = tk.StringVar()

        simple = [
            ("开发操作系统", self.os_var, "例如 Windows 11"),
            ("开发工具", self.ide_var, "例如 Visual Studio Code"),
            ("开发目的", self.purpose_var, "不超过 50 字，不能只写软件名"),
            ("面向领域/行业", self.domain_var, "不超过 50 字"),
            ("源程序总行数", self.lines_var, "纯数字，不含「行」字"),
        ]
        for row, (label, var, hint) in enumerate(simple):
            ttk.Label(box, text=label).grid(row=row, column=0, sticky="w", pady=4)
            ttk.Entry(box, textvariable=var).grid(row=row, column=1, sticky="ew", padx=8)
            ttk.Label(box, text=hint, foreground="#666666").grid(row=row, column=2, sticky="w")
        base = len(simple)
        ttk.Label(box, text="软件的主要功能").grid(row=base, column=0, sticky="nw", pady=6)
        self.functions_text = tk.Text(box, height=4, width=34, wrap="word", undo=True)
        self.functions_text.grid(row=base, column=1, sticky="nsew", padx=8, pady=6)
        box.rowconfigure(base, weight=1)
        ttk.Label(box, text="建议 500–1300 字", foreground="#666666").grid(
            row=base, column=2, sticky="nw", pady=6
        )

    def _build_actions(self, parent: ttk.Frame) -> None:
        actions = ttk.Frame(parent)
        actions.pack(side="bottom", fill="x", pady=(6, 8))
        self.drop_cjk_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            actions, variable=self.drop_cjk_var,
            text="在材料中去掉纯中文说明行（默认保留，原始文件不变）",
        ).pack(anchor="w", pady=(0, 6))
        bar = ttk.Frame(actions)
        bar.pack(fill="x")
        self.controls = [self.load_button, self.save_button]
        for i, (text, handler) in enumerate((
            ("扫描预览", self._on_scan), ("检查表单", self._on_fields),
            ("环境检查", self._on_check_env), ("试写目录…", self._on_probe),
            ("生成材料", self._on_generate), ("复核材料", self._on_verify),
            ("打开目录", self._open_output),
        )):
            button = ttk.Button(bar, text=text, width=10, command=handler)
            button.grid(row=0, column=i, sticky="ew", padx=(0, 5 if i < 6 else 0))
            bar.columnconfigure(i, weight=1)
            self.controls.append(button)

    def _build_output(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="结果", padding=6)
        box.pack(side="bottom", fill="x")
        self.output_text = tk.Text(box, height=5, wrap="word", state="disabled", borderwidth=0)
        scroll = ttk.Scrollbar(box, command=self.output_text.yview)
        scroll.pack(side="right", fill="y")
        self.output_text.configure(yscrollcommand=scroll.set)
        self.output_text.pack(side="left", fill="both", expand=True)
        self._append("选好项目后可先扫描预览。复核已有材料只需指定输出目录。")

    # --- actions ------------------------------------------------------------

    def _choose_project(self) -> None:
        chosen = filedialog.askdirectory(title="选择要申请软著的项目目录")
        if chosen:
            self.project_var.set(chosen)

    def _choose_output(self) -> None:
        chosen = filedialog.askdirectory(title="选择输出目录")
        if chosen:
            self.output_var.set(chosen)

    def _toggle_publication(self) -> None:
        state = "normal" if self.published_var.get() else "disabled"
        self.pub_date_entry.configure(state=state)
        self.pub_place_entry.configure(state=state)

    def _collect_state(self) -> FormState:
        return FormState(
            project_root=self.project_var.get().strip(),
            software_name=self.name_var.get().strip(),
            version=self.version_var.get().strip(),
            output_dir=self.output_var.get().strip(),
            owner=self.owner_var.get().strip(),
            owner_category=self.owner_category_var.get(),
            development_completed=self.completed_var.get().strip(),
            dev_os=self.os_var.get().strip(),
            dev_ide=self.ide_var.get().strip(),
            purpose=self.purpose_var.get().strip(),
            domain=self.domain_var.get().strip(),
            main_functions=self.functions_text.get("1.0", "end").strip(),
            source_line_count=self.lines_var.get().strip(),
            published=self.published_var.get(),
            first_publication_date=self.pub_date_var.get().strip(),
            first_publication_place=self.pub_place_var.get().strip(),
        )

    def _target(self) -> str:
        out = self.output_var.get().strip()
        root = self.project_var.get().strip()
        return out or (str(Path(root) / DEFAULT_OUTPUT_DIRNAME) if root else "")

    def _on_check_env(self) -> None:
        out = self._target()
        self._append("正在只读检查 Python、PDF 库、字体和目录…")
        self._start_worker(lambda: ("environment", check_environment(out or None)))

    def _on_probe(self) -> None:
        out = self._target()
        if not out:
            messagebox.showinfo("需要已有目录", "请先在「输出目录」中选择一个已有目录。")
            return
        if messagebox.askokcancel(
            "试写输出目录",
            f"将在以下目录创建一个临时文件，写入后立即清理。\n\n{out}\n\n是否继续？",
        ):
            self._start_worker(lambda: ("probe", probe_output_directory(out)))

    def _on_verify(self) -> None:
        out = self._target()
        if not out:
            out = filedialog.askdirectory(title="选择含代码提取清单的输出目录")
            if not out:
                return
        self._append(f"正在复核现有材料，不会重新生成。目录为 {out}")
        self._start_worker(lambda: ("verify", verify_materials(out)))

    def _on_fields(self) -> None:
        state = self._collect_state()
        data = check_fields(dict(
            state.to_fields(), software_name=state.software_name, version=state.version,
        ))
        if data["ok"]:
            self._append("申请表字段检查通过。尚未生成文件。")
            return
        self._append(f"请检查以下 {data['issue_count']} 处申请表信息。")
        for issue in data["issues"]:
            self._append(f"  {issue['field']}　{issue['message']}")

    def _on_export_manual(self) -> None:
        name, version = self.name_var.get().strip(), self.version_var.get().strip()
        if not name or not version:
            self.notebook.select(0)
            messagebox.showwarning("缺少页眉信息", "请在「软件与著作权人」中填写软件全称和版本号。")
            return
        chapters = self.manual.outline()
        for i, chapter in enumerate(chapters):
            if not chapter["body"].strip():
                self.manual.select(i)
                messagebox.showwarning("缺少正文", f"请补充「{chapter['title']}」的正文。")
                return
        path = filedialog.asksaveasfilename(
            title="导出手册草稿，请使用新文件名", defaultextension=".docx",
            initialfile="操作手册草稿.docx", filetypes=[("Word", "*.docx")], confirmoverwrite=False,
        )
        if path:
            self._start_worker(lambda: ("manual", export_manual(name, version, chapters, path)))

    def _on_close(self) -> None:
        if self.worker is not None and (self.worker.is_alive() or not self.queue.empty()):
            messagebox.showinfo("正在处理", "请等当前操作结束后再关闭窗口。")
            return
        if self.manual.dirty and not messagebox.askyesno(
            "手册未保存", "操作手册尚未保存到配置，确定关闭窗口吗？"
        ):
            return
        self.root.destroy()

    def _save_profile(self) -> None:
        path = filedialog.asksaveasfilename(defaultextension=".hag.json", title="配置含个人资料，请保存在项目外")
        if path:
            try:
                data = dict(asdict(self._collect_state()), drop_cjk=self.drop_cjk_var.get(),
                            manual_bodies=self.manual.values())
                from .output import write_text
                write_text(Path(path), json.dumps(data, ensure_ascii=False, indent=2))
                self.manual.mark_saved()
                self._append("配置已保存，其中含申请人与手册内容，请妥善保管。")
            except OSError as exc:
                messagebox.showerror("无法写入", str(exc))

    def _load_profile(self) -> None:
        path = filedialog.askopenfilename(filetypes=[("HAG", "*.json")])
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf8"))
            bodies = data.pop("manual_bodies", [""] * len(MANUAL_REQUIRED_CHAPTERS))
            if (not isinstance(bodies, list) or len(bodies) != len(MANUAL_REQUIRED_CHAPTERS)
                    or not all(isinstance(body, str) for body in bodies)):
                raise ValueError("手册章节应为六段正文")
            drop = data.pop("drop_cjk", False)
            if type(drop) is not bool or any(type(data[k]) is not type(v) for k,v in asdict(FormState()).items()):
                raise ValueError("字段类型不匹配")
            state = FormState(**data)
        except (OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
            messagebox.showerror("无法读取配置", str(exc))
            return
        if self.manual.dirty and not messagebox.askyesno(
            "手册尚未保存", "读取配置将替换当前手册内容，确定继续吗？"
        ):
            return
        self.manual.load(bodies)
        keys = dict(project_root="project", software_name="name", output_dir="output",
                    development_completed="completed", dev_os="os", dev_ide="ide",
                    source_line_count="lines", first_publication_date="pub_date",
                    first_publication_place="pub_place")
        for key, value in asdict(state).items():
            if key != "main_functions":
                getattr(self, keys.get(key, key) + "_var").set(value)
        self.functions_text.delete("1.0", "end")
        self.functions_text.insert("1.0", state.main_functions)
        self.functions_text.edit_reset()
        self.drop_cjk_var.set(drop)
        self._toggle_publication()

    def _on_scan(self) -> None:
        root = self.project_var.get().strip()
        if not root:
            messagebox.showwarning("缺少项目目录", "请先选择要扫描的项目目录。")
            return
        try:
            local_directory(Path(root))
        except (OSError, ValueError) as exc:
            messagebox.showerror("项目目录不可用", str(exc))
            return

        self._append("正在扫描项目…")
        drop = self.drop_cjk_var.get()
        output = self.output_var.get().strip()

        def preview():
            data = inspect_project(root)
            if data["ok"]:
                estimate = estimate_material(root, output_dir=output or None, drop_cjk=drop)
                if estimate["ok"]:
                    data["preview"] = [
                        f"{name}  {count} 行" for name, count in estimate["selected_files"].items()
                    ] + [
                        estimate["mask_summary"],
                        f"预计 {estimate['rendered_pages']} 页，入选 {estimate['selected_lines']} 行",
                    ]
                else:
                    data["preview"] = [estimate["error"], estimate["next"]]
            return "scan", data

        self._start_worker(preview)

    def _confirm_existing(self, state: FormState) -> bool:
        """Check only the exact filenames this run can replace."""
        try:
            out = local_directory(Path(self._target()), allow_missing=True)
            official = local_directory(out / "正式资料", allow_missing=True)
            names = {"代码提取清单.json", "校验报告.md", "选材变化.json"}
            records = {"申请表信息.txt", f"{state.software_name}-代码.pdf"}
            existing = []
            for folder, targets in ((out, names), (official, records)):
                if not folder.exists():
                    continue
                wanted = {name.casefold() for name in targets}
                existing.extend(
                    str(item.relative_to(out)) for item in folder.iterdir()
                    if item.name.casefold() in wanted
                )
        except (OSError, ValueError) as exc:
            messagebox.showerror("无法核对输出目录", str(exc))
            return False
        if not existing:
            return True
        return messagebox.askyesno(
            "确认替换已有材料",
            f"输出目录为 {out}。以下文件可能被替换，程序不会备份。\n\n"
            + "\n".join(sorted(existing)) + "\n\n继续生成吗？如需保留旧文件，请取消并另选输出目录。",
            default=messagebox.NO,
        )

    def _on_generate(self) -> None:
        state = self._collect_state()
        missing = state.missing_required()
        if missing:
            messagebox.showwarning(
                "信息不完整", "请先填写：" + "、".join(missing)
            )
            return

        try:
            local_directory(Path(state.project_root))
        except (OSError, ValueError) as exc:
            messagebox.showerror("项目目录不可用", str(exc))
            return

        if not self._confirm_existing(state):
            return
        drop_cjk = self.drop_cjk_var.get()
        if drop_cjk:
            self._append(
                "正在生成材料，已选择跳过纯中文说明行。"
            )
        else:
            self._append(
                "正在排版并生成材料，原始源码保持不变。"
            )

        def job() -> tuple[str, Any]:
            result = generate_materials(
                project_root=state.project_root,
                software_name=state.software_name,
                version=state.version,
                output_dir=state.output_dir or None,
                fields=state.to_fields(),
                drop_cjk=drop_cjk,
            )
            return "generate", result

        self._start_worker(job)

    def _open_output(self) -> None:
        target = self._target()
        if not target:
            messagebox.showinfo("未选择目录", "请选择项目或输出目录。")
            return
        try:
            self._reveal(local_directory(Path(target)))
        except (OSError, ValueError) as exc:
            messagebox.showinfo("输出目录不可用", str(exc))

    def _reveal(self, path: Path) -> None:
        import os
        import subprocess
        import sys

        try:
            if sys.platform == "win32":
                os.startfile(str(path))  # noqa: S606 - opening a folder is intended
            elif sys.platform == "darwin":
                subprocess.run(["open", str(path)], check=False)
            else:
                subprocess.run(["xdg-open", str(path)], check=False)
        except Exception as exc:  # pragma: no cover - platform specific
            messagebox.showerror("无法打开目录", str(exc))

    # --- worker plumbing ----------------------------------------------------

    def _start_worker(self, job) -> None:  # noqa: ANN001 - callable returning (tag, payload)
        if self.worker is not None and self.worker.is_alive():
            messagebox.showinfo("正在处理", "上一个任务还没结束，请稍候。")
            return

        self._set_busy(True)
        self.progress.pack(side="right", padx=12)
        self.progress.start(12)

        def run() -> None:
            try:
                tag, payload = job()
                self.queue.put((tag, payload))
            except Exception as exc:  # pragma: no cover - defensive
                self.queue.put(("error", f"{type(exc).__name__}: {exc}"))

        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()

    def _drain_queue(self) -> None:
        try:
            while True:
                tag, payload = self.queue.get_nowait()
                self._handle(tag, payload)
        except queue.Empty:
            pass
        self.root.after(120, self._drain_queue)

    def _handle(self, tag: str, payload: Any) -> None:
        self.progress.stop()
        self.progress.pack_forget()
        self._set_busy(False)

        if tag == "scan":
            for item in payload.get("skipped", []):
                self._append(f"跳过 {item['path']}  {item['reason']}")
            if payload.get("skipped_truncated"):
                self._append("仅显示前 100 条跳过记录。")
            self._append(summarize_inspection(payload))
            for line in payload.get("preview", []):
                self._append(line)
            return

        if tag in ("environment", "probe", "verify"):
            if tag == "verify":
                for check in payload.get("checks", []):
                    mark = {"ok": "通过", "warn": "注意", "fail": "失败"}[check["status"]]
                    self._append(f"[{mark}] {check['name']}　{check['detail']}")
                    if check["fix"]:
                        self._append(f"  {check['fix']}")
            self._append(payload.get("summary") or payload.get("error", ""))
            self._append(payload["next"])
            if not payload["ok"]:
                messagebox.showerror(
                    "检查未通过", (payload.get("summary") or payload.get("error", ""))
                    + "\n" + payload["next"],
                )
            return

        if tag == "manual":
            if payload["ok"]:
                self._append(f"已导出手册草稿 {payload['output_path']}\n{payload['next']}")
                messagebox.showinfo("手册草稿已导出", payload["next"])
            else:
                self._append(payload["error"])
                messagebox.showerror("导出失败", payload["error"] + "\n" + payload["next"])
            return

        if tag == "generate":
            outcome = interpret_result(payload)
            self._append(outcome.summary)
            if not outcome.ok and payload.get("next"):
                self._append(payload["next"])
            for item in outcome.blocking:
                self._append(f"  阻断：{item}")
            for item in outcome.warnings:
                self._append(f"  提示：{item}")
            if outcome.ok:
                messagebox.showinfo("生成完成", outcome.summary)
            else:
                messagebox.showerror(
                    "未通过校验",
                    "材料未通过校验：\n\n" + "\n".join(outcome.blocking[:6]),
                )
            return

        self._append(f"出错：{payload}")
        messagebox.showerror("操作失败", str(payload))

    def _set_busy(self, busy: bool) -> None:
        state = "disabled" if busy else "normal"
        for control in [*self.controls, self.manual.export_button]:
            control.configure(state=state)

    def _append(self, text: str) -> None:
        self.output_text.configure(state="normal")
        self.output_text.insert("end", text.rstrip() + "\n")
        self.output_text.see("end")
        self.output_text.configure(state="disabled")


def main() -> int:
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista")
    except tk.TclError:
        pass
    app = App(root)
    # Set the title again after the first frame: launching via `python -m`
    # leaves the interpreter path in the title bar otherwise.
    root.after(200, lambda: root.title(WINDOW_TITLE))
    _ = app
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
