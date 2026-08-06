"""Test delle regole di calcolo e di calendario di WorkBreak Guard.

L'applicazione è un singolo file GTK: istanziare `WorkBreakApp` aprirebbe
finestre e scriverebbe nella configurazione reale dell'utente. I test creano
quindi un'istanza non inizializzata (`object.__new__`) e le assegnano soltanto
lo stato necessario al metodo sotto esame.

Esecuzione:
    python3 -m unittest discover -s tests -v
"""

import datetime as dt
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import workbreak_guard as wg  # noqa: E402


def make_app(**overrides):
    """Istanza minimale di WorkBreakApp, senza GTK né file su disco."""
    app = object.__new__(wg.WorkBreakApp)
    app.settings = wg.Settings()
    app.activity_log = {"schema_version": 6, "days": {}, "pending_call_reports": []}
    app.slack_call_allocations = {}
    app.slack_call_tracking_active = False
    app.slack_call_temp_activity = ""
    app.slack_call_project = ""
    app.current_activity = "Sviluppo"
    app.current_project = ""
    app.current_session = None
    app.current_session_date = None
    app.day_suspended = False
    app.waiting_session_start = False
    app.in_midday_recovery = False
    app.compensating_daily_balance = False
    app.waiting_daily_close_choice = False
    app.daily_target_window = None
    app.daily_target_prompt_day = None
    app._save_activity_log = lambda: None
    app._save_runtime_state = lambda: None
    app.update_indicator_menu = lambda: None
    app._update_ui = lambda: None
    app._play_timer_end_sound = lambda: None
    for key, value in overrides.items():
        setattr(app, key, value)
    return app


def set_day(app, day, **stats):
    entry = {
        "work_seconds": 0,
        "break_seconds": 0,
        "overtime_seconds": 0,
        "credited_break_seconds": 0,
        "activity_totals": [],
    }
    entry.update(stats)
    app.activity_log["days"][day.isoformat()] = entry
    return entry


class CustomDayOffMatchTests(unittest.TestCase):
    def test_intervallo_semplice(self):
        entry = {"start": "2026-08-10", "end": "2026-08-14", "kind": "vacation"}
        self.assertTrue(wg.custom_day_off_matches(dt.date(2026, 8, 12), entry))
        self.assertFalse(wg.custom_day_off_matches(dt.date(2026, 8, 15), entry))

    def test_intervallo_ricorrente_ignora_anno(self):
        entry = {
            "start": "2020-12-24",
            "end": "2020-12-26",
            "kind": "holiday",
            "recurring": True,
        }
        self.assertTrue(wg.custom_day_off_matches(dt.date(2026, 12, 25), entry))
        self.assertFalse(wg.custom_day_off_matches(dt.date(2026, 12, 27), entry))


class SpecialWorkdayFlagTests(unittest.TestCase):
    """Regressione: la natura EXTRA va congelata nel log, non ricalcolata."""

    def test_giorno_feriale_lavorato_non_e_speciale(self):
        app = make_app()
        day = dt.date(2026, 8, 6)  # giovedì
        stats = set_day(app, day, work_seconds=3600)
        self.assertFalse(app._sync_special_workday_flag(day, stats))
        self.assertFalse(stats.get("special_workday", False))

    def test_weekend_lavorato_viene_marcato_extra(self):
        app = make_app()
        day = dt.date(2026, 8, 8)  # sabato
        stats = set_day(app, day, work_seconds=1800)
        self.assertTrue(app._sync_special_workday_flag(day, stats))
        self.assertTrue(stats["special_workday"])
        self.assertTrue(stats["special_workday_label"])

    def test_marcatura_non_cambia_se_gia_presente(self):
        app = make_app()
        day = dt.date(2026, 8, 8)
        stats = set_day(
            app,
            day,
            work_seconds=1800,
            special_workday=True,
            special_workday_label="Ferie",
        )
        self.assertFalse(app._sync_special_workday_flag(day, stats))
        self.assertEqual(stats["special_workday_label"], "Ferie")

    def test_ferie_aggiunte_a_caldo_marcano_la_giornata(self):
        app = make_app()
        day = dt.date(2026, 8, 6)
        stats = set_day(app, day, work_seconds=3600)
        app.settings.custom_days_off = [
            {"start": day.isoformat(), "end": day.isoformat(), "kind": "vacation"}
        ]
        self.assertTrue(app._sync_special_workday_flag(day, stats))
        self.assertTrue(stats["special_workday"])

    def test_giorno_senza_lavoro_non_viene_marcato(self):
        app = make_app()
        day = dt.date(2026, 8, 8)
        stats = set_day(app, day, work_seconds=0)
        self.assertFalse(app._sync_special_workday_flag(day, stats))
        self.assertFalse(stats.get("special_workday", False))


