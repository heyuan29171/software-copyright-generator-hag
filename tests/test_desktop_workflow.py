"""Drive the desktop controls with sample data, no real projects or dialogs."""

import gc
import json
import tkinter as tk
from dataclasses import asdict
from unittest.mock import patch

import pytest

from hag.gui import App, FormState, WINDOW_MIN_SIZE
from hag.layout import MANUAL_REQUIRED_CHAPTERS


@pytest.fixture(scope="module")
def interpreter():
    # Desktop runs one Tcl interpreter. Keep it on the main thread for every window.
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Tk display unavailable: {exc}")
    root.withdraw()
    try:
        yield root
    finally:
        root.destroy()
        gc.collect()


@pytest.fixture
def app(interpreter):
    gc.collect()  # Reclaim any old Tk variables before starting a worker thread.
    root = tk.Toplevel(interpreter)
    root.withdraw()
    try:
        gui = App(root)
        with patch("hag.gui.messagebox") as messages:
            yield gui, messages
    finally:
        for callback in root.tk.call("after", "info"):
            root.after_cancel(callback)
        root.destroy()


def run_job(gui):
    assert gui.worker is not None
    gui.worker.join(timeout=30)
    assert not gui.worker.is_alive()
    tag, data = gui.queue.get_nowait()
    assert tag != "error", data
    gui._handle(tag, data)
    assert all(str(button["state"]) == "normal" for button in gui.controls)
    return data


def test_current_and_legacy_profiles(app, tmp_path):
    gui, messages = app
    file = tmp_path / "draft.hag.json"
    gui.manual.body.insert("1.0", "测试正文。\n\n保留换行。")
    gui.manual.select(3)
    gui.manual.body.insert("1.0", "第四章")
    with patch("hag.gui.filedialog.asksaveasfilename", return_value=str(file)):
        gui._save_profile()
    assert not gui.manual.dirty
    gui.manual.body.insert("end", "尚未保存")
    with patch("hag.gui.filedialog.askopenfilename", return_value=str(file)):
        messages.askyesno.return_value = False
        gui._load_profile()
        assert gui.manual.values()[3] == "第四章尚未保存"
        messages.askyesno.return_value = True
        gui._load_profile()
        assert gui.manual.values() == ["测试正文。\n\n保留换行。", "", "", "第四章", "", ""]
        old = asdict(FormState(software_name="旧配置"))
        file.write_text(json.dumps(old), encoding="utf8")
        gui._load_profile()
        assert gui.name_var.get() == "旧配置" and gui.manual.values() == [""] * 6
        old["manual_bodies"] = ["incomplete"]
        file.write_text(json.dumps(old), encoding="utf8")
        gui.name_var.set("保留")
        gui._load_profile()
        assert gui.name_var.get() == "保留"
        messages.showerror.assert_called_once()


def test_manual_editor_empty_chapter_and_export(app, tmp_path):
    pytest.importorskip("docx")
    gui, messages = app
    gui.notebook.select(gui.manual)
    gui.name_var.set("样本软件")
    gui._on_export_manual()
    messages.showwarning.assert_called_once()
    assert gui.worker is None
    for index, name in enumerate(MANUAL_REQUIRED_CHAPTERS):
        gui.manual.select(index)
        gui.manual.body.insert("1.0", name + "的正文")
    target = tmp_path / "draft.docx"
    with patch("hag.gui.filedialog.asksaveasfilename", return_value=str(target)):
        gui.manual.export_button.invoke()
        assert run_job(gui)["ok"]
        messages.showinfo.assert_called_once()
    assert target.exists()
    assert gui.manual.dirty
    assert gui.manual.values() == [s + "的正文" for s in MANUAL_REQUIRED_CHAPTERS]


def test_gui_readonly_and_probe_are_different_actions(app, tmp_path):
    gui, messages = app
    gui.project_var.set(str(tmp_path))
    expected = tmp_path / "软件著作权申请资料"
    assert gui._target() == str(expected)
    gui._on_check_env()
    assert run_job(gui)["write_tested"] is False
    assert not expected.exists()
    gui.output_var.set(str(tmp_path))
    old = gui.worker
    messages.askokcancel.return_value = False
    gui._on_probe()
    assert gui.worker is old
    messages.askokcancel.return_value = True
    gui._on_probe()
    assert run_job(gui)["ok"]
    assert not list(tmp_path.iterdir())


