"""Window navigation regressions; no GUI, model calls, or user settings writes."""
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "plugins/pixelpet/app"))
import runtime

_temp = tempfile.TemporaryDirectory()
with patch.object(runtime, "DATA_DIR", _temp.name):
    import pet
import winfocus


class NavigationTests(unittest.TestCase):
    def test_codex_hook_to_card_click(self):
        app = pet.App.__new__(pet.App)
        app.sessions, app.open_cards = {}, set()
        app.render, app.toggle_detail = Mock(), Mock()
        with patch.object(winfocus, "console_info", return_value=("", None)), \
                patch.object(winfocus, "ancestor_window", return_value=321) as ancestor, \
                patch.object(winfocus, "codex_thread_name", return_value="Fix editor"), \
                patch.object(winfocus, "focus", return_value=True) as focus:
            app.handle({"source": "codex", "event": "UserPromptSubmit", "session_id": "test",
                        "codex_pid": 123, "cwd": r"C:\work\project"})
            session = app.sessions["codex:test"]
            self.assertEqual((session.pid, session.hwnd, session.title), (123, 321, "Fix editor"))
            # Keep the last known window when the CLI process exits after finishing.
            ancestor.return_value = None
            app.on_card_click(session.key)
            focus.assert_called_once_with(321, "Fix editor", pid=123)
            app.toggle_detail.assert_not_called()

    def test_hidden_pseudoconsole_owner_is_not_a_target(self):
        kernel = Mock()
        kernel.AttachConsole.return_value = True
        kernel.GetConsoleWindow.return_value = 100
        user = Mock()
        user.GetWindow.return_value = 200
        user.IsWindowVisible.return_value = False
        with patch.object(winfocus, "_k32", kernel), patch.object(winfocus, "_u32", user):
            self.assertIsNone(winfocus._console_info(123)[1])
            kernel.FreeConsole.assert_called()

    def test_vscode_window_matches_project_in_nested_cwd(self):
        with patch.object(winfocus.proctree, "ancestors", return_value=[(123, "codex.exe"), (9, "code.exe")]), \
                patch.object(winfocus, "visible_windows", return_value=[(9, 100), (9, 200)]), \
                patch.object(winfocus, "window_text", side_effect=lambda h: {
                    100: "README.md - other - Visual Studio Code",
                    200: "Welcome - project - Visual Studio Code"}[h]):
            self.assertEqual(winfocus.ancestor_window(123, r"C:\work\project\src"), 200)

    def test_ambiguous_vscode_windows_are_not_selected(self):
        with patch.object(winfocus.proctree, "ancestors", return_value=[(123, "claude.exe"), (9, "code.exe")]), \
                patch.object(winfocus, "visible_windows", return_value=[(9, 100), (9, 200)]), \
                patch.object(winfocus, "window_text", return_value="project - Visual Studio Code"):
            self.assertIsNone(winfocus.ancestor_window(123, r"C:\work\project"))

    def test_vscode_focus_does_not_select_editor_tabs(self):
        self.check_focus("Chrome_WidgetWin_1", False)

    def test_windows_terminal_still_selects_session_tab(self):
        self.check_focus("CASCADIA_HOSTING_WINDOW_CLASS", True)

    def check_focus(self, class_name, selects_tab):
        user = Mock()
        user.IsWindow.return_value = True
        user.IsIconic.return_value = False
        user.GetForegroundWindow.return_value = 321
        user.GetClassNameW.side_effect = lambda hwnd, buf, size: setattr(buf, "value", class_name)
        with patch.object(winfocus, "_u32", user), patch.object(winfocus.threading, "Thread") as thread:
            self.assertTrue(winfocus.focus(321, "session", pid=123))
            self.assertEqual(thread.called, selects_tab)


if __name__ == "__main__":
    unittest.main()