class CalendarHotApplyTests(unittest.TestCase):
    """Regressione del bug: le ferie salvate non arrivavano al Settings vivo."""

    def test_apply_calendar_settings_aggiorna_le_impostazioni_correnti(self):
        app = make_app()
        day = dt.date(2026, 8, 6)
        set_day(app, day, work_seconds=3600)
        persisted = wg.Settings()
        persisted.custom_days_off = [
            {"start": day.isoformat(), "end": day.isoformat(), "kind": "vacation"}
        ]
        app.settings_window = None
        app.apply_calendar_settings(persisted)
        self.assertEqual(len(app.settings.custom_days_off), 1)
        self.assertTrue(
            app.activity_log["days"][day.isoformat()].get("special_workday", False)
        )

    def test_apply_calendar_settings_non_azzera_il_tempo_gia_registrato(self):
        app = make_app()
        day = dt.date(2026, 8, 6)
        set_day(app, day, work_seconds=7200)
        persisted = wg.Settings()
        persisted.custom_days_off = [
            {"start": day.isoformat(), "end": day.isoformat(), "kind": "vacation"}
        ]
        app.settings_window = None
        app.apply_calendar_settings(persisted)
        self.assertEqual(
            app.activity_log["days"][day.isoformat()]["work_seconds"], 7200
        )


class CallOvertimeTests(unittest.TestCase):
    def test_nessun_extra_sotto_obiettivo(self):
        app = make_app()
        day = dt.date(2026, 8, 6)
        set_day(app, day, work_seconds=4 * 3600)
        self.assertEqual(app._call_overtime_seconds(day), 0)

    def test_extra_oltre_obiettivo(self):
        app = make_app()
        day = dt.date(2026, 8, 6)
        set_day(app, day, work_seconds=9 * 3600)
        self.assertEqual(app._call_overtime_seconds(day), 3600)

    def test_giornata_non_ordinaria_non_produce_extra(self):
        app = make_app()
        day = dt.date(2026, 8, 8)  # sabato
        set_day(app, day, work_seconds=9 * 3600)
        self.assertEqual(app._call_overtime_seconds(day), 0)


class TruncateDayTests(unittest.TestCase):
    def test_troncamento_riporta_la_giornata_all_obiettivo(self):
        app = make_app()
        day = dt.date(2026, 8, 6)
        stats = set_day(
            app,
            day,
            work_seconds=11 * 3600,
            overtime_seconds=3 * 3600,
            activity_totals=[
                {
                    "activity": "Sviluppo",
                    "project": "",
                    "work_seconds": 11 * 3600,
                    "last_used": "2026-08-06T18:00:00",
                }
            ],
        )
        app.slack_call_allocations = {day.isoformat(): 5 * 3600}
        removed = app._truncate_day_to_target(day)
        self.assertEqual(removed, 3 * 3600)
        self.assertEqual(stats["work_seconds"], 8 * 3600)
        self.assertEqual(stats["overtime_seconds"], 0)
        self.assertEqual(stats["activity_totals"][0]["work_seconds"], 8 * 3600)
        self.assertEqual(app.slack_call_allocations[day.isoformat()], 2 * 3600)

    def test_nessun_troncamento_sotto_obiettivo(self):
        app = make_app()
        day = dt.date(2026, 8, 6)
        set_day(app, day, work_seconds=6 * 3600)
        self.assertEqual(app._truncate_day_to_target(day), 0)

    def test_nessun_troncamento_su_giornata_extra(self):
        app = make_app()
        day = dt.date(2026, 8, 8)  # sabato
        set_day(app, day, work_seconds=11 * 3600)
        self.assertEqual(app._truncate_day_to_target(day), 0)