def test_desktop_preview_generate_verify_and_find_damage(app, tmp_path):
    gui, messages = app
    (tmp_path / "source.py").write_text("".join(f"x={i}\n" for i in range(150)), encoding="utf8")
    gui.project_var.set(str(tmp_path))
    gui.name_var.set("样本软件")
    gui.owner_var.set("样本公司")
    gui.completed_var.set("2025-04-02")
    gui._on_fields()
    assert "字段检查通过" in gui.output_text.get("1.0", "end")
    gui._on_scan()
    result = run_job(gui)
    assert result["ok"] and "预计 3 页" in result["preview"][-1]
    gui._on_generate()
    result = run_job(gui)
    assert result["ok"], result
    gui._on_verify()
    assert run_job(gui)["ok"]
    messages.showerror.assert_not_called()
    (tmp_path / "软件著作权申请资料" / "正式资料" / "申请表信息.txt").write_bytes(b"changed")
    gui._on_verify()
    assert not run_job(gui)["ok"]
    messages.showerror.assert_called_once()
    assert "SHA-256" in gui.output_text.get("1.0", "end")


def test_minimum_size_has_visible_controls(app):
    gui, _ = app
    root = gui.root
    root.geometry("%dx%d+6000+100" % WINDOW_MIN_SIZE)
    root.deiconify()
    for index, widget in enumerate([gui.pub_place_entry, gui.functions_text, gui.manual.export_button]):
        gui.notebook.select(index)
        root.update()
        if root.tk.call("tk", "scaling") > 1.4:
            pytest.skip("This geometry check targets 96 DPI")
        assert widget.winfo_ismapped() and widget.winfo_height() > 8
        assert widget.winfo_y() + widget.winfo_height() <= widget.master.winfo_height()
        assert widget.winfo_x() + widget.winfo_width() <= widget.master.winfo_width()
        for action in gui.controls:
            assert action.winfo_ismapped() and action.winfo_width() >= 50


def test_review_picker_does_not_change_the_next_output(app, tmp_path):
    gui, _ = app
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    with patch("hag.gui.filedialog.askdirectory", return_value=str(a)):
        gui._on_verify()
        assert not run_job(gui)["ok"]
    assert gui.output_var.get() == ""
    with patch("hag.gui.filedialog.askdirectory", return_value=str(b)):
        gui._choose_project()
    assert gui._target() == str(b / "软件著作权申请资料")
    assert not list(a.iterdir())


def test_declining_overwrite_preserves_report_and_form(app, tmp_path):
    gui, messages = app
    gui.project_var.set(str(tmp_path))
    gui.output_var.set(str(tmp_path))
    gui.name_var.set("系统B")
    gui.owner_var.set("样本公司")
    gui.completed_var.set("2025-09-01")
    form = tmp_path / "正式资料" / "申请表信息.txt"
    form.parent.mkdir()
    report = tmp_path / "校验报告.md"
    for file in (form, report):
        file.write_bytes(b"KEEP")
    messages.askyesno.return_value = False
    gui._on_generate()
    assert gui.worker is None
    prompt = messages.askyesno.call_args.args[1]
    assert form.name in prompt and report.name in prompt
    assert form.read_bytes() == report.read_bytes() == b"KEEP"


def test_loaded_profile_cannot_undo_to_previous_text(app, tmp_path):
    gui, _ = app
    gui.functions_text.insert("end", "PRIVATE")
    gui.functions_text.edit_separator()
    file = tmp_path / "other.hag.json"
    file.write_text(json.dumps(asdict(FormState(main_functions="new"))), encoding="utf8")
    with patch("hag.gui.filedialog.askopenfilename", return_value=str(file)):
        gui._load_profile()
    with pytest.raises(tk.TclError):
        gui.functions_text.edit_undo()
    assert gui._collect_state().main_functions == "new"
