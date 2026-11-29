"""Real GTK widget smoke test (Xvfb in CI; native Wayland still needs validation)."""
import unittest

import workbreak_guard as wg
from test_workbreak_guard import make_app


class ControlWindowSmokeTests(unittest.TestCase):
    def test_real_gtk_controls_reflect_timer_state(self):
        if not wg.Gtk.init_check()[0]:
            self.skipTest("No GTK display available")
        app = make_app(current_session="morning", manual_break=False,
                       in_break=False, waiting_return=False, in_overtime=False,
                       waiting_session_end=False)
        window = wg.ControlWindow(app)
        try:
            window.update("Working", True)
            self.assertTrue(window.manual_pause_btn.get_sensitive())
            self.assertTrue(window.finish_day_btn.get_sensitive())
            app.in_break = True
            window.update("Break", True)
            self.assertEqual(window.manual_pause_btn.get_label(), "Riprendi il lavoro")
            self.assertTrue(window.start_now_btn.get_sensitive())
            window.update("Frozen", False)
            self.assertFalse(window.manual_pause_btn.get_sensitive())
            self.assertFalse(window.finish_day_btn.get_sensitive())
        finally:
            window.destroy()