class DailyTargetPromptTests(unittest.TestCase):
    def test_prompt_solo_al_raggiungimento_dell_obiettivo(self):
        app = make_app()
        day = dt.date(2026, 8, 6)
        app.current_session_date = day
        shown = []
        app._show_daily_target_reached_prompt = lambda **kw: shown.append(1)

        set_day(app, day, work_seconds=7 * 3600)
        app._check_daily_target_reached(dt.datetime(2026, 8, 6, 16, 0))
        self.assertEqual(shown, [])

        app.activity_log["days"][day.isoformat()]["work_seconds"] = 8 * 3600
        app._check_daily_target_reached(dt.datetime(2026, 8, 6, 17, 0))
        self.assertEqual(len(shown), 1)

    def test_prompt_non_si_ripete_nella_stessa_giornata(self):
        app = make_app()
        day = dt.date(2026, 8, 6)
        app.current_session_date = day
        shown = []
        app._show_daily_target_reached_prompt = lambda **kw: shown.append(1)
        set_day(app, day, work_seconds=9 * 3600)
        for _ in range(5):
            app._check_daily_target_reached(dt.datetime(2026, 8, 6, 17, 0))
        self.assertEqual(len(shown), 1)

    def test_nessun_prompt_su_giornata_non_ordinaria(self):
        app = make_app()
        day = dt.date(2026, 8, 8)  # sabato
        app.current_session_date = day
        shown = []
        app._show_daily_target_reached_prompt = lambda **kw: shown.append(1)
        set_day(app, day, work_seconds=9 * 3600)
        app._check_daily_target_reached(dt.datetime(2026, 8, 8, 17, 0))
        self.assertEqual(shown, [])


class MiddayBreakAvailabilityTests(unittest.TestCase):
    """Voce di menu per iniziare la pausa di intermezzo nella fascia 13:00-14:00."""

    def _app_in_morning(self):
        app = make_app()
        app.current_session = "morning"
        app.current_session_date = dt.date(2026, 8, 6)
        return app

    def test_disponibile_dopo_la_fine_del_mattino(self):
        app = self._app_in_morning()
        app._session_boundary = lambda *a, **k: dt.datetime.now() - dt.timedelta(minutes=5)
        self.assertTrue(app.midday_break_available())

    def test_non_disponibile_prima_della_fine_del_mattino(self):
        app = self._app_in_morning()
        app._session_boundary = lambda *a, **k: dt.datetime.now() + dt.timedelta(hours=2)
        self.assertFalse(app.midday_break_available())

    def test_non_disponibile_nel_pomeriggio(self):
        app = self._app_in_morning()
        app.current_session = "afternoon"
        app._session_boundary = lambda *a, **k: dt.datetime.now() - dt.timedelta(minutes=5)
        self.assertFalse(app.midday_break_available())

    def test_non_disponibile_durante_una_call(self):
        app = self._app_in_morning()
        app.slack_call_tracking_active = True
        app._session_boundary = lambda *a, **k: dt.datetime.now() - dt.timedelta(minutes=5)
        self.assertFalse(app.midday_break_available())

    def test_non_disponibile_durante_la_pausa_di_intermezzo(self):
        app = self._app_in_morning()
        app.in_midday_recovery = True
        app._session_boundary = lambda *a, **k: dt.datetime.now() - dt.timedelta(minutes=5)
        self.assertFalse(app.midday_break_available())


class PauseCreditTests(unittest.TestCase):
    """Formula del plafond: 10 min ogni 2 ore iniziate + 20 min di abbuono."""

    def test_plafond_a_otto_ore_e_sessanta_minuti(self):
        app = make_app()
        day = dt.date(2026, 8, 6)
        set_day(app, day, work_seconds=8 * 3600)
        self.assertEqual(app.regular_pause_credit_limit_seconds(day), 60 * 60)

    def test_plafond_cresce_per_blocchi_iniziati(self):
        app = make_app()
        day = dt.date(2026, 8, 6)
        set_day(app, day, work_seconds=2 * 3600 + 1)
        self.assertEqual(app.regular_pause_credit_limit_seconds(day), 40 * 60)


if __name__ == "__main__":
    unittest.main()
