#!/usr/bin/env python3
# Copyright (c) 2026 Giuseppe Mazzullo <info@animalsina.work>
# Licensed under the PolyForm Noncommercial License 1.0.0. See LICENSE.
"""
WorkBreak Guard - promemoria pausa per Ubuntu/Wayland.

Funzioni principali:
- Gestisce mattina e pomeriggio come sessioni separate.
- All'inizio di ogni sessione azzera il timer e chiede conferma prima di partire.
- Esclude sabato/domenica e, se attivo, festivi italiani.
- Alla fine del tempo di lavoro permette un ultimatum predefinito, di 5 o 10 minuti.
- Mostra i countdown soltanto accanto all'icona nella barra di sistema.
- Registra progetto, attività corrente, lavoro effettivo e pause effettive.
- Permette di cambiare attività, riprendere quelle di oggi/ieri e consultare 24 mesi di storico.
- Supporta Ctrl+Alt+Q come scorciatoia globale per cambiare attività.
- Permette di aggiungere, modificare ed eliminare manualmente attività e durate giornaliere, incluso il tempo precedente non classificato.
- Genera un riepilogo Markdown del giorno selezionato, pronto da copiare.
- Mostra un riepilogo dettagliato al termine della giornata, con straordinari giornalieri e mensili.
- Continua a conteggiare il lavoro fino alla conferma effettiva di inizio pausa.
- Calcola obiettivo giornaliero, pausa accreditata, massimale settimanale ed EXTRA.
- Mantiene un saldo ore tra giornate, con recupero post chiusura o rinvio al giorno successivo.
- Tronca le pause pomeridiane all'orario effettivo di chiusura.
- Chiude mensilmente il saldo positivo nel primo giorno della settimana configurato dopo il giorno base.
- Permette di lavorare su festività/ferie/giorni esclusi classificando quelle ore come EXTRA.
- Può azzerare il ciclo e ripartire subito dal tempo completo configurato.
- Permette di iniziare manualmente prima della fascia, sospendere e riprendere la giornata, oppure terminarla in anticipo.
- Supporta pause manuali a durata definita o senza scadenza, registrate ma non accreditate nell’obiettivo giornaliero.
- Ripristina fase, tempo residuo, progetto e attività dopo la chiusura nella stessa fascia.
- Gestisce il lavoro oltre la fine fascia con conferma, promemoria periodici e recupero della pausa mattutina.
- Calcola festività nazionali, patroni di Este/Firenze e ferie o ricorrenze personalizzate.
- Impostazioni GTK salvate in ~/.config/workbreak-guard/settings.json.
- Statistiche salvate in ~/.config/workbreak-guard/activity-log.json.
- Backup e ripristino JSON locale con un solo file remoto opzionale su Google Drive.
- Rileva le chiamate Slack su Wayland tramite PipeWire/PulseAudio, correla il chiamante dalle notifiche desktop e le registra come attività separate.
- AppIndicator/Ayatana tray se disponibile, con etichetta tempo compatta se supportata.
- Finestra controllo fallback se la tray non è disponibile.
"""

from __future__ import annotations

import datetime as dt
import atexit
import copy
import fcntl
import hashlib
import html
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import traceback
import tempfile
import threading
import wave
import time
from dataclasses import dataclass, asdict, field
from functools import lru_cache
from pathlib import Path
from typing import Callable, Optional

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib, Gdk, Pango, Gio  # type: ignore

# AppIndicator è opzionale. Su Ubuntu/GNOME spesso serve l'estensione AppIndicator.
Indicator = None
IndicatorCategory = None
IndicatorStatus = None
try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as Indicator  # type: ignore

    IndicatorCategory = Indicator.IndicatorCategory
    IndicatorStatus = Indicator.IndicatorStatus
except Exception:
    try:
        gi.require_version("AppIndicator3", "0.1")
        from gi.repository import AppIndicator3 as Indicator  # type: ignore

        IndicatorCategory = Indicator.IndicatorCategory
        IndicatorStatus = Indicator.IndicatorStatus
    except Exception:
        Indicator = None

APP_ID = "workbreak-guard"
APP_NAME = "WorkBreak Guard"
CONFIG_DIR = Path.home() / ".config" / APP_ID
CONFIG_FILE = CONFIG_DIR / "settings.json"
ACTIVITY_LOG_FILE = CONFIG_DIR / "activity-log.json"
RUNTIME_STATE_FILE = CONFIG_DIR / "runtime-state.json"
RESTORE_SAFETY_DIR = CONFIG_DIR / "restore-safety"
RESTORE_JOURNAL_FILE = CONFIG_DIR / "restore-pending.json"
DEFAULT_LOCAL_BACKUP_DIR = CONFIG_DIR / "backups"
GOOGLE_DRIVE_BACKUP_FILENAME = "workbreak-guard-backup.json"
PID_FILE = CONFIG_DIR / "app.pid"
INSTANCE_LOCK_FILE = CONFIG_DIR / "instance.lock"
UI_FREEZE_LOG_FILE = CONFIG_DIR / "ui-freeze.log"
AUTOSTART_DIR = Path.home() / ".config" / "autostart"
AUTOSTART_FILE = AUTOSTART_DIR / f"{APP_ID}.desktop"
SESSION_END_INACTIVITY_SECONDS = 20 * 60
REGULAR_PAUSE_WORK_BLOCK_SECONDS = 2 * 60 * 60
POST_CALL_PAUSE_PROMPT_DELAY_SECONDS = 30
# Chiamata ancora aperta molto oltre l'obiettivo: prima di dare per abbandonata
# la postazione si chiede conferma e si concede un margine di risposta.
CALL_PRESENCE_CHECK_AFTER_TARGET_SECONDS = 30 * 60
CALL_PRESENCE_RESPONSE_SECONDS = 15 * 60

TIMER_END_SOUND_OPTIONS = {
    "none": "Nessun suono",
    "soft": "Beep morbido",
    "double": "Doppio beep",
    "chime": "Campanello",
}


@dataclass
class Settings:
    enabled: bool = True
    work_minutes: int = 60
    break_minutes: int = 5
    regular_pause_credit_minutes: int = 10
    daily_pause_extra_credit_minutes: int = 20
    daily_target_hours: int = 8
    warning_seconds: int = 60
    overtime_reminder_minutes: int = 10
    extra_closure_day: int = 1
    extra_closure_weekday: int = 0  # lun=0
    active_days: list[int] = field(default_factory=lambda: [0, 1, 2, 3, 4])  # lun=0
    morning_start: str = "09:00"
    morning_end: str = "13:00"
    afternoon_start: str = "14:00"
    afternoon_end: str = "18:00"
    skip_italian_holidays: bool = True
    local_holidays: list[str] = field(default_factory=lambda: ["este", "firenze"])
    custom_holidays: list[str] = field(default_factory=list)  # compatibilità: YYYY-MM-DD
    custom_days_off: list[dict] = field(default_factory=list)
    audio_enabled: bool = True
    timer_end_sound: str = "soft"
    beep_volume: float = 0.10  # ampiezza wav, volutamente bassa
    beep_count: int = 5
    beep_interval_seconds: int = 20
    show_clock_last_minutes: int = 5
    clock_enabled: bool = True
    indicator_label_enabled: bool = True
    markdown_include_task_times: bool = True
    clock_opacity_low: float = 0.22
    clock_opacity_high: float = 0.72
    launch_minimized: bool = True
    local_backup_enabled: bool = True
    local_backup_folder: str = field(
        default_factory=lambda: str(DEFAULT_LOCAL_BACKUP_DIR)
    )
    local_backup_last_success_at: str = ""
    local_backup_last_error: str = ""
    local_backup_last_auto_key: str = ""
    google_drive_backup_frequency: str = "off"
    google_drive_backup_folder_uri: str = ""
    google_drive_backup_folder_name: str = ""
    google_drive_backup_single_file_configured: bool = False
    google_drive_backup_last_success_at: str = ""
    google_drive_backup_last_error: str = ""
    google_drive_backup_last_auto_key: str = ""
    slack_call_tracking_enabled: bool = False
    slack_call_detection_interval_seconds: int = 2
    slack_call_end_retention_seconds: int = 60
    slack_call_default_project: str = "Expomeeting"
    slack_call_default_activity: str = "Call Slack"
    manual_call_default_activity: str = "Call"
    slack_call_ask_description: bool = True
    slack_call_detect_caller_name: bool = True
    slack_call_caller_notification_retention_seconds: int = 180

    @classmethod
    def load(cls) -> "Settings":
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        if not CONFIG_FILE.exists():
            s = cls()
            s.save()
            return s
        try:
            raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            base = cls()
            for key, value in raw.items():
                if key in cls.__dataclass_fields__:
                    setattr(base, key, value)
            base.sanitize()
            return base
        except Exception:
            backup = CONFIG_FILE.with_name(
                f"{CONFIG_FILE.name}.broken.{time.time_ns()}.json"
            )
            try:
                CONFIG_FILE.rename(backup)
            except Exception:
                pass
            s = cls()
            s.save()
            return s

    def sanitize(self) -> None:
        self.work_minutes = clamp_int(self.work_minutes, 5, 240)
        self.break_minutes = clamp_int(self.break_minutes, 1, 60)
        self.regular_pause_credit_minutes = clamp_int(
            self.regular_pause_credit_minutes, 0, 60
        )
        self.daily_pause_extra_credit_minutes = clamp_int(
            self.daily_pause_extra_credit_minutes, 0, 240
        )
        self.daily_target_hours = clamp_int(self.daily_target_hours, 1, 24)
        self.warning_seconds = clamp_int(self.warning_seconds, 5, 600)
        self.overtime_reminder_minutes = clamp_int(self.overtime_reminder_minutes, 1, 120)
        self.extra_closure_day = clamp_int(self.extra_closure_day, 1, 28)
        self.extra_closure_weekday = clamp_int(self.extra_closure_weekday, 0, 6)
        self.show_clock_last_minutes = clamp_int(self.show_clock_last_minutes, 0, 60)
        self.timer_end_sound = str(self.timer_end_sound or "soft")
        if self.timer_end_sound not in TIMER_END_SOUND_OPTIONS:
            self.timer_end_sound = "soft"
        self.beep_count = clamp_int(self.beep_count, 0, 20)
        self.beep_interval_seconds = clamp_int(self.beep_interval_seconds, 5, 300)
        self.beep_volume = max(0.0, min(float(self.beep_volume), 0.30))
        self.markdown_include_task_times = bool(self.markdown_include_task_times)
        self.local_backup_enabled = bool(self.local_backup_enabled)
        self.local_backup_folder = os.path.expandvars(
            os.path.expanduser(str(self.local_backup_folder or DEFAULT_LOCAL_BACKUP_DIR))
        ).strip()
        if not self.local_backup_folder:
            self.local_backup_folder = str(DEFAULT_LOCAL_BACKUP_DIR)
        self.local_backup_last_success_at = str(
            self.local_backup_last_success_at or ""
        ).strip()
        self.local_backup_last_error = str(
            self.local_backup_last_error or ""
        ).strip()
        self.local_backup_last_auto_key = str(
            self.local_backup_last_auto_key or ""
        ).strip()
        self.google_drive_backup_frequency = str(
            self.google_drive_backup_frequency or "off"
        ).strip().lower()
        if self.google_drive_backup_frequency not in {"off", "daily", "monthly"}:
            self.google_drive_backup_frequency = "off"
        self.google_drive_backup_folder_uri = str(
            self.google_drive_backup_folder_uri or ""
        ).strip()
        self.google_drive_backup_folder_name = str(
            self.google_drive_backup_folder_name or ""
        ).strip()
        self.google_drive_backup_single_file_configured = bool(
            self.google_drive_backup_single_file_configured
        )
        if (
            self.google_drive_backup_folder_uri
            and not self.google_drive_backup_single_file_configured
        ):
            # Le versioni precedenti memorizzavano una cartella arbitraria.
            # Il nuovo flusso richiede la selezione dell'account e gestisce un
            # solo file remoto, quindi la vecchia destinazione va riconfigurata.
            self.google_drive_backup_folder_uri = ""
            self.google_drive_backup_folder_name = ""
            self.google_drive_backup_last_error = (
                "Riconfigura Google Drive per usare il file remoto unico."
            )
        self.google_drive_backup_last_success_at = str(
            self.google_drive_backup_last_success_at or ""
        ).strip()
        self.google_drive_backup_last_error = str(
            self.google_drive_backup_last_error or ""
        ).strip()
        self.google_drive_backup_last_auto_key = str(
            self.google_drive_backup_last_auto_key or ""
        ).strip()
        self.slack_call_tracking_enabled = bool(self.slack_call_tracking_enabled)
        self.slack_call_detection_interval_seconds = clamp_int(
            self.slack_call_detection_interval_seconds, 1, 30
        )
        self.slack_call_end_retention_seconds = clamp_int(
            self.slack_call_end_retention_seconds, 0, 60
        )
        self.slack_call_default_project = str(
            self.slack_call_default_project or "Expomeeting"
        ).strip() or "Expomeeting"
        self.slack_call_default_activity = str(
            self.slack_call_default_activity or "Call Slack"
        ).strip() or "Call Slack"
        if self.slack_call_default_activity.casefold() == "chiamata slack":
            self.slack_call_default_activity = "Call Slack"
        self.manual_call_default_activity = str(
            self.manual_call_default_activity or "Call"
        ).strip() or "Call"
        if self.manual_call_default_activity.casefold() == "chiamata":
            self.manual_call_default_activity = "Call"
        self.slack_call_ask_description = bool(self.slack_call_ask_description)
        self.slack_call_detect_caller_name = bool(
            self.slack_call_detect_caller_name
        )
        self.slack_call_caller_notification_retention_seconds = clamp_int(
            self.slack_call_caller_notification_retention_seconds, 15, 600
        )
        days = set()
        for value in self.active_days if isinstance(self.active_days, list) else []:
            try:
                day = int(value)
            except (ValueError, TypeError, OverflowError):
                continue
            if 0 <= day <= 6:
                days.add(day)
        self.active_days = sorted(days) or [0, 1, 2, 3, 4]
        self.morning_start = normalize_time(self.morning_start, "09:00")
        self.morning_end = normalize_time(self.morning_end, "13:00")
        self.afternoon_start = normalize_time(self.afternoon_start, "14:00")
        self.afternoon_end = normalize_time(self.afternoon_end, "18:00")
        local_holidays = self.local_holidays if isinstance(self.local_holidays, list) else []
        self.local_holidays = [
            key for key in local_holidays if str(key) in LOCAL_HOLIDAY_DEFINITIONS
        ]
        self.local_holidays = sorted(set(str(key) for key in self.local_holidays))

        cleaned = []
        legacy_holidays = self.custom_holidays if isinstance(self.custom_holidays, list) else []
        for item in legacy_holidays:
            try:
                dt.date.fromisoformat(str(item).strip())
                cleaned.append(str(item).strip())
            except Exception:
                pass
        self.custom_holidays = sorted(set(cleaned))

        normalized_days_off: list[dict] = []
        seen_days_off: set[tuple[str, str, str, bool, str]] = set()
        custom_days_off = self.custom_days_off if isinstance(self.custom_days_off, list) else []
        for item in custom_days_off:
            normalized = normalize_day_off_entry(item)
            if normalized is None:
                continue
            key = (
                normalized["start"],
                normalized["end"],
                normalized["label"].casefold(),
                bool(normalized["recurring"]),
                normalized["kind"],
            )
            if key in seen_days_off:
                continue
            seen_days_off.add(key)
            normalized_days_off.append(normalized)

        # Migra senza perdita il vecchio elenco di date singole.
        existing_exact_dates = {
            entry["start"]
            for entry in normalized_days_off
            if not entry["recurring"] and entry["start"] == entry["end"]
        }
        for date_text in self.custom_holidays:
            if date_text in existing_exact_dates:
                continue
            normalized_days_off.append(
                {
                    "start": date_text,
                    "end": date_text,
                    "label": "Festività personalizzata",
                    "recurring": False,
                    "kind": "holiday",
                }
            )
        self.custom_days_off = sorted(
            normalized_days_off,
            key=lambda item: (item["start"], item["end"], item["label"].casefold()),
        )
        # Il vecchio campo viene svuotato dopo la migrazione, così una data eliminata
        # dalla nuova interfaccia non viene ricreata al salvataggio successivo.
        self.custom_holidays = []

    def save(self) -> None:
        self.sanitize()
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        write_private_json(CONFIG_FILE, asdict(self), compact=False)


def clone_json_tree(value):
    """Clone mutable JSON containers, reusing immutable scalar values."""
    kind = type(value)
    if kind is dict:
        return {key: clone_json_tree(item) for key, item in value.items()}
    if kind is list:
        return [clone_json_tree(item) for item in value]
    if kind in (str, int, float, bool, type(None)):
        return value
    return copy.deepcopy(value)


def write_private_json(path: Path, payload: object, *, compact: bool = True) -> None:
    """Publish complete JSON with private permissions, preserving the old file on failure."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False,
                      separators=(",", ":") if compact else None,
                      indent=None if compact else 2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def sync_directory(path: Path) -> None:
    """Persist directory entries for the local restore transaction."""
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def archived_day_path(digest: str) -> Path:
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Identificativo archivio non valido")
    return CONFIG_DIR / "history-archive" / (digest + ".json")


def store_archived_day(stats: dict) -> str:
    encoded = json.dumps(stats, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    path = archived_day_path(digest)
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("Percorso archivio non valido")
    try:
        if path.exists() and load_archived_day(digest) == stats:
            return digest
    except (OSError, ValueError):
        pass
    write_private_json(path, stats)
    sync_directory(path.parent)
    sync_directory(CONFIG_DIR)
    return digest


def load_archived_day(digest: str) -> dict:
    path = archived_day_path(digest)
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("Percorso archivio non valido")
    stats = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(stats, dict):
        raise ValueError("Giornata archiviata non valida")
    encoded = json.dumps(stats, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    if hashlib.sha256(encoded).hexdigest() != digest:
        raise ValueError("Integrità archivio non valida")
    return stats


def dump_portable_backup(payload: dict, handle) -> None:
    """Stream archived days individually; do not hydrate the entire archive."""
    data = payload["data"]
    log = data["activity-log.json"]
    index = log.get("archived_day_index", {})
    if not index:
        # Never expose internal references, even when empty.
        portable_log = {key: value for key, value in log.items() if key != "archived_day_index"}
        portable = {**payload, "data": {**data, "activity-log.json": portable_log}}
        json.dump(portable, handle, ensure_ascii=False, separators=(",", ":"))
        return
    def dump(value):
        json.dump(value, handle, ensure_ascii=False, separators=(",", ":"))
    header = {key: value for key, value in payload.items() if key != "data"}
    handle.write("{")
    for key, value in header.items():
        dump(key)
        handle.write(":")
        dump(value)
        handle.write(",")
    handle.write('"data":{')
    for key, value in data.items():
        if key == "activity-log.json":
            continue
        dump(key)
        handle.write(":")
        dump(value)
        handle.write(",")
    handle.write('"activity-log.json":{')
    for key, value in log.items():
        if key in ("archived_day_index", "archived_days"):
            continue
        dump(key)
        handle.write(":")
        dump(value)
        handle.write(",")
    handle.write('"archived_days":{')
    for i, (key, digest) in enumerate(index.items()):
        if i:
            handle.write(",")
        dump(key)
        handle.write(":")
        dump(load_archived_day(digest))
    handle.write("}}}}")


class StagedBackup(dict):
    """Internal result of the streaming reader; never accepted from JSON directly."""


def validate_backup_day(key, stats) -> None:
    dt.date.fromisoformat(key)
    if not isinstance(stats, dict):
        raise ValueError("Giornata del backup non valida")
    for field in ("work_seconds", "break_seconds", "credited_break_seconds", "overtime_seconds"):
        if int(stats.get(field, 0)) < 0:
            raise ValueError("Durata negativa nel backup")
    totals = stats.get("activity_totals", [])
    if not isinstance(totals, list):
        raise ValueError("Attività del backup non valide")
    for item in totals:
        if not isinstance(item, dict) or int(item.get("work_seconds", 0)) < 0:
            raise ValueError("Durata attività non valida")


class BackupJSONReader:
    """Incremental JSON object reader, keeping only one archived day in RAM."""
    def __init__(self, handle, chunk_size=65536):
        self.handle = handle
        self.chunk_size = chunk_size
        self.buffer = ""
        self.pos = 0
        self.eof = False
        self.decoder = json.JSONDecoder(object_pairs_hook=self.unique_object)

    @staticmethod
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Chiave JSON duplicata")
            result[key] = value
        return result

    def refill(self):
        self.buffer = self.buffer[self.pos:]
        self.pos = 0
        chunk = self.handle.read(self.chunk_size)
        self.eof = not chunk
        self.buffer += chunk
        if len(self.buffer) > 128 * 1024 * 1024:
            raise ValueError("Singolo elemento JSON troppo grande")

    def peek(self):
        while True:
            while self.pos < len(self.buffer) and self.buffer[self.pos] in " \t\r\n":
                self.pos += 1
            if self.pos < len(self.buffer):
                return self.buffer[self.pos]
            if self.eof:
                return ""
            self.refill()

    def take(self, token):
        if self.peek() != token:
            raise ValueError(f"JSON non valido: atteso {token}")
        self.pos += 1

    def value(self):
        self.peek()
        while True:
            try:
                value, end = self.decoder.raw_decode(self.buffer, self.pos)
                if end < len(self.buffer) and self.buffer[end] in " \t\r\n,}]:":
                    self.pos = end
                    return value
                if end == len(self.buffer) and self.eof:
                    self.pos = end
                    return value
            except json.JSONDecodeError:
                pass
            if self.eof:
                raise ValueError("Valore JSON non valido")
            self.refill()

    def object(self, path=()):
        self.take("{")
        result = {}
        seen = set()
        if self.peek() == "}":
            self.take("}")
            return result
        while True:
            if self.peek() != '"':
                raise ValueError("Chiave JSON non valida")
            key = self.value()
            if key in seen:
                raise ValueError("Chiave JSON duplicata")
            seen.add(key)
            self.take(":")
            child = path + (key,)
            if child in (("data",), ("data", "activity-log.json"),
                         ("data", "activity-log.json", "days")) and self.peek() == "{":
                result[key] = self.object(child)
            elif child == ("data", "activity-log.json", "archived_days"):
                index = self.object(child)
                if "archived_day_index" in result:
                    raise ValueError("Riferimenti archivio duplicati")
                result["archived_day_index"] = index
            elif path in (("data", "activity-log.json", "archived_days"),
                          ("data", "activity-log.json", "days")):
                stats = self.value()
                validate_backup_day(key, stats)
                result[key] = store_archived_day(stats) if path[-1] == "archived_days" else stats
            else:
                if child == ("data", "activity-log.json", "archived_day_index"):
                    # Earlier backups could include an empty index. No external
                    # reference may ever enter the staged restore.
                    if self.value() != {} or "archived_day_index" in result:
                        raise ValueError("Riferimenti archivio locali non ammessi nel backup")
                else:
                    result[key] = self.value()
            token = self.peek()
            if token == "}":
                self.take("}")
                return result
            self.take(",")


def archive_space_status(*, cleanup: bool = False, min_age_days: int = 30) -> dict:
    """Offline-only maintenance. Never remove referenced objects or pending restores."""
    if RESTORE_JOURNAL_FILE.exists():
        raise RuntimeError("Ripristino pendente: riavvia prima della manutenzione")
    log = json.loads(ACTIVITY_LOG_FILE.read_text(encoding="utf-8"))
    if not isinstance(log, dict) or not isinstance(log.get("days"), dict):
        raise ValueError("Storico operativo non valido")
    index = log.get("archived_day_index", {})
    if not isinstance(index, dict):
        raise ValueError("Indice archivio non valido")
    folder = CONFIG_DIR / "history-archive"
    if folder.is_symlink():
        raise ValueError("Directory archivio non valida")
    referenced = set()
    for key, digest in index.items():
        dt.date.fromisoformat(key)
        load_archived_day(digest)
        referenced.add(digest)
    # A quarantined log could contain the only reference to recoverable history.
    # Refuse destructive maintenance until those files have been reconciled.
    quarantined = list(ACTIVITY_LOG_FILE.parent.glob(f"{ACTIVITY_LOG_FILE.name}.broken.*.json"))
    if cleanup and quarantined:
        raise RuntimeError("Storici in quarantena presenti: riconciliarli prima della pulizia")
    cutoff = time.time() - max(30, min_age_days) * 86400
    report = {"referenced": len(referenced), "referenced_bytes": 0,
              "quarantined_logs": len(quarantined),
              "unreferenced": 0, "unreferenced_bytes": 0,
              "eligible": 0, "eligible_bytes": 0, "removed": 0}
    candidates = []
    for path in folder.glob("*.json"):
        if path.is_symlink() or not path.is_file() or not re.fullmatch(r"[0-9a-f]{64}", path.stem):
            continue
        info = path.stat()
        if path.stem in referenced:
            report["referenced_bytes"] += info.st_size
            continue
        report["unreferenced"] += 1
        report["unreferenced_bytes"] += info.st_size
        if info.st_mtime <= cutoff:
            # Only remove verified archive objects, never arbitrary JSON files.
            load_archived_day(path.stem)
            report["eligible"] += 1
            report["eligible_bytes"] += info.st_size
            candidates.append(path)
    # Validate the complete candidate set before making any destructive change.
    if cleanup:
        for path in candidates:
            path.unlink()
            report["removed"] += 1
        if report["removed"]:
            sync_directory(folder)
    return report


def read_portable_backup(path: Path) -> StagedBackup:
    """Stage immutable archive objects without changing the live log or journal."""
    with path.open("r", encoding="utf-8") as handle:
        reader = BackupJSONReader(handle)
        payload = StagedBackup(reader.object())
        if reader.peek():
            raise ValueError("Dati dopo il documento JSON")
    return WorkBreakApp._validate_backup_payload(payload)


def materialize_activity_archive(log: dict) -> dict:
    """Convert portable archive contents to immutable local files before publishing."""
    result = dict(log)
    archived = result.pop("archived_days", {})
    if not isinstance(archived, dict):
        raise ValueError("Archivio storico non valido")
    index = dict(result.get("archived_day_index", {}))
    if set(result.get("days", {})) & (set(index) | set(archived)):
        raise ValueError("Giornate duplicate nello storico e nell'archivio")
    for key, digest in index.items():
        dt.date.fromisoformat(key)
        load_archived_day(digest)
    for key, stats in archived.items():
        dt.date.fromisoformat(key)
        if not isinstance(stats, dict):
            raise ValueError("Giornata archiviata non valida")
        index[key] = store_archived_day(stats)
    if index:
        result["archived_day_index"] = index
    return result


def apply_restore_journal(data: dict, *, clear: bool = True) -> None:
    """Replay a prepared restore; leave the journal on any failure."""
    if (not isinstance(data, dict)
            or set(data) != {"settings.json", "activity-log.json", "runtime-state.json"}
            or not isinstance(data["settings.json"], dict)
            or not isinstance(data["activity-log.json"], dict)
            or not isinstance(data["activity-log.json"].get("days"), dict)
            or (data["runtime-state.json"] is not None
                and not isinstance(data["runtime-state.json"], dict))):
        raise ValueError("Journal di ripristino non valido")
    activity = materialize_activity_archive(data["activity-log.json"])
    write_private_json(CONFIG_FILE, data["settings.json"], compact=False)
    write_private_json(ACTIVITY_LOG_FILE, activity)
    if data["runtime-state.json"] is None:
        RUNTIME_STATE_FILE.unlink(missing_ok=True)
    else:
        write_private_json(RUNTIME_STATE_FILE, data["runtime-state.json"])
    sync_directory(RESTORE_JOURNAL_FILE.parent)
    if clear:
        RESTORE_JOURNAL_FILE.unlink()
        sync_directory(RESTORE_JOURNAL_FILE.parent)


def recover_pending_restore() -> bool:
    if not RESTORE_JOURNAL_FILE.exists():
        return False
    data = json.loads(RESTORE_JOURNAL_FILE.read_text(encoding="utf-8"))
    apply_restore_journal(data)
    return True


def elapsed_tick_budget(previous_mono: float, previous_wall: float,
                        current_mono: float, current_wall: float,
                        remainder: float = 0.0) -> tuple[int, float]:
    """Count short scheduling delays, never replay suspension or clock jumps.

    Long gaps are intentionally discarded: there is no evidence of work during
    sleep, a frozen UI or a large clock correction.
    """
    elapsed = current_mono - previous_mono
    wall_elapsed = current_wall - previous_wall
    if (not 0 <= elapsed <= 5.0
            or abs(wall_elapsed - elapsed) > 2.0
            or wall_elapsed < 0):
        return 0, 0.0
    total = max(0.0, remainder) + elapsed
    whole = int(total)
    return whole, total - whole


def clamp_int(value: int, low: int, high: int) -> int:
    try:
        ivalue = int(value)
    except Exception:
        ivalue = low
    return max(low, min(ivalue, high))


def normalize_time(value: str, fallback: str) -> str:
    try:
        h, m = str(value).strip().split(":", 1)
        hh = max(0, min(int(h), 23))
        mm = max(0, min(int(m), 59))
        return f"{hh:02d}:{mm:02d}"
    except Exception:
        return fallback


def parse_hhmm(value: str) -> dt.time:
    h, m = normalize_time(value, "00:00").split(":")
    return dt.time(int(h), int(m))


@lru_cache(maxsize=32)
def easter_date(year: int) -> dt.date:
    """Algoritmo Meeus/Jones/Butcher per Pasqua gregoriana."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    mm = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * mm + 114) // 31
    day = ((h + l - 7 * mm + 114) % 31) + 1
    return dt.date(year, month, day)


LOCAL_HOLIDAY_DEFINITIONS = {
    "este": {
        "label": "Santa Tecla, patrona di Este",
        "month": 9,
        "day": 23,
    },
    "firenze": {
        "label": "San Giovanni Battista, patrono di Firenze",
        "month": 6,
        "day": 24,
    },
}


def italian_holiday_names(year: int) -> dict[dt.date, str]:
    holidays = {
        dt.date(year, 1, 1): "Capodanno",
        dt.date(year, 1, 6): "Epifania",
        dt.date(year, 4, 25): "Festa della Liberazione",
        dt.date(year, 5, 1): "Festa del Lavoro",
        dt.date(year, 6, 2): "Festa della Repubblica",
        dt.date(year, 8, 15): "Ferragosto",
        dt.date(year, 11, 1): "Ognissanti",
        dt.date(year, 12, 8): "Immacolata Concezione",
        dt.date(year, 12, 25): "Natale",
        dt.date(year, 12, 26): "Santo Stefano",
        easter_date(year) + dt.timedelta(days=1): "Lunedì dell’Angelo",
    }
    # Legge 8 ottobre 2025, n. 151, in vigore dal 1° gennaio 2026.
    if year >= 2026:
        holidays[dt.date(year, 10, 4)] = "San Francesco d’Assisi"
    return holidays


def italian_holidays(year: int) -> set[dt.date]:
    return set(italian_holiday_names(year))


def local_holiday_names(year: int, enabled: list[str]) -> dict[dt.date, str]:
    holidays: dict[dt.date, str] = {}
    for key in enabled:
        definition = LOCAL_HOLIDAY_DEFINITIONS.get(str(key))
        if not definition:
            continue
        holidays[dt.date(year, int(definition["month"]), int(definition["day"]))] = str(
            definition["label"]
        )
    return holidays


def normalize_day_off_entry(item: object) -> Optional[dict]:
    if not isinstance(item, dict):
        return None
    try:
        start = dt.date.fromisoformat(str(item.get("start", "")).strip())
        end = dt.date.fromisoformat(str(item.get("end", item.get("start", ""))).strip())
    except Exception:
        return None
    if end < start:
        start, end = end, start
    if (end - start).days > 366:
        end = start + dt.timedelta(days=366)
    kind = str(item.get("kind", "vacation")).strip().lower()
    if kind not in {"vacation", "holiday", "workday"}:
        kind = "vacation"
    label = str(item.get("label", "")).strip()
    if not label:
        default_labels = {
            "vacation": "Ferie",
            "holiday": "Festività personalizzata",
            "workday": "Giornata lavorativa straordinaria",
        }
        label = default_labels[kind]
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "label": label,
        "recurring": bool(item.get("recurring", False)),
        "kind": kind,
    }


def _safe_date(year: int, month: int, day: int) -> dt.date:
    while day > 28:
        try:
            return dt.date(year, month, day)
        except ValueError:
            day -= 1
    return dt.date(year, month, day)


def custom_day_off_matches(day: dt.date, entry: dict) -> bool:
    normalized = normalize_day_off_entry(entry)
    if normalized is None:
        return False
    start = dt.date.fromisoformat(normalized["start"])
    end = dt.date.fromisoformat(normalized["end"])
    if not normalized["recurring"]:
        return start <= day <= end

    start_this_year = _safe_date(day.year, start.month, start.day)
    end_this_year = _safe_date(day.year, end.month, end.day)
    if (end.month, end.day) >= (start.month, start.day):
        return start_this_year <= day <= end_this_year

    # Intervallo ricorrente che attraversa Capodanno.
    end_next_year = _safe_date(day.year + 1, end.month, end.day)
    start_previous_year = _safe_date(day.year - 1, start.month, start.day)
    end_current_year = _safe_date(day.year, end.month, end.day)
    return start_this_year <= day <= end_next_year or start_previous_year <= day <= end_current_year


def custom_day_off_label(day: dt.date, entries: list[dict]) -> Optional[str]:
    for entry in entries:
        normalized = normalize_day_off_entry(entry)
        if normalized is None or normalized["kind"] == "workday":
            continue
        if custom_day_off_matches(day, normalized):
            label = str(normalized.get("label", "")).strip()
            return label or "Giornata esclusa"
    return None


def custom_workday_label(day: dt.date, entries: list[dict]) -> Optional[str]:
    """Restituisce l'eventuale autorizzazione a lavorare in una giornata esclusa."""
    for entry in entries:
        normalized = normalize_day_off_entry(entry)
        if normalized is None or normalized["kind"] != "workday":
            continue
        if custom_day_off_matches(day, normalized):
            label = str(normalized.get("label", "")).strip()
            return label or "Giornata lavorativa straordinaria"
    return None


def format_mmss(seconds: int) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def format_hhmmss(seconds: int) -> str:
    seconds = max(0, int(seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def format_negative_countdown(seconds: int) -> str:
    """Formatta un tempo trascorso come countdown negativo, es. -05:30."""
    return f"-{format_mmss(seconds)}"


def format_signed_hours_minutes(seconds: int, always_sign: bool = True) -> str:
    seconds = int(seconds)
    sign = "+" if seconds >= 0 else "−"
    total_minutes = int(math.ceil(abs(seconds) / 60.0)) if seconds else 0
    hours, minutes = divmod(total_minutes, 60)
    prefix = sign if always_sign or seconds < 0 else ""
    return f"{prefix}{hours:02d}:{minutes:02d}"


def format_compact_time(seconds: int) -> str:
    seconds = max(0, int(seconds))
    if seconds >= 3600:
        hours = seconds // 3600
        minutes = (seconds % 3600) // 60
        return f"{hours}h{minutes:02d}"
    if seconds >= 60:
        return f"{seconds // 60}m"
    return f"{seconds}s"


ITALIAN_MONTH_NAMES = (
    "gennaio",
    "febbraio",
    "marzo",
    "aprile",
    "maggio",
    "giugno",
    "luglio",
    "agosto",
    "settembre",
    "ottobre",
    "novembre",
    "dicembre",
)

ITALIAN_MONTH_ABBREVIATIONS = (
    "gen",
    "feb",
    "mar",
    "apr",
    "mag",
    "giu",
    "lug",
    "ago",
    "set",
    "ott",
    "nov",
    "dic",
)


def format_italian_markdown_date(day: dt.date) -> str:
    return f"{day.day:02d} {ITALIAN_MONTH_ABBREVIATIONS[day.month - 1]} {day.year}"


def installed_command() -> str:
    local_bin = Path.home() / ".local" / "bin" / APP_ID
    if local_bin.exists():
        return str(local_bin)
    return str(Path(__file__).resolve())


def autostart_desktop_text() -> str:
    cmd = installed_command()
    return f"""[Desktop Entry]
Type=Application
Name={APP_NAME}
Comment=Promemoria pause configurabile per Ubuntu/Wayland
Exec={cmd} --autostart
Icon=alarm-symbolic
Terminal=false
Categories=Utility;GTK;
StartupNotify=false
X-GNOME-Autostart-enabled=true
Hidden=false
"""


def set_autostart_enabled(enabled: bool) -> None:
    AUTOSTART_DIR.mkdir(parents=True, exist_ok=True)
    if enabled:
        AUTOSTART_FILE.write_text(autostart_desktop_text(), encoding="utf-8")
    else:
        if AUTOSTART_FILE.exists():
            AUTOSTART_FILE.unlink()


def is_autostart_enabled() -> bool:
    return AUTOSTART_FILE.exists()


def rgba(css: str) -> None:
    provider = Gtk.CssProvider()
    provider.load_from_data(css.encode("utf-8"))
    screen = Gdk.Screen.get_default()
    if screen:
        Gtk.StyleContext.add_provider_for_screen(screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


rgba(
    """
    .wb-card {
        background: rgba(18, 18, 22, 0.94);
        color: #ffffff;
        border-radius: 22px;
        padding: 24px;
        box-shadow: 0 18px 70px rgba(0,0,0,0.50);
    }
    .wb-title { font-size: 28px; font-weight: 800; }
    .wb-body { font-size: 18px; }
    .wb-clock {
        background: rgba(18, 18, 22, 0.40);
        color: #ffffff;
        border-radius: 13px;
        padding: 7px 12px;
        font-size: 14px;
        font-weight: 700;
    }
    .wb-countdown { font-size: 64px; font-weight: 900; }
    .wb-summary-card {
        background: alpha(@theme_fg_color, 0.055);
        border: 1px solid alpha(@theme_fg_color, 0.12);
        border-radius: 12px;
        padding: 12px;
    }
    .wb-summary-value { font-size: 22px; font-weight: 800; }
    .wb-summary-caption { font-size: 12px; opacity: 0.72; }
    .wb-chart-title { font-size: 18px; font-weight: 800; }
    .wb-danger { color: #ff8a80; }
    .wb-ok { color: #b9f6ca; }
    """
)


class AlertWindow(Gtk.Window):
    def __init__(self, title: str, message: str, button_text: str = "OK", on_click: Optional[Callable] = None):
        super().__init__(title=title)
        self.on_click = on_click
        self.set_default_size(520, 220)
        self.set_position(Gtk.WindowPosition.CENTER_ALWAYS)
        self.set_keep_above(True)
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_type_hint(Gdk.WindowTypeHint.NOTIFICATION)
        self.set_accept_focus(False)
        self.set_focus_on_map(False)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        outer.set_border_width(24)
        outer.get_style_context().add_class("wb-card")
        self.add(outer)

        title_label = Gtk.Label(label=title)
        title_label.get_style_context().add_class("wb-title")
        title_label.set_line_wrap(True)
        title_label.set_justify(Gtk.Justification.CENTER)
        outer.pack_start(title_label, False, False, 0)

        msg_label = Gtk.Label(label=message)
        msg_label.get_style_context().add_class("wb-body")
        msg_label.set_line_wrap(True)
        msg_label.set_justify(Gtk.Justification.CENTER)
        outer.pack_start(msg_label, True, True, 0)

        button = Gtk.Button(label=button_text)
        button.set_size_request(220, 48)
        button.set_can_focus(False)
        button.set_sensitive(False)
        button.connect("clicked", self._clicked)
        outer.pack_start(button, False, False, 0)
        GLib.timeout_add(800, self._enable_button_safely, button)

        self.show_all()
        place_on_active_monitor_top_right(self, 520, 220)

    @staticmethod
    def _enable_button_safely(button: Gtk.Button) -> bool:
        try:
            button.set_sensitive(True)
        except Exception:
            pass
        return False

    def _clicked(self, *_args) -> None:
        if self.on_click:
            self.on_click()
        self.destroy()

    def _on_key(self, _widget, event) -> bool:
        # Invio/Spazio equivalgono al pulsante principale.
        if event.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space):
            self._clicked()
            return True
        return False



def active_monitor_geometry():
    """Restituisce la geometria del monitor in cui si trova il puntatore."""
    try:
        display = Gdk.Display.get_default()
        if not display:
            return None
        monitor = None
        seat = display.get_default_seat()
        pointer = seat.get_pointer() if seat else None
        if pointer:
            _screen, x, y = pointer.get_position()
            if hasattr(display, "get_monitor_at_point"):
                monitor = display.get_monitor_at_point(x, y)
        monitor = monitor or display.get_primary_monitor() or display.get_monitor(0)
        return monitor.get_geometry() if monitor else None
    except Exception:
        return None


def place_on_active_monitor(window: Gtk.Window, width: int, height: int) -> None:
    """Centra la finestra sul monitor in cui si trova il puntatore."""
    try:
        geo = active_monitor_geometry()
        if not geo:
            return
        window.resize(width, height)
        window.move(geo.x + max(0, (geo.width - width) // 2), geo.y + max(0, (geo.height - height) // 2))
    except Exception:
        # Su Wayland il compositor può ignorare il posizionamento esplicito.
        pass


def place_on_active_monitor_top_right(
    window: Gtk.Window, width: int, height: int, margin: int = 24
) -> None:
    """Posiziona un avviso in alto a destra senza coprire il centro del lavoro."""
    try:
        geo = active_monitor_geometry()
        if not geo:
            return
        window.resize(width, height)
        window.move(
            geo.x + max(0, geo.width - width - margin),
            geo.y + max(0, margin),
        )
    except Exception:
        # Su Wayland il compositor può ignorare il posizionamento esplicito.
        pass


class ChoiceAlertWindow(Gtk.Window):
    def __init__(
        self,
        title: str,
        message: str,
        choices: list[tuple[str, Callable[[], None]]],
    ):
        super().__init__(title=title)
        self.choices = choices
        if len(choices) >= 5:
            self.window_width = 1040
        elif len(choices) >= 4:
            self.window_width = 820
        else:
            self.window_width = 620
        self.set_default_size(self.window_width, 250)
        self.set_position(Gtk.WindowPosition.CENTER_ALWAYS)
        self.set_keep_above(True)
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_type_hint(Gdk.WindowTypeHint.NOTIFICATION)
        self.set_accept_focus(False)
        self.set_focus_on_map(False)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        outer.set_border_width(24)
        outer.get_style_context().add_class("wb-card")
        self.add(outer)

        title_label = Gtk.Label(label=title)
        title_label.get_style_context().add_class("wb-title")
        title_label.set_line_wrap(True)
        title_label.set_justify(Gtk.Justification.CENTER)
        outer.pack_start(title_label, False, False, 0)

        msg_label = Gtk.Label(label=message)
        msg_label.get_style_context().add_class("wb-body")
        msg_label.set_line_wrap(True)
        msg_label.set_justify(Gtk.Justification.CENTER)
        outer.pack_start(msg_label, True, True, 0)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.set_homogeneous(True)
        outer.pack_start(row, False, False, 0)
        for label, callback in choices:
            button = Gtk.Button(label=label)
            button.set_size_request(170, 48)
            button.set_can_focus(False)
            button.set_sensitive(False)
            button.connect("clicked", self._clicked, callback)
            row.pack_start(button, True, True, 0)
            GLib.timeout_add(800, self._enable_button_safely, button)

        self.show_all()
        place_on_active_monitor_top_right(self, self.window_width, 250)

    @staticmethod
    def _enable_button_safely(button: Gtk.Button) -> bool:
        try:
            button.set_sensitive(True)
        except Exception:
            pass
        return False

    def _clicked(self, _button: Gtk.Button, callback: Callable[[], None]) -> None:
        self.destroy()
        callback()

    def _on_key(self, _widget, event) -> bool:
        if event.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space) and self.choices:
            self.destroy()
            self.choices[0][1]()
            return True
        return False


class CallStartWindow(Gtk.Window):
    """Avvio Call non modale con progetto modificabile."""

    def __init__(
        self,
        app: "WorkBreakApp",
        manual_mode: bool,
        caller_name: str,
        default_project: str,
    ):
        title = "Avvia modalità Call" if manual_mode else "Avvia timer Call Slack"
        super().__init__(title=title)
        self.app = app
        self.manual_mode = bool(manual_mode)
        self.caller_name = " ".join(str(caller_name or "").split())
        self.default_project = str(default_project or "").strip()
        self.set_default_size(650, 330)
        self.set_position(Gtk.WindowPosition.CENTER_ALWAYS)
        self.set_keep_above(True)
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_type_hint(Gdk.WindowTypeHint.DIALOG)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        outer.set_border_width(24)
        outer.get_style_context().add_class("wb-card")
        self.add(outer)

        heading = Gtk.Label(
            label=(
                "Avvia modalità Call manuale"
                if self.manual_mode
                else (
                    f"Call Slack con {self.caller_name}"
                    if self.caller_name
                    else "Call Slack rilevata"
                )
            )
        )
        heading.get_style_context().add_class("wb-title")
        heading.set_line_wrap(True)
        heading.set_justify(Gtk.Justification.CENTER)
        outer.pack_start(heading, False, False, 0)

        explanation = Gtk.Label(
            label=(
                "Scegli o modifica il progetto prima di avviare il conteggio. "
                "Al termine della Call verrà ripristinata automaticamente "
                "l’attività precedente."
            )
        )
        explanation.get_style_context().add_class("wb-body")
        explanation.set_line_wrap(True)
        explanation.set_justify(Gtk.Justification.CENTER)
        outer.pack_start(explanation, False, False, 0)

        project_label = Gtk.Label(label="Nome progetto")
        project_label.set_xalign(0)
        outer.pack_start(project_label, False, False, 0)

        self.project_combo = Gtk.ComboBoxText.new_with_entry()
        suggestions = app._project_suggestions()
        for project in suggestions:
            self.project_combo.append_text(project)
        project_entry = self.project_combo.get_child()
        if isinstance(project_entry, Gtk.Entry):
            project_entry.set_text(self.default_project)
            project_entry.set_placeholder_text("Scrivi o cerca un progetto")
            completion_model = Gtk.ListStore(str)
            for project in suggestions:
                completion_model.append([project])
            completion = Gtk.EntryCompletion()
            completion.set_model(completion_model)
            completion.set_text_column(0)
            completion.set_match_func(ActivityPromptWindow._project_match)
            project_entry.set_completion(completion)
            project_entry.connect("activate", lambda *_: self._start())
        outer.pack_start(self.project_combo, False, False, 0)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        buttons.set_homogeneous(True)
        outer.pack_start(buttons, False, False, 0)

        cancel = Gtk.Button(
            label="Annulla" if self.manual_mode else "Ignora questa Call"
        )
        cancel.connect("clicked", lambda *_: self._cancel())
        buttons.pack_start(cancel, True, True, 0)

        start = Gtk.Button(label="Avvia Call")
        start.get_style_context().add_class("suggested-action")
        start.connect("clicked", lambda *_: self._start())
        buttons.pack_start(start, True, True, 0)

        self.connect("delete-event", self._on_delete)
        self.show_all()
        place_on_active_monitor(self, 650, 330)
        self.present()
        if isinstance(project_entry, Gtk.Entry):
            project_entry.grab_focus()
            project_entry.set_position(-1)

    def _project(self) -> str:
        child = self.project_combo.get_child()
        if isinstance(child, Gtk.Entry):
            return child.get_text().strip()
        return self.default_project

    def _start(self) -> None:
        project = self._project() or self.default_project or "Senza progetto"
        self.destroy()
        self.app._start_slack_call_tracking(
            manual_mode=self.manual_mode,
            project=project,
        )

    def _cancel(self) -> None:
        self.destroy()
        self.app._cancel_call_start_prompt(self.manual_mode)

    def _on_delete(self, *_args) -> bool:
        self._cancel()
        return True


class SlackCallDescriptionWindow(Gtk.Window):
    def __init__(self, app: "WorkBreakApp", call_info: dict, deferred: bool = False):
        super().__init__(title="Descrizione Call")
        self.app = app
        self.call_info = call_info
        self.deferred = bool(deferred)
        self.set_default_size(660, 390)
        self.set_position(Gtk.WindowPosition.CENTER_ALWAYS)
        self.set_keep_above(True)
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_type_hint(Gdk.WindowTypeHint.DIALOG)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        outer.set_border_width(24)
        outer.get_style_context().add_class("wb-card")
        self.add(outer)

        title = Gtk.Label(
            label=(
                "L’ultima volta è stata registrata una Call senza interromperla.\n"
                "Di cosa avete parlato?"
                if self.deferred
                else "Di cosa avete parlato?"
            )
        )
        title.get_style_context().add_class("wb-title")
        title.set_line_wrap(True)
        title.set_justify(Gtk.Justification.CENTER)
        outer.pack_start(title, False, False, 0)

        seconds = max(0, int(call_info.get("seconds", 0)))
        project = str(call_info.get("project", "")).strip()
        caller_name = str(call_info.get("caller_name", "")).strip()
        start_day = str(call_info.get("start_day", "")).strip()
        info = Gtk.Label(
            label=(
                f"Call registrata per {format_hhmmss(seconds)}"
                + (f" con {caller_name}" if caller_name else "")
                + (f" nel progetto {project}" if project else "")
                + (f" il {start_day}." if self.deferred and start_day else ".")
                + " La descrizione verrà usata come nome dell’attività."
            )
        )
        info.get_style_context().add_class("wb-body")
        info.set_line_wrap(True)
        info.set_justify(Gtk.Justification.CENTER)
        outer.pack_start(info, False, False, 0)

        self.text = Gtk.TextView()
        self.text.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.text.set_accepts_tab(False)
        self.text.set_size_request(-1, 150)
        text_scrolled = Gtk.ScrolledWindow()
        text_scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        text_scrolled.add(self.text)
        outer.pack_start(text_scrolled, True, True, 0)

        hint = Gtk.Label(
            label="Esempio: verifica sincronizzazione accessi e problemi del frontend evento"
        )
        hint.set_xalign(0)
        hint.set_line_wrap(True)
        outer.pack_start(hint, False, False, 0)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        buttons.set_homogeneous(True)
        outer.pack_start(buttons, False, False, 0)

        keep = Gtk.Button(label="Lascia descrizione generica")
        keep.connect("clicked", lambda *_: self._finish(""))
        buttons.pack_start(keep, True, True, 0)

        save = Gtk.Button(label="Salva descrizione")
        save.get_style_context().add_class("suggested-action")
        save.connect("clicked", lambda *_: self._save())
        buttons.pack_start(save, True, True, 0)

        self.connect("delete-event", self._on_delete)
        self.show_all()
        place_on_active_monitor(self, 660, 390)
        self.present()
        self.text.grab_focus()

    def _description(self) -> str:
        buffer = self.text.get_buffer()
        return buffer.get_text(
            buffer.get_start_iter(), buffer.get_end_iter(), True
        ).strip()

    def _save(self) -> None:
        self._finish(self._description())

    def _finish(self, description: str) -> None:
        self.destroy()
        self.app._complete_slack_call_description(
            self, self.call_info, description
        )

    def _on_delete(self, *_args) -> bool:
        GLib.idle_add(
            self.app._complete_slack_call_description,
            self,
            self.call_info,
            "",
        )
        return False


class ManualPauseWindow(Gtk.Window):
    def __init__(self, app: "WorkBreakApp"):
        super().__init__(title="Pausa manuale")
        self.app = app
        self.set_default_size(620, 330)
        self.set_position(Gtk.WindowPosition.CENTER_ALWAYS)
        self.set_keep_above(True)
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_type_hint(Gdk.WindowTypeHint.DIALOG)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        outer.set_border_width(24)
        outer.get_style_context().add_class("wb-card")
        self.add(outer)

        title = Gtk.Label(label="Quanto deve durare la pausa?")
        title.get_style_context().add_class("wb-title")
        title.set_line_wrap(True)
        title.set_justify(Gtk.Justification.CENTER)
        outer.pack_start(title, False, False, 0)

        message = Gtk.Label(
            label=(
                "La pausa manuale viene registrata come pausa effettiva, ma non viene "
                "conteggiata nelle ore di lavoro giornaliere. Puoi scegliere una durata "
                "oppure lasciarla senza scadenza e riprendere quando vuoi."
            )
        )
        message.get_style_context().add_class("wb-body")
        message.set_line_wrap(True)
        message.set_justify(Gtk.Justification.CENTER)
        outer.pack_start(message, False, False, 0)

        quick = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        quick.set_homogeneous(True)
        outer.pack_start(quick, False, False, 0)
        for minutes in (5, 10, 15, 30, 60):
            button = Gtk.Button(label=f"{minutes} min")
            button.connect("clicked", lambda _button, value=minutes: self._start(value))
            quick.pack_start(button, True, True, 0)

        custom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        outer.pack_start(custom, False, False, 0)
        custom.pack_start(Gtk.Label(label="Durata personalizzata:"), False, False, 0)
        self.minutes = Gtk.SpinButton.new_with_range(1, 720, 1)
        self.minutes.set_value(20)
        custom.pack_start(self.minutes, False, False, 0)
        custom.pack_start(Gtk.Label(label="minuti"), False, False, 0)
        start_custom = Gtk.Button(label="Avvia pausa")
        start_custom.connect("clicked", lambda *_: self._start(int(self.minutes.get_value())))
        custom.pack_end(start_custom, False, False, 0)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        actions.set_homogeneous(True)
        outer.pack_start(actions, False, False, 0)
        indefinite = Gtk.Button(label="Pausa senza scadenza")
        indefinite.connect("clicked", lambda *_: self._start(None))
        actions.pack_start(indefinite, True, True, 0)
        cancel = Gtk.Button(label="Annulla")
        cancel.connect("clicked", lambda *_: self._cancel())
        actions.pack_start(cancel, True, True, 0)

        self.connect("delete-event", self._on_delete)
        self.show_all()
        place_on_active_monitor(self, 620, 330)
        self.present()

    def _start(self, minutes: Optional[int]) -> None:
        self.app.manual_pause_window = None
        self.destroy()
        self.app.start_manual_break(minutes)

    def _cancel(self) -> None:
        self.app.manual_pause_window = None
        self.destroy()

    def _on_delete(self, *_args) -> bool:
        self.app.manual_pause_window = None
        return False


class RegularPauseWindow(Gtk.Window):
    """Scelta della durata per la pausa ciclica accreditabile nell’obiettivo."""

    def __init__(self, app: "WorkBreakApp"):
        super().__init__(title="Durata della pausa")
        self.app = app
        self.set_default_size(650, 330)
        self.set_position(Gtk.WindowPosition.CENTER_ALWAYS)
        self.set_keep_above(True)
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_type_hint(Gdk.WindowTypeHint.DIALOG)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        outer.set_border_width(24)
        outer.get_style_context().add_class("wb-card")
        self.add(outer)

        title = Gtk.Label(label="Quanto deve durare la pausa?")
        title.get_style_context().add_class("wb-title")
        title.set_line_wrap(True)
        title.set_justify(Gtk.Justification.CENTER)
        outer.pack_start(title, False, False, 0)

        day = app.current_session_date or dt.date.today()
        available = app.regular_pause_credit_available_seconds(day)
        credit_minutes = max(0, int(app.settings.regular_pause_credit_minutes))
        extra_minutes = max(0, int(app.settings.daily_pause_extra_credit_minutes))
        if credit_minutes > 0:
            credit_explanation = (
                f"Ogni pausa può abbuonare fino a {credit_minutes} minuti. "
                f"La giornata matura {credit_minutes} minuti ogni 2 ore lavorate "
                f"più {extra_minutes} minuti di tolleranza giornaliera: soltanto "
                "la parte oltre il tetto complessivo sarà da recuperare."
            )
        else:
            credit_explanation = (
                "Nelle impostazioni la pausa abbuonata per singola pausa è disattivata: "
                "tutta la durata scelta resterà una pausa reale da recuperare."
            )
        message = Gtk.Label(
            label=(
                "La pausa parte nel momento in cui scegli una durata. "
                f"{credit_explanation}\n"
                f"Quota ancora disponibile oggi: {app._format_effective_minutes(available)}."
            )
        )
        message.get_style_context().add_class("wb-body")
        message.set_line_wrap(True)
        message.set_justify(Gtk.Justification.CENTER)
        outer.pack_start(message, False, False, 0)

        quick = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        quick.set_homogeneous(True)
        outer.pack_start(quick, False, False, 0)
        for minutes in (5, 10, 15):
            button = Gtk.Button(label=f"{minutes} minuti")
            button.connect("clicked", lambda _button, value=minutes: self._start(value))
            quick.pack_start(button, True, True, 0)

        custom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        outer.pack_start(custom, False, False, 0)
        custom.pack_start(Gtk.Label(label="Durata personalizzata:"), False, False, 0)
        self.minutes = Gtk.SpinButton.new_with_range(1, 720, 1)
        self.minutes.set_value(max(1, int(app.settings.break_minutes)))
        custom.pack_start(self.minutes, False, False, 0)
        custom.pack_start(Gtk.Label(label="minuti"), False, False, 0)
        start_custom = Gtk.Button(label="Avvia pausa personalizzata")
        start_custom.connect("clicked", lambda *_: self._start(int(self.minutes.get_value())))
        custom.pack_end(start_custom, False, False, 0)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        actions.set_homogeneous(True)
        outer.pack_start(actions, False, False, 0)
        if not app.required_pause_after_call:
            skip = Gtk.Button(label="Salta pausa e continua il lavoro")
            skip.connect("clicked", lambda *_: self._skip())
            actions.pack_start(skip, True, True, 0)
        cancel = Gtk.Button(
            label=(
                "Torna all’avviso"
                if app.required_pause_after_call
                else "Annulla"
            )
        )
        cancel.connect("clicked", lambda *_: self._cancel())
        actions.pack_start(cancel, True, True, 0)

        self.connect("delete-event", self._on_delete)
        self.show_all()
        place_on_active_monitor(self, 650, 330)
        self.present()

    def _start(self, minutes: int) -> None:
        self.app.regular_pause_window = None
        self.destroy()
        self.app._begin_regular_break(minutes)

    def _cancel(self) -> None:
        self.app.regular_pause_window = None
        self.destroy()
        self.app._cancel_regular_pause_choice()

    def _skip(self) -> None:
        self.app.regular_pause_window = None
        self.destroy()
        self.app._skip_regular_break()

    def _on_delete(self, *_args) -> bool:
        self.app.regular_pause_window = None
        GLib.idle_add(self.app._cancel_regular_pause_choice)
        return False


class ActivityPromptWindow(Gtk.Window):
    def __init__(
        self,
        title: str,
        current_activity: str,
        current_project: str,
        recent_activities: list[dict],
        project_suggestions: list[str],
        on_activity: Callable[[str, str], None],
        on_later: Optional[Callable[[], None]] = None,
        activity_question: str = "Cosa stai facendo adesso?",
        info_lines: Optional[list[str]] = None,
    ):
        super().__init__(title=title)
        self.current_activity = current_activity.strip()
        self.current_project = current_project.strip()
        self.recent_activities = recent_activities
        self.on_activity = on_activity
        self.on_later = on_later
        self.activity_question = activity_question
        self.set_default_size(700, 610 if info_lines else 500)
        self.set_position(Gtk.WindowPosition.CENTER_ALWAYS)
        self.set_keep_above(True)
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_type_hint(Gdk.WindowTypeHint.DIALOG)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.set_border_width(24)
        outer.get_style_context().add_class("wb-card")
        self.add(outer)

        title_label = Gtk.Label(label=title)
        title_label.get_style_context().add_class("wb-title")
        title_label.set_line_wrap(True)
        title_label.set_justify(Gtk.Justification.CENTER)
        outer.pack_start(title_label, False, False, 0)

        self.info_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        self.info_box.set_margin_top(2)
        self.info_box.set_margin_bottom(4)
        outer.pack_start(self.info_box, False, False, 0)
        self.update_info_lines(info_lines or [])

        if self.current_activity:
            current_label = self._display_activity(self.current_project, self.current_activity)
            if len(current_label) > 75:
                current_label = current_label[:72] + "…"
            continue_button = Gtk.Button(label=f"Continuo: {current_label}")
            continue_button.set_size_request(-1, 46)
            continue_button.connect(
                "clicked",
                lambda *_: self._finish(self.current_activity, self.current_project),
            )
            outer.pack_start(continue_button, False, False, 0)

        if self.recent_activities:
            recent_label = Gtk.Label(label="Riprendi un’attività di oggi o di ieri")
            recent_label.set_xalign(0)
            outer.pack_start(recent_label, False, False, 0)

            recent_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            outer.pack_start(recent_row, False, False, 0)
            self.recent_combo = Gtk.ComboBoxText()
            for item in self.recent_activities:
                self.recent_combo.append_text(str(item.get("label", "")))
            self.recent_combo.set_active(0)
            recent_row.pack_start(self.recent_combo, True, True, 0)

            resume_button = Gtk.Button(label="Riprendi")
            resume_button.connect("clicked", lambda *_: self._resume_recent())
            recent_row.pack_start(resume_button, False, False, 0)
        else:
            self.recent_combo = None

        separator = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        outer.pack_start(separator, False, False, 4)

        new_label = Gtk.Label(label="Oppure crea una nuova attività")
        new_label.set_xalign(0)
        new_label.get_style_context().add_class("wb-body")
        outer.pack_start(new_label, False, False, 0)

        project_label = Gtk.Label(label="Progetto")
        project_label.set_xalign(0)
        outer.pack_start(project_label, False, False, 0)

        self.project_combo = Gtk.ComboBoxText.new_with_entry()
        for project in project_suggestions:
            self.project_combo.append_text(project)
        project_entry = self.project_combo.get_child()
        if isinstance(project_entry, Gtk.Entry):
            project_entry.set_placeholder_text("Scrivi o cerca un progetto già usato")
            project_entry.set_text(self.current_project)
            completion_model = Gtk.ListStore(str)
            for project in project_suggestions:
                completion_model.append([project])
            completion = Gtk.EntryCompletion()
            completion.set_model(completion_model)
            completion.set_text_column(0)
            completion.set_inline_completion(True)
            completion.set_popup_completion(True)
            completion.set_match_func(self._project_match)
            project_entry.set_completion(completion)
        outer.pack_start(self.project_combo, False, False, 0)

        activity_label = Gtk.Label(label=self.activity_question)
        activity_label.set_xalign(0)
        outer.pack_start(activity_label, False, False, 0)

        self.entry = Gtk.Entry()
        self.entry.set_placeholder_text("Descrivi brevemente l’attività")
        self.entry.set_activates_default(True)
        outer.pack_start(self.entry, False, False, 0)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        outer.pack_start(buttons, False, False, 0)

        start_button = Gtk.Button(label="Inizia o passa a questa attività")
        start_button.set_can_default(True)
        start_button.connect("clicked", lambda *_: self._submit_entry())
        buttons.pack_start(start_button, True, True, 0)
        start_button.grab_default()

        if on_later:
            later_button = Gtk.Button(label="Non ancora")
            later_button.connect("clicked", lambda *_: self._later())
            buttons.pack_start(later_button, False, False, 0)

        self.show_all()
        place_on_active_monitor(self, 700, 610 if info_lines else 500)
        self.present()
        self.entry.grab_focus()

    def update_info_lines(self, lines: list[str]) -> None:
        """Aggiorna il riquadro informativo senza ricreare la finestra."""
        for child in self.info_box.get_children():
            self.info_box.remove(child)
        if not lines:
            self.info_box.set_no_show_all(True)
            self.info_box.hide()
            return

        self.info_box.set_no_show_all(False)
        separator = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        self.info_box.pack_start(separator, False, False, 2)
        for index, text in enumerate(lines):
            label = Gtk.Label(label=text)
            label.set_xalign(0)
            label.set_line_wrap(True)
            label.set_selectable(True)
            if index >= max(0, len(lines) - 2):
                label.get_style_context().add_class("wb-body")
            self.info_box.pack_start(label, False, False, 0)
        self.info_box.show_all()

    @staticmethod
    def _display_activity(project: str, activity: str) -> str:
        return f"{project or 'Senza progetto'} - {activity or 'Tempo non classificato'}"

    @staticmethod
    def _project_match(_completion: Gtk.EntryCompletion, key: str, tree_iter: Gtk.TreeIter, data=None) -> bool:
        model = _completion.get_model()
        value = str(model[tree_iter][0]) if model is not None else ""
        return key.casefold() in value.casefold()

    def _project_text(self) -> str:
        child = self.project_combo.get_child()
        if isinstance(child, Gtk.Entry):
            return child.get_text().strip()
        return ""

    def _resume_recent(self) -> None:
        if self.recent_combo is None:
            return
        index = self.recent_combo.get_active()
        if index < 0 or index >= len(self.recent_activities):
            return
        item = self.recent_activities[index]
        self._finish(str(item.get("text", "")), str(item.get("project", "")))

    def _submit_entry(self) -> None:
        activity = self.entry.get_text().strip()
        if not activity:
            self.entry.set_placeholder_text("Indica l’attività oppure riprendine una")
            self.entry.grab_focus()
            return
        self._finish(activity, self._project_text())

    def _finish(self, activity: str, project: str) -> None:
        self.destroy()
        self.on_activity(activity.strip(), project.strip())

    def _later(self) -> None:
        self.destroy()
        if self.on_later:
            self.on_later()


class ActivityEntryDialog(Gtk.Dialog):
    def __init__(
        self,
        parent: Gtk.Window,
        title: str,
        project_suggestions: list[str],
        project: str = "",
        activity: str = "",
        seconds: int = 0,
    ):
        super().__init__(title=title, transient_for=parent, flags=Gtk.DialogFlags.MODAL)
        self.add_button("Annulla", Gtk.ResponseType.CANCEL)
        save_button = self.add_button("Salva", Gtk.ResponseType.OK)
        save_button.get_style_context().add_class("suggested-action")
        self.set_default_response(Gtk.ResponseType.OK)
        self.set_default_size(560, 280)
        self.set_resizable(False)

        content = self.get_content_area()
        content.set_spacing(12)
        content.set_border_width(16)

        grid = Gtk.Grid(column_spacing=12, row_spacing=12)
        content.pack_start(grid, True, True, 0)

        project_label = Gtk.Label(label="Progetto")
        project_label.set_xalign(0)
        grid.attach(project_label, 0, 0, 1, 1)

        self.project_combo = Gtk.ComboBoxText.new_with_entry()
        for suggestion in project_suggestions:
            self.project_combo.append_text(suggestion)
        project_entry = self.project_combo.get_child()
        if isinstance(project_entry, Gtk.Entry):
            project_entry.set_text(project)
            project_entry.set_placeholder_text("Scrivi o cerca un progetto")
            completion_model = Gtk.ListStore(str)
            for suggestion in project_suggestions:
                completion_model.append([suggestion])
            completion = Gtk.EntryCompletion()
            completion.set_model(completion_model)
            completion.set_text_column(0)
            completion.set_inline_completion(True)
            completion.set_popup_completion(True)
            completion.set_match_func(ActivityPromptWindow._project_match)
            project_entry.set_completion(completion)
        grid.attach(self.project_combo, 1, 0, 3, 1)

        activity_label = Gtk.Label(label="Attività")
        activity_label.set_xalign(0)
        grid.attach(activity_label, 0, 1, 1, 1)

        self.activity_entry = Gtk.Entry()
        self.activity_entry.set_text(activity)
        self.activity_entry.set_placeholder_text("Descrivi l’attività")
        self.activity_entry.set_activates_default(True)
        grid.attach(self.activity_entry, 1, 1, 3, 1)

        duration_label = Gtk.Label(label="Tempo impiegato")
        duration_label.set_xalign(0)
        grid.attach(duration_label, 0, 2, 1, 1)

        seconds = max(0, int(seconds))
        hours, remainder = divmod(seconds, 3600)
        minutes, secs = divmod(remainder, 60)

        self.hours_spin = Gtk.SpinButton.new_with_range(0, 9999, 1)
        self.hours_spin.set_value(hours)
        self.minutes_spin = Gtk.SpinButton.new_with_range(0, 59, 1)
        self.minutes_spin.set_value(minutes)
        self.seconds_spin = Gtk.SpinButton.new_with_range(0, 59, 1)
        self.seconds_spin.set_value(secs)

        duration_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        duration_box.pack_start(self.hours_spin, False, False, 0)
        duration_box.pack_start(Gtk.Label(label="ore"), False, False, 0)
        duration_box.pack_start(self.minutes_spin, False, False, 0)
        duration_box.pack_start(Gtk.Label(label="min"), False, False, 0)
        duration_box.pack_start(self.seconds_spin, False, False, 0)
        duration_box.pack_start(Gtk.Label(label="sec"), False, False, 0)
        grid.attach(duration_box, 1, 2, 3, 1)

        note = Gtk.Label(
            label="La durata modifica automaticamente il totale di lavoro della giornata."
        )
        note.set_xalign(0)
        note.set_line_wrap(True)
        grid.attach(note, 0, 3, 4, 1)

        self.show_all()
        self.activity_entry.grab_focus()

    def values(self) -> tuple[str, str, int]:
        project_entry = self.project_combo.get_child()
        project = project_entry.get_text().strip() if isinstance(project_entry, Gtk.Entry) else ""
        activity = self.activity_entry.get_text().strip()
        seconds = (
            int(self.hours_spin.get_value_as_int()) * 3600
            + int(self.minutes_spin.get_value_as_int()) * 60
            + int(self.seconds_spin.get_value_as_int())
        )
        return activity, project, seconds


class TransferTimeDialog(Gtk.Dialog):
    def __init__(
        self,
        parent: Gtk.Window,
        source: dict,
        targets: list[dict],
    ):
        super().__init__(
            title="Trasferisci tempo in un altro task",
            transient_for=parent,
            flags=Gtk.DialogFlags.MODAL,
        )
        self.targets = targets
        self.source_seconds = max(0, int(source.get("seconds", 0)))
        self.add_button("Annulla", Gtk.ResponseType.CANCEL)
        transfer_button = self.add_button("Trasferisci", Gtk.ResponseType.OK)
        transfer_button.get_style_context().add_class("suggested-action")
        self.set_default_response(Gtk.ResponseType.OK)
        self.set_default_size(620, 320)
        self.set_resizable(False)

        content = self.get_content_area()
        content.set_spacing(12)
        content.set_border_width(16)

        grid = Gtk.Grid(column_spacing=12, row_spacing=12)
        content.pack_start(grid, True, True, 0)

        source_project = str(source.get("project", "")).strip()
        source_activity = str(source.get("activity", "")).strip()
        source_text = (
            f"{source_project or 'Senza progetto'} - {source_activity or 'Tempo non classificato'}"
        )
        source_label = Gtk.Label(label="Task di origine")
        source_label.set_xalign(0)
        grid.attach(source_label, 0, 0, 1, 1)
        source_value = Gtk.Label(label=source_text)
        source_value.set_xalign(0)
        source_value.set_line_wrap(True)
        grid.attach(source_value, 1, 0, 3, 1)

        target_label = Gtk.Label(label="Task di destinazione")
        target_label.set_xalign(0)
        grid.attach(target_label, 0, 1, 1, 1)
        self.target_combo = Gtk.ComboBoxText()
        for index, target in enumerate(targets):
            project = str(target.get("project", "")).strip()
            activity = str(target.get("activity", "")).strip()
            label = f"{project or 'Senza progetto'} - {activity or 'Tempo non classificato'}"
            self.target_combo.append(str(index), label)
        if targets:
            self.target_combo.set_active(0)
        grid.attach(self.target_combo, 1, 1, 3, 1)

        duration_label = Gtk.Label(label="Tempo da trasferire")
        duration_label.set_xalign(0)
        grid.attach(duration_label, 0, 2, 1, 1)

        hours, remainder = divmod(self.source_seconds, 3600)
        minutes, secs = divmod(remainder, 60)
        self.hours_spin = Gtk.SpinButton.new_with_range(0, max(9999, hours), 1)
        self.hours_spin.set_value(hours)
        self.minutes_spin = Gtk.SpinButton.new_with_range(0, 59, 1)
        self.minutes_spin.set_value(minutes)
        self.seconds_spin = Gtk.SpinButton.new_with_range(0, 59, 1)
        self.seconds_spin.set_value(secs)

        duration_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        duration_box.pack_start(self.hours_spin, False, False, 0)
        duration_box.pack_start(Gtk.Label(label="ore"), False, False, 0)
        duration_box.pack_start(self.minutes_spin, False, False, 0)
        duration_box.pack_start(Gtk.Label(label="min"), False, False, 0)
        duration_box.pack_start(self.seconds_spin, False, False, 0)
        duration_box.pack_start(Gtk.Label(label="sec"), False, False, 0)
        grid.attach(duration_box, 1, 2, 3, 1)

        available = Gtk.Label(
            label=f"Tempo disponibile nel task: {format_hhmmss(self.source_seconds)}"
        )
        available.set_xalign(0)
        grid.attach(available, 1, 3, 3, 1)

        note = Gtk.Label(
            label=(
                "Il trasferimento modifica soltanto la distribuzione del tempo tra i task: "
                "il totale di lavoro, il saldo e gli straordinari della giornata non cambiano."
            )
        )
        note.set_xalign(0)
        note.set_line_wrap(True)
        grid.attach(note, 0, 4, 4, 1)

        self.show_all()

    def values(self) -> Optional[tuple[dict, int]]:
        target_id = self.target_combo.get_active_id()
        if target_id is None:
            return None
        try:
            target = self.targets[int(target_id)]
        except (ValueError, IndexError):
            return None
        seconds = (
            int(self.hours_spin.get_value_as_int()) * 3600
            + int(self.minutes_spin.get_value_as_int()) * 60
            + int(self.seconds_spin.get_value_as_int())
        )
        return target, seconds


class MarkdownPreviewWindow(Gtk.Window):
    def __init__(self, parent: Optional[Gtk.Window], markdown_text: str):
        super().__init__(title="Riepilogo Markdown")
        self.markdown_text = markdown_text
        if parent is not None:
            self.set_transient_for(parent)
            self.set_position(Gtk.WindowPosition.CENTER_ON_PARENT)
        else:
            self.set_position(Gtk.WindowPosition.CENTER)
        # È una finestra consultabile a lungo, non un dialogo bloccante. Un grab
        # modale lasciato attivo dietro ad altri popup rendeva apparentemente
        # congelate tutte le finestre dell’applicazione.
        self.set_modal(False)
        self.set_default_size(720, 560)
        self.set_border_width(16)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.add(outer)

        title = Gtk.Label(label="Riepilogo pronto in Markdown")
        title.set_xalign(0)
        title.modify_font(Pango.FontDescription("Sans Bold 16"))
        outer.pack_start(title, False, False, 0)

        self.text_view = Gtk.TextView()
        self.text_view.set_editable(True)
        self.text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.text_view.set_monospace(True)
        self.text_view.get_buffer().set_text(markdown_text)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.add(self.text_view)
        outer.pack_start(scroll, True, True, 0)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        outer.pack_start(footer, False, False, 0)

        copy_button = Gtk.Button(label="Copia negli appunti")
        copy_button.connect("clicked", self._copy_markdown)
        footer.pack_start(copy_button, False, False, 0)

        close_button = Gtk.Button(label="Chiudi")
        close_button.connect("clicked", lambda *_: self.destroy())
        footer.pack_end(close_button, False, False, 0)

        self.show_all()
        place_on_active_monitor(self, 720, 560)
        self.present()

    def _copy_markdown(self, button: Gtk.Button) -> None:
        buffer = self.text_view.get_buffer()
        start, end = buffer.get_bounds()
        current_text = buffer.get_text(start, end, True)
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        clipboard.set_text(current_text, -1)
        clipboard.store()
        button.set_label("Copiato")
        GLib.timeout_add_seconds(2, lambda: self._restore_copy_label(button))

    @staticmethod
    def _restore_copy_label(button: Gtk.Button) -> bool:
        if button.get_parent() is not None:
            button.set_label("Copia negli appunti")
        return False


class DayChartView(Gtk.ScrolledWindow):
    """Dashboard grafica del riepilogo giornaliero, senza dipendenze esterne."""

    def __init__(self, app: "WorkBreakApp", day: dt.date):
        super().__init__()
        self.app = app
        self.day = day
        self.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)

        viewport = Gtk.Viewport()
        viewport.set_shadow_type(Gtk.ShadowType.NONE)
        self.add(viewport)

        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.content.set_border_width(16)
        viewport.add(self.content)
        self.refresh()

    def _clear(self) -> None:
        for child in self.content.get_children():
            child.destroy()

    @staticmethod
    def _duration(app: "WorkBreakApp", seconds: int) -> str:
        return app._format_effective_minutes(max(0, int(seconds)))

    @staticmethod
    def _signed_duration(seconds: int) -> str:
        return format_signed_hours_minutes(int(seconds))

    def _section_title(self, text: str, subtitle: str = "") -> None:
        title = Gtk.Label(label=text)
        title.set_xalign(0)
        title.get_style_context().add_class("wb-chart-title")
        self.content.pack_start(title, False, False, 0)
        if subtitle:
            detail = Gtk.Label(label=subtitle)
            detail.set_xalign(0)
            detail.set_line_wrap(True)
            detail.get_style_context().add_class("wb-summary-caption")
            self.content.pack_start(detail, False, False, 0)

    @staticmethod
    def _metric_card(caption: str, value: str, detail: str = "") -> Gtk.Widget:
        card = Gtk.EventBox()
        card.get_style_context().add_class("wb-summary-card")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        box.set_border_width(10)
        card.add(box)

        value_label = Gtk.Label(label=value)
        value_label.set_xalign(0)
        value_label.set_selectable(True)
        value_label.get_style_context().add_class("wb-summary-value")
        box.pack_start(value_label, False, False, 0)

        caption_label = Gtk.Label(label=caption)
        caption_label.set_xalign(0)
        caption_label.set_line_wrap(True)
        box.pack_start(caption_label, False, False, 0)

        if detail:
            detail_label = Gtk.Label(label=detail)
            detail_label.set_xalign(0)
            detail_label.set_line_wrap(True)
            detail_label.get_style_context().add_class("wb-summary-caption")
            box.pack_start(detail_label, False, False, 0)
        return card

    @staticmethod
    def _bar_row(label: str, value: str, fraction: float, subtitle: str = "") -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.pack_start(header, False, False, 0)

        name = Gtk.Label(label=label)
        name.set_xalign(0)
        name.set_ellipsize(Pango.EllipsizeMode.END)
        name.set_tooltip_text(label)
        header.pack_start(name, True, True, 0)

        duration = Gtk.Label(label=value)
        duration.set_xalign(1)
        duration.set_selectable(True)
        header.pack_end(duration, False, False, 0)

        progress = Gtk.ProgressBar()
        progress.set_fraction(max(0.0, min(1.0, float(fraction))))
        progress.set_hexpand(True)
        row.pack_start(progress, False, False, 0)

        if subtitle:
            detail = Gtk.Label(label=subtitle)
            detail.set_xalign(0)
            detail.set_ellipsize(Pango.EllipsizeMode.END)
            detail.set_tooltip_text(subtitle)
            detail.get_style_context().add_class("wb-summary-caption")
            row.pack_start(detail, False, False, 0)
        return row

    def refresh(self) -> None:
        self._clear()
        day = self.day
        stats = self.app._history_day_stats(day)

        work_seconds = max(0, int(stats.get("work_seconds", 0)))
        break_seconds = max(0, int(stats.get("break_seconds", 0)))
        credited_break_seconds = max(
            0, int(self.app.credited_break_for_day_seconds(day, stats))
        )
        recoverable_break_seconds = max(0, break_seconds - credited_break_seconds)
        counted_seconds = max(0, int(self.app.daily_counted_seconds(day)))
        target_seconds = max(0, int(self.app._daily_target_seconds_for(day)))
        remaining_seconds = max(0, int(self.app.daily_remaining_seconds(day)))
        overtime_seconds = max(0, int(stats.get("overtime_seconds", 0)))
        total_extra_seconds = max(0, int(self.app.total_extra_for_day_seconds(day)))
        balance_before_seconds = int(self.app.time_balance_before_day_seconds(day))
        if bool(stats.get("day_closed", False)):
            balance_after_seconds = int(self.app.active_time_balance_seconds(day))
        else:
            balance_after_seconds = int(self.app.projected_time_balance_for_day_seconds(day))

        date_title = Gtk.Label(label=format_italian_markdown_date(day))
        date_title.set_xalign(0)
        date_title.modify_font(Pango.FontDescription("Sans Bold 22"))
        self.content.pack_start(date_title, False, False, 0)

        goal_card = Gtk.EventBox()
        goal_card.get_style_context().add_class("wb-summary-card")
        goal_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        goal_box.set_border_width(12)
        goal_card.add(goal_box)
        self.content.pack_start(goal_card, False, False, 0)

        goal_title = Gtk.Label(label="Avanzamento della giornata")
        goal_title.set_xalign(0)
        goal_title.get_style_context().add_class("wb-chart-title")
        goal_box.pack_start(goal_title, False, False, 0)

        goal_bar = Gtk.ProgressBar()
        goal_bar.set_show_text(True)
        if self.app.day_has_regular_target(day) and target_seconds > 0:
            goal_bar.set_fraction(min(1.0, counted_seconds / target_seconds))
            if remaining_seconds > 0:
                goal_bar.set_text(
                    f"{self._duration(self.app, counted_seconds)} su "
                    f"{self._duration(self.app, target_seconds)} · "
                    f"mancano {self._duration(self.app, remaining_seconds)}"
                )
            else:
                surplus = max(0, counted_seconds - target_seconds)
                suffix = (
                    f" · +{self._duration(self.app, surplus)}"
                    if surplus > 0
                    else " · obiettivo raggiunto"
                )
                goal_bar.set_text(
                    f"{self._duration(self.app, counted_seconds)} su "
                    f"{self._duration(self.app, target_seconds)}{suffix}"
                )
        elif self.app._is_special_workday(day, stats):
            goal_bar.set_fraction(1.0 if work_seconds > 0 else 0.0)
            goal_bar.set_text(
                f"Giornata EXTRA · {self._duration(self.app, work_seconds)} lavorate"
            )
        else:
            goal_bar.set_fraction(0.0)
            goal_bar.set_text("Nessun obiettivo ordinario previsto")
        goal_box.pack_start(goal_bar, False, False, 0)

        grid = Gtk.Grid()
        grid.set_column_spacing(12)
        grid.set_row_spacing(12)
        grid.set_column_homogeneous(True)
        cards = [
            ("Lavoro effettivo", self._duration(self.app, work_seconds), "Tempo attribuito alle attività"),
            ("Pause totali", self._duration(self.app, break_seconds), "Tutto il tempo trascorso in pausa"),
            ("Pausa abbuonata", self._duration(self.app, credited_break_seconds), "Quota conteggiata nell’obiettivo"),
            ("Pausa da recuperare", self._duration(self.app, recoverable_break_seconds), "Parte non conteggiata come lavoro"),
            ("Lavoro oltre fascia", self._duration(self.app, overtime_seconds), "Dato informativo: non viene sommato separatamente agli EXTRA"),
            ("EXTRA totale del giorno", self._duration(self.app, total_extra_seconds), "Oltre obiettivo giornaliero o lavoro in giorno festivo/non lavorativo"),
            ("Saldo iniziale", self._signed_duration(balance_before_seconds), "Credito o debito prima della giornata"),
            ("Saldo dopo la giornata", self._signed_duration(balance_after_seconds), "Valore aggiornato con i dati correnti"),
        ]
        for index, (caption, value, detail) in enumerate(cards):
            grid.attach(self._metric_card(caption, value, detail), index % 2, index // 2, 1, 1)
        self.content.pack_start(grid, False, False, 0)

        self._section_title(
            "Composizione del tempo",
            "Le barre confrontano lavoro, pausa abbuonata e pausa da recuperare.",
        )
        composition = [
            ("Lavoro effettivo", work_seconds),
            ("Pausa abbuonata", credited_break_seconds),
            ("Pausa da recuperare", recoverable_break_seconds),
        ]
        composition_max = max([value for _label, value in composition] + [1])
        composition_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for label, seconds in composition:
            composition_box.pack_start(
                self._bar_row(
                    label,
                    self._duration(self.app, seconds),
                    seconds / composition_max,
                ),
                False,
                False,
                0,
            )
        self.content.pack_start(composition_box, False, False, 0)

        rows = self.app._activity_totals_for(day, include_unclassified=True)
        rows = sorted(
            rows,
            key=lambda item: int(item.get("work_seconds", 0)),
            reverse=True,
        )
        self._section_title(
            "Tempo per attività",
            "Le attività sono ordinate dalla più lunga alla più breve.",
        )
        if not rows:
            empty = Gtk.Label(label="Nessuna attività registrata per questa giornata.")
            empty.set_xalign(0)
            self.content.pack_start(empty, False, False, 0)
        else:
            activities_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            max_activity_seconds = max(
                [max(0, int(item.get("work_seconds", 0))) for item in rows] + [1]
            )
            for item in rows:
                seconds = max(0, int(item.get("work_seconds", 0)))
                activity = str(item.get("text", "")).strip() or "Tempo non classificato"
                project = str(item.get("project", "")).strip()
                activities_box.pack_start(
                    self._bar_row(
                        self.app._activity_display_name(project, activity),
                        self._duration(self.app, seconds),
                        seconds / max_activity_seconds,
                        "Nome progetto - Descrizione lavoro",
                    ),
                    False,
                    False,
                    0,
                )
            self.content.pack_start(activities_box, False, False, 0)

        self.content.show_all()


class DaySummaryWindow(Gtk.Window):
    """Riepilogo giornaliero con lista copiabile, grafico e dettagli."""

    def __init__(
        self,
        app: "WorkBreakApp",
        day: dt.date,
        parent: Optional[Gtk.Window] = None,
    ):
        super().__init__(title="Riepilogo giornaliero")
        self.app = app
        self.day = day
        if parent is not None:
            self.set_transient_for(parent)
            self.set_position(Gtk.WindowPosition.CENTER_ON_PARENT)
        else:
            self.set_position(Gtk.WindowPosition.CENTER)
        # È una finestra consultabile a lungo, non un dialogo bloccante. Un grab
        # modale lasciato attivo dietro ad altri popup rendeva apparentemente
        # congelate tutte le finestre dell’applicazione.
        self.set_modal(False)
        self.set_default_size(860, 680)
        self.set_border_width(14)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.add(outer)

        title = Gtk.Label(label=f"Riepilogo · {format_italian_markdown_date(day)}")
        title.set_xalign(0)
        title.modify_font(Pango.FontDescription("Sans Bold 17"))
        outer.pack_start(title, False, False, 0)

        self.notebook = Gtk.Notebook()
        self.notebook.set_scrollable(True)
        outer.pack_start(self.notebook, True, True, 0)

        task_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.task_list_view = Gtk.TextView()
        self.task_list_view.set_editable(True)
        self.task_list_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.task_list_view.set_monospace(True)
        self.task_list_view.get_buffer().set_text(app.build_day_task_list(day))
        task_list_scroll = Gtk.ScrolledWindow()
        task_list_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        task_list_scroll.add(self.task_list_view)
        task_list_box.pack_start(task_list_scroll, True, True, 0)
        self.notebook.append_page(task_list_box, Gtk.Label(label="Lista lavori"))

        self.chart_view = DayChartView(app, day)
        self.notebook.append_page(self.chart_view, Gtk.Label(label="Grafico"))

        plain_text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.plain_text_view = Gtk.TextView()
        self.plain_text_view.set_editable(False)
        self.plain_text_view.set_cursor_visible(False)
        self.plain_text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.plain_text_view.get_buffer().set_text(app.build_day_plain_text(day))
        plain_text_scroll = Gtk.ScrolledWindow()
        plain_text_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        plain_text_scroll.add(self.plain_text_view)
        plain_text_box.pack_start(plain_text_scroll, True, True, 0)
        self.notebook.append_page(plain_text_box, Gtk.Label(label="Solo testo"))

        markdown_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.markdown_view = Gtk.TextView()
        self.markdown_view.set_editable(True)
        self.markdown_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.markdown_view.set_monospace(True)
        self.markdown_view.get_buffer().set_text(app.build_day_markdown(day))
        markdown_scroll = Gtk.ScrolledWindow()
        markdown_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        markdown_scroll.add(self.markdown_view)
        markdown_box.pack_start(markdown_scroll, True, True, 0)
        self.notebook.append_page(markdown_box, Gtk.Label(label="Markdown"))

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        outer.pack_start(footer, False, False, 0)

        copy_task_list_button = Gtk.Button(label="Copia lista lavori")
        copy_task_list_button.connect(
            "clicked",
            lambda button: self._copy_view_text(
                self.task_list_view,
                button,
                "Copia lista lavori",
            ),
        )
        footer.pack_start(copy_task_list_button, False, False, 0)

        copy_text_button = Gtk.Button(label="Copia testo")
        copy_text_button.connect(
            "clicked",
            lambda button: self._copy_view_text(
                self.plain_text_view,
                button,
                "Copia testo",
            ),
        )
        footer.pack_start(copy_text_button, False, False, 0)

        copy_markdown_button = Gtk.Button(label="Copia Markdown")
        copy_markdown_button.connect(
            "clicked",
            lambda button: self._copy_view_text(
                self.markdown_view,
                button,
                "Copia Markdown",
            ),
        )
        footer.pack_start(copy_markdown_button, False, False, 0)

        refresh_button = Gtk.Button(label="Aggiorna riepilogo")
        refresh_button.connect("clicked", lambda *_: self._refresh_summary())
        footer.pack_start(refresh_button, False, False, 0)

        close_button = Gtk.Button(label="Chiudi")
        close_button.connect("clicked", lambda *_: self.destroy())
        footer.pack_end(close_button, False, False, 0)

        self.show_all()
        width, height = 860, 680
        geometry = active_monitor_geometry()
        if geometry is not None:
            width = max(620, min(width, geometry.width - 64))
            height = max(460, min(height, geometry.height - 96))
        self.resize(width, height)
        place_on_active_monitor(self, width, height)
        self.present()

    def _refresh_summary(self) -> None:
        self.task_list_view.get_buffer().set_text(
            self.app.build_day_task_list(self.day)
        )
        self.chart_view.refresh()
        self.plain_text_view.get_buffer().set_text(
            self.app.build_day_plain_text(self.day)
        )
        self.markdown_view.get_buffer().set_text(
            self.app.build_day_markdown(self.day)
        )

    @staticmethod
    def _copy_view_text(
        text_view: Gtk.TextView,
        button: Gtk.Button,
        original_label: str,
    ) -> None:
        buffer = text_view.get_buffer()
        start, end = buffer.get_bounds()
        current_text = buffer.get_text(start, end, True)
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        clipboard.set_text(current_text, -1)
        clipboard.store()
        button.set_label("Copiato")
        GLib.timeout_add_seconds(
            2,
            lambda: DaySummaryWindow._restore_copy_label(button, original_label),
        )

    @staticmethod
    def _restore_copy_label(button: Gtk.Button, original_label: str) -> bool:
        if button.get_parent() is not None:
            button.set_label(original_label)
        return False


class ActivitySummaryWindow(Gtk.Window):
    def __init__(self, app: "WorkBreakApp", selected_day: Optional[dt.date] = None):
        super().__init__(title="Attività e tempi")
        self.app = app
        self.selected_day = selected_day or dt.date.today()
        self._changing_day = False
        self._day_combo_signature: tuple[str, ...] = ()
        self.markdown_window: Optional[Gtk.Window] = None
        self.set_default_size(1180, 600)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_border_width(16)
        self.connect("destroy", self._on_destroy)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.add(outer)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        outer.pack_start(header, False, False, 0)
        previous_button = Gtk.Button(label="‹ Giorno precedente")
        previous_button.connect("clicked", lambda *_: self._move_day(-1))
        header.pack_start(previous_button, False, False, 0)

        self.date_label = Gtk.Label()
        self.date_label.modify_font(Pango.FontDescription("Sans Bold 16"))
        header.pack_start(self.date_label, True, True, 0)

        self.day_combo = Gtk.ComboBoxText()
        self.day_combo.set_tooltip_text("Vai rapidamente a un giorno già registrato")
        self.day_combo.connect("changed", self._day_selected)
        header.pack_start(self.day_combo, False, False, 0)

        today_button = Gtk.Button(label="Oggi")
        today_button.connect("clicked", lambda *_: self._set_day(dt.date.today()))
        header.pack_start(today_button, False, False, 0)

        refresh_button = Gtk.Button(label="Aggiorna")
        refresh_button.set_tooltip_text(
            "Ricalcola manualmente riepilogo e attività. L'aggiornamento completo "
            "non viene eseguito ogni pochi secondi per non rallentare l'interfaccia."
        )
        refresh_button.connect("clicked", lambda *_: self.refresh())
        header.pack_start(refresh_button, False, False, 0)

        next_button = Gtk.Button(label="Giorno successivo ›")
        next_button.connect("clicked", lambda *_: self._move_day(1))
        header.pack_start(next_button, False, False, 0)

        self.totals_label = Gtk.Label()
        self.totals_label.set_xalign(0)
        self.totals_label.set_line_wrap(True)
        self.totals_label.set_selectable(True)
        outer.pack_start(self.totals_label, False, False, 0)

        # display name, project, activity, formatted duration, seconds, editable, unclassified
        self.store = Gtk.ListStore(str, str, str, str, int, bool, bool)
        self.tree = Gtk.TreeView(model=self.store)
        self.tree.connect("row-activated", lambda *_: self._edit_selected())
        for title, column_index in (("Lavoro", 0), ("Orari", 3)):
            renderer = Gtk.CellRendererText()
            column = Gtk.TreeViewColumn(title, renderer, text=column_index)
            column.set_resizable(True)
            column.set_expand(column_index == 0)
            self.tree.append_column(column)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.add(self.tree)
        outer.pack_start(scroll, True, True, 0)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        outer.pack_start(actions, False, False, 0)

        add_button = Gtk.Button(label="Aggiungi voce")
        add_button.connect("clicked", lambda *_: self._add_entry())
        actions.pack_start(add_button, False, False, 0)

        edit_button = Gtk.Button(label="Modifica selezionata")
        edit_button.connect("clicked", lambda *_: self._edit_selected())
        actions.pack_start(edit_button, False, False, 0)

        transfer_button = Gtk.Button(label="Trasferisci tempo in un altro task")
        transfer_button.connect("clicked", lambda *_: self._transfer_selected())
        transfer_button.set_tooltip_text(
            "Sposta tutto o parte del tempo del task selezionato verso un altro task della stessa giornata"
        )
        actions.pack_start(transfer_button, False, False, 0)

        delete_button = Gtk.Button(label="Elimina selezionata")
        delete_button.connect("clicked", lambda *_: self._delete_selected())
        actions.pack_start(delete_button, False, False, 0)

        markdown_button = Gtk.Button(label="Mostra riepilogo")
        markdown_button.connect("clicked", lambda *_: self._show_summary())
        actions.pack_end(markdown_button, False, False, 0)

        overtime_button = Gtk.Button(label="Straordinari ed EXTRA del mese")
        overtime_button.connect("clicked", lambda *_: self._show_month_overtime())
        actions.pack_end(overtime_button, False, False, 0)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        outer.pack_start(footer, False, False, 0)
        hint = Gtk.Label(label="Doppio clic su una riga per modificarla. I dati restano disponibili per 24 mesi.")
        hint.set_xalign(0)
        footer.pack_start(hint, True, True, 0)
        close = Gtk.Button(label="Chiudi")
        close.connect("clicked", lambda *_: self.destroy())
        footer.pack_end(close, False, False, 0)

        self.refresh()
        self.show_all()
        place_on_active_monitor(self, 1180, 600)
        self.present()

    def _on_destroy(self, *_args) -> None:
        if self.markdown_window and self.markdown_window.get_visible():
            self.markdown_window.destroy()
        if self.app.summary_window is self:
            self.app.summary_window = None

    def _move_day(self, delta: int) -> None:
        self._set_day(self.selected_day + dt.timedelta(days=delta))

    def _set_day(self, day: dt.date) -> None:
        if day > dt.date.today():
            day = dt.date.today()
        self.selected_day = day
        self.refresh()

    def _day_selected(self, combo: Gtk.ComboBoxText) -> None:
        if self._changing_day:
            return
        day_id = combo.get_active_id()
        if not day_id:
            return
        try:
            self.selected_day = dt.date.fromisoformat(day_id)
        except Exception:
            return
        self.refresh()

    def _reload_day_combo(self, force: bool = False) -> None:
        stored_days = self.app._history_day_keys()
        stored_days.add(dt.date.today().isoformat())
        stored_days.add(self.selected_day.isoformat())
        ordered_days = tuple(sorted(stored_days, reverse=True))

        self._changing_day = True
        try:
            if force or ordered_days != self._day_combo_signature:
                self.day_combo.remove_all()
                for day_key in ordered_days:
                    try:
                        day = dt.date.fromisoformat(day_key)
                    except Exception:
                        continue
                    self.day_combo.append(day_key, day.strftime("%d/%m/%Y"))
                self._day_combo_signature = ordered_days
            self.day_combo.set_active_id(self.selected_day.isoformat())
        finally:
            self._changing_day = False

    def _selected_row(self) -> Optional[dict]:
        model, tree_iter = self.tree.get_selection().get_selected()
        if tree_iter is None:
            return None
        return {
            "project": str(model[tree_iter][1]),
            "activity": str(model[tree_iter][2]),
            "seconds": int(model[tree_iter][4]),
            "editable": bool(model[tree_iter][5]),
            "unclassified": bool(model[tree_iter][6]),
        }

    def _message(self, title: str, message: str, message_type=Gtk.MessageType.INFO) -> None:
        dialog = Gtk.MessageDialog(
            transient_for=self,
            flags=Gtk.DialogFlags.MODAL,
            message_type=message_type,
            buttons=Gtk.ButtonsType.OK,
            text=title,
        )
        dialog.format_secondary_text(message)
        dialog.run()
        dialog.destroy()

    def _open_editor(
        self,
        title: str,
        project: str = "",
        activity: str = "",
        seconds: int = 0,
        allow_empty_activity: bool = False,
    ) -> Optional[tuple[str, str, int]]:
        dialog = ActivityEntryDialog(
            self,
            title,
            self.app._project_suggestions(),
            project=project,
            activity=activity,
            seconds=seconds,
        )
        response = dialog.run()
        values = dialog.values() if response == Gtk.ResponseType.OK else None
        dialog.destroy()
        if values is None:
            return None
        new_activity, new_project, new_seconds = values
        if not new_activity and not allow_empty_activity:
            self._message("Attività mancante", "Inserisci un nome per l’attività.", Gtk.MessageType.WARNING)
            return None
        return new_activity, new_project, new_seconds

    def _add_entry(self) -> None:
        values = self._open_editor("Aggiungi attività")
        if values is None:
            return
        activity, project, seconds = values
        self.app.add_manual_activity(self.selected_day, activity, project, seconds)
        self.refresh()

    def _edit_selected(self) -> None:
        row = self._selected_row()
        if row is None:
            self._message("Nessuna selezione", "Seleziona prima una riga da modificare.")
            return
        if not row["editable"]:
            self._message("Voce non modificabile", "Questa riga non può essere modificata.")
            return

        if row["unclassified"]:
            values = self._open_editor(
                "Modifica o classifica il tempo precedente",
                project="",
                activity="",
                seconds=row["seconds"],
                allow_empty_activity=True,
            )
            if values is None:
                return
            activity, project, seconds = values
            changed = self.app.update_unclassified_time(
                self.selected_day,
                activity,
                project,
                seconds,
            )
        else:
            values = self._open_editor(
                "Modifica attività",
                project=row["project"],
                activity=row["activity"],
                seconds=row["seconds"],
            )
            if values is None:
                return
            activity, project, seconds = values
            changed = self.app.edit_manual_activity(
                self.selected_day,
                row["activity"],
                row["project"],
                activity,
                project,
                seconds,
            )

        if not changed:
            self._message("Voce non trovata", "La voce è cambiata nel frattempo. Aggiorna la finestra e riprova.")
        self.refresh()

    def _transfer_selected(self) -> None:
        row = self._selected_row()
        if row is None:
            self._message("Nessuna selezione", "Seleziona prima il task da cui trasferire il tempo.")
            return
        if row["unclassified"]:
            self._message(
                "Tempo non classificato",
                "Prima assegna il tempo non classificato a un task, poi potrai trasferirlo.",
                Gtk.MessageType.WARNING,
            )
            return
        if row["seconds"] <= 0:
            self._message("Nessun tempo disponibile", "Il task selezionato non contiene tempo da trasferire.")
            return

        targets = []
        for item in self.app._activity_totals_for(self.selected_day):
            activity = str(item.get("text", "")).strip()
            project = str(item.get("project", "")).strip()
            if not activity or self.app._same_activity(item, row["activity"], row["project"]):
                continue
            targets.append(
                {
                    "activity": activity,
                    "project": project,
                    "seconds": max(0, int(item.get("work_seconds", 0))),
                }
            )

        if not targets:
            self._message(
                "Nessun task di destinazione",
                "Nella giornata deve esistere almeno un altro task a cui trasferire il tempo.",
                Gtk.MessageType.WARNING,
            )
            return

        dialog = TransferTimeDialog(self, row, targets)
        response = dialog.run()
        values = dialog.values() if response == Gtk.ResponseType.OK else None
        dialog.destroy()
        if values is None:
            return
        target, seconds = values
        if seconds <= 0:
            self._message(
                "Durata non valida",
                "Indica almeno un secondo da trasferire.",
                Gtk.MessageType.WARNING,
            )
            return
        if seconds > row["seconds"]:
            self._message(
                "Tempo insufficiente",
                "Non puoi trasferire più tempo di quello presente nel task di origine.",
                Gtk.MessageType.WARNING,
            )
            return

        changed = self.app.transfer_activity_time(
            self.selected_day,
            row["activity"],
            row["project"],
            str(target.get("activity", "")),
            str(target.get("project", "")),
            seconds,
        )
        if not changed:
            self._message(
                "Trasferimento non riuscito",
                "I task sono cambiati nel frattempo. Aggiorna la finestra e riprova.",
                Gtk.MessageType.WARNING,
            )
        self.refresh()

    def _delete_selected(self) -> None:
        row = self._selected_row()
        if row is None:
            self._message("Nessuna selezione", "Seleziona prima una riga da eliminare.")
            return
        if not row["editable"]:
            self._message("Voce non eliminabile", "Questa riga non può essere eliminata.")
            return
        confirm = Gtk.MessageDialog(
            transient_for=self,
            flags=Gtk.DialogFlags.MODAL,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.NONE,
            text=(
                "Eliminare il tempo precedente non classificato?"
                if row["unclassified"]
                else "Eliminare questa voce?"
            ),
        )
        confirm.format_secondary_text(
            "Il tempo verrà sottratto dal totale di lavoro della giornata e il saldo ore sarà ricalcolato."
        )
        confirm.add_button("Annulla", Gtk.ResponseType.CANCEL)
        confirm.add_button("Elimina", Gtk.ResponseType.OK)
        response = confirm.run()
        confirm.destroy()
        if response != Gtk.ResponseType.OK:
            return
        if row["unclassified"]:
            self.app.delete_unclassified_time(self.selected_day)
        else:
            self.app.delete_manual_activity(
                self.selected_day,
                row["activity"],
                row["project"],
            )
        self.refresh()

    def _show_summary(self) -> None:
        if self.markdown_window and self.markdown_window.get_visible():
            self.markdown_window.destroy()
        self.markdown_window = DaySummaryWindow(self.app, self.selected_day, self)

    def _show_month_overtime(self) -> None:
        markdown_text = self.app.build_month_overtime_markdown(
            self.selected_day.year,
            self.selected_day.month,
        )
        if self.markdown_window and self.markdown_window.get_visible():
            self.markdown_window.destroy()
        self.markdown_window = MarkdownPreviewWindow(self, markdown_text)

    def refresh(self, reload_days: bool = True) -> None:
        if reload_days:
            self._reload_day_combo()
        stats = self.app._history_day_stats(self.selected_day)
        self.date_label.set_text(self.selected_day.strftime("%A %d/%m/%Y").capitalize())
        work = self.app._format_effective_minutes(stats.get("work_seconds", 0))
        pause = self.app._format_effective_minutes(stats.get("break_seconds", 0))
        credited_pause_seconds = self.app.credited_break_for_day_seconds(self.selected_day, stats)
        credited_pause = self.app._format_effective_minutes(credited_pause_seconds)
        counted = self.app._format_effective_minutes(self.app.daily_counted_seconds(self.selected_day))
        target = self.app._format_effective_minutes(self.app._daily_target_seconds_for(self.selected_day))
        remaining = self.app._format_effective_minutes(self.app.daily_remaining_seconds(self.selected_day))
        balance_before_seconds = self.app.time_balance_before_day_seconds(self.selected_day)
        if bool(stats.get("day_closed", False)):
            balance_after_seconds = self.app.active_time_balance_seconds(self.selected_day)
        else:
            balance_after_seconds = self.app.projected_time_balance_for_day_seconds(self.selected_day)
        balance_before = format_signed_hours_minutes(balance_before_seconds)
        balance_after = format_signed_hours_minutes(balance_after_seconds)
        day_overtime = self.app._format_effective_minutes(stats.get("overtime_seconds", 0))
        special_extra_seconds = self.app.special_day_extra_seconds(self.selected_day)
        regular_day_extra_seconds = self.app.regular_day_extra_seconds(self.selected_day)
        total_day_extra_seconds = self.app.total_extra_for_day_seconds(self.selected_day)
        special_extra = self.app._format_effective_minutes(special_extra_seconds)
        regular_day_extra = self.app._format_effective_minutes(regular_day_extra_seconds)
        total_day_extra = self.app._format_effective_minutes(total_day_extra_seconds)
        week_counted = self.app._format_effective_minutes(
            self.app.regular_week_counted_seconds(self.selected_day)
        )
        week_target = self.app._format_effective_minutes(
            self.app._weekly_target_seconds_for(self.selected_day)
        )
        month_overtime = self.app._format_effective_minutes(
            self.app.month_overtime_seconds(self.selected_day.year, self.selected_day.month)
        )
        month_extra = self.app._format_effective_minutes(
            self.app.month_extra_seconds(self.selected_day.year, self.selected_day.month)
        )
        month_special_extra = self.app._format_effective_minutes(
            self.app.month_special_extra_seconds(self.selected_day.year, self.selected_day.month)
        )
        month_regular_extra = self.app._format_effective_minutes(
            self.app.month_regular_extra_seconds(self.selected_day.year, self.selected_day.month)
        )
        month_closed_balance_extra = self.app._format_effective_minutes(
            self.app.closed_balance_extra_seconds(self.selected_day.year, self.selected_day.month)
        )
        closure_date = self.app._extra_closure_date(self.selected_day.year, self.selected_day.month)
        previous_year, previous_month = self.app.previous_month(
            self.selected_day.year, self.selected_day.month
        )
        previous_overtime = self.app._format_effective_minutes(
            self.app.month_overtime_seconds(previous_year, previous_month)
        )
        previous_extra = self.app._format_effective_minutes(
            self.app.month_extra_seconds(previous_year, previous_month)
        )
        current_month_label = (
            f"{ITALIAN_MONTH_NAMES[self.selected_day.month - 1]} {self.selected_day.year}"
        )
        previous_month_label = f"{ITALIAN_MONTH_NAMES[previous_month - 1]} {previous_year}"
        if self.app._is_special_workday(self.selected_day, stats):
            objective_line = (
                f"Giornata EXTRA: {self.app._special_workday_label(self.selected_day, stats)}    •    "
                f"EXTRA festivo/ferie: {special_extra}"
            )
        elif self.app.day_has_regular_target(self.selected_day):
            objective_line = (
                f"Tempo utile per l’obiettivo: {counted} / {target}    •    Mancano: {remaining}    •    "
                f"Pausa conteggiata nelle ore: {credited_pause}\n"
                f"Saldo iniziale: {balance_before}    •    Saldo dopo la giornata: {balance_after}    •    "
                f"Scelta di chiusura: {str(stats.get('close_choice', '')).strip() or 'non ancora effettuata'}"
            )
        else:
            objective_line = "Nessun obiettivo ordinario previsto per questa giornata"

        self.totals_label.set_text(
            f"Lavoro effettivo: {work}    •    Pause effettive: {pause}    •    "
            f"Lavoro oltre fascia: {day_overtime} (solo informativo)\n"
            f"{objective_line}\n"
            f"Settimana ordinaria: {week_counted} / {week_target}\n"
            f"EXTRA oltre obiettivo giornaliero: {regular_day_extra}    •    "
            f"EXTRA festivo/non lavorativo: {special_extra}\n"
            f"EXTRA totale del giorno: {total_day_extra}    •    EXTRA {current_month_label}: {month_extra}    •    "
            f"di cui oltre obiettivo: {month_regular_extra}    •    di cui festivi/ferie: {month_special_extra}\n"
            f"Lavoro oltre fascia {current_month_label}: {month_overtime} (solo informativo)    •    "
            f"EXTRA mese precedente ({previous_month_label}, solo confronto): {previous_extra}    •    "
            f"Lavoro oltre fascia precedente: {previous_overtime}\n"
            f"Saldo ore attivo: {format_signed_hours_minutes(self.app.active_time_balance_seconds())}    •    "
            f"Credito saldo chiuso: {month_closed_balance_extra} (non sommato agli EXTRA)    •    "
            f"Prossima/prevista chiusura: {closure_date.strftime('%d/%m/%Y')}"
        )
        self.store.clear()
        rows = self.app._activity_totals_for(self.selected_day, include_unclassified=True)
        for item in rows:
            seconds = int(item.get("work_seconds", 0))
            unclassified = bool(item.get("unclassified", False))
            editable = bool(str(item.get("text", "")).strip()) or unclassified
            project = str(item.get("project", ""))
            activity = str(item.get("text", "")) or "Tempo non classificato"
            self.store.append(
                [
                    self.app._activity_display_name(project, activity),
                    project,
                    activity,
                    self.app._format_effective_minutes(seconds),
                    seconds,
                    editable,
                    unclassified,
                ]
            )
        self.tree.set_tooltip_text("Seleziona o fai doppio clic per modificare progetto, attività e durata")


class ClockOverlay(Gtk.Window):
    def __init__(self):
        super().__init__(title="Work timer")
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_skip_taskbar_hint(True)
        self.set_keep_above(True)
        self.set_type_hint(Gdk.WindowTypeHint.NOTIFICATION)
        self.set_app_paintable(True)
        self.opacity_toggle = False

        self.label = Gtk.Label(label="")
        self.label.get_style_context().add_class("wb-clock")
        self.add(self.label)
        self.hide()

    def update(self, text: str, low: float, high: float) -> None:
        self.label.set_text(text)
        self.opacity_toggle = not self.opacity_toggle
        self.set_opacity(high if self.opacity_toggle else low)
        if not self.get_visible():
            self.show_all()
        self._move_top_right()

    def _move_top_right(self) -> None:
        # Wayland può limitare il posizionamento assoluto: in quel caso il compositor decide.
        display = Gdk.Display.get_default()
        if not display:
            return
        monitor = display.get_primary_monitor() or display.get_monitor(0)
        if not monitor:
            return
        geo = monitor.get_geometry()
        self.resize(150, 34)
        self.move(geo.x + geo.width - 170, geo.y + 18)


class BreakCountdown(Gtk.Window):
    def __init__(self, app: "WorkBreakApp"):
        super().__init__(title="Pausa in corso")
        self.app = app
        self.set_default_size(460, 260)
        self.set_position(Gtk.WindowPosition.CENTER_ALWAYS)
        self.set_keep_above(True)
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_type_hint(Gdk.WindowTypeHint.DIALOG)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_border_width(28)
        box.get_style_context().add_class("wb-card")
        self.add(box)

        title = Gtk.Label(label="Pausa attiva")
        title.get_style_context().add_class("wb-title")
        box.pack_start(title, False, False, 0)

        self.timer = Gtk.Label(label="05:00")
        self.timer.get_style_context().add_class("wb-countdown")
        box.pack_start(self.timer, True, True, 0)

        hint = Gtk.Label(label="Alzati, guarda lontano, respira e muoviti un po'.")
        hint.get_style_context().add_class("wb-body")
        hint.set_line_wrap(True)
        hint.set_justify(Gtk.Justification.CENTER)
        box.pack_start(hint, False, False, 0)

        self.show_all()
        self.present()

    def update(self, seconds_left: int) -> None:
        self.timer.set_text(format_mmss(seconds_left))


class MiddayRecoveryWindow(Gtk.Window):
    def __init__(self, app: "WorkBreakApp"):
        super().__init__(title="Recupero pausa mattutina")
        self.app = app
        self.set_default_size(560, 320)
        self.set_position(Gtk.WindowPosition.CENTER_ALWAYS)
        self.set_keep_above(True)
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_type_hint(Gdk.WindowTypeHint.DIALOG)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_border_width(28)
        box.get_style_context().add_class("wb-card")
        self.add(box)

        title = Gtk.Label(label="Recupero della pausa mattutina")
        title.get_style_context().add_class("wb-title")
        title.set_line_wrap(True)
        title.set_justify(Gtk.Justification.CENTER)
        box.pack_start(title, False, False, 0)

        self.timer = Gtk.Label(label="00:00")
        self.timer.get_style_context().add_class("wb-countdown")
        box.pack_start(self.timer, True, True, 0)

        self.hint = Gtk.Label(
            label="Il lavoro oltre l’orario mattutino sposta in avanti il rientro. "
            "Puoi interrompere il recupero e ricominciare quando vuoi."
        )
        self.hint.get_style_context().add_class("wb-body")
        self.hint.set_line_wrap(True)
        self.hint.set_justify(Gtk.Justification.CENTER)
        box.pack_start(self.hint, False, False, 0)

        button = Gtk.Button(label="Interrompi e ricomincia a lavorare")
        button.set_size_request(320, 52)
        button.connect("clicked", lambda *_: app.start_afternoon_from_recovery())
        box.pack_start(button, False, False, 0)

        self.show_all()
        place_on_active_monitor(self, 560, 320)
        self.present()

    def update(
        self,
        seconds_left: int,
        overrun_seconds: int = 0,
        started_late: bool = False,
    ) -> None:
        seconds_left = max(0, int(seconds_left))
        overrun_seconds = max(0, int(overrun_seconds))
        if overrun_seconds > 0:
            self.timer.set_text(format_negative_countdown(overrun_seconds))
            self.hint.set_text(
                "La pausa prevista è terminata e stai sforando da "
                f"{format_mmss(overrun_seconds)}. Premi il pulsante quando riprendi a lavorare."
            )
        elif seconds_left <= 0:
            self.timer.set_text("00:00")
            self.hint.set_text(
                "La pausa prevista è terminata. Se non riprendi ora, il timer inizierà a contare in negativo."
            )
        else:
            self.timer.set_text(format_mmss(seconds_left))
            if started_late:
                self.hint.set_text(
                    "Hai iniziato la pausa dopo la fine della mattina: il rientro è stato spostato "
                    "per garantirti l’intera pausa prevista. Puoi interromperla quando vuoi."
                )
            else:
                self.hint.set_text(
                    "Il countdown termina all’orario previsto di rientro. Se continui la pausa, "
                    "proseguirà in negativo finché non confermi di aver ripreso."
                )


class DailyCompensationWindow(Gtk.Window):
    def __init__(self, app: "WorkBreakApp"):
        super().__init__(title="Compensazione ore")
        self.app = app
        self.set_default_size(580, 330)
        self.set_position(Gtk.WindowPosition.CENTER_ALWAYS)
        self.set_keep_above(True)
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_type_hint(Gdk.WindowTypeHint.DIALOG)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_border_width(28)
        box.get_style_context().add_class("wb-card")
        self.add(box)

        title = Gtk.Label(label="Compensazione post chiusura")
        title.get_style_context().add_class("wb-title")
        title.set_line_wrap(True)
        title.set_justify(Gtk.Justification.CENTER)
        box.pack_start(title, False, False, 0)

        self.timer = Gtk.Label(label="00:00")
        self.timer.get_style_context().add_class("wb-countdown")
        box.pack_start(self.timer, True, True, 0)

        self.hint = Gtk.Label(
            label="Il lavoro continua a essere attribuito all’attività corrente finché il saldo mancante non arriva a zero."
        )
        self.hint.get_style_context().add_class("wb-body")
        self.hint.set_line_wrap(True)
        self.hint.set_justify(Gtk.Justification.CENTER)
        box.pack_start(self.hint, False, False, 0)

        button = Gtk.Button(label="Concludi definitivamente adesso")
        button.set_tooltip_text("Chiude subito la giornata e riporta soltanto il tempo ancora mancante")
        button.set_size_request(330, 52)
        button.connect("clicked", lambda *_: app.finish_daily_compensation_now())
        box.pack_start(button, False, False, 0)

        self.show_all()
        place_on_active_monitor(self, 580, 330)
        self.present()

    def update(self, seconds_left: int) -> None:
        self.timer.set_text(format_signed_hours_minutes(max(0, seconds_left)))
        if seconds_left <= 0:
            self.hint.set_text("Saldo ore compensato. La giornata viene chiusa automaticamente.")



class DayOffEntryDialog(Gtk.Dialog):
    def __init__(self, parent: Gtk.Window, title: str, entry: Optional[dict] = None):
        super().__init__(
            title=title,
            transient_for=parent,
            flags=Gtk.DialogFlags.MODAL,
        )
        self.add_button("Annulla", Gtk.ResponseType.CANCEL)
        self.add_button("Salva", Gtk.ResponseType.OK)
        self.set_default_size(700, 520)
        self.set_border_width(12)

        normalized = normalize_day_off_entry(entry or {})
        today = dt.date.today()
        start_day = dt.date.fromisoformat(normalized["start"]) if normalized else today
        end_day = dt.date.fromisoformat(normalized["end"]) if normalized else today

        content = self.get_content_area()
        content.set_spacing(10)

        form = Gtk.Grid(column_spacing=12, row_spacing=10)
        content.pack_start(form, False, False, 0)

        kind_label = Gtk.Label(label="Tipo")
        kind_label.set_xalign(0)
        form.attach(kind_label, 0, 0, 1, 1)
        self.kind = Gtk.ComboBoxText()
        self.kind.append("vacation", "Ferie / assenza")
        self.kind.append("holiday", "Festività personalizzata")
        self.kind.append("workday", "Giornata lavorativa straordinaria")
        self.kind.set_active_id(normalized["kind"] if normalized else "vacation")
        form.attach(self.kind, 1, 0, 1, 1)

        description_label = Gtk.Label(label="Descrizione")
        description_label.set_xalign(0)
        form.attach(description_label, 0, 1, 1, 1)
        self.description = Gtk.Entry()
        self.description.set_placeholder_text("Esempio: Ferie estive")
        self.description.set_text(normalized["label"] if normalized else "")
        form.attach(self.description, 1, 1, 1, 1)

        self.recurring = Gtk.CheckButton(
            label="Ripeti ogni anno nelle stesse date"
        )
        self.recurring.set_active(bool(normalized and normalized["recurring"]))
        form.attach(self.recurring, 0, 2, 2, 1)

        calendars = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        content.pack_start(calendars, True, True, 0)

        self.start_calendar = Gtk.Calendar()
        self.end_calendar = Gtk.Calendar()
        self._select_calendar_day(self.start_calendar, start_day)
        self._select_calendar_day(self.end_calendar, end_day)

        start_frame = Gtk.Frame(label="Dal giorno")
        start_frame.set_border_width(6)
        start_frame.add(self.start_calendar)
        calendars.pack_start(start_frame, True, True, 0)

        end_frame = Gtk.Frame(label="Al giorno (anche uguale)")
        end_frame.set_border_width(6)
        end_frame.add(self.end_calendar)
        calendars.pack_start(end_frame, True, True, 0)

        note = Gtk.Label(
            label=(
                "Per un solo giorno seleziona la stessa data in entrambi i calendari. "
                "Le ferie non ricorrenti restano legate all’anno scelto; le festività e le "
                "giornate lavorative straordinarie ricorrenti vengono riconosciute automaticamente "
                "anche negli anni successivi."
            )
        )
        note.set_xalign(0)
        note.set_line_wrap(True)
        content.pack_start(note, False, False, 0)
        self.show_all()

    @staticmethod
    def _select_calendar_day(calendar: Gtk.Calendar, day: dt.date) -> None:
        calendar.select_month(day.month - 1, day.year)
        calendar.select_day(day.day)

    @staticmethod
    def _calendar_day(calendar: Gtk.Calendar) -> dt.date:
        year, month_zero_based, day = calendar.get_date()
        return dt.date(int(year), int(month_zero_based) + 1, int(day))

    def values(self) -> Optional[dict]:
        start = self._calendar_day(self.start_calendar)
        end = self._calendar_day(self.end_calendar)
        if end < start:
            start, end = end, start
        if (end - start).days > 366:
            return None
        kind = self.kind.get_active_id() or "vacation"
        label = self.description.get_text().strip()
        if not label:
            default_labels = {
                "vacation": "Ferie",
                "holiday": "Festività personalizzata",
                "workday": "Giornata lavorativa straordinaria",
            }
            label = default_labels.get(kind, "Ferie")
        return {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "label": label,
            "recurring": self.recurring.get_active(),
            "kind": kind,
        }


class DayOffManagerWindow(Gtk.Window):
    def __init__(self, app: "WorkBreakApp"):
        super().__init__(title="Ferie, festività e giornate extra")
        self.app = app
        self.persisted_settings = Settings.load()
        self.set_default_size(820, 520)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_border_width(16)
        self.connect("destroy", self._on_destroy)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.add(outer)

        title = Gtk.Label(label="Ferie, festività e giornate lavorative extra")
        title.set_xalign(0)
        title.modify_font(Pango.FontDescription("Sans Bold 18"))
        outer.pack_start(title, False, False, 0)

        info = Gtk.Label(
            label=(
                "Aggiungi singoli giorni o intervalli. Puoi anche autorizzare una giornata "
                "festiva, di ferie o normalmente non lavorativa: tutte le ore svolte in quel "
                "giorno saranno conteggiate separatamente come EXTRA. Le modifiche al calendario "
                "sono applicate subito, senza interrompere il timer corrente."
            )
        )
        info.set_xalign(0)
        info.set_line_wrap(True)
        outer.pack_start(info, False, False, 0)

        # periodo, descrizione, tipo, ricorrenza, start, end, recurring, kind
        self.store = Gtk.ListStore(str, str, str, str, str, str, bool, str)
        self.tree = Gtk.TreeView(model=self.store)
        self.tree.connect("row-activated", lambda *_: self._edit_selected())
        for title_text, index in (
            ("Periodo", 0),
            ("Descrizione", 1),
            ("Tipo", 2),
            ("Ricorrenza", 3),
        ):
            renderer = Gtk.CellRendererText()
            column = Gtk.TreeViewColumn(title_text, renderer, text=index)
            column.set_resizable(True)
            column.set_expand(index == 1)
            self.tree.append_column(column)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.add(self.tree)
        outer.pack_start(scroll, True, True, 0)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        outer.pack_start(actions, False, False, 0)

        add_button = Gtk.Button(label="Aggiungi data o giornata extra")
        add_button.connect("clicked", lambda *_: self._add_entry())
        actions.pack_start(add_button, False, False, 0)

        edit_button = Gtk.Button(label="Modifica selezionata")
        edit_button.connect("clicked", lambda *_: self._edit_selected())
        actions.pack_start(edit_button, False, False, 0)

        delete_button = Gtk.Button(label="Elimina selezionata")
        delete_button.connect("clicked", lambda *_: self._delete_selected())
        actions.pack_start(delete_button, False, False, 0)

        close_button = Gtk.Button(label="Chiudi")
        close_button.connect("clicked", lambda *_: self.destroy())
        actions.pack_end(close_button, False, False, 0)

        self.refresh()
        self.show_all()
        place_on_active_monitor(self, 820, 520)
        self.present()

    def _on_destroy(self, *_args) -> None:
        if self.app.day_off_window is self:
            self.app.day_off_window = None

    def _selected(self) -> Optional[dict]:
        model, tree_iter = self.tree.get_selection().get_selected()
        if tree_iter is None:
            return None
        return {
            "start": str(model[tree_iter][4]),
            "end": str(model[tree_iter][5]),
            "recurring": bool(model[tree_iter][6]),
            "kind": str(model[tree_iter][7]),
            "label": str(model[tree_iter][1]),
        }

    def _message(self, title: str, message: str) -> None:
        dialog = Gtk.MessageDialog(
            transient_for=self,
            flags=Gtk.DialogFlags.MODAL,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.OK,
            text=title,
        )
        dialog.format_secondary_text(message)
        dialog.run()
        dialog.destroy()

    def _open_editor(self, title: str, entry: Optional[dict] = None) -> Optional[dict]:
        dialog = DayOffEntryDialog(self, title, entry)
        response = dialog.run()
        values = dialog.values() if response == Gtk.ResponseType.OK else None
        dialog.destroy()
        if response == Gtk.ResponseType.OK and values is None:
            self._message("Intervallo troppo lungo", "L’intervallo massimo consentito è di 366 giorni.")
        return values

    def _save_entries(self, entries: list[dict]) -> None:
        persisted = Settings.load()
        persisted.custom_days_off = entries
        persisted.save()
        self.persisted_settings = persisted
        # Il calendario è l'unica impostazione strutturale applicata subito:
        # attendere il riavvio equivaleva a non registrare affatto le ferie.
        self.app.apply_calendar_settings(persisted)
        if self.app.settings_window and self.app.settings_window.get_visible():
            try:
                self.app.settings_window.edit_settings = persisted
                self.app.settings_window.holidays_count.set_text(
                    f"{len(persisted.custom_days_off)} date o intervalli personalizzati"
                )
                self.app.settings_window.save_status.set_text(
                    "Calendario salvato e applicato subito, senza interrompere "
                    "il timer corrente."
                )
            except Exception:
                pass
        self.refresh()

    def _add_entry(self) -> None:
        values = self._open_editor("Aggiungi data o giornata lavorativa extra")
        if values is None:
            return
        entries = list(self.persisted_settings.custom_days_off)
        entries.append(values)
        self._save_entries(entries)

    def _edit_selected(self) -> None:
        selected = self._selected()
        if selected is None:
            self._message("Nessuna selezione", "Seleziona prima una voce da modificare.")
            return
        values = self._open_editor("Modifica data o giornata lavorativa extra", selected)
        if values is None:
            return
        entries = list(self.persisted_settings.custom_days_off)
        for index, item in enumerate(entries):
            if normalize_day_off_entry(item) == normalize_day_off_entry(selected):
                entries[index] = values
                self._save_entries(entries)
                return
        self._message("Voce non trovata", "La voce è cambiata nel frattempo. Aggiorna e riprova.")

    def _delete_selected(self) -> None:
        selected = self._selected()
        if selected is None:
            self._message("Nessuna selezione", "Seleziona prima una voce da eliminare.")
            return
        confirm = Gtk.MessageDialog(
            transient_for=self,
            flags=Gtk.DialogFlags.MODAL,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.NONE,
            text="Eliminare questa data?",
        )
        if selected.get("kind") == "workday":
            confirm.format_secondary_text(
                "La data tornerà a essere esclusa se è festiva, di ferie o normalmente non lavorativa."
            )
        else:
            confirm.format_secondary_text(
                "La giornata tornerà a essere considerata lavorativa, se prevista dall’orario."
            )
        confirm.add_button("Annulla", Gtk.ResponseType.CANCEL)
        confirm.add_button("Elimina", Gtk.ResponseType.OK)
        response = confirm.run()
        confirm.destroy()
        if response != Gtk.ResponseType.OK:
            return
        normalized_selected = normalize_day_off_entry(selected)
        entries = [
            item
            for item in self.persisted_settings.custom_days_off
            if normalize_day_off_entry(item) != normalized_selected
        ]
        self._save_entries(entries)

    def refresh(self) -> None:
        self.store.clear()
        for entry in self.persisted_settings.custom_days_off:
            normalized = normalize_day_off_entry(entry)
            if normalized is None:
                continue
            start = dt.date.fromisoformat(normalized["start"])
            end = dt.date.fromisoformat(normalized["end"])
            if normalized["recurring"]:
                if start == end:
                    period = start.strftime("%d/%m")
                else:
                    period = f"{start.strftime('%d/%m')} – {end.strftime('%d/%m')}"
            elif start == end:
                period = start.strftime("%d/%m/%Y")
            else:
                period = f"{start.strftime('%d/%m/%Y')} – {end.strftime('%d/%m/%Y')}"
            kind_labels = {
                "vacation": "Ferie / assenza",
                "holiday": "Festività",
                "workday": "Lavorativa EXTRA",
            }
            kind_label = kind_labels.get(normalized["kind"], "Ferie / assenza")
            recurrence_label = "Ogni anno" if normalized["recurring"] else "Solo una volta"
            self.store.append(
                [
                    period,
                    normalized["label"],
                    kind_label,
                    recurrence_label,
                    normalized["start"],
                    normalized["end"],
                    normalized["recurring"],
                    normalized["kind"],
                ]
            )


class SettingsWindow(Gtk.Window):
    RESTART_FIELDS = (
        "work_minutes",
        "break_minutes",
        "regular_pause_credit_minutes",
        "daily_pause_extra_credit_minutes",
        "daily_target_hours",
        "warning_seconds",
        "overtime_reminder_minutes",
        "extra_closure_day",
        "extra_closure_weekday",
        "active_days",
        "morning_start",
        "morning_end",
        "afternoon_start",
        "afternoon_end",
        "skip_italian_holidays",
        "local_holidays",
        # custom_days_off non è più qui: ferie e giornate extra sono applicate
        # subito da apply_calendar_settings().
    )

    IMMEDIATE_FIELDS = (
        "audio_enabled",
        "timer_end_sound",
        "beep_volume",
        "beep_count",
        "beep_interval_seconds",
        "markdown_include_task_times",
        "slack_call_tracking_enabled",
        "slack_call_detection_interval_seconds",
        "slack_call_end_retention_seconds",
        "slack_call_default_project",
        "slack_call_default_activity",
        "manual_call_default_activity",
        "slack_call_ask_description",
        "slack_call_detect_caller_name",
        "slack_call_caller_notification_retention_seconds",
    )

    def __init__(self, app: "WorkBreakApp"):
        super().__init__(title="Impostazioni WorkBreak Guard")
        self.app = app
        # Mostra sempre i valori già salvati su disco. Durante l'esecuzione le
        # impostazioni strutturali possono essere diverse da quelle attive,
        # perché vengono applicate soltanto al prossimo avvio.
        self.edit_settings = Settings.load()
        screen = Gdk.Screen.get_default()
        available_width = screen.get_width() - 100 if screen else 720
        available_height = screen.get_height() - 100 if screen else 760
        self.set_default_size(
            max(560, min(760, available_width)),
            max(420, min(820, available_height)),
        )
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_border_width(18)
        self.set_keep_above(False)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.add(outer)

        title = Gtk.Label(label="Impostazioni pause")
        title.set_xalign(0)
        title.modify_font(Pango.FontDescription("Sans Bold 18"))
        outer.pack_start(title, False, False, 0)

        apply_notice = Gtk.Label(
            label=(
                "Le voci contrassegnate con ↻ vengono salvate senza interrompere il lavoro "
                "e saranno applicate al prossimo avvio del programma."
            )
        )
        apply_notice.set_xalign(0)
        apply_notice.set_line_wrap(True)
        outer.pack_start(apply_notice, False, False, 0)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_shadow_type(Gtk.ShadowType.IN)
        outer.pack_start(scrolled, True, True, 0)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        content.set_border_width(10)
        scrolled.add_with_viewport(content)

        actions_frame = Gtk.Frame(label="Azioni programma")
        actions_grid = Gtk.Grid(column_spacing=10, row_spacing=10)
        actions_grid.set_column_homogeneous(True)
        actions_grid.set_border_width(10)
        actions_frame.add(actions_grid)
        content.pack_start(actions_frame, False, False, 0)

        reset_now = Gtk.Button(label="Resetta e comincia adesso")
        reset_now.connect("clicked", lambda *_: app.reset_and_start_now())
        actions_grid.attach(reset_now, 0, 0, 1, 1)

        activities = Gtk.Button(label="Attività e tempi")
        activities.connect("clicked", lambda *_: app.show_activity_summary())
        actions_grid.attach(activities, 1, 0, 1, 1)

        day_offs = Gtk.Button(label="Ferie, festività e giornate EXTRA")
        day_offs.connect("clicked", lambda *_: app.show_day_off_manager())
        actions_grid.attach(day_offs, 0, 1, 1, 1)

        show_control = Gtk.Button(label="Mostra controllo")
        show_control.connect("clicked", lambda *_: app.show_control())
        actions_grid.attach(show_control, 1, 1, 1, 1)

        backup_frame = Gtk.Frame(label="Backup dati locale e Google Drive")
        backup_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9)
        backup_box.set_border_width(10)
        backup_frame.add(backup_box)
        content.pack_start(backup_frame, False, False, 0)

        backup_intro = Gtk.Label(
            label=(
                "Il backup locale funziona senza account Google. Se configuri anche "
                "Google Drive, lo stesso JSON viene salvato in entrambe le destinazioni."
            )
        )
        backup_intro.set_xalign(0)
        backup_intro.set_line_wrap(True)
        backup_box.pack_start(backup_intro, False, False, 0)

        self.local_backup_enabled = Gtk.CheckButton(
            label="Crea sempre anche una copia locale"
        )
        self.local_backup_enabled.set_active(
            self.edit_settings.local_backup_enabled
        )
        self.local_backup_enabled.connect(
            "toggled", self._local_backup_enabled_changed
        )
        backup_box.pack_start(self.local_backup_enabled, False, False, 0)

        self.local_backup_status = Gtk.Label(label="")
        self.local_backup_status.set_xalign(0)
        self.local_backup_status.set_line_wrap(True)
        self.local_backup_status.set_selectable(True)
        backup_box.pack_start(self.local_backup_status, False, False, 0)

        local_buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.local_backup_choose = Gtk.Button(label="Scegli cartella locale")
        self.local_backup_choose.connect(
            "clicked", lambda *_: self.app.configure_local_backup_folder(self)
        )
        local_buttons.pack_start(self.local_backup_choose, False, False, 0)
        backup_box.pack_start(local_buttons, False, False, 0)

        backup_schedule = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        schedule_label = Gtk.Label(label="Frequenza automatica")
        schedule_label.set_xalign(0)
        backup_schedule.pack_start(schedule_label, False, False, 0)
        self.backup_frequency = Gtk.ComboBoxText()
        self.backup_frequency.append("off", "Disattivata")
        self.backup_frequency.append(
            "daily", "Ogni giorno all'apertura mattutina"
        )
        self.backup_frequency.append(
            "monthly", "Ogni mese alla prima apertura"
        )
        self.backup_frequency.set_active_id(
            self.edit_settings.google_drive_backup_frequency
        )
        self.backup_frequency.connect(
            "changed", self._backup_frequency_changed
        )
        backup_schedule.pack_start(self.backup_frequency, True, True, 0)
        backup_box.pack_start(backup_schedule, False, False, 0)

        self.backup_schedule_info = Gtk.Label(label="")
        self.backup_schedule_info.set_xalign(0)
        self.backup_schedule_info.set_line_wrap(True)
        backup_box.pack_start(self.backup_schedule_info, False, False, 0)

        separator = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        backup_box.pack_start(separator, False, False, 2)

        google_title = Gtk.Label(label="Seconda copia opzionale su Google Drive")
        google_title.set_xalign(0)
        google_title.modify_font(Pango.FontDescription("Sans Bold 10"))
        backup_box.pack_start(google_title, False, False, 0)

        google_help = Gtk.Label(
            label=(
                "Premi Configura e scegli soltanto l’account Google già collegato. "
                "Non viene sincronizzata una cartella: sul Drive viene creato e "
                f"aggiornato esclusivamente il file {GOOGLE_DRIVE_BACKUP_FILENAME}."
            )
        )
        google_help.set_xalign(0)
        google_help.set_line_wrap(True)
        backup_box.pack_start(google_help, False, False, 0)

        self.google_backup_status = Gtk.Label(label="")
        self.google_backup_status.set_xalign(0)
        self.google_backup_status.set_line_wrap(True)
        backup_box.pack_start(self.google_backup_status, False, False, 0)

        self.google_backup_folder = Gtk.Label(label="")
        self.google_backup_folder.set_xalign(0)
        self.google_backup_folder.set_line_wrap(True)
        self.google_backup_folder.set_selectable(True)
        backup_box.pack_start(self.google_backup_folder, False, False, 0)

        google_buttons = Gtk.Grid(column_spacing=8, row_spacing=8)
        google_buttons.set_column_homogeneous(True)
        backup_box.pack_start(google_buttons, False, False, 0)

        self.google_backup_configure = Gtk.Button(
            label="Configura backup su Google Drive"
        )
        self.google_backup_configure.connect(
            "clicked", lambda *_: self.app.configure_google_drive_backup(self)
        )
        google_buttons.attach(self.google_backup_configure, 0, 0, 1, 1)

        self.google_account_settings = Gtk.Button(label="Gestisci account Google")
        self.google_account_settings.connect(
            "clicked", lambda *_: self.app.open_google_account_settings(self)
        )
        google_buttons.attach(self.google_account_settings, 1, 0, 1, 1)

        self.google_backup_disconnect = Gtk.Button(label="Scollega Google Drive")
        self.google_backup_disconnect.connect(
            "clicked", lambda *_: self.app.disconnect_google_drive_backup(self)
        )
        google_buttons.attach(self.google_backup_disconnect, 0, 1, 2, 1)

        action_buttons = Gtk.Grid(column_spacing=8, row_spacing=8)
        action_buttons.set_column_homogeneous(True)
        backup_box.pack_start(action_buttons, False, False, 0)

        self.backup_now = Gtk.Button(label="Esegui backup adesso")
        self.backup_now.connect(
            "clicked", lambda *_: self.app.backup_data_async(
                manual=True, parent=self, notify=True
            )
        )
        action_buttons.attach(self.backup_now, 0, 0, 2, 1)

        self.backup_restore = Gtk.Button(label="Ripristina da file")
        self.backup_restore.connect(
            "clicked", lambda *_: self.app.restore_from_backup(self)
        )
        action_buttons.attach(self.backup_restore, 0, 1, 1, 1)

        self.google_backup_restore = Gtk.Button(
            label="Ripristina dal file su Google Drive"
        )
        self.google_backup_restore.connect(
            "clicked",
            lambda *_: self.app.restore_from_google_drive_backup(self),
        )
        action_buttons.attach(self.google_backup_restore, 1, 1, 1, 1)

        slack_frame = Gtk.Frame(label="Modalità Call e rilevamento Slack")
        slack_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9)
        slack_box.set_border_width(10)
        slack_frame.add(slack_box)
        content.pack_start(slack_frame, False, False, 0)

        slack_help = Gtk.Label(
            label=(
                "Il rilevamento controlla il flusso microfono di Slack tramite "
                "PipeWire/PulseAudio. La richiesta appare dopo l'accettazione "
                "della Call, non durante lo squillo. Il nome del partecipante "
                "viene correlato dalla notifica desktop, quando Slack lo espone. "
                "Dal menu dell’icona puoi inoltre avviare e terminare una "
                "modalità Call manuale per telefono, Meet o altre occasioni."
            )
        )
        slack_help.set_xalign(0)
        slack_help.set_line_wrap(True)
        slack_box.pack_start(slack_help, False, False, 0)

        self.slack_call_tracking_enabled = Gtk.CheckButton(
            label="Rileva le Call Slack e proponi il timer dedicato"
        )
        self.slack_call_tracking_enabled.set_active(
            self.edit_settings.slack_call_tracking_enabled
        )
        slack_box.pack_start(self.slack_call_tracking_enabled, False, False, 0)

        slack_grid = Gtk.Grid(column_spacing=12, row_spacing=9)
        slack_box.pack_start(slack_grid, False, False, 0)
        self.slack_call_detection_interval_seconds = self._spin(
            self.edit_settings.slack_call_detection_interval_seconds, 1, 30
        )
        self.slack_call_end_retention_seconds = self._spin(
            self.edit_settings.slack_call_end_retention_seconds, 0, 60
        )
        self.slack_call_default_project = Gtk.Entry(
            text=self.edit_settings.slack_call_default_project
        )
        self.slack_call_default_activity = Gtk.Entry(
            text=self.edit_settings.slack_call_default_activity
        )
        self.manual_call_default_activity = Gtk.Entry(
            text=self.edit_settings.manual_call_default_activity
        )
        self.slack_call_caller_notification_retention_seconds = self._spin(
            self.edit_settings.slack_call_caller_notification_retention_seconds,
            15,
            600,
        )
        slack_row = 0
        slack_row = self._labeled(
            slack_grid, slack_row, "Intervallo controllo, secondi",
            self.slack_call_detection_interval_seconds
        )
        slack_row = self._labeled(
            slack_grid, slack_row, "Retention alla chiusura, secondi (massimo 60)",
            self.slack_call_end_retention_seconds
        )
        slack_row = self._labeled(
            slack_grid, slack_row, "Progetto predefinito",
            self.slack_call_default_project
        )
        slack_row = self._labeled(
            slack_grid, slack_row, "Nome attività Slack predefinito",
            self.slack_call_default_activity
        )
        slack_row = self._labeled(
            slack_grid, slack_row, "Nome attività Call manuale",
            self.manual_call_default_activity
        )
        slack_row = self._labeled(
            slack_grid,
            slack_row,
            "Validità nome chiamante da notifica, secondi",
            self.slack_call_caller_notification_retention_seconds,
        )

        self.slack_call_detect_caller_name = Gtk.CheckButton(
            label=(
                "Prova a recuperare il nome del chiamante dalle notifiche "
                "desktop di Slack"
            )
        )
        self.slack_call_detect_caller_name.set_active(
            self.edit_settings.slack_call_detect_caller_name
        )
        slack_box.pack_start(
            self.slack_call_detect_caller_name, False, False, 0
        )

        self.slack_call_ask_description = Gtk.CheckButton(
            label="Alla fine chiedi: ‘Di cosa avete parlato?’"
        )
        self.slack_call_ask_description.set_active(
            self.edit_settings.slack_call_ask_description
        )
        slack_box.pack_start(self.slack_call_ask_description, False, False, 0)

        slack_test = Gtk.Button(label="Verifica rilevamento Slack adesso")
        slack_test.connect(
            "clicked", lambda *_: self.app.test_slack_call_detection(self)
        )
        slack_box.pack_start(slack_test, False, False, 0)

        grid = Gtk.Grid(column_spacing=12, row_spacing=10)
        grid.set_column_homogeneous(False)
        content.pack_start(grid, False, False, 0)

        self.enabled = Gtk.CheckButton(
            label="Promemoria attivo (usa il pulsante in basso per disattivarlo o riattivarlo)"
        )
        self.enabled.set_active(app.settings.enabled)
        self.enabled.set_sensitive(False)
        grid.attach(self.enabled, 0, 0, 2, 1)

        self.audio = Gtk.CheckButton(label="Audio attivo, con volume lieve")
        self.audio.set_active(self.edit_settings.audio_enabled)
        grid.attach(self.audio, 0, 1, 2, 1)

        self.skip_holidays = Gtk.CheckButton(label="↻ Non contare le festività nazionali italiane")
        self.skip_holidays.set_active(self.edit_settings.skip_italian_holidays)
        grid.attach(self.skip_holidays, 0, 2, 2, 1)

        self.este_holiday = Gtk.CheckButton(label="↻ Includi Santa Tecla, patrona di Este — 23 settembre")
        self.este_holiday.set_active("este" in self.edit_settings.local_holidays)
        grid.attach(self.este_holiday, 0, 3, 2, 1)

        self.florence_holiday = Gtk.CheckButton(
            label="↻ Includi San Giovanni Battista, patrono di Firenze — 24 giugno"
        )
        self.florence_holiday.set_active("firenze" in self.edit_settings.local_holidays)
        grid.attach(self.florence_holiday, 0, 4, 2, 1)

        self.autostart_enabled = Gtk.CheckButton(label="Avvia automaticamente all'accesso")
        self.autostart_enabled.set_active(is_autostart_enabled())
        grid.attach(self.autostart_enabled, 0, 5, 2, 1)

        self.work_minutes = self._spin(self.edit_settings.work_minutes, 5, 240)
        self.break_minutes = self._spin(self.edit_settings.break_minutes, 1, 60)
        self.regular_pause_credit_minutes = self._spin(
            self.edit_settings.regular_pause_credit_minutes, 0, 60
        )
        self.daily_pause_extra_credit_minutes = self._spin(
            self.edit_settings.daily_pause_extra_credit_minutes, 0, 240
        )
        self.daily_target_hours = self._spin(self.edit_settings.daily_target_hours, 1, 24)
        self.warning_seconds = self._spin(self.edit_settings.warning_seconds, 5, 600)
        self.overtime_reminder_minutes = self._spin(self.edit_settings.overtime_reminder_minutes, 1, 120)
        self.extra_closure_day = self._spin(self.edit_settings.extra_closure_day, 1, 28)
        self.extra_closure_weekday = Gtk.ComboBoxText()
        for index, weekday_name in enumerate(
            ["Lunedì", "Martedì", "Mercoledì", "Giovedì", "Venerdì", "Sabato", "Domenica"]
        ):
            self.extra_closure_weekday.append(str(index), weekday_name)
        self.extra_closure_weekday.set_active_id(str(self.edit_settings.extra_closure_weekday))
        self.timer_end_sound = Gtk.ComboBoxText()
        for sound_id, sound_label in TIMER_END_SOUND_OPTIONS.items():
            self.timer_end_sound.append(sound_id, sound_label)
        self.timer_end_sound.set_active_id(self.edit_settings.timer_end_sound)
        timer_sound_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        timer_sound_box.pack_start(self.timer_end_sound, True, True, 0)
        preview_sound = Gtk.Button(label="Prova")
        preview_sound.connect("clicked", self._preview_timer_sound)
        timer_sound_box.pack_start(preview_sound, False, False, 0)
        self.timer_sound_box = timer_sound_box
        self.beep_count = self._spin(self.edit_settings.beep_count, 0, 20)
        self.beep_interval = self._spin(self.edit_settings.beep_interval_seconds, 5, 300)
        self.volume = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 30, 1)
        self.volume.set_value(int(self.edit_settings.beep_volume * 100))
        self.volume.set_digits(0)

        row = 6
        row = self._labeled(grid, row, "↻ Minuti lavoro", self.work_minutes)
        row = self._labeled(grid, row, "↻ Minuti pausa", self.break_minutes)
        row = self._labeled(
            grid,
            row,
            "↻ Quota pausa regolare ogni 2 ore, minuti",
            self.regular_pause_credit_minutes,
        )
        row = self._labeled(
            grid,
            row,
            "↻ Abbuono extra giornaliero pause, minuti",
            self.daily_pause_extra_credit_minutes,
        )
        row = self._labeled(grid, row, "↻ Tempo massimo per giornata, ore", self.daily_target_hours)
        row = self._labeled(grid, row, "↻ Tempo predefinito prima di 'Fermati subito', secondi", self.warning_seconds)
        row = self._labeled(
            grid,
            row,
            "↻ Promemoria lavoro oltre orario, minuti",
            self.overtime_reminder_minutes,
        )
        row = self._labeled(
            grid,
            row,
            "↻ Chiusura mensile EXTRA: giorno base del mese",
            self.extra_closure_day,
        )
        row = self._labeled(
            grid,
            row,
            "↻ Primo giorno uguale o successivo per la chiusura",
            self.extra_closure_weekday,
        )
        row = self._labeled(
            grid, row, "Suono alla scadenza dei timer", self.timer_sound_box
        )
        row = self._labeled(grid, row, "Numero beep in pausa", self.beep_count)
        row = self._labeled(grid, row, "Distanza beep, secondi", self.beep_interval)
        row = self._labeled(grid, row, "Volume beep 0-30%", self.volume)

        self.morning_start = Gtk.Entry(text=self.edit_settings.morning_start)
        self.morning_end = Gtk.Entry(text=self.edit_settings.morning_end)
        self.afternoon_start = Gtk.Entry(text=self.edit_settings.afternoon_start)
        self.afternoon_end = Gtk.Entry(text=self.edit_settings.afternoon_end)
        row = self._labeled(grid, row, "↻ Mattina inizio HH:MM", self.morning_start)
        row = self._labeled(grid, row, "↻ Mattina fine HH:MM", self.morning_end)
        row = self._labeled(grid, row, "↻ Pomeriggio inizio HH:MM", self.afternoon_start)
        row = self._labeled(grid, row, "↻ Pomeriggio fine HH:MM", self.afternoon_end)

        days_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.days = []
        for idx, name in enumerate(["L", "M", "M", "G", "V", "S", "D"]):
            chk = Gtk.CheckButton(label=name)
            chk.set_active(idx in self.edit_settings.active_days)
            self.days.append(chk)
            days_box.pack_start(chk, False, False, 0)
        row = self._labeled(grid, row, "↻ Giorni attivi", days_box)

        holidays_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.holidays_count = Gtk.Label(
            label=f"{len(self.edit_settings.custom_days_off)} date o intervalli personalizzati"
        )
        self.holidays_count.set_xalign(0)
        holidays_box.pack_start(self.holidays_count, True, True, 0)
        row = self._labeled(grid, row, "↻ Calendario e giornate EXTRA", holidays_box)

        self.markdown_include_task_times = Gtk.CheckButton(
            label="Mostra la durata accanto ai lavori nei riepiloghi dettagliati"
        )
        self.markdown_include_task_times.set_active(
            self.edit_settings.markdown_include_task_times
        )
        self.markdown_include_task_times.set_tooltip_text(
            "Se disattivata, i riepiloghi dettagliati elencano i lavori senza la "
            "durata. La scheda Lista lavori resta sempre completamente pulita."
        )
        grid.attach(self.markdown_include_task_times, 0, row, 2, 1)
        row += 1

        self.save_status = Gtk.Label(label="")
        self.save_status.set_xalign(0)
        self.save_status.set_line_wrap(True)
        outer.pack_start(self.save_status, False, False, 0)

        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        outer.pack_start(controls, False, False, 0)

        save = Gtk.Button(label="Salva")
        save.connect("clicked", self._save)
        controls.pack_start(save, False, False, 0)

        pause = Gtk.Button(label="Disattiva/Riattiva promemoria")
        pause.connect("clicked", lambda *_: app.toggle_enabled())
        controls.pack_start(pause, False, False, 0)

        start_break = Gtk.Button(label="Metti in pausa")
        start_break.connect("clicked", lambda *_: app.request_manual_pause())
        controls.pack_start(start_break, False, False, 0)

        close = Gtk.Button(label="Chiudi")
        close.connect("clicked", lambda *_: self.destroy())
        controls.pack_end(close, False, False, 0)

        self.refresh_backup_ui()
        self.show_all()

    def _backup_frequency_changed(self, *_args) -> None:
        frequency = self.backup_frequency.get_active_id() or "off"
        self.app.set_backup_frequency(frequency)
        self.refresh_backup_ui()

    def _local_backup_enabled_changed(self, *_args) -> None:
        self.app.set_local_backup_enabled(
            self.local_backup_enabled.get_active()
        )
        self.refresh_backup_ui()

    @staticmethod
    def _format_backup_time(value: str) -> str:
        if not value:
            return ""
        try:
            return dt.datetime.fromisoformat(value).astimezone().strftime(
                "%d/%m/%Y %H:%M"
            )
        except Exception:
            return value

    def refresh_backup_ui(self) -> None:
        settings = Settings.load()
        if (
            self.backup_frequency.get_active_id()
            != settings.google_drive_backup_frequency
        ):
            self.backup_frequency.handler_block_by_func(
                self._backup_frequency_changed
            )
            self.backup_frequency.set_active_id(
                settings.google_drive_backup_frequency
            )
            self.backup_frequency.handler_unblock_by_func(
                self._backup_frequency_changed
            )
        if self.local_backup_enabled.get_active() != settings.local_backup_enabled:
            self.local_backup_enabled.handler_block_by_func(
                self._local_backup_enabled_changed
            )
            self.local_backup_enabled.set_active(settings.local_backup_enabled)
            self.local_backup_enabled.handler_unblock_by_func(
                self._local_backup_enabled_changed
            )

        local_last = self._format_backup_time(
            settings.local_backup_last_success_at
        )
        local_folder = settings.local_backup_folder or str(DEFAULT_LOCAL_BACKUP_DIR)
        if not settings.local_backup_enabled:
            self.local_backup_status.set_text(
                f"Backup locale disattivato. Cartella predisposta: {local_folder}"
            )
        elif settings.local_backup_last_error:
            self.local_backup_status.set_text(
                "Copia locale attiva, ma l'ultima operazione ha avuto problemi: "
                + settings.local_backup_last_error
                + f"\nCartella: {local_folder}"
            )
        else:
            suffix = f" Ultimo backup: {local_last}." if local_last else ""
            self.local_backup_status.set_text(
                f"Copia locale attiva. Cartella: {local_folder}." + suffix
            )

        configured = bool(settings.google_drive_backup_folder_uri)
        if not configured:
            if settings.google_drive_backup_last_error:
                self.google_backup_status.set_text(
                    "Google Drive da configurare: "
                    + settings.google_drive_backup_last_error
                    + " I backup locali continuano a funzionare."
                )
            else:
                self.google_backup_status.set_text(
                    "Google Drive non configurato. I backup locali continuano a funzionare."
                )
            self.google_backup_folder.set_text("")
            self.google_backup_configure.set_label(
                "Configura account Google Drive"
            )
        elif settings.google_drive_backup_last_error:
            self.google_backup_status.set_text(
                "La copia locale resta valida. Problema Google Drive: "
                + settings.google_drive_backup_last_error
            )
            self.google_backup_folder.set_text(
                "Account Google: "
                + (
                    settings.google_drive_backup_folder_name
                    or settings.google_drive_backup_folder_uri
                )
                + f"\nFile remoto unico: {GOOGLE_DRIVE_BACKUP_FILENAME}"
            )
            self.google_backup_configure.set_label(
                "Cambia account Google Drive"
            )
        else:
            drive_last = self._format_backup_time(
                settings.google_drive_backup_last_success_at
            )
            suffix = f" Ultima copia: {drive_last}." if drive_last else ""
            self.google_backup_status.set_text(
                "File di backup Google Drive configurato." + suffix
            )
            self.google_backup_folder.set_text(
                "Account Google: "
                + (
                    settings.google_drive_backup_folder_name
                    or settings.google_drive_backup_folder_uri
                )
                + f"\nFile remoto unico: {GOOGLE_DRIVE_BACKUP_FILENAME}"
            )
            self.google_backup_configure.set_label(
                "Cambia account Google Drive"
            )

        frequency = settings.google_drive_backup_frequency
        destinations = []
        if settings.local_backup_enabled:
            destinations.append("locale")
        if configured:
            destinations.append("Google Drive")
        destination_text = (
            " e ".join(destinations) if destinations else "nessuna destinazione"
        )
        if frequency == "daily":
            self.backup_schedule_info.set_text(
                "Backup automatico giornaliero alle "
                f"{settings.morning_start} verso {destination_text}; se il programma "
                "viene aperto più tardi, parte alla prima apertura utile."
            )
        elif frequency == "monthly":
            self.backup_schedule_info.set_text(
                "Backup automatico alla prima apertura utile di ogni mese verso "
                f"{destination_text}."
            )
        else:
            self.backup_schedule_info.set_text(
                "Backup automatico disattivato; resta disponibile il backup manuale."
            )

        any_destination = settings.local_backup_enabled or configured
        self.backup_now.set_sensitive(any_destination)
        self.backup_restore.set_sensitive(True)
        self.google_backup_restore.set_sensitive(configured)
        self.google_backup_disconnect.set_sensitive(configured)
        self.local_backup_choose.set_sensitive(settings.local_backup_enabled)

    # Nome mantenuto per compatibilità con le chiamate già presenti.
    def refresh_google_drive_backup_ui(self) -> None:
        self.refresh_backup_ui()

    def _preview_timer_sound(self, *_args) -> None:
        sound_id = self.timer_end_sound.get_active_id() or "soft"
        self.app._play_sound(sound_id)

    def _spin(self, value: int, low: int, high: int) -> Gtk.SpinButton:
        adj = Gtk.Adjustment(value=value, lower=low, upper=high, step_increment=1, page_increment=5)
        spin = Gtk.SpinButton(adjustment=adj, climb_rate=1, digits=0)
        return spin

    def _labeled(self, grid: Gtk.Grid, row: int, text: str, widget: Gtk.Widget) -> int:
        label = Gtk.Label(label=text)
        label.set_xalign(0)
        grid.attach(label, 0, row, 1, 1)
        grid.attach(widget, 1, row, 1, 1)
        return row + 1

    def _save(self, *_args) -> None:
        if getattr(self.app, "_restored_data_pending_restart", False):
            return
        # Costruisce una copia destinata al file di configurazione senza
        # modificare la configurazione strutturale usata dal timer corrente.
        current = self.app.settings
        pending = Settings(**asdict(Settings.load()))
        pending.enabled = current.enabled
        pending.audio_enabled = self.audio.get_active()
        pending.skip_italian_holidays = self.skip_holidays.get_active()
        pending.local_holidays = []
        if self.este_holiday.get_active():
            pending.local_holidays.append("este")
        if self.florence_holiday.get_active():
            pending.local_holidays.append("firenze")
        pending.work_minutes = int(self.work_minutes.get_value())
        pending.break_minutes = int(self.break_minutes.get_value())
        pending.regular_pause_credit_minutes = int(
            self.regular_pause_credit_minutes.get_value()
        )
        pending.daily_pause_extra_credit_minutes = int(
            self.daily_pause_extra_credit_minutes.get_value()
        )
        pending.daily_target_hours = int(self.daily_target_hours.get_value())
        pending.warning_seconds = int(self.warning_seconds.get_value())
        pending.overtime_reminder_minutes = int(
            self.overtime_reminder_minutes.get_value()
        )
        pending.extra_closure_day = int(self.extra_closure_day.get_value())
        pending.markdown_include_task_times = (
            self.markdown_include_task_times.get_active()
        )
        pending.slack_call_tracking_enabled = (
            self.slack_call_tracking_enabled.get_active()
        )
        pending.slack_call_detection_interval_seconds = int(
            self.slack_call_detection_interval_seconds.get_value()
        )
        pending.slack_call_end_retention_seconds = int(
            self.slack_call_end_retention_seconds.get_value()
        )
        pending.slack_call_default_project = (
            self.slack_call_default_project.get_text().strip() or "Expomeeting"
        )
        pending.slack_call_default_activity = (
            self.slack_call_default_activity.get_text().strip() or "Call Slack"
        )
        pending.manual_call_default_activity = (
            self.manual_call_default_activity.get_text().strip() or "Call"
        )
        pending.slack_call_ask_description = (
            self.slack_call_ask_description.get_active()
        )
        pending.slack_call_detect_caller_name = (
            self.slack_call_detect_caller_name.get_active()
        )
        pending.slack_call_caller_notification_retention_seconds = int(
            self.slack_call_caller_notification_retention_seconds.get_value()
        )
        try:
            pending.extra_closure_weekday = int(
                self.extra_closure_weekday.get_active_id() or 0
            )
        except Exception:
            pending.extra_closure_weekday = 0
        pending.timer_end_sound = self.timer_end_sound.get_active_id() or "soft"
        pending.beep_count = int(self.beep_count.get_value())
        pending.beep_interval_seconds = int(self.beep_interval.get_value())
        pending.beep_volume = float(self.volume.get_value()) / 100.0
        pending.morning_start = self.morning_start.get_text()
        pending.morning_end = self.morning_end.get_text()
        pending.afternoon_start = self.afternoon_start.get_text()
        pending.afternoon_end = self.afternoon_end.get_text()
        pending.active_days = [
            idx for idx, chk in enumerate(self.days) if chk.get_active()
        ]
        pending.save()

        restart_required = any(
            getattr(current, field_name) != getattr(pending, field_name)
            for field_name in self.RESTART_FIELDS
        )

        # Solo le preferenze realmente innocue vengono applicate subito.
        # Non richiamare reload_schedule(), toggle_enabled() o metodi di reset:
        # salvare non deve mai alterare fase, residuo o attività corrente.
        for field_name in self.IMMEDIATE_FIELDS:
            setattr(current, field_name, getattr(pending, field_name))
        self.app._slack_settings_changed()

        set_autostart_enabled(self.autostart_enabled.get_active())
        self.enabled.set_active(current.enabled)
        self.app.update_indicator_menu()
        self.app._update_ui()

        if restart_required:
            self.save_status.set_text(
                "Salvato. Le modifiche contrassegnate con ↻ saranno applicate "
                "al prossimo avvio; il timer corrente continua senza interruzioni."
            )
        else:
            self.save_status.set_text(
                "Salvato. Le preferenze immediate sono state aggiornate senza "
                "interrompere il timer."
            )


class ControlWindow(Gtk.Window):
    def __init__(self, app: "WorkBreakApp"):
        super().__init__(title=APP_NAME)
        self.app = app
        self.set_default_size(560, 260)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_border_width(14)
        self.connect("delete-event", self._on_delete)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.add(box)
        self.status = Gtk.Label(label="")
        self.status.set_xalign(0)
        box.pack_start(self.status, True, True, 0)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.pack_start(row, False, False, 0)
        self.toggle_btn = Gtk.Button(label="Pausa")
        self.toggle_btn.connect("clicked", lambda *_: app.toggle_enabled())
        row.pack_start(self.toggle_btn, True, True, 0)
        settings = Gtk.Button(label="Impostazioni")
        settings.connect("clicked", lambda *_: app.show_settings())
        row.pack_start(settings, True, True, 0)
        quit_btn = Gtk.Button(label="Esci")
        quit_btn.connect("clicked", lambda *_: app.quit())
        row.pack_start(quit_btn, True, True, 0)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.pack_start(actions, False, False, 0)
        activities = Gtk.Button(label="Attività e tempi")
        activities.connect("clicked", lambda *_: app.show_activity_summary())
        actions.pack_start(activities, True, True, 0)
        reset_now = Gtk.Button(label="Resetta e comincia adesso")
        reset_now.connect("clicked", lambda *_: app.reset_and_start_now())
        actions.pack_start(reset_now, True, True, 0)

        manual_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.pack_start(manual_actions, False, False, 0)
        self.start_now_btn = Gtk.Button(label="Inizia a lavorare adesso")
        self.start_now_btn.connect("clicked", lambda *_: app.request_start_work_now())
        manual_actions.pack_start(self.start_now_btn, True, True, 0)
        self.manual_pause_btn = Gtk.Button(label="Pausa manuale…")
        self.manual_pause_btn.connect("clicked", lambda *_: app.request_manual_pause())
        manual_actions.pack_start(self.manual_pause_btn, True, True, 0)
        self.finish_day_btn = Gtk.Button(label="Termina giornata")
        self.finish_day_btn.connect("clicked", lambda *_: app.request_finish_day_early())
        manual_actions.pack_start(self.finish_day_btn, True, True, 0)

        self.overtime_stop_btn = Gtk.Button(label="")
        self.overtime_stop_btn.connect(
            "clicked", lambda *_: app.confirm_overtime_stop_now()
        )
        self.overtime_stop_btn.set_no_show_all(True)
        box.pack_start(self.overtime_stop_btn, False, False, 0)
        self.show_all()
        self.overtime_stop_btn.hide()

    def _on_delete(self, *_args) -> bool:
        self.hide()
        return True

    def update(self, text: str, enabled: bool) -> None:
        self.status.set_text(text)
        self.toggle_btn.set_label("Disattiva Promemoria" if enabled else "Riattiva promemoria")
        if self.app.in_midday_recovery:
            self.start_now_btn.set_label("Interrompi pausa e inizia")
        elif self.app.day_suspended:
            self.start_now_btn.set_label("Riprendi la giornata")
        else:
            self.start_now_btn.set_label("Inizia a lavorare adesso")
        self.start_now_btn.set_sensitive(
            enabled
            and (
                self.app.day_suspended
                or self.app.in_midday_recovery
                or self.app.current_session is None
                or self.app.waiting_session_start
                or self.app.manual_break
                or self.app.in_break
                or self.app.waiting_return
            )
        )
        self.manual_pause_btn.set_label(
            "Riprendi il lavoro"
            if self.app.manual_break or self.app.in_break or self.app.waiting_return
            else "Pausa manuale…"
        )
        self.manual_pause_btn.set_sensitive(
            enabled and self.app.current_session is not None and not self.app.day_suspended
        )
        overtime_flow_active = bool(
            self.app.in_overtime or self.app.waiting_session_end
        )
        self.finish_day_btn.set_sensitive(
            enabled
            and self.app.current_session is not None
            and not self.app.day_suspended
            and not self.app.waiting_session_start
            and not self.app.waiting_daily_close_choice
            and not self.app.in_midday_recovery
            and not overtime_flow_active
        )
        if enabled and overtime_flow_active:
            self.overtime_stop_btn.set_label(
                self.app.overtime_stop_action_label()
            )
            self.overtime_stop_btn.set_sensitive(True)
            self.overtime_stop_btn.show()
        else:
            self.overtime_stop_btn.hide()


class WorkBreakApp:
    def __init__(self):
        self.settings = Settings.load()
        self.work_remaining = self.settings.work_minutes * 60
        self.grace_remaining = 0
        self.break_remaining = 0
        self.break_elapsed = 0
        self.regular_break_credit_remaining = 0
        self.break_credit_eligible_seconds = 0
        self.break_planned_seconds = 0
        self.break_credited_seconds = 0
        self.return_overrun_seconds = 0
        self.waiting_session_start = False
        self.waiting_grace_choice = False
        self.waiting_break_start = False
        self.in_grace = False
        self.in_break = False
        self.waiting_return = False
        self.waiting_session_end = False
        self.in_overtime = False
        self.overtime_seconds = 0
        self.overtime_reminder_remaining = 0
        self.end_prompt_wait_seconds = 0
        self.end_prompt_unaccounted_seconds = 0
        self.end_prompt_is_reminder = False
        self.in_midday_recovery = False
        self.midday_recovery_remaining = 0
        self.midday_recovery_total = 0
        self.midday_recovery_overrun_seconds = 0
        self.midday_recovery_started_late = False
        self.afternoon_started_early = False
        self.waiting_daily_close_choice = False
        self.compensating_daily_balance = False
        self.compensation_remaining = 0
        self.compensation_day: Optional[dt.date] = None
        self.break_truncated_by_day_end = False
        self.manual_break = False
        self.manual_break_indefinite = False
        self.manual_schedule_override = False
        self.manual_open_ended_work = False
        self.day_suspended = False
        # Quando i promemoria vengono riattivati con “Continua”, il ciclo deve
        # conservare esattamente il residuo congelato senza essere ricappato
        # automaticamente all'orario di fine fascia.
        self.resume_preserves_cycle = False
        self.pending_manual_session: Optional[str] = None
        self.current_session: Optional[str] = None
        self.current_session_date: Optional[dt.date] = None
        self.current_activity = ""
        self.current_project = ""
        self.stats_save_counter = 0
        self.runtime_save_counter = 0
        # I campi di persistenza devono esistere prima delle migrazioni dello
        # storico, perché una riparazione all’avvio può salvare immediatamente.
        self._activity_save_idle_id = 0
        self._activity_save_pid = 0  # compatibilità diagnostica: non viene più usato os.fork()
        self._activity_save_pending = False
        self._activity_save_generation = 0
        self._activity_generation_file = CONFIG_DIR / "activity-log.generation"
        self._activity_save_lock = threading.Lock()
        self._activity_save_busy = False
        self._activity_save_pending_payload: Optional[tuple[int, object]] = None
        self._runtime_write_lock = threading.Lock()
        self._runtime_write_generation = 0
        self._runtime_write_busy = False
        self._runtime_write_pending: Optional[tuple[int, dict]] = None
        self.activity_log = self._load_activity_log()
        self._repair_orphaned_call_activities()
        self._finalize_unclosed_past_days()
        self._ensure_due_balance_settlements()

        self.warning_window: Optional[Gtk.Window] = None
        self.grace_choice_window: Optional[ChoiceAlertWindow] = None
        self.stop_window: Optional[Gtk.Window] = None
        self.return_window: Optional[Gtk.Window] = None
        self.session_window: Optional[ActivityPromptWindow] = None
        self.activity_window: Optional[ActivityPromptWindow] = None
        self.summary_window: Optional[ActivitySummaryWindow] = None
        self.day_markdown_window: Optional[DaySummaryWindow] = None
        self.day_off_window: Optional[DayOffManagerWindow] = None
        self.session_end_window: Optional[ChoiceAlertWindow] = None
        self.midday_recovery_window: Optional[MiddayRecoveryWindow] = None
        self.midday_break_window: Optional[Gtk.Window] = None
        self.post_call_overtime_window: Optional[Gtk.Window] = None
        self.daily_close_window: Optional[ChoiceAlertWindow] = None
        self.compensation_window: Optional[DailyCompensationWindow] = None
        self.manual_pause_window: Optional[ManualPauseWindow] = None
        self.regular_pause_window: Optional[RegularPauseWindow] = None
        self.reminder_reactivation_window: Optional[ChoiceAlertWindow] = None
        self.regular_pause_origin = "stop"
        # Mantenuti per compatibilità interna, ma i countdown non usano più popup.
        self.break_window: Optional[BreakCountdown] = None
        self.clock = ClockOverlay()
        self.clock.hide()
        self.settings_window: Optional[SettingsWindow] = None
        self.control_window: Optional[ControlWindow] = None
        self.indicator = None
        self.indicator_status_item: Optional[Gtk.MenuItem] = None
        self.indicator_toggle_item: Optional[Gtk.MenuItem] = None
        self.sound_files: dict[str, Path] = {}
        self.beep_file = self._build_sound_file("soft")
        self._backup_busy = False
        self._backup_state_lock = threading.Lock()
        self._google_drive_discovery_busy = False
        self._google_drive_probe_busy = False
        self._google_restore_busy = False
        self._gtk_thread_id = threading.get_ident()
        self._message_dialogs: list[Gtk.MessageDialog] = []
        self._next_balance_maintenance_monotonic = 0.0
        self._next_stale_grab_check_monotonic = 0.0
        self._cached_daily_progress_day: Optional[dt.date] = None
        self._cached_daily_progress_text = ""
        self._next_daily_progress_refresh_monotonic = 0.0
        self._cached_indicator_suffix_day: Optional[dt.date] = None
        self._cached_indicator_suffix = ""
        self._next_indicator_suffix_refresh_monotonic = 0.0
        self._ui_heartbeat_monotonic = time.monotonic()
        self._ui_watchdog_last_report_monotonic = 0.0
        self._ui_watchdog_stop = threading.Event()
        self._restored_data_pending_restart = False
        self._backup_attempted_targets: set[str] = set()
        self._backup_next_check_monotonic = 0.0

        self.slack_call_prompt_window: Optional[Gtk.Window] = None
        self.slack_call_description_windows: list[SlackCallDescriptionWindow] = []
        self.slack_call_tracking_active = False
        self.slack_call_manual_mode = False
        self.slack_call_stream_present = False
        self.slack_call_prompted_for_presence = False
        self.slack_call_end_missing_since: Optional[float] = None
        self.slack_call_end_missing_wall_at: Optional[dt.datetime] = None
        self.slack_call_id = ""
        self.slack_call_temp_activity = ""
        self.slack_call_project = ""
        self.slack_call_caller_name = ""
        self.slack_call_started_at: Optional[dt.datetime] = None
        self.slack_call_allocations: dict[str, int] = {}
        self.slack_call_last_detection_detail = ""
        self.slack_call_last_notification_detail = ""
        self.slack_call_pending_caller_name = ""
        self.slack_call_pending_caller_detected_at = 0.0
        self._slack_detection_busy = False
        self._slack_next_detection_monotonic = 0.0
        self._slack_notification_monitor_thread: Optional[threading.Thread] = None
        self._slack_notification_monitor_process: Optional[subprocess.Popen] = None
        self._slack_notification_monitor_stop = threading.Event()
        self._slack_notification_monitor_last_start = 0.0
        # La chiamata resta lavoro: il ciclo verso la pausa continua, ma gli
        # avvisi vengono trattenuti fino alla conferma della descrizione e per
        # altri 30 secondi. Se la pausa scade nel frattempo diventa obbligatoria.
        self.call_cycle_hold_active = False
        self.call_pause_due_at: Optional[dt.datetime] = None
        self.call_pause_prompt_timeout_id = 0
        self.required_pause_after_call = False
        self.call_interrupted_break = False
        # Controllo presenza: una Call che resta aperta molto oltre l'obiettivo
        # può significare postazione abbandonata, non lavoro reale.
        self.call_presence_window: Optional[Gtk.Window] = None
        self.call_presence_prompt_at: Optional[dt.datetime] = None
        self.call_presence_next_threshold = CALL_PRESENCE_CHECK_AFTER_TARGET_SECONDS
        # Pausa di intermezzo scavalcata perché la Call ha superato il confine
        # del mattino: va riproposta alla chiusura della Call.
        self.midday_break_due_after_call = False
        # Obiettivo giornaliero raggiunto: la proposta di chiusura va fatta una
        # sola volta al giorno, altrimenti diventa un avviso ogni secondo.
        self.daily_target_window: Optional[Gtk.Window] = None
        self.daily_target_prompt_day: Optional[dt.date] = None

        self._setup_indicator_or_control()
        self._restore_latest_activity()
        now = dt.datetime.now()
        if self._restore_runtime_state(now):
            self.update_indicator_menu()
            self._update_ui()
            GLib.idle_add(self._restore_pending_runtime_window)
        else:
            self._sync_session(now, force=True)
        self._tick_last_mono = time.monotonic()
        self._tick_last_wall = time.time()
        self._tick_remainder = 0.0
        self._system_sleeping = False
        self._sleep_bus = None
        self._sleep_subscription = 0
        self._sleep_inhibitor_fd = None
        self._sleep_inhibitor_generation = 0
        self._sleep_inhibitor_pending = False
        Gio.bus_get(Gio.BusType.SYSTEM, None, self._connect_sleep_monitor, None)
        GLib.timeout_add_seconds(1, self.tick)
        GLib.timeout_add_seconds(1, self._schedule_slack_call_detection)
        GLib.timeout_add(250, self._ui_heartbeat)
        self._ui_watchdog_thread = threading.Thread(
            target=self._ui_watchdog_worker,
            daemon=True,
            name="workbreak-guard-ui-watchdog",
        )
        self._ui_watchdog_thread.start()
        self._ensure_slack_notification_monitor()
        GLib.idle_add(self._show_pending_summary_if_needed)
        GLib.idle_add(self.show_pending_call_reports)
        for signum in (signal.SIGINT, signal.SIGTERM):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signum, self._handle_termination_signal)
        if hasattr(signal, "SIGUSR1"):
            signal.signal(signal.SIGUSR1, self._handle_change_activity_signal)
        self._write_pid_file()
        atexit.register(self._save_runtime_state_sync_for_exit)
        atexit.register(self._remove_pid_file)

    def _write_pid_file(self) -> None:
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
        except Exception:
            pass

    def _remove_pid_file(self) -> None:
        try:
            if PID_FILE.exists() and PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
                PID_FILE.unlink()
        except Exception:
            pass

    def _handle_termination_signal(self) -> bool:
        self.quit()
        return False

    def _handle_change_activity_signal(self, *_args) -> None:
        # I signal Python possono arrivare fuori dal ciclo GTK: rimandiamo l'apertura
        # della finestra al main loop per evitare accessi concorrenti alla UI.
        GLib.idle_add(self.request_activity_prompt)

    def _ui_heartbeat(self) -> bool:
        now_mono = time.monotonic()
        self._ui_heartbeat_monotonic = now_mono
        if now_mono >= self._next_stale_grab_check_monotonic:
            self._next_stale_grab_check_monotonic = now_mono + 2.0
            self._release_stale_gtk_grab()
        return not self._ui_watchdog_stop.is_set()

    @staticmethod
    def _release_stale_gtk_grab() -> None:
        """Rimuove esclusivamente grab GTK appartenenti a widget ormai nascosti.

        Un dialogo distrutto, spostato dietro ad altre finestre o chiuso mentre
        arrivava una callback asincrona poteva lasciare il grab globale attivo.
        In quel caso le finestre restavano visibili ma non ricevevano più input.
        """
        try:
            widget = Gtk.grab_get_current()
        except Exception:
            return
        if widget is None:
            return
        try:
            top = widget.get_toplevel()
            visible = bool(widget.get_visible())
            mapped = bool(widget.get_mapped())
            if isinstance(top, Gtk.Window):
                visible = visible and bool(top.get_visible())
                mapped = mapped and bool(top.get_mapped())
            if visible and mapped:
                return
            Gtk.grab_remove(widget)
        except Exception:
            pass

    def _ui_watchdog_worker(self) -> None:
        """Registra lo stack del thread GTK quando il main loop resta fermo.

        Il watchdog non tocca mai GTK dal thread secondario. Serve sia come rete
        di sicurezza sia per distinguere un vero blocco del main loop da una
        finestra modale rimasta sopra o dietro ad altre finestre.
        """
        while not self._ui_watchdog_stop.wait(1.0):
            now_mono = time.monotonic()
            lag = now_mono - self._ui_heartbeat_monotonic
            if lag < 2.5:
                continue
            if now_mono - self._ui_watchdog_last_report_monotonic < 10.0:
                continue
            self._ui_watchdog_last_report_monotonic = now_mono
            frame = sys._current_frames().get(self._gtk_thread_id)
            if frame is None:
                continue
            try:
                CONFIG_DIR.mkdir(parents=True, exist_ok=True)
                stack = "".join(traceback.format_stack(frame))
                with UI_FREEZE_LOG_FILE.open("a", encoding="utf-8") as handle:
                    handle.write(
                        "\n=== UI freeze rilevato "
                        + dt.datetime.now().astimezone().isoformat(timespec="seconds")
                        + f" · main loop fermo da {lag:.1f}s ===\n"
                    )
                    handle.write(
                        "backup_busy=" + str(self._backup_busy)
                        + " slack_detection_busy=" + str(self._slack_detection_busy)
                        + " slack_call_active=" + str(self.slack_call_tracking_active)
                        + " runtime_write_busy=" + str(self._runtime_write_busy)
                        + " activity_save_pid=" + str(self._activity_save_pid)
                        + "\n"
                    )
                    handle.write(stack)
                    handle.write("=== fine stack ===\n")
            except Exception:
                pass

    @staticmethod
    def _clean_subprocess_env() -> dict[str, str]:
        """Restituisce un ambiente sicuro per i comandi di sistema.

        I terminali avviati da applicazioni Snap, IDE o AppImage possono
        esportare percorsi verso una glibc privata, per esempio quella di
        ``/snap/core20``. Anche usando un eseguibile di sistema, queste variabili
        possono provocare errori ``GLIBC_PRIVATE`` o caricare moduli GTK/GIO non
        compatibili con Ubuntu. Manteniamo le variabili di sessione Wayland e
        D-Bus, ma rimuoviamo esclusivamente i percorsi di runtime incorporati.
        """
        env = os.environ.copy()
        unsafe_keys = {
            "LD_LIBRARY_PATH",
            "LD_PRELOAD",
            "LD_AUDIT",
            "PYTHONHOME",
            "PYTHONPATH",
            "GTK_PATH",
            "GIO_MODULE_DIR",
            "GIO_EXTRA_MODULES",
            "GI_TYPELIB_PATH",
            "GSETTINGS_SCHEMA_DIR",
            "LIBGL_DRIVERS_PATH",
            "LIBVA_DRIVERS_PATH",
            "VK_ICD_FILENAMES",
            "SNAP",
            "SNAP_ARCH",
            "SNAP_COMMON",
            "SNAP_CONTEXT",
            "SNAP_COOKIE",
            "SNAP_DATA",
            "SNAP_INSTANCE_KEY",
            "SNAP_INSTANCE_NAME",
            "SNAP_LIBRARY_PATH",
            "SNAP_NAME",
            "SNAP_REAL_HOME",
            "SNAP_REEXEC",
            "SNAP_REVISION",
            "SNAP_USER_COMMON",
            "SNAP_USER_DATA",
            "SNAP_VERSION",
        }
        for key in unsafe_keys:
            env.pop(key, None)
        env["PATH"] = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
        env["XDG_DATA_DIRS"] = "/usr/local/share:/usr/share:/var/lib/snapd/desktop"
        return env

    @staticmethod
    def _is_internal_call_activity(value: object) -> bool:
        return bool(
            re.fullmatch(
                r"__wbg_(?:slack_)?call_[A-Za-z0-9_-]+__",
                str(value or "").strip(),
            )
        )

    def _call_base_activity(
        self, manual_mode: bool = False, caller_name: str = ""
    ) -> str:
        base = (
            self.settings.manual_call_default_activity
            if manual_mode
            else self.settings.slack_call_default_activity
        ).strip()
        base = base or ("Call" if manual_mode else "Call Slack")
        caller_name = " ".join(str(caller_name or "").split())
        if caller_name and not manual_mode:
            base = f"{base} con {caller_name}"
        return base

    def _repair_orphaned_call_activities(self) -> None:
        """Consolida le chiamate rimaste con l'identificativo tecnico.

        Può accadere se il processo viene terminato brutalmente, se un comando
        esterno manda in errore l'istanza o durante un aggiornamento. Il valore
        ``__wbg_slack_call_*__`` è solo una chiave temporanea e non deve mai
        comparire nei riepiloghi dell'utente.
        """
        changed = False
        for stats in self.activity_log.get("days", {}).values():
            if not isinstance(stats, dict):
                continue
            events = stats.get("activities", [])
            event_info: dict[tuple[str, str], dict] = {}
            if isinstance(events, list):
                for event in events:
                    if not isinstance(event, dict):
                        continue
                    text = str(event.get("text", "")).strip()
                    if not (
                        self._is_internal_call_activity(text)
                        or (event.get("temporary") and event.get("slack_call"))
                    ):
                        continue
                    project = str(event.get("project", "")).strip()
                    manual_mode = bool(
                        event.get("manual_call")
                        or event.get("call_source") == "manual"
                    )
                    caller_name = " ".join(
                        str(event.get("caller_name", "") or "").split()
                    )
                    description = " ".join(
                        str(event.get("description", "") or "").split()
                    )
                    final_activity = self._call_base_activity(
                        manual_mode, caller_name
                    )
                    if description:
                        final_activity = f"{final_activity} — {description}"
                    event_info[(text.casefold(), project.casefold())] = {
                        "activity": final_activity,
                        "caller_name": caller_name,
                        "manual_mode": manual_mode,
                    }
                    event["text"] = final_activity
                    event["temporary"] = False
                    event["recovered_after_interruption"] = True
                    changed = True

            totals = stats.get("activity_totals", [])
            if not isinstance(totals, list):
                continue
            merged: list[dict] = []
            for item in totals:
                if not isinstance(item, dict):
                    continue
                text = str(item.get("text", "")).strip()
                project = str(item.get("project", "")).strip()
                if self._is_internal_call_activity(text):
                    info = event_info.get(
                        (text.casefold(), project.casefold()), {}
                    )
                    item = dict(item)
                    item["text"] = str(
                        info.get("activity")
                        or self._call_base_activity(False, "")
                    )
                    item["temporary"] = False
                    item["recovered_after_interruption"] = True
                    if info.get("caller_name"):
                        item["caller_name"] = info["caller_name"]
                    changed = True

                target = None
                for existing in merged:
                    if self._same_activity(
                        existing,
                        str(item.get("text", "")),
                        str(item.get("project", "")),
                    ):
                        target = existing
                        break
                if target is None:
                    merged.append(item)
                else:
                    target["work_seconds"] = max(
                        0, int(target.get("work_seconds", 0))
                    ) + max(0, int(item.get("work_seconds", 0)))
                    if str(item.get("last_used", "")) > str(
                        target.get("last_used", "")
                    ):
                        target["last_used"] = item.get("last_used", "")
                    changed = True
            if merged != totals:
                stats["activity_totals"] = merged

        if changed:
            self._save_activity_log()

    @staticmethod
    def _decode_dbus_string(line: str) -> str:
        raw = str(line or "").strip()
        raw = re.sub(r"^variant\s+string\s+", "variant string ", raw)
        prefix = ""
        for candidate in ("string ", "variant string "):
            if raw.startswith(candidate):
                prefix = candidate
                break
        if not prefix:
            return ""
        encoded = raw[len(prefix):].strip()
        try:
            value = json.loads(encoded)
            return str(value)
        except Exception:
            if len(encoded) >= 2 and encoded[0] == '"' and encoded[-1] == '"':
                encoded = encoded[1:-1]
            return bytes(encoded, "utf-8").decode(
                "unicode_escape", errors="replace"
            )

    @staticmethod
    def _notification_plain_text(value: str) -> str:
        text = html.unescape(str(value or ""))
        text = re.sub(r"<[^>]+>", " ", text)
        return " ".join(text.split())

    @classmethod
    def _extract_slack_caller_name(
        cls, summary: str, body: str
    ) -> str:
        clean_summary = cls._notification_plain_text(summary)
        clean_body = cls._notification_plain_text(body)
        texts = [clean_body, clean_summary]
        patterns = (
            r"^(?:incoming call|call incoming|chiamata in arrivo)\s+(?:from|da)\s+(.+?)(?:[.!]|$)",
            r"^(?:call from|chiamata da)\s+(.+?)(?:[.!]|$)",
            r"^(?:call|huddle|chiamata)\s+(?:with|con)\s+(.+?)(?:[.!]|$)",
            r"^(.+?)\s+(?:is calling(?: you)?|ti sta chiamando|sta chiamando|ha avviato una chiamata|ha iniziato una chiamata|started a call|started a huddle|ha avviato un huddle|ha iniziato un huddle|ti ha invitato a un huddle)\b",
            r"^(.+?)\s+(?:started|avviato|iniziato)\s+(?:a|una|un)?\s*(?:call|huddle|chiamata)\b",
        )
        candidate = ""
        for text in texts:
            for pattern in patterns:
                match = re.search(pattern, text, flags=re.IGNORECASE)
                if match:
                    candidate = match.group(1)
                    break
            if candidate:
                break

        generic_call_markers = (
            "incoming call",
            "call incoming",
            "chiamata in arrivo",
            "is calling",
            "calling you",
            "ti sta chiamando",
            "sta chiamando",
            "started a call",
            "ha avviato una chiamata",
            "huddle",
        )
        if not candidate and any(
            marker in clean_body.casefold() for marker in generic_call_markers
        ):
            candidate = clean_summary
        if not candidate and any(
            marker in clean_summary.casefold() for marker in generic_call_markers
        ):
            candidate = clean_body

        candidate = cls._notification_plain_text(candidate)
        candidate = re.sub(
            r"\s*[-–—|]\s*(?:Slack|incoming call|chiamata in arrivo).*$",
            "",
            candidate,
            flags=re.IGNORECASE,
        ).strip(" .,:;–—-")
        generic_values = {
            "",
            "slack",
            "incoming call",
            "call incoming",
            "chiamata in arrivo",
            "new call",
            "nuova chiamata",
            "huddle",
        }
        if candidate.casefold() in generic_values:
            return ""
        if len(candidate) > 100:
            candidate = candidate[:100].rstrip()
        return candidate

    @classmethod
    def _parse_slack_notification_block(
        cls, lines: list[str]
    ) -> tuple[str, str]:
        header = str(lines[0] if lines else "")
        if "member=AddNotification" in header:
            return cls._parse_slack_portal_notification_block(lines)

        values = [
            cls._decode_dbus_string(line)
            for line in lines
            if str(line).lstrip().startswith("string ")
        ]
        if len(values) < 4:
            return "", ""
        app_name, app_icon, summary, body = values[:4]
        identity = f"{app_name} {app_icon}".casefold()
        if "slack" not in identity:
            return "", ""
        caller = cls._extract_slack_caller_name(summary, body)
        detail = " | ".join(
            item for item in (
                cls._notification_plain_text(summary),
                cls._notification_plain_text(body),
            ) if item
        )
        return caller, detail

    @classmethod
    def _parse_slack_portal_notification_block(
        cls, lines: list[str]
    ) -> tuple[str, str]:
        decoded = [cls._decode_dbus_string(line) for line in lines]
        decoded = [value for value in decoded if value != ""]
        if not decoded:
            return "", ""
        app_id = decoded[0]
        if "slack" not in app_id.casefold():
            return "", ""

        title = ""
        body = ""
        for index, line in enumerate(lines):
            key = cls._decode_dbus_string(line).casefold()
            if key not in {"title", "body"}:
                continue
            for candidate_line in lines[index + 1:index + 6]:
                value = cls._decode_dbus_string(candidate_line)
                if value:
                    if key == "title":
                        title = value
                    else:
                        body = value
                    break
        caller = cls._extract_slack_caller_name(title, body)
        detail = " | ".join(
            item for item in (
                cls._notification_plain_text(title),
                cls._notification_plain_text(body),
            ) if item
        )
        return caller, detail

    def _monitor_slack_notifications(self) -> None:
        monitor = shutil.which("dbus-monitor")
        if not monitor:
            GLib.idle_add(
                self._apply_slack_notification_monitor_status,
                "dbus-monitor non installato: nome chiamante non disponibile",
            )
            return
        command = [
            monitor,
            "--session",
            "type='method_call',interface='org.freedesktop.Notifications',member='Notify'",
            "type='method_call',interface='org.freedesktop.portal.Notification',member='AddNotification'",
        ]
        process: Optional[subprocess.Popen] = None
        try:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
                env=self._clean_subprocess_env(),
            )
            self._slack_notification_monitor_process = process
            block: list[str] = []
            assert process.stdout is not None
            for raw_line in process.stdout:
                if self._slack_notification_monitor_stop.is_set():
                    break
                line = raw_line.rstrip("\n")
                is_message_header = line.startswith(
                    ("method call", "method return", "signal", "error")
                )
                if is_message_header:
                    if block:
                        caller, detail = self._parse_slack_notification_block(
                            block
                        )
                        if caller or detail:
                            GLib.idle_add(
                                self._apply_slack_notification,
                                caller,
                                detail,
                            )
                    block = (
                        [line]
                        if line.startswith("method call")
                        and (
                            "member=Notify" in line
                            or "member=AddNotification" in line
                        )
                        else []
                    )
                elif block:
                    block.append(line)
                    # expire_timeout è l'ultimo argomento di Notify. Elaborare
                    # qui evita di aspettare la notifica successiva prima di
                    # rendere disponibile il nome del chiamante.
                    if line.startswith("   int32 "):
                        caller, detail = self._parse_slack_notification_block(
                            block
                        )
                        if caller or detail:
                            GLib.idle_add(
                                self._apply_slack_notification,
                                caller,
                                detail,
                            )
                        block = []
                    elif (
                        "member=AddNotification" in block[0]
                        and line == "   ]"
                    ):
                        caller, detail = self._parse_slack_notification_block(
                            block
                        )
                        if caller or detail:
                            GLib.idle_add(
                                self._apply_slack_notification,
                                caller,
                                detail,
                            )
                        block = []
            if block:
                caller, detail = self._parse_slack_notification_block(block)
                if caller or detail:
                    GLib.idle_add(
                        self._apply_slack_notification, caller, detail
                    )
        except Exception as exc:
            GLib.idle_add(
                self._apply_slack_notification_monitor_status,
                f"Monitor notifiche Slack non disponibile: {exc}",
            )
        finally:
            if process is not None:
                try:
                    process.stdout.close() if process.stdout else None
                except Exception:
                    pass
                try:
                    if process.poll() is None:
                        process.terminate()
                except Exception:
                    pass
            self._slack_notification_monitor_process = None

    def _apply_slack_notification_monitor_status(self, detail: str) -> bool:
        self.slack_call_last_notification_detail = str(detail or "")
        return False

    def _apply_slack_notification(
        self, caller_name: str, detail: str
    ) -> bool:
        self.slack_call_last_notification_detail = detail
        if not self.settings.slack_call_detect_caller_name:
            return False
        caller_name = " ".join(str(caller_name or "").split())
        if not caller_name:
            return False
        if self.slack_call_tracking_active:
            if self.slack_call_manual_mode:
                return False
            if not self.slack_call_caller_name:
                self.slack_call_caller_name = caller_name
                for day_stats in self.activity_log.get("days", {}).values():
                    if not isinstance(day_stats, dict):
                        continue
                    for event in day_stats.get("activities", []):
                        if (
                            isinstance(event, dict)
                            and str(event.get("slack_call_id", ""))
                            == self.slack_call_id
                        ):
                            event["caller_name"] = caller_name
                self._save_activity_log()
                self.update_indicator_menu()
                self._update_ui()
            return False
        self.slack_call_pending_caller_name = caller_name
        self.slack_call_pending_caller_detected_at = time.monotonic()
        if (
            self.slack_call_prompt_window
            and not self.slack_call_tracking_active
        ):
            try:
                self.slack_call_prompt_window.destroy()
            except Exception:
                pass
            self.slack_call_prompt_window = None
            self._show_slack_call_start_prompt()
        return False

    def _stop_slack_notification_monitor(self) -> None:
        self._slack_notification_monitor_stop.set()
        process = self._slack_notification_monitor_process
        if process is not None:
            try:
                process.terminate()
            except Exception:
                pass

    def _ensure_slack_notification_monitor(self) -> None:
        enabled = (
            self.settings.slack_call_tracking_enabled
            and self.settings.slack_call_detect_caller_name
        )
        if not enabled:
            self._stop_slack_notification_monitor()
            return
        thread = self._slack_notification_monitor_thread
        if thread is not None and thread.is_alive():
            return
        now = time.monotonic()
        if now - self._slack_notification_monitor_last_start < 10:
            return
        self._slack_notification_monitor_last_start = now
        self._slack_notification_monitor_stop = threading.Event()
        self._slack_notification_monitor_thread = threading.Thread(
            target=self._monitor_slack_notifications,
            daemon=True,
            name="wbg-slack-notifications",
        )
        self._slack_notification_monitor_thread.start()

    def _pending_slack_caller_name(self) -> str:
        if not self.settings.slack_call_detect_caller_name:
            return ""
        if not self.slack_call_pending_caller_name:
            return ""
        retention = max(
            15,
            int(
                self.settings.slack_call_caller_notification_retention_seconds
            ),
        )
        if (
            time.monotonic() - self.slack_call_pending_caller_detected_at
            > retention
        ):
            self.slack_call_pending_caller_name = ""
            self.slack_call_pending_caller_detected_at = 0.0
            return ""
        return self.slack_call_pending_caller_name

    def _slack_settings_changed(self) -> None:
        self._slack_detection_generation = getattr(self, "_slack_detection_generation", 0) + 1
        self._slack_next_detection_monotonic = 0.0
        self._ensure_slack_notification_monitor()
        if not self.settings.slack_call_detect_caller_name:
            self.slack_call_pending_caller_name = ""
            self.slack_call_pending_caller_detected_at = 0.0
        if not self.settings.slack_call_tracking_enabled:
            if self.slack_call_prompt_window:
                try:
                    self.slack_call_prompt_window.destroy()
                except Exception:
                    pass
                self.slack_call_prompt_window = None
            if (
                self.slack_call_tracking_active
                and not self.slack_call_manual_mode
            ):
                self._finish_slack_call_tracking()
        self._update_ui()

    @staticmethod
    def _slack_props_text(props: object) -> str:
        if not isinstance(props, dict):
            return ""
        return " ".join(
            f"{key}={value}" for key, value in props.items()
        ).casefold()

    def _detect_slack_microphone_stream(self) -> tuple[bool, str]:
        """Rileva Slack senza decodificare JSON nel processo GTK.

        Anche se il controllo parte da un thread, ``json.loads`` trattiene il
        GIL. Su grafi PulseAudio/PipeWire grandi questo bastava a fermare tutte
        le finestre. L’intera scansione viene quindi eseguita in un interprete
        separato e qui rientra soltanto una riga di risultato.
        """
        pactl = shutil.which("pactl") or ""
        pw_dump = shutil.which("pw-dump") or ""
        helper = r"""
import json
import subprocess
import sys

pactl, pw_dump = sys.argv[1:3]
errors = []

if pactl:
    try:
        result = subprocess.run(
            [pactl, "-f", "json", "list", "source-outputs"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=2.0,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            payload = json.loads(result.stdout.decode("utf-8", errors="replace"))
            if not isinstance(payload, list):
                raise ValueError("Formato audio non valido")
            for item in payload:
                if not isinstance(item, dict):
                    continue
                props = item.get("properties", {})
                if not isinstance(props, dict):
                    continue
                text = " ".join(f"{key}={value}" for key, value in props.items()).casefold()
                if "slack" in text:
                    name = str(
                        props.get("application.name", "")
                        or props.get("application.process.binary", "")
                        or "Slack"
                    ).replace("\n", " ")
                    print("1\tpactl: " + name)
                    raise SystemExit(0)
            print("0\tpactl disponibile: nessun flusso microfono Slack")
            raise SystemExit(0)
        errors.append("pactl: output non leggibile")
    except BaseException as exc:
        if isinstance(exc, SystemExit):
            raise
        errors.append("pactl: " + str(exc))
else:
    errors.append("pactl non installato")

if pw_dump:
    try:
        result = subprocess.run(
            [pw_dump],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=2.5,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            payload = json.loads(result.stdout.decode("utf-8", errors="replace"))
            if not isinstance(payload, list):
                raise ValueError("Formato audio non valido")
            for item in payload:
                if not isinstance(item, dict):
                    continue
                info = item.get("info", {})
                props = info.get("props", {}) if isinstance(info, dict) else {}
                if not isinstance(props, dict):
                    continue
                media_class = str(props.get("media.class", "")).casefold()
                text = " ".join(f"{key}={value}" for key, value in props.items()).casefold()
                if "slack" not in text:
                    continue
                if not any(token in media_class for token in (
                    "stream/input/audio", "audio/source", "input"
                )):
                    continue
                name = str(
                    props.get("application.name", "")
                    or props.get("node.name", "")
                    or "Slack"
                ).replace("\n", " ")
                print("1\tpw-dump: " + name)
                raise SystemExit(0)
            print("0\tpw-dump disponibile: nessun flusso microfono Slack")
            raise SystemExit(0)
        errors.append("pw-dump: output non leggibile")
    except BaseException as exc:
        if isinstance(exc, SystemExit):
            raise
        errors.append("pw-dump: " + str(exc))
else:
    errors.append("pw-dump non installato")

print("0\tRilevamento non riuscito: " + "; ".join(errors))
"""
        python = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else sys.executable
        try:
            result = subprocess.run(
                [python, "-I", "-c", helper, pactl, pw_dump],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=5.0,
                check=False,
                env=self._clean_subprocess_env(),
            )
            output = (result.stdout or "").strip().splitlines()
            line = output[-1] if output else ""
            if result.returncode == 0 and "\t" in line:
                state, detail = line.split("\t", 1)
                if state in {"0", "1"}:
                    return state == "1", detail.strip()
            detail = (result.stderr or line or "output non leggibile").strip()
            return False, f"Rilevamento non riuscito: {detail}"
        except Exception as exc:
            return False, f"Rilevamento non riuscito: {exc}"

    def _schedule_slack_call_detection(self) -> bool:
        if (getattr(self, "_system_sleeping", False)
                or getattr(self, "_restored_data_pending_restart", False)
                or not self.settings.slack_call_tracking_enabled):
            return True
        self._ensure_slack_notification_monitor()
        now_mono = time.monotonic()
        if (
            self._slack_detection_busy
            or now_mono < self._slack_next_detection_monotonic
        ):
            return True
        self._slack_next_detection_monotonic = (
            now_mono
            + max(
                1,
                int(self.settings.slack_call_detection_interval_seconds),
            )
        )
        self._slack_detection_busy = True
        generation = getattr(self, "_slack_detection_generation", 0)

        def worker() -> None:
            try:
                detected, detail = self._detect_slack_microphone_stream()
            except Exception as exc:
                detected = False
                detail = f"Rilevamento Slack non riuscito: {exc}"
            GLib.idle_add(
                self._apply_slack_call_detection,
                detected,
                detail,
                generation,
            )

        try:
            threading.Thread(
                target=worker,
                daemon=True,
                name="wbg-slack-detection",
            ).start()
        except RuntimeError as exc:
            self._slack_detection_busy = False
            self.slack_call_last_detection_detail = f"Rilevamento Slack non riuscito: {exc}"
        return True

    def _apply_slack_call_detection(
        self, detected: bool, detail: str, generation: Optional[int] = None
    ) -> bool:
        self._slack_detection_busy = False
        if getattr(self, "_restored_data_pending_restart", False) or getattr(self, "_system_sleeping", False):
            return False
        if generation is not None and generation != getattr(self, "_slack_detection_generation", 0):
            return False
        self.slack_call_last_detection_detail = detail
        if not self.settings.slack_call_tracking_enabled:
            return False
        # Un errore del backend audio non dimostra la fine della chiamata.
        if not detected and detail.startswith(("Rilevamento non riuscito:", "Rilevamento Slack non riuscito:")):
            # Keep accounting frozen after confirmed absence; an error must
            # neither close the call nor resume recording unconfirmed work.
            if getattr(self, "slack_call_end_missing_since", None) is not None:
                self.slack_call_end_missing_since = time.monotonic()
            return False

        was_present = self.slack_call_stream_present
        self.slack_call_stream_present = bool(detected)
        if detected:
            self.slack_call_end_missing_since = None
            self.slack_call_end_missing_wall_at = None
            if not was_present:
                self.slack_call_prompted_for_presence = False
            if (
                not self.slack_call_tracking_active
                and not self.slack_call_prompted_for_presence
            ):
                self.slack_call_prompted_for_presence = True
                self._show_slack_call_start_prompt()
        else:
            if (
                self.slack_call_prompt_window
                and not self.slack_call_tracking_active
            ):
                try:
                    self.slack_call_prompt_window.destroy()
                except Exception:
                    pass
                self.slack_call_prompt_window = None
            if (
                self.slack_call_tracking_active
                and not self.slack_call_manual_mode
            ):
                if self.slack_call_end_missing_since is None:
                    self.slack_call_end_missing_since = time.monotonic()
                    self.slack_call_end_missing_wall_at = dt.datetime.now()
                retention = max(
                    0,
                    int(self.settings.slack_call_end_retention_seconds),
                )
                if (
                    time.monotonic() - self.slack_call_end_missing_since
                    >= retention
                ):
                    self._finish_slack_call_tracking()
            elif was_present:
                self.slack_call_prompted_for_presence = False
                self.slack_call_pending_caller_name = ""
                self.slack_call_pending_caller_detected_at = 0.0
        self._update_ui()
        return False

    def _show_slack_call_start_prompt(self) -> None:
        if (
            self.slack_call_prompt_window
            and self.slack_call_prompt_window.get_visible()
        ):
            self.slack_call_prompt_window.present()
            return
        caller_name = self._pending_slack_caller_name()
        default_project = (
            self.settings.slack_call_default_project.strip()
            or self.current_project.strip()
            or "Expomeeting"
        )
        self.slack_call_prompt_window = CallStartWindow(
            self,
            manual_mode=False,
            caller_name=caller_name,
            default_project=default_project,
        )

    def _cancel_call_start_prompt(self, manual_mode: bool) -> None:
        self.slack_call_prompt_window = None
        if not manual_mode:
            self.slack_call_prompted_for_presence = True

    def _decline_slack_call_tracking(self) -> None:
        self._cancel_call_start_prompt(False)

    def _cancel_post_call_pause_timeout(self) -> None:
        timeout_id = int(getattr(self, "call_pause_prompt_timeout_id", 0) or 0)
        if timeout_id:
            try:
                GLib.source_remove(timeout_id)
            except Exception:
                pass
        self.call_pause_prompt_timeout_id = 0

    def _destroy_deferred_pause_windows(self) -> None:
        for attr in (
            "grace_choice_window",
            "stop_window",
            "regular_pause_window",
            "return_window",
        ):
            window = getattr(self, attr, None)
            try:
                if window:
                    window.destroy()
            except Exception:
                pass
            setattr(self, attr, None)

    def _call_pause_overdue_seconds(self, now: Optional[dt.datetime] = None) -> int:
        if self.call_pause_due_at is None:
            return 0
        current = now or dt.datetime.now()
        return max(0, int((current - self.call_pause_due_at).total_seconds()))

    def _mark_pause_due_during_call(self, now: Optional[dt.datetime] = None) -> None:
        current = now or dt.datetime.now()
        if self.call_pause_due_at is None:
            self.call_pause_due_at = current
        self.required_pause_after_call = True
        self.work_remaining = 0
        self.grace_remaining = 0
        self.in_grace = False
        self.waiting_grace_choice = False
        self.waiting_break_start = False
        self.regular_pause_origin = "stop"
        self._destroy_deferred_pause_windows()

    def _prepare_call_cycle_hold(self, now: dt.datetime) -> None:
        self._cancel_post_call_pause_timeout()
        self.call_cycle_hold_active = True
        self.call_interrupted_break = bool(self.in_break)

        # Una chiamata è lavoro, quindi non può soddisfare una pausa già dovuta.
        # Le vecchie finestre vengono chiuse per impedire che la pausa venga
        # saltata o azzerata mentre la chiamata è in corso.
        if self.waiting_grace_choice or self.waiting_break_start:
            self._mark_pause_due_during_call(now)
        elif self.in_grace and self.grace_remaining <= 0:
            self._mark_pause_due_during_call(now)
        elif self.required_pause_after_call:
            self._destroy_deferred_pause_windows()
        elif self.in_break or self.waiting_return:
            # La pausa eventualmente già avviata viene semplicemente sospesa:
            # nessun secondo di chiamata viene registrato come pausa.
            self._destroy_deferred_pause_windows()

    def _advance_cycle_during_call(self, now: dt.datetime) -> None:
        """Fa avanzare il ciclo lavorativo senza aprire modali durante la chiamata."""
        if (
            not self.settings.enabled
            or self.current_session is None
            or self.day_suspended
            or self.waiting_session_start
            or self.waiting_session_end
            or self.in_overtime
            or self.in_midday_recovery
            or self.waiting_daily_close_choice
            or self.compensating_daily_balance
            or self.in_break
            or self.waiting_return
            or self.manual_break
            or self.required_pause_after_call
        ):
            return

        if self.waiting_grace_choice or self.waiting_break_start:
            self._mark_pause_due_during_call(now)
            return

        if self.in_grace:
            self.grace_remaining = max(0, self.grace_remaining - 1)
            if self.grace_remaining <= 0:
                self._mark_pause_due_during_call(now)
            return

        self.work_remaining = max(0, self.work_remaining - 1)
        if self.work_remaining <= 0:
            self._mark_pause_due_during_call(now)

    def _mark_midday_break_due_during_call(self, now: dt.datetime) -> None:
        """Segna la pausa di intermezzo scavalcata mentre la Call era in corso.

        Durante la Call il confine di fine mattina non viene sincronizzato: senza
        questa marcatura la pausa lunga sparirebbe senza essere mai proposta.
        """
        if self.midday_break_due_after_call:
            return
        if (
            not self.settings.enabled
            or self.current_session != "morning"
            or self.current_session_date != now.date()
            or self.day_suspended
            or self.waiting_session_start
            or self.in_midday_recovery
        ):
            return
        if now >= self._session_boundary("morning", now.date(), end=True):
            self.midday_break_due_after_call = True

    def _show_skipped_midday_break_prompt(self, restoring: bool = False) -> None:
        if self.midday_break_window and self.midday_break_window.get_visible():
            self.midday_break_window.present()
            return
        # La pausa lunga assorbe l'eventuale pausa oraria rimasta in sospeso.
        self.required_pause_after_call = False
        self.call_pause_due_at = None
        self.midday_break_window = ChoiceAlertWindow(
            "Hai saltato la pausa di intermezzo",
            (
                "La Call è proseguita oltre l’orario mattutino. Vuoi iniziare "
                "adesso la pausa di intermezzo? Durerà comunque il tempo previsto "
                "tra fine mattina e inizio pomeriggio e non sarà conteggiata come lavoro."
            ),
            [
                ("Inizia la pausa di intermezzo", self._start_midday_break_after_call),
                ("No, continuo a lavorare", self._decline_midday_break_after_call),
            ],
        )
        if not restoring:
            self._play_timer_end_sound()

    def _close_midday_break_prompt(self) -> None:
        window = self.midday_break_window
        self.midday_break_window = None
        try:
            if window:
                window.destroy()
        except Exception:
            pass

    def _start_midday_break_after_call(self) -> None:
        self._close_midday_break_prompt()
        self.midday_break_due_after_call = False
        day = self.current_session_date or dt.date.today()
        self._start_midday_recovery(day, 0)

    def _decline_midday_break_after_call(self) -> None:
        """Nessuna pausa lunga: il lavoro prosegue come straordinario mattutino."""
        self._close_midday_break_prompt()
        self.midday_break_due_after_call = False
        self.in_overtime = True
        self.overtime_reminder_remaining = self.settings.overtime_reminder_minutes * 60
        self._save_runtime_state(force=True)
        self.update_indicator_menu()
        self._update_ui()

    def _post_call_overtime_pending(self) -> bool:
        """Vero se alla chiusura della Call risulta già superato l'obiettivo."""
        if (
            self.current_session is None
            or self.day_suspended
            or self.waiting_session_start
            or self.waiting_daily_close_choice
            or self.compensating_daily_balance
            or self.in_midday_recovery
        ):
            return False
        return self._call_overtime_seconds(dt.date.today()) > 0

    def _show_post_call_overtime_prompt(self, restoring: bool = False) -> None:
        if self.post_call_overtime_window and self.post_call_overtime_window.get_visible():
            self.post_call_overtime_window.present()
            return
        extra = self._call_overtime_seconds(dt.date.today())
        if extra <= 0:
            return
        self.post_call_overtime_window = ChoiceAlertWindow(
            "Hai già superato l’obiettivo",
            (
                f"Hai lavorato {format_hhmmss(extra)} oltre l’obiettivo giornaliero. "
                "Vuoi terminare adesso la giornata oppure continuare? "
                "Il tempo in più resta EXTRA da godere nei giorni successivi."
            ),
            [
                ("Termina adesso la giornata", self._finish_day_from_post_call_prompt),
                ("Continuo a lavorare", self._close_post_call_overtime_prompt),
            ],
        )
        if not restoring:
            self._play_timer_end_sound()

    def _close_post_call_overtime_prompt(self) -> None:
        window = self.post_call_overtime_window
        self.post_call_overtime_window = None
        try:
            if window:
                window.destroy()
        except Exception:
            pass

    def _finish_day_from_post_call_prompt(self) -> None:
        self._close_post_call_overtime_prompt()
        self.request_finish_day_early()

    def _check_daily_target_reached(self, now: dt.datetime) -> None:
        """Propone la chiusura appena l'obiettivo giornaliero è coperto.

        Serve allo scenario in cui la pausa di intermezzo viene saltata: l'orario
        di fine reale si sposta indietro e senza avviso si continuerebbe a lavorare
        fino al termine della fascia pomeridiana.
        """
        day = self.current_session_date or now.date()
        if self.daily_target_prompt_day == day:
            return
        if not self.day_has_regular_target(day):
            return
        if self.daily_remaining_seconds(day) > 0:
            return
        self.daily_target_prompt_day = day
        self._show_daily_target_reached_prompt()

    def _show_daily_target_reached_prompt(self, restoring: bool = False) -> None:
        if self.daily_target_window and self.daily_target_window.get_visible():
            self.daily_target_window.present()
            return
        self.daily_target_window = ChoiceAlertWindow(
            "Obiettivo giornaliero raggiunto",
            (
                "Hai completato le ore previste per oggi. "
                "Vuoi terminare adesso la giornata oppure continuare a lavorare? "
                "Il tempo in più viene registrato come EXTRA e resta a saldo."
            ),
            [
                ("Termina adesso la giornata", self._finish_day_from_target_prompt),
                ("Continuo a lavorare", self._close_daily_target_prompt),
            ],
        )
        if not restoring:
            self._play_timer_end_sound()

    def _close_daily_target_prompt(self) -> None:
        window = self.daily_target_window
        self.daily_target_window = None
        try:
            if window:
                window.destroy()
        except Exception:
            pass

    def _finish_day_from_target_prompt(self) -> None:
        self._close_daily_target_prompt()
        self.request_finish_day_early()

    def _call_overtime_seconds(self, day: dt.date) -> int:
        """Secondi già registrati oltre l'obiettivo di una giornata ordinaria."""
        if not self.day_has_regular_target(day):
            return 0
        target = self._daily_target_seconds_for(day)
        if target <= 0:
            return 0
        return max(0, self.daily_counted_seconds(day) - target)

    def _close_call_presence_window(self) -> None:
        window = self.call_presence_window
        self.call_presence_window = None
        try:
            if window:
                window.destroy()
        except Exception:
            pass

    def _reset_call_presence_watch(self) -> None:
        self._close_call_presence_window()
        self.call_presence_prompt_at = None
        self.call_presence_next_threshold = CALL_PRESENCE_CHECK_AFTER_TARGET_SECONDS

    def _check_call_presence(self, now: dt.datetime) -> None:
        """Verifica che dietro una Call molto lunga ci sia ancora qualcuno.

        Oltre l'obiettivo giornaliero una Call mai chiusa è indistinguibile da
        una postazione abbandonata: prima di dare per buono l'extra si chiede
        conferma esplicita.
        """
        if not self.slack_call_tracking_active:
            return
        day = now.date()
        if self.call_presence_prompt_at is not None:
            waited = int((now - self.call_presence_prompt_at).total_seconds())
            if waited >= CALL_PRESENCE_RESPONSE_SECONDS:
                self._handle_abandoned_call(now)
            return
        overtime = self._call_overtime_seconds(day)
        if overtime < self.call_presence_next_threshold:
            return
        self._show_call_presence_prompt(now, overtime)

    def _show_call_presence_prompt(
        self, now: dt.datetime, overtime: int, restoring: bool = False
    ) -> None:
        self.call_presence_prompt_at = now
        if self.call_presence_window and self.call_presence_window.get_visible():
            self.call_presence_window.present()
            return
        minutes = max(1, CALL_PRESENCE_RESPONSE_SECONDS // 60)
        self.call_presence_window = ChoiceAlertWindow(
            "Sei ancora lì?",
            (
                f"La Call è ancora aperta e hai superato l’obiettivo giornaliero "
                f"di {format_hhmmss(overtime)}. Conferma entro {minutes} minuti: "
                "senza risposta considero la postazione abbandonata, chiudo la Call "
                "e registro il lavoro solo fino al completamento dell’obiettivo."
            ),
            [
                ("Sì, sono qui", self._confirm_call_presence),
                ("Chiudi la Call adesso", self._finish_call_from_presence_prompt),
            ],
        )
        if not restoring:
            self._play_timer_end_sound()
        self._save_runtime_state(force=True)

    def _confirm_call_presence(self) -> None:
        self._close_call_presence_window()
        self.call_presence_prompt_at = None
        # Il prossimo controllo scatta dopo un altro blocco di sforamento.
        self.call_presence_next_threshold = (
            self._call_overtime_seconds(dt.date.today())
            + CALL_PRESENCE_CHECK_AFTER_TARGET_SECONDS
        )
        self._save_runtime_state(force=True)
        self._update_ui()

    def _finish_call_from_presence_prompt(self) -> None:
        self._reset_call_presence_watch()
        self._finish_slack_call_tracking()

    def _truncate_day_to_target(self, day: dt.date) -> int:
        """Riporta la giornata all'obiettivo, stornando l'extra non confermato.

        Restituisce i secondi rimossi. Serve quando la postazione risulta
        abbandonata: quel tempo non è lavoro dimostrabile.
        """
        if not self.day_has_regular_target(day):
            return 0
        stats = self.activity_log.get("days", {}).get(day.isoformat())
        if not isinstance(stats, dict):
            return 0
        if self._is_special_workday(day, stats):
            return 0
        target = self._daily_target_seconds_for(day)
        work = max(0, int(stats.get("work_seconds", 0)))
        credited = self.credited_break_for_day_seconds(day, stats)
        excess = max(0, work + credited - target)
        if excess <= 0:
            return 0

        stats["work_seconds"] = max(0, work - excess)
        stats["overtime_seconds"] = max(
            0, int(stats.get("overtime_seconds", 0)) - excess
        )

        # Storna prima dall'attività della Call, che è quella rimasta appesa.
        activity, project = self._recording_activity()
        remaining = excess
        item = self._activity_total_entry(stats, activity, project, create=False)
        if item is not None:
            available = max(0, int(item.get("work_seconds", 0)))
            removed = min(available, remaining)
            item["work_seconds"] = available - removed
            remaining -= removed
        if remaining > 0:
            for other in sorted(
                (x for x in stats.get("activity_totals", []) if isinstance(x, dict)),
                key=lambda x: str(x.get("last_used", "")),
                reverse=True,
            ):
                if remaining <= 0:
                    break
                available = max(0, int(other.get("work_seconds", 0)))
                removed = min(available, remaining)
                other["work_seconds"] = available - removed
                remaining -= removed

        day_key = day.isoformat()
        if day_key in self.slack_call_allocations:
            self.slack_call_allocations[day_key] = max(
                0, int(self.slack_call_allocations[day_key]) - excess
            )

        stats["credited_break_seconds"] = self.credited_break_for_day_seconds(day, stats)
        self._normalize_extra_allocations_for_day(day)
        self._refresh_closed_balance_delta(day)
        self._save_activity_log()
        return excess

    def _handle_abandoned_call(self, now: dt.datetime) -> None:
        """Nessuna risposta al controllo presenza: chiude tutto all'ottava ora."""
        self._reset_call_presence_watch()
        day = now.date()
        removed = self._truncate_day_to_target(day)
        # La descrizione non può essere raccolta adesso: viene rimandata alla
        # prima interazione utile, come previsto per ogni Call registrata.
        self._finish_slack_call_tracking(ask_description=False, defer_description=True)
        self.call_cycle_hold_active = False
        self.required_pause_after_call = False
        self.call_pause_due_at = None
        self._prepare_end_of_day(day, explicit=False)
        AlertWindow(
            "Call chiusa: postazione abbandonata",
            (
                "Non ho ricevuto risposta al controllo di presenza. "
                f"Ho scartato {format_hhmmss(removed)} oltre l’obiettivo e ho chiuso "
                "la giornata al completamento dell’orario previsto."
            ),
            "OK",
        )

    def _schedule_post_call_pause_resolution(self) -> None:
        self._cancel_post_call_pause_timeout()
        if (
            self.required_pause_after_call
            or self.midday_break_due_after_call
            or self._post_call_overtime_pending()
        ):
            self.call_cycle_hold_active = True
            self.call_pause_prompt_timeout_id = GLib.timeout_add_seconds(
                POST_CALL_PAUSE_PROMPT_DELAY_SECONDS,
                self._release_cycle_after_call,
            )
        else:
            # Se la pausa non è ancora scaduta, il ciclo riprende subito dopo
            # la conferma della descrizione. Il ritardo di 30 secondi serve solo
            # per l'avviso della pausa diventata obbligatoria durante la chiamata.
            self.call_cycle_hold_active = False
            if self.call_interrupted_break:
                self.call_interrupted_break = False
            elif self.waiting_return:
                self._show_return_activity_prompt()
        self._save_runtime_state(force=True)
        self._update_ui()

    def _release_cycle_after_call(self) -> bool:
        self.call_pause_prompt_timeout_id = 0
        if self.slack_call_tracking_active:
            # Una nuova chiamata è partita prima della scadenza: sarà la sua
            # conferma finale a programmare nuovamente il rilascio.
            return False

        self.call_cycle_hold_active = False
        if self.midday_break_due_after_call:
            # La pausa lunga scavalcata ha precedenza su quella oraria.
            self._show_skipped_midday_break_prompt()
        elif self.required_pause_after_call:
            self._show_required_pause_after_call()
        elif self.call_interrupted_break:
            # Riprende esattamente dal residuo precedente: il tempo della
            # chiamata e della descrizione non viene conteggiato come pausa.
            self.call_interrupted_break = False
        elif self.waiting_return:
            self._show_return_activity_prompt()
        elif self._post_call_overtime_pending():
            self._show_post_call_overtime_prompt()
        self._save_runtime_state(force=True)
        self._update_ui()
        return False

    def _show_required_pause_after_call(self, restoring: bool = False) -> None:
        if self.call_cycle_hold_active or self.slack_call_tracking_active:
            return
        self.required_pause_after_call = True
        self.waiting_grace_choice = False
        self.in_grace = False
        self.grace_remaining = 0
        self.waiting_break_start = True
        self.work_remaining = 0
        self.regular_pause_origin = "stop"
        overdue = self._call_pause_overdue_seconds()

        if self.stop_window and self.stop_window.get_visible():
            self.stop_window.present()
            return
        self.stop_window = ChoiceAlertWindow(
            "Pausa rimandata dalla Call",
            (
                f"La pausa è scaduta da {format_hhmmss(overdue)}. "
                "La Call è tempo di lavoro: non sostituisce, non salta e "
                "non azzera la pausa. Puoi iniziarla a partire da questo momento."
            ),
            [
                (
                    "Scegli durata pausa",
                    lambda: self._request_regular_pause_duration("stop"),
                ),
                (
                    "Annulla e continua a lavorare",
                    self._dismiss_required_pause_after_call,
                ),
            ],
        )
        if not restoring:
            self._play_timer_end_sound()
        self._save_runtime_state(force=True)

    def _dismiss_required_pause_after_call(self) -> None:
        """Rinuncia alla pausa maturata durante la Call e riparte con il lavoro.

        La pausa non goduta semplicemente non viene abbuonata: l'obiettivo
        giornaliero resta invariato.
        """
        self.required_pause_after_call = False
        self.call_pause_due_at = None
        self._skip_regular_break()

    def _start_manual_call_tracking(self) -> None:
        if self.slack_call_tracking_active:
            return
        if (
            self.slack_call_prompt_window
            and self.slack_call_prompt_window.get_visible()
        ):
            self.slack_call_prompt_window.present()
            return
        default_project = (
            self.current_project.strip()
            or self.settings.slack_call_default_project.strip()
            or "Expomeeting"
        )
        self.slack_call_prompt_window = CallStartWindow(
            self,
            manual_mode=True,
            caller_name="",
            default_project=default_project,
        )

    def _start_slack_call_tracking(
        self, manual_mode: bool = False, project: str = ""
    ) -> None:
        self.slack_call_prompt_window = None
        if self.slack_call_tracking_active:
            return
        now = dt.datetime.now()
        self._prepare_call_cycle_hold(now)
        self.slack_call_tracking_active = True
        self.slack_call_manual_mode = bool(manual_mode)
        self.slack_call_end_missing_since = None
        self.slack_call_end_missing_wall_at = None
        self.slack_call_id = now.strftime("%Y%m%d-%H%M%S-%f")
        self.slack_call_temp_activity = (
            f"__wbg_slack_call_{self.slack_call_id}__"
        )
        selected_project = str(project or "").strip()
        self.slack_call_project = (
            selected_project
            or (self.current_project.strip() if self.slack_call_manual_mode else "")
            or self.settings.slack_call_default_project.strip()
            or "Expomeeting"
        )
        self._remember_project(self.slack_call_project)
        self.slack_call_caller_name = (
            ""
            if self.slack_call_manual_mode
            else self._pending_slack_caller_name()
        )
        self.slack_call_pending_caller_name = ""
        self.slack_call_pending_caller_detected_at = 0.0
        self.slack_call_started_at = now
        self.slack_call_allocations = {}

        stats = self._stats_for(now.date())
        stats.setdefault("activities", []).append(
            {
                "time": now.isoformat(timespec="seconds"),
                "text": self.slack_call_temp_activity,
                "project": self.slack_call_project,
                "slack_call": not self.slack_call_manual_mode,
                "manual_call": self.slack_call_manual_mode,
                "call_source": (
                    "manual" if self.slack_call_manual_mode else "slack"
                ),
                "slack_call_id": self.slack_call_id,
                "caller_name": self.slack_call_caller_name,
                "temporary": True,
            }
        )
        stats["summary_shown"] = False
        self._save_activity_log()
        self._save_runtime_state(force=True)
        self.update_indicator_menu()
        self._update_ui()

    def _recording_activity(self) -> tuple[str, str]:
        if (
            self.slack_call_tracking_active
            and self.slack_call_temp_activity
        ):
            return (
                self.slack_call_temp_activity,
                self.slack_call_project,
            )
        return self.current_activity, self.current_project

    def _record_slack_call_independent_second(
        self, day: dt.date
    ) -> None:
        if not self.slack_call_tracking_active:
            return
        self._record_work_seconds(day, 1, overtime=False)

    def _finish_slack_call_tracking(
        self,
        ask_description: Optional[bool] = None,
        defer_description: bool = False,
    ) -> None:
        if not self.slack_call_tracking_active:
            return
        self._reset_call_presence_watch()
        ended_at = self.slack_call_end_missing_wall_at or dt.datetime.now()
        call_info = {
            "id": self.slack_call_id,
            "temp_activity": self.slack_call_temp_activity,
            "project": self.slack_call_project,
            "caller_name": self.slack_call_caller_name,
            "manual_mode": self.slack_call_manual_mode,
            "call_source": (
                "manual" if self.slack_call_manual_mode else "slack"
            ),
            "started_at": (
                self.slack_call_started_at.isoformat(timespec="seconds")
                if self.slack_call_started_at
                else ""
            ),
            "ended_at": ended_at.isoformat(timespec="seconds"),
            "start_day": (
                self.slack_call_started_at.date().isoformat()
                if self.slack_call_started_at
                else ended_at.date().isoformat()
            ),
            "allocations": dict(self.slack_call_allocations),
            "seconds": sum(
                max(0, int(value))
                for value in self.slack_call_allocations.values()
            ),
        }
        finished_manual_mode = self.slack_call_manual_mode
        self.slack_call_tracking_active = False
        self.slack_call_manual_mode = False
        self.slack_call_end_missing_since = None
        self.slack_call_end_missing_wall_at = None
        self.slack_call_id = ""
        self.slack_call_temp_activity = ""
        self.slack_call_project = ""
        self.slack_call_caller_name = ""
        self.slack_call_pending_caller_name = ""
        self.slack_call_pending_caller_detected_at = 0.0
        self.slack_call_started_at = None
        self.slack_call_allocations = {}
        if finished_manual_mode and self.slack_call_stream_present:
            # Evita che una chiamata Slack già in corso venga proposta subito
            # dopo aver chiuso manualmente la stessa modalità.
            self.slack_call_prompted_for_presence = True
        self._save_runtime_state(force=True)
        self.update_indicator_menu()

        should_ask_description = (
            self.settings.slack_call_ask_description
            if ask_description is None
            else bool(ask_description)
        )
        if call_info["seconds"] <= 0:
            self._complete_slack_call_description(
                None, call_info, ""
            )
        elif defer_description:
            self._queue_pending_call_report(call_info)
        elif should_ask_description:
            window = SlackCallDescriptionWindow(self, call_info)
            self.slack_call_description_windows.append(window)
        else:
            self._complete_slack_call_description(
                None, call_info, ""
            )
        self._update_ui()

    def _queue_pending_call_report(self, call_info: dict) -> None:
        """Rimanda la richiesta della descrizione alla prima interazione utile."""
        pending = self.activity_log.setdefault("pending_call_reports", [])
        if not isinstance(pending, list):
            pending = []
            self.activity_log["pending_call_reports"] = pending
        call_id = str(call_info.get("id", ""))
        if any(
            isinstance(item, dict) and str(item.get("id", "")) == call_id
            for item in pending
        ):
            return
        pending.append(dict(call_info))
        self._save_activity_log()

    def _drop_pending_call_report(self, call_info: dict) -> None:
        pending = self.activity_log.get("pending_call_reports")
        if not isinstance(pending, list):
            return
        call_id = str(call_info.get("id", ""))
        remaining = [
            item
            for item in pending
            if not (isinstance(item, dict) and str(item.get("id", "")) == call_id)
        ]
        if len(remaining) != len(pending):
            self.activity_log["pending_call_reports"] = remaining
            self._save_activity_log()

    def show_pending_call_reports(self) -> bool:
        """Mostra le descrizioni arretrate delle Call chiuse d'ufficio."""
        pending = self.activity_log.get("pending_call_reports")
        if not isinstance(pending, list) or not pending:
            return False
        if self.slack_call_description_windows:
            return False
        call_info = next(
            (item for item in pending if isinstance(item, dict)), None
        )
        if call_info is None:
            return False
        window = SlackCallDescriptionWindow(self, dict(call_info), deferred=True)
        self.slack_call_description_windows.append(window)
        return False

    def _complete_slack_call_description(
        self,
        window: Optional[SlackCallDescriptionWindow],
        call_info: dict,
        description: str,
    ) -> bool:
        if window in self.slack_call_description_windows:
            self.slack_call_description_windows.remove(window)
        self._drop_pending_call_report(call_info)
        manual_mode = bool(
            call_info.get("manual_mode")
            or call_info.get("call_source") == "manual"
        )
        caller_name = " ".join(
            str(call_info.get("caller_name", "") or "").split()
        )
        base_activity = self._call_base_activity(
            manual_mode, caller_name
        )
        description = " ".join(str(description or "").split())
        final_activity = (
            f"{base_activity} — {description}"
            if description
            else base_activity
        )
        temp_activity = str(
            call_info.get("temp_activity", "")
        ).strip()
        project = str(call_info.get("project", "")).strip()
        allocations = call_info.get("allocations", {})
        if not isinstance(allocations, dict):
            allocations = {}

        day_keys = set(str(key) for key in allocations)
        start_day = str(call_info.get("start_day", "")).strip()
        if start_day:
            day_keys.add(start_day)

        for day_key in sorted(day_keys):
            try:
                allocated_seconds = max(
                    0, int(allocations.get(day_key, 0))
                )
            except Exception:
                allocated_seconds = 0
            stats = self.activity_log.get("days", {}).get(
                str(day_key), {}
            )
            if not isinstance(stats, dict):
                continue
            totals = stats.setdefault("activity_totals", [])
            source = None
            for item in list(totals):
                if (
                    isinstance(item, dict)
                    and self._same_activity(
                        item, temp_activity, project
                    )
                ):
                    source = item
                    totals.remove(item)
                    break
            if source is not None:
                target = self._activity_total_entry(
                    stats,
                    final_activity,
                    project,
                    create=True,
                )
                if target is not None:
                    source_seconds = max(
                        0,
                        int(source.get("work_seconds", 0)),
                    )
                    target["work_seconds"] = max(
                        0,
                        int(target.get("work_seconds", 0)),
                    ) + (allocated_seconds or source_seconds)
                    target["last_used"] = str(
                        call_info.get("ended_at", "")
                    )
                    target["slack_call"] = not manual_mode
                    target["manual_call"] = manual_mode
                    target["call_source"] = (
                        "manual" if manual_mode else "slack"
                    )
                    target["caller_name"] = caller_name
            for event in stats.get("activities", []):
                if not isinstance(event, dict):
                    continue
                if (
                    str(event.get("slack_call_id", ""))
                    == str(call_info.get("id", ""))
                    or self._same_activity(
                        event, temp_activity, project
                    )
                ):
                    event["text"] = final_activity
                    event["project"] = project
                    event["temporary"] = False
                    event["description"] = description
                    event["caller_name"] = caller_name
                    event["slack_call"] = not manual_mode
                    event["manual_call"] = manual_mode
                    event["call_source"] = (
                        "manual" if manual_mode else "slack"
                    )
                    event["ended_at"] = str(
                        call_info.get("ended_at", "")
                    )
                    event["work_seconds"] = allocated_seconds
            stats["summary_shown"] = False

        self._remember_project(project)
        self._save_activity_log()
        self._schedule_post_call_pause_resolution()
        if self.summary_window and self.summary_window.get_visible():
            self.summary_window.refresh()
        self._update_ui()
        return False

    def test_slack_call_detection(
        self, parent: Optional[Gtk.Window] = None
    ) -> None:
        self._ensure_slack_notification_monitor()

        def worker() -> None:
            detected, detail = self._detect_slack_microphone_stream()
            GLib.idle_add(show_result, detected, detail)

        def show_result(detected: bool, detail: str) -> bool:
            if detected:
                title = "Call Slack rilevata"
                message = (
                    "Il flusso microfono di Slack è attivo. "
                    + detail
                )
            else:
                title = "Nessuna Call Slack rilevata"
                message = detail
            caller_name = self._pending_slack_caller_name()
            if caller_name:
                message += f"\nNome chiamante rilevato: {caller_name}."
            elif self.settings.slack_call_detect_caller_name:
                notification_detail = (
                    self.slack_call_last_notification_detail
                    or "nessuna notifica di Call Slack acquisita"
                )
                message += (
                    "\nNome chiamante non disponibile. Dettaglio notifiche: "
                    + notification_detail
                )
            alert = AlertWindow(title, message, "OK")
            if parent:
                try:
                    alert.set_transient_for(parent)
                except Exception:
                    pass
            return False

        threading.Thread(target=worker, daemon=True).start()


    def _setup_indicator_or_control(self) -> None:
        if Indicator is not None:
            try:
                self.indicator = Indicator.Indicator.new(
                    APP_ID,
                    "alarm-symbolic",
                    IndicatorCategory.APPLICATION_STATUS,
                )
                self.indicator.set_status(IndicatorStatus.ACTIVE)
                self.update_indicator_menu()
                self._update_indicator_label()
                return
            except Exception:
                self.indicator = None
        self.control_window = ControlWindow(self)
        if self.settings.launch_minimized:
            self.control_window.hide()

    def update_indicator_menu(self) -> None:
        if self.indicator is None:
            return
        menu = Gtk.Menu()
        self.indicator_status_item = Gtk.MenuItem(label=self.status_text())
        self.indicator_status_item.set_sensitive(False)
        menu.append(self.indicator_status_item)
        menu.append(Gtk.SeparatorMenuItem())

        self.indicator_toggle_item = Gtk.MenuItem(
            label="Disattiva Promemoria" if self.settings.enabled else "Riattiva promemoria"
        )
        self.indicator_toggle_item.connect("activate", lambda *_: self.toggle_enabled())
        menu.append(self.indicator_toggle_item)

        activity_item = Gtk.MenuItem(
            label="Cosa stai facendo adesso? (CTRL + ALT + Q)"
        )
        activity_item.connect("activate", lambda *_: self.request_activity_prompt())
        menu.append(activity_item)

        if self.slack_call_tracking_active:
            stop_call = Gtk.MenuItem(
                label=(
                    "Termina modalità Call"
                    if self.slack_call_manual_mode
                    else "Termina timer Call Slack adesso"
                )
            )
            stop_call.connect(
                "activate", lambda *_: self._finish_slack_call_tracking()
            )
            menu.append(stop_call)
        else:
            start_call = Gtk.MenuItem(
                label="Avvia modalità Call manuale"
            )
            start_call.connect(
                "activate", lambda *_: self._start_manual_call_tracking()
            )
            menu.append(start_call)

        if (
            self.day_suspended
            or self.current_session is None
            or self.waiting_session_start
            or self.in_midday_recovery
        ):
            if self.in_midday_recovery:
                start_label = "Interrompi la pausa e inizia adesso"
            elif self.day_suspended:
                start_label = "Riprendi la giornata adesso"
            else:
                start_label = "Inizia a lavorare adesso"
            start_or_resume = Gtk.MenuItem(label=start_label)
            start_or_resume.connect("activate", lambda *_: self.request_start_work_now())
            menu.append(start_or_resume)

        if self.in_break:
            pause_item = Gtk.MenuItem(label="Termina la pausa adesso")
            pause_item.connect("activate", lambda *_: self.finish_break_now())
        elif self.waiting_return:
            pause_item = Gtk.MenuItem(label="Riprendi il lavoro adesso")
            pause_item.connect("activate", lambda *_: self.resume_work_now())
        else:
            pause_item = Gtk.MenuItem(label="Metti in pausa")
            pause_item.connect("activate", lambda *_: self.request_manual_pause())
        menu.append(pause_item)

        overtime_flow_active = bool(self.in_overtime or self.waiting_session_end)
        if not overtime_flow_active and self.midday_break_available():
            midday_item = Gtk.MenuItem(label="Inizia la pausa di intermezzo adesso")
            midday_item.connect("activate", lambda *_: self.request_midday_break_now())
            menu.append(midday_item)

        if overtime_flow_active:
            overtime_stop = Gtk.MenuItem(label=self.overtime_stop_action_label())
            overtime_stop.connect(
                "activate", lambda *_: self.confirm_overtime_stop_now()
            )
            menu.append(overtime_stop)

        if (
            self.current_session is not None
            and not self.day_suspended
            and not self.waiting_session_start
            and not self.waiting_daily_close_choice
            and not self.in_midday_recovery
            and not overtime_flow_active
        ):
            finish_day = Gtk.MenuItem(label="Termina la giornata adesso")
            finish_day.connect("activate", lambda *_: self.request_finish_day_early())
            menu.append(finish_day)

        if self.compensating_daily_balance:
            finish_now = Gtk.MenuItem(label="Concludi definitivamente adesso")
            finish_now.connect("activate", lambda *_: self.finish_daily_compensation_now())
            menu.append(finish_now)

        menu.append(Gtk.SeparatorMenuItem())

        markdown_item = Gtk.MenuItem(label="Mostra riepilogo")
        markdown_item.connect("activate", lambda *_: self.show_day_markdown())
        menu.append(markdown_item)

        menu.append(Gtk.SeparatorMenuItem())

        settings = Gtk.MenuItem(label="Impostazioni")
        settings.connect("activate", lambda *_: self.show_settings())
        menu.append(settings)

        menu.append(Gtk.SeparatorMenuItem())

        quit_item = Gtk.MenuItem(label="Esci")
        quit_item.connect("activate", lambda *_: self.quit())
        menu.append(quit_item)

        menu.show_all()
        self.indicator.set_menu(menu)

    def show_control(self) -> None:
        if self.control_window is None:
            self.control_window = ControlWindow(self)
        self.control_window.show_all()
        self.control_window.present()

    def show_settings(self) -> None:
        if self.settings_window and self.settings_window.get_visible():
            self.settings_window.present()
            return
        self.settings_window = SettingsWindow(self)

    def _queue_backup_metadata(self, original: Settings, updates: dict) -> None:
        """Apply worker results on GTK, never overwrite a new backup destination."""
        def apply() -> bool:
            if getattr(self, "_restored_data_pending_restart", False):
                return False
            current = Settings.load()
            valid = {
                key: value for key, value in updates.items()
                if (
                    key.startswith("local_backup_")
                    and current.local_backup_enabled == original.local_backup_enabled
                    and current.local_backup_folder == original.local_backup_folder
                    or key.startswith("google_drive_backup_")
                    and current.google_drive_backup_folder_uri == original.google_drive_backup_folder_uri
                )
                and current.google_drive_backup_frequency == original.google_drive_backup_frequency
            }
            if valid:
                self._update_persisted_backup_settings(**valid)
            return False
        if threading.get_ident() == self._gtk_thread_id:
            apply()
        else:
            GLib.idle_add(apply)

    def _update_persisted_backup_settings(self, **values: object) -> Settings:
        pending = Settings.load()
        if getattr(self, "_restored_data_pending_restart", False):
            return pending
        for key, value in values.items():
            if hasattr(pending, key):
                setattr(pending, key, value)
        pending.save()
        for key in values:
            if hasattr(self.settings, key):
                setattr(self.settings, key, getattr(pending, key))
        self._refresh_google_backup_settings_ui()
        return pending

    def _refresh_google_backup_settings_ui(self) -> None:
        # Qualunque risultato proveniente dai worker di backup deve rientrare
        # nel thread GTK prima di toccare widget o finestre. Aggiornare GTK da
        # un thread secondario può lasciare la finestra Impostazioni congelata.
        if threading.get_ident() != self._gtk_thread_id:
            GLib.idle_add(self._refresh_google_backup_settings_ui)
            return
        if self.settings_window and self.settings_window.get_visible():
            try:
                self.settings_window.refresh_backup_ui()
            except Exception:
                pass

    def set_backup_frequency(self, frequency: str) -> None:
        normalized = str(frequency or "off").strip().lower()
        if normalized not in {"off", "daily", "monthly"}:
            normalized = "off"
        self._update_persisted_backup_settings(
            google_drive_backup_frequency=normalized
        )
        self._backup_attempted_targets.clear()

    def set_google_drive_backup_frequency(self, frequency: str) -> None:
        self.set_backup_frequency(frequency)

    def set_local_backup_enabled(self, enabled: bool) -> None:
        self._update_persisted_backup_settings(
            local_backup_enabled=bool(enabled),
            local_backup_last_error="",
        )
        self._backup_attempted_targets.clear()

    def configure_local_backup_folder(
        self, parent: Optional[Gtk.Window] = None
    ) -> None:
        settings = Settings.load()
        dialog = Gtk.FileChooserDialog(
            title="Scegli la cartella per i backup locali",
            parent=parent,
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        dialog.add_buttons(
            "Annulla",
            Gtk.ResponseType.CANCEL,
            "Usa questa cartella",
            Gtk.ResponseType.OK,
        )
        dialog.set_local_only(True)
        dialog.set_create_folders(True)
        try:
            dialog.set_current_folder(settings.local_backup_folder)
        except Exception:
            pass
        response = dialog.run()
        folder = dialog.get_filename() if response == Gtk.ResponseType.OK else ""
        dialog.destroy()
        if not folder:
            return
        try:
            selected = Path(folder).expanduser().resolve()
            selected.mkdir(parents=True, exist_ok=True)
            probe = selected / ".workbreak-guard-write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
        except Exception as exc:
            self._show_backup_message(
                parent,
                "Cartella locale non utilizzabile",
                f"Non posso scrivere nella cartella selezionata: {exc}",
                error=True,
            )
            return
        self._update_persisted_backup_settings(
            local_backup_enabled=True,
            local_backup_folder=str(selected),
            local_backup_last_error="",
        )
        self._backup_attempted_targets.clear()
        def completed(success: bool, message: str) -> None:
            self._show_backup_message(
                parent,
                "Cartella locale configurata" if success else "Ci sono stati problemi",
                message,
                error=not success,
            )

        self.backup_data_async(
            manual=True,
            parent=parent,
            notify=False,
            targets={"local"},
            on_complete=completed,
        )

    @staticmethod
    def _is_google_drive_uri(uri: str) -> bool:
        normalized = str(uri or "").lower().replace("%3a", ":")
        return normalized.startswith("google-drive://") or (
            normalized.startswith("file://")
            and "/gvfs/google-drive:" in normalized
        )

    @staticmethod
    def _variant_value(value: object, default: object = "") -> object:
        try:
            return value.unpack()  # type: ignore[attr-defined]
        except Exception:
            return default if value is None else value

    def _google_drive_goa_accounts(self) -> list[tuple[str, str]]:
        """Legge gli account con servizio File direttamente da GNOME Online Accounts."""
        accounts: list[tuple[str, str]] = []
        try:
            connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            result = connection.call_sync(
                "org.gnome.OnlineAccounts",
                "/org/gnome/OnlineAccounts",
                "org.freedesktop.DBus.ObjectManager",
                "GetManagedObjects",
                None,
                GLib.VariantType.new("(a{oa{sa{sv}}})"),
                Gio.DBusCallFlags.NONE,
                5000,
                None,
            )
            managed_objects = result.unpack()[0]
            for interfaces in managed_objects.values():
                account = interfaces.get("org.gnome.OnlineAccounts.Account")
                files = interfaces.get("org.gnome.OnlineAccounts.Files")
                if not account or not files:
                    continue
                provider = str(
                    self._variant_value(account.get("ProviderType"), "") or ""
                ).lower()
                files_disabled = bool(
                    self._variant_value(account.get("FilesDisabled"), False)
                )
                uri = str(self._variant_value(files.get("Uri"), "") or "")
                if provider != "google" or files_disabled or not self._is_google_drive_uri(uri):
                    continue
                name = str(
                    self._variant_value(account.get("PresentationIdentity"), "")
                    or self._variant_value(account.get("Identity"), "")
                    or "Google Drive"
                )
                accounts.append((name, uri))
        except Exception:
            # GNOME Online Accounts può non essere disponibile su desktop non GNOME.
            pass
        return accounts

    def _google_drive_mounts(self) -> list[tuple[str, str]]:
        accounts: list[tuple[str, str]] = []
        seen: set[str] = set()

        def add_account(name: str, uri: str) -> None:
            normalized = str(uri or "").strip()
            if not normalized or normalized in seen:
                return
            seen.add(normalized)
            accounts.append((str(name or "Google Drive"), normalized))

        # Prima recupera gli account configurati, anche se Nautilus non li ha
        # ancora montati nella sessione corrente.
        for name, uri in self._google_drive_goa_accounts():
            add_account(name, uri)

        try:
            monitor = Gio.VolumeMonitor.get()
            for mount in monitor.get_mounts():
                root = mount.get_root()
                uri = root.get_uri() if root else ""
                name = str(mount.get_name() or "Google Drive")
                if self._is_google_drive_uri(uri):
                    add_account(name, uri)
        except Exception:
            pass

        # Fallback per versioni di GVFS che espongono solo il mount FUSE.
        runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        gvfs_dir = Path(runtime_dir) / "gvfs"
        try:
            for item in gvfs_dir.iterdir():
                if not item.name.startswith("google-drive:"):
                    continue
                add_account("Google Drive", item.resolve().as_uri())
        except Exception:
            pass
        return accounts

    @staticmethod
    def _mount_google_drive_uri(account_uri: str) -> str:
        """Tenta il montaggio tramite GIO e restituisce l'eventuale dettaglio."""
        gio_command = shutil.which("gio")
        if not gio_command:
            return "Comando gio non disponibile (pacchetto libglib2.0-bin)."
        try:
            result = subprocess.run(
                [gio_command, "mount", account_uri],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=45,
                check=False,
                env=WorkBreakApp._clean_subprocess_env(),
            )
        except subprocess.TimeoutExpired:
            return "Il montaggio di Google Drive non ha risposto entro 45 secondi."
        except Exception as exc:
            return str(exc)

        detail = (result.stderr or result.stdout or "").strip()
        if result.returncode == 0 or "already mounted" in detail.lower():
            return ""
        return detail or f"gio mount terminato con codice {result.returncode}."

    def _show_backup_message(
        self,
        parent: Optional[Gtk.Window],
        title: str,
        message: str,
        error: bool = False,
    ) -> None:
        # Non usare dialog.run(): un risultato di backup può arrivare da un
        # worker mentre è aperta un'altra finestra. I main loop annidati e la
        # modalità transiente potevano lasciare una finestra invisibile attiva
        # e far sembrare bloccati tutti gli altri controlli.
        safe_parent = parent
        if safe_parent is not None:
            try:
                if not safe_parent.get_visible():
                    safe_parent = None
            except Exception:
                safe_parent = None
        dialog = Gtk.MessageDialog(
            transient_for=safe_parent,
            flags=Gtk.DialogFlags.DESTROY_WITH_PARENT,
            message_type=(Gtk.MessageType.ERROR if error else Gtk.MessageType.INFO),
            buttons=Gtk.ButtonsType.OK,
            text=title,
        )
        dialog.set_modal(False)
        dialog.format_secondary_text(message)
        self._message_dialogs.append(dialog)

        def close_dialog(current: Gtk.MessageDialog, *_args) -> None:
            try:
                self._message_dialogs.remove(current)
            except ValueError:
                pass
            current.destroy()

        def delete_dialog(current: Gtk.MessageDialog, *_args) -> bool:
            close_dialog(current)
            return True

        dialog.connect("response", close_dialog)
        dialog.connect("delete-event", delete_dialog)
        dialog.show_all()
        dialog.present()

    def open_google_account_settings(
        self, parent: Optional[Gtk.Window] = None
    ) -> None:
        if not shutil.which("gnome-control-center"):
            self._show_backup_message(
                parent,
                "Gestione account non disponibile",
                "Account online di GNOME non è installato. Il backup locale resta "
                "comunque disponibile; per il file remoto installa GNOME Online "
                "Accounts e GVFS.",
                error=True,
            )
            return
        try:
            subprocess.Popen(
                ["gnome-control-center", "online-accounts"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                env=self._clean_subprocess_env(),
            )
        except Exception as exc:
            self._show_backup_message(
                parent,
                "Apertura non riuscita",
                f"Non è stato possibile aprire la gestione account: {exc}",
                error=True,
            )

    def _set_google_configure_busy(
        self, parent: Optional[Gtk.Window], busy: bool, label: str = ""
    ) -> None:
        if parent is None:
            return
        try:
            button = getattr(parent, "google_backup_configure", None)
            if button is None:
                return
            button.set_sensitive(not busy)
            if busy:
                button.set_label(label or "Ricerca account Google…")
            else:
                parent.refresh_backup_ui()
        except Exception:
            pass

    def configure_google_drive_backup(
        self, parent: Optional[Gtk.Window] = None
    ) -> None:
        if self._google_drive_discovery_busy or self._google_drive_probe_busy:
            self._show_backup_message(
                parent,
                "Operazione Google Drive in corso",
                "Attendi il completamento dell’operazione già avviata.",
            )
            return
        self._google_drive_discovery_busy = True
        self._set_google_configure_busy(parent, True, "Ricerca account Google…")

        def worker() -> None:
            try:
                mounts = self._google_drive_mounts()
                error = ""
            except Exception as exc:
                mounts = []
                error = str(exc)
            GLib.idle_add(
                self._finish_google_drive_discovery, parent, mounts, error
            )

        threading.Thread(
            target=worker,
            daemon=True,
            name="workbreak-guard-google-discovery",
        ).start()

    def _finish_google_drive_discovery(
        self,
        parent: Optional[Gtk.Window],
        mounts: list[tuple[str, str]],
        error: str,
    ) -> bool:
        self._google_drive_discovery_busy = False
        self._set_google_configure_busy(parent, False)
        if error:
            self._show_backup_message(
                parent,
                "Ricerca Google Drive non riuscita",
                error,
                error=True,
            )
            return False
        if not mounts:
            self._show_backup_message(
                parent,
                "Google Drive non disponibile",
                (
                    "Non risulta alcun account Google con il servizio File attivo "
                    "nella sessione GNOME. Apri Account online, seleziona l’account "
                    "Google e verifica che File sia abilitato. Non aggiungere un "
                    "duplicato dell’account già presente."
                ),
                error=True,
            )
            return False

        if len(mounts) == 1:
            name, uri = mounts[0]
            self._configure_google_drive_account(parent, name, uri)
            return False

        dialog = Gtk.Dialog(
            title="Scegli l’account Google Drive",
            transient_for=parent,
            flags=Gtk.DialogFlags.MODAL,
        )
        dialog.add_button("Annulla", Gtk.ResponseType.CANCEL)
        dialog.add_button("Usa questo account", Gtk.ResponseType.OK)
        content = dialog.get_content_area()
        content.set_spacing(10)
        content.set_border_width(14)
        info = Gtk.Label(
            label=(
                "Scegli l’account. WorkBreak Guard aggiornerà soltanto il file "
                f"{GOOGLE_DRIVE_BACKUP_FILENAME} nella radice del Drive."
            )
        )
        info.set_xalign(0)
        info.set_line_wrap(True)
        content.pack_start(info, False, False, 0)
        combo = Gtk.ComboBoxText()
        for index, (name, uri) in enumerate(mounts):
            account_label = name or "Google Drive"
            if uri and uri not in account_label:
                account_label = f"{account_label} — {uri}"
            combo.append(str(index), account_label)
        combo.set_active(0)
        content.pack_start(combo, False, False, 0)
        dialog.show_all()
        response = dialog.run()
        selected = combo.get_active_id() if response == Gtk.ResponseType.OK else ""
        dialog.destroy()
        if selected is None or selected == "":
            return False
        try:
            name, uri = mounts[int(selected)]
        except Exception:
            return False
        self._configure_google_drive_account(parent, name, uri)
        return False

    def _configure_google_drive_account(
        self,
        parent: Optional[Gtk.Window],
        account_name: str,
        account_uri: str,
    ) -> None:
        if self._google_drive_probe_busy:
            return
        self._google_drive_probe_busy = True
        self._set_google_configure_busy(parent, True, "Verifica account Google…")

        def worker() -> None:
            display_name = ""
            error = ""
            root = Gio.File.new_for_uri(account_uri)
            first_error = ""
            try:
                info = root.query_info(
                    "standard::display-name,standard::type",
                    Gio.FileQueryInfoFlags.NONE,
                    None,
                )
            except Exception as exc:
                first_error = str(exc)
                mount_error = self._mount_google_drive_uri(account_uri)
                try:
                    info = root.query_info(
                        "standard::display-name,standard::type",
                        Gio.FileQueryInfoFlags.NONE,
                        None,
                    )
                except Exception as retry_exc:
                    details = mount_error or str(retry_exc) or first_error
                    error = (
                        "L’account è stato trovato, ma il servizio File non può "
                        "essere montato. Verifica in Account online che File sia "
                        "attivo e che l’account non richieda nuovamente l’accesso. "
                        f"Dettaglio: {details}"
                    )
                    info = None
            if not error and info is not None:
                if info.get_file_type() != Gio.FileType.DIRECTORY:
                    error = (
                        "La destinazione restituita da GNOME non è una cartella "
                        "accessibile."
                    )
                else:
                    display_name = str(
                        info.get_display_name()
                        or account_name
                        or "Google Drive"
                    )
            GLib.idle_add(
                self._finish_google_drive_account_probe,
                parent,
                account_uri,
                display_name,
                error,
            )

        threading.Thread(
            target=worker,
            daemon=True,
            name="workbreak-guard-google-probe",
        ).start()

    def _finish_google_drive_account_probe(
        self,
        parent: Optional[Gtk.Window],
        account_uri: str,
        display_name: str,
        error: str,
    ) -> bool:
        self._google_drive_probe_busy = False
        self._set_google_configure_busy(parent, False)
        if error:
            self._show_backup_message(
                parent,
                "Account Google Drive non accessibile",
                error,
                error=True,
            )
            return False

        self._update_persisted_backup_settings(
            google_drive_backup_folder_uri=account_uri,
            google_drive_backup_folder_name=display_name,
            google_drive_backup_single_file_configured=True,
            google_drive_backup_last_error="",
        )
        self._backup_attempted_targets.clear()

        def completed(success: bool, message: str) -> None:
            self._show_backup_message(
                parent,
                "Backup Google Drive configurato"
                if success
                else "Ci sono stati problemi",
                message,
                error=not success,
            )

        self.backup_data_async(
            manual=True,
            parent=parent,
            notify=False,
            targets={"google"},
            on_complete=completed,
        )
        return False

    def disconnect_google_drive_backup(
        self, parent: Optional[Gtk.Window] = None
    ) -> None:
        dialog = Gtk.MessageDialog(
            transient_for=parent,
            flags=Gtk.DialogFlags.MODAL,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.NONE,
            text="Scollegare il file di backup Google Drive?",
        )
        dialog.format_secondary_text(
            f"Il file {GOOGLE_DRIVE_BACKUP_FILENAME} già presente su Drive "
            "non verrà cancellato. "
            "Il backup locale e la sua pianificazione resteranno attivi."
        )
        dialog.add_button("Annulla", Gtk.ResponseType.CANCEL)
        dialog.add_button("Scollega", Gtk.ResponseType.OK)
        response = dialog.run()
        dialog.destroy()
        if response != Gtk.ResponseType.OK:
            return
        self._update_persisted_backup_settings(
            google_drive_backup_folder_uri="",
            google_drive_backup_folder_name="",
            google_drive_backup_single_file_configured=False,
            google_drive_backup_last_success_at="",
            google_drive_backup_last_error="",
            google_drive_backup_last_auto_key="",
        )
        self._backup_attempted_targets.clear()

    @staticmethod
    def _json_from_file(path: Path, required: bool = False) -> object:
        if not path.exists():
            if required:
                raise FileNotFoundError(str(path))
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ValueError(f"JSON non valido in {path.name}: {exc}") from exc

    def _build_live_backup_payload(self, backup_type: str) -> dict:
        """Capture a consistent snapshot on the GTK thread before transfer."""
        return {
            "backup_format": "workbreak-guard-portable-json",
            "schema_version": 1,
            "application": {"id": APP_ID, "name": APP_NAME},
            "created_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "backup_type": backup_type,
            "data": {
                "settings.json": asdict(Settings.load()),
                "activity-log.json": self._activity_log_snapshot(),
                "runtime-state.json": self._runtime_state_payload(),
            },
        }

    def _build_backup_payload(self, backup_type: str) -> dict:
        # Il backup gira in un worker: non serializzare qui il dizionario vivo,
        # perché json.dumps trattiene il GIL e può congelare GTK. I file vengono
        # aggiornati periodicamente in modo atomico e sono sempre leggibili.
        return {
            "backup_format": "workbreak-guard-portable-json",
            "schema_version": 1,
            "application": {
                "id": APP_ID,
                "name": APP_NAME,
            },
            "created_at": dt.datetime.now().astimezone().isoformat(
                timespec="seconds"
            ),
            "backup_type": backup_type,
            "data": {
                "settings.json": self._json_from_file(CONFIG_FILE, required=True),
                "activity-log.json": self._json_from_file(
                    ACTIVITY_LOG_FILE, required=False
                ),
                "runtime-state.json": self._json_from_file(
                    RUNTIME_STATE_FILE, required=False
                ),
            },
        }

    def _build_google_drive_backup_payload(self, backup_type: str) -> dict:
        # Legacy internal helper; use live snapshot, not stale disk state.
        return self._build_live_backup_payload(backup_type)

    @staticmethod
    def _is_gio_error(exc: Exception, code: Gio.IOErrorEnum) -> bool:
        try:
            return isinstance(exc, GLib.Error) and exc.matches(
                Gio.io_error_quark(), code
            )
        except Exception:
            return False

    @classmethod
    def _delete_gio_file_if_present(cls, destination: Gio.File) -> None:
        try:
            destination.delete(None)
        except Exception as exc:
            if cls._is_gio_error(exc, Gio.IOErrorEnum.NOT_FOUND):
                return
            raise

    @staticmethod
    def _run_gio_transfer_helper(
        mode: str,
        source: str,
        destination: str,
        timeout_seconds: int = 45,
    ) -> None:
        """Esegue il trasferimento GVfs fuori dal processo GTK.

        Alcuni backend Google Drive possono restare bloccati dentro una chiamata
        GIO sincrona. Il processo separato permette di imporre un timeout reale:
        anche in caso di mount GVfs non responsivo l'interfaccia continua a
        funzionare e il helper viene terminato.
        """
        helper = r"""
import os
import sys
import hashlib
import json
import tempfile
from pathlib import Path

import gi
from gi.repository import Gio, GLib


def fail(message):
    print(str(message), file=sys.stderr)
    raise SystemExit(2)


def write_remote(local_path, remote_uri):
    destination = Gio.File.new_for_uri(remote_uri)
    preserve_remote(remote_uri)
    # For native files GIO supports atomic replacement. The Google Drive
    # backend may not, so retain its documented delete/create fallback.
    if destination.is_native():
        stream = destination.replace(None, False, Gio.FileCreateFlags.PRIVATE, None)
        upload_stream(local_path, stream)
        verify_remote(local_path, remote_uri)
        return
    try:
        destination.delete(None)
    except Exception as exc:
        try:
            missing = isinstance(exc, GLib.Error) and exc.matches(
                Gio.io_error_quark(), Gio.IOErrorEnum.NOT_FOUND
            )
        except Exception:
            missing = False
        if not missing:
            raise

    # Remote permissions are defined by the mounted account/backend.
    stream = destination.create(Gio.FileCreateFlags.NONE, None)
    upload_stream(local_path, stream)
    verify_remote(local_path, remote_uri)


def upload_stream(local_path, stream):
    closed = False
    try:
        with open(local_path, "rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                offset = 0
                while offset < len(chunk):
                    written = stream.write(chunk[offset:], None)
                    if not written:
                        raise OSError("Google Drive non ha accettato altri dati")
                    offset += int(written)
        stream.flush(None)
        stream.close(None)
        closed = True
    finally:
        if not closed:
            try:
                stream.close(None)
            except Exception:
                pass


def verify_remote(local_path, remote_uri):
    expected = hashlib.sha256()
    with open(local_path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            expected.update(block)
    actual = hashlib.sha256()
    stream = Gio.File.new_for_uri(remote_uri).read(None)
    try:
        while True:
            block = bytes(stream.read_bytes(1024 * 1024, None).get_data())
            if not block:
                break
            actual.update(block)
    finally:
        stream.close(None)
    if actual.digest() != expected.digest():
        raise OSError("Verifica SHA-256 del backup remoto fallita")


def read_remote(remote_uri, local_path):
    source = Gio.File.new_for_uri(remote_uri)
    stream = source.read(None)
    try:
        with open(local_path, "wb") as handle:
            while True:
                block = stream.read_bytes(1024 * 1024, None)
                data = bytes(block.get_data())
                if not data:
                    break
                handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        try:
            stream.close(None)
        except Exception:
            pass


def preserve_remote(remote_uri):
    # GVfs Google Drive may not implement atomic replacement. Preserve the
    # previous valid remote file locally BEFORE any destructive operation.
    folder = Path.home() / ".config" / "workbreak-guard" / "remote-recovery"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = hashlib.sha256(remote_uri.encode("utf-8")).hexdigest()
    fd, name = tempfile.mkstemp(prefix=".remote-", suffix=".tmp", dir=folder)
    os.close(fd)
    try:
        try:
            read_remote(remote_uri, name)
        except GLib.Error as exc:
            if exc.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_FOUND):
                return
            raise
        # Do not replace a known-good recovery copy with an interrupted upload.
        try:
            with open(name, encoding="utf-8") as handle:
                previous = json.load(handle)
            valid = isinstance(previous, dict) and (
                previous.get("backup_format") == "workbreak-guard-portable-json"
            ) and isinstance(previous.get("data"), dict)
        except (ValueError, UnicodeError):
            valid = False
        if valid:
            os.replace(name, folder / (key + ".json"))
            directory_fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if os.path.exists(name):
            os.unlink(name)


try:
    operation, first, second = sys.argv[1:4]
    if operation == "write":
        write_remote(first, second)
    elif operation == "read":
        read_remote(first, second)
    else:
        fail("Operazione helper non valida")
except BaseException as exc:
    if isinstance(exc, SystemExit):
        raise
    fail(exc)
"""
        python = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else sys.executable
        try:
            result = subprocess.run(
                [python, "-I", "-c", helper, mode, source, destination],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=max(5, int(timeout_seconds)),
                check=False,
                env=WorkBreakApp._clean_subprocess_env(),
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(
                f"Google Drive non ha risposto entro {timeout_seconds} secondi"
            ) from exc
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            raise RuntimeError(
                detail or f"Helper Google Drive terminato con codice {result.returncode}"
            )

    @classmethod
    def _copy_local_file_to_gio(
        cls, source_path: Path, destination: Gio.File
    ) -> None:
        cls._run_gio_transfer_helper(
            "write",
            str(source_path),
            destination.get_uri(),
        )

    @classmethod
    def _copy_gio_file_to_local(
        cls, source: Gio.File, destination_path: Path
    ) -> None:
        destination_path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=f".{destination_path.name}.",
                                    dir=destination_path.parent)
        os.close(fd)
        temp = Path(name)
        try:
            cls._run_gio_transfer_helper(
                "read",
                source.get_uri(),
                str(temp),
            )
            temp.replace(destination_path)
        finally:
            try:
                temp.unlink(missing_ok=True)
            except Exception:
                pass

    def _current_backup_schedule_key(
        self, now: Optional[dt.datetime] = None, settings: Optional[Settings] = None
    ) -> str:
        current = now or dt.datetime.now()
        frequency = (settings if settings is not None else Settings.load()).google_drive_backup_frequency
        if frequency == "daily":
            return f"daily:{current.date().isoformat()}"
        if frequency == "monthly":
            return f"monthly:{current:%Y-%m}"
        return ""

    @staticmethod
    def _write_local_backup_file(source: Path, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=f".{destination.name}.", dir=destination.parent)
        temp = Path(name)
        try:
            with os.fdopen(fd, "wb") as output, source.open("rb") as input_file:
                shutil.copyfileobj(input_file, output)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temp, destination)
        finally:
            temp.unlink(missing_ok=True)

    @staticmethod
    def _friendly_local_backup_error(exc: Exception) -> str:
        text = str(exc).strip() or exc.__class__.__name__
        return f"Backup locale non riuscito: {text}"

    @staticmethod
    def _friendly_google_drive_error(exc: Exception) -> str:
        text = str(exc).strip() or exc.__class__.__name__
        lowered = text.lower()
        if "not mounted" in lowered or "mount" in lowered:
            return (
                "Google Drive non è montato. Apri File → Altre posizioni e accedi "
                "al Drive già collegato, poi riconfigura l’account nell’app."
            )
        if (
            "permission" in lowered
            or "denied" in lowered
            or "sola lettura" in lowered
        ):
            return (
                "Google Drive non consente di aggiornare il file di backup. "
                "Verifica che l’account sia accessibile e non in sola lettura."
            )
        if (
            "timed out" in lowered
            or "timeout" in lowered
            or "non ha risposto" in lowered
        ):
            return "Connessione a Google Drive scaduta. Controlla Internet e riprova."
        if (
            "not supported" in lowered
            or "non supportata (15)" in lowered
            or "not-supported" in lowered
        ):
            return (
                "Il backend Google Drive di GNOME ha rifiutato l’operazione di "
                "scrittura. Riconfigura l’account nell’app e riprova; se persiste, "
                "apri una volta Google Drive in File per rinnovare il mount GVfs."
            )
        return f"Backup Google Drive non riuscito: {text}"

    def _reserve_backup_slot(self) -> bool:
        with self._backup_state_lock:
            if self._backup_busy or getattr(self, "_restored_data_pending_restart", False):
                return False
            self._backup_busy = True
            return True

    def _release_backup_slot(self) -> None:
        with self._backup_state_lock:
            self._backup_busy = False

    def _finish_backup_async(
        self,
        success: bool,
        message: str,
        parent: Optional[Gtk.Window],
        notify: bool,
        on_complete: Optional[Callable[[bool, str], None]],
    ) -> bool:
        # Questa callback gira sempre nel main loop GTK.
        safe_parent = parent
        if safe_parent is not None:
            try:
                if not safe_parent.get_visible():
                    safe_parent = None
            except Exception:
                safe_parent = None
        if notify:
            has_valid_copy = "Backup creato correttamente:" in message
            self._show_backup_message(
                safe_parent,
                (
                    "Backup completato"
                    if success
                    else (
                        "Backup locale completato con avvisi"
                        if has_valid_copy
                        else "Ci sono stati problemi"
                    )
                ),
                message,
                error=not has_valid_copy,
            )
        if on_complete is not None:
            try:
                on_complete(success, message)
            except Exception:
                pass
        self._refresh_google_backup_settings_ui()
        return False

    def backup_data_async(
        self,
        manual: bool = False,
        parent: Optional[Gtk.Window] = None,
        notify: bool = False,
        targets: Optional[set[str]] = None,
        on_complete: Optional[Callable[[bool, str], None]] = None,
    ) -> bool:
        """Avvia il backup senza bloccare il main loop GTK."""
        if not self._reserve_backup_slot():
            message = "Un backup è già in corso."
            if notify:
                self._show_backup_message(parent, "Backup già in corso", message)
            return False

        try:
            snapshot = self._build_live_backup_payload("manual" if manual else "automatic")
        except Exception as exc:
            self._release_backup_slot()
            message = f"Impossibile preparare il backup: {exc}"
            if notify:
                self._show_backup_message(parent, "Ci sono stati problemi", message, error=True)
            if on_complete is not None:
                on_complete(False, message)
            return False

        def worker() -> None:
            try:
                success, message = self.backup_data(
                    manual=manual,
                    parent=None,
                    notify=False,
                    targets=set(targets or ()),
                    _slot_reserved=True,
                    _snapshot=snapshot,
                )
            except Exception as exc:
                self._release_backup_slot()
                success = False
                message = f"Backup non riuscito: {exc}"
            GLib.idle_add(
                self._finish_backup_async,
                success,
                message,
                parent,
                notify,
                on_complete,
            )

        try:
            threading.Thread(
                target=worker,
                name="workbreak-guard-backup",
                daemon=True,
            ).start()
        except Exception as exc:
            self._release_backup_slot()
            message = f"Impossibile avviare il backup: {exc}"
            if notify:
                self._show_backup_message(parent, "Ci sono stati problemi", message, error=True)
            return False
        return True

    def backup_data(
        self,
        manual: bool = False,
        parent: Optional[Gtk.Window] = None,
        notify: bool = False,
        targets: Optional[set[str]] = None,
        _slot_reserved: bool = False,
        _snapshot: Optional[dict] = None,
    ) -> tuple[bool, str]:
        if not _slot_reserved and not self._reserve_backup_slot():
            message = "Un backup è già in corso."
            if notify:
                self._show_backup_message(parent, "Backup già in corso", message)
            return False, message

        settings = (Settings(**_snapshot["data"]["settings.json"])
                    if _snapshot is not None else Settings.load())
        requested = set(targets or ())
        if not requested:
            if settings.local_backup_enabled:
                requested.add("local")
            if settings.google_drive_backup_folder_uri:
                requested.add("google")
        if "local" in requested and not settings.local_backup_enabled:
            requested.remove("local")
        if "google" in requested and not settings.google_drive_backup_folder_uri:
            requested.remove("google")
        if not requested:
            message = (
                "Nessuna destinazione attiva. Abilita il backup locale oppure "
                "configura Google Drive."
            )
            if notify:
                self._show_backup_message(
                    parent, "Backup non configurato", message, error=True
                )
            self._release_backup_slot()
            return False, message

        temp_path: Optional[Path] = None
        successes: list[str] = []
        errors: list[str] = []
        updates: dict[str, object] = {}
        try:
            payload = _snapshot if _snapshot is not None else self._build_live_backup_payload(
                "manual" if manual else "automatic"
            )
            schedule_key = "" if manual else self._current_backup_schedule_key(
                dt.datetime.fromisoformat(payload["created_at"]), settings
            )
            timestamp = dt.datetime.now().strftime("%Y-%m-%d_%H%M%S_%f")
            filename = f"workbreak-guard-backup-{timestamp}.json"
            with tempfile.NamedTemporaryFile(
                prefix="workbreak-guard-backup-",
                suffix=".json",
                delete=False,
                mode="w", encoding="utf-8",
            ) as handle:
                temp_path = Path(handle.name)
                # Compact portable JSON keeps the same schema and reduces disk,
                # network traffic and peak memory from building a large string.
                dump_portable_backup(payload, handle)
            now_text = dt.datetime.now().astimezone().isoformat(timespec="seconds")

            if "local" in requested:
                try:
                    local_dir = Path(settings.local_backup_folder).expanduser()
                    destination = local_dir / filename
                    self._write_local_backup_file(temp_path, destination)
                    successes.append(f"copia locale: {destination}")
                    updates.update(
                        local_backup_last_success_at=now_text,
                        local_backup_last_error="",
                    )
                    if schedule_key:
                        updates["local_backup_last_auto_key"] = schedule_key
                except Exception as exc:
                    message = self._friendly_local_backup_error(exc)
                    errors.append(message)
                    updates["local_backup_last_error"] = message

            if "google" in requested:
                try:
                    folder = Gio.File.new_for_uri(
                        settings.google_drive_backup_folder_uri
                    )
                    # All potentially blocking remote I/O runs in the bounded helper.
                    destination = folder.get_child(
                        GOOGLE_DRIVE_BACKUP_FILENAME
                    )
                    self._copy_local_file_to_gio(temp_path, destination)
                    successes.append(
                        "file Google Drive aggiornato: "
                        + (
                            settings.google_drive_backup_folder_name
                            or settings.google_drive_backup_folder_uri
                        )
                        + f"/{GOOGLE_DRIVE_BACKUP_FILENAME}"
                    )
                    updates.update(
                        google_drive_backup_last_success_at=now_text,
                        google_drive_backup_last_error="",
                    )
                    if schedule_key:
                        updates["google_drive_backup_last_auto_key"] = schedule_key
                except Exception as exc:
                    message = self._friendly_google_drive_error(exc)
                    errors.append(message)
                    updates["google_drive_backup_last_error"] = message

            if updates:
                self._queue_backup_metadata(settings, updates)

            lines = []
            if successes:
                lines.append("Backup creato correttamente:")
                lines.extend(f"• {item}" for item in successes)
            if errors:
                if lines:
                    lines.append("")
                lines.append("Problemi riscontrati:")
                lines.extend(f"• {item}" for item in errors)
                if "local" in requested and any(
                    item.startswith("copia locale:") for item in successes
                ):
                    lines.append(
                        "La copia locale è comunque valida e può essere usata "
                        "per il ripristino."
                    )
            message = "\n".join(lines)
            complete_success = bool(successes) and not errors
            if notify:
                self._show_backup_message(
                    parent,
                    (
                        "Backup completato"
                        if complete_success
                        else (
                            "Backup locale completato con avvisi"
                            if successes
                            else "Ci sono stati problemi"
                        )
                    ),
                    message,
                    error=not successes,
                )
            return complete_success, message
        except Exception as exc:
            message = f"Impossibile preparare il backup: {exc}"
            failure_updates: dict[str, object] = {}
            if "local" in requested:
                failure_updates["local_backup_last_error"] = message
            if "google" in requested:
                failure_updates["google_drive_backup_last_error"] = message
            if failure_updates:
                self._queue_backup_metadata(settings, failure_updates)
            if notify:
                self._show_backup_message(
                    parent,
                    "Ci sono stati problemi",
                    message,
                    error=True,
                )
            return False, message
        finally:
            self._release_backup_slot()
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except Exception:
                    pass

    def backup_to_google_drive(
        self,
        manual: bool = False,
        parent: Optional[Gtk.Window] = None,
        notify: bool = False,
    ) -> tuple[bool, str]:
        return self.backup_data(
            manual=manual,
            parent=parent,
            notify=notify,
            targets={"google"},
        )

    def _scheduled_backup_due(
        self, now: dt.datetime, settings: Settings
    ) -> tuple[bool, str]:
        frequency = settings.google_drive_backup_frequency
        if frequency == "daily":
            scheduled = dt.datetime.combine(
                now.date(), parse_hhmm(settings.morning_start)
            )
            if now < scheduled:
                return False, ""
            return True, f"daily:{now.date().isoformat()}"
        if frequency == "monthly":
            return True, f"monthly:{now:%Y-%m}"
        return False, ""

    def _check_scheduled_backup(self, now: dt.datetime) -> None:
        monotonic_now = time.monotonic()
        if monotonic_now < self._backup_next_check_monotonic:
            return
        self._backup_next_check_monotonic = monotonic_now + 30
        settings = Settings.load()
        due, key = self._scheduled_backup_due(now, settings)
        if not due or not key:
            return

        targets: set[str] = set()
        local_attempt = f"local:{key}"
        google_attempt = f"google:{key}"
        self._backup_attempted_targets.intersection_update({local_attempt, google_attempt})
        if (
            settings.local_backup_enabled
            and settings.local_backup_last_auto_key != key
            and local_attempt not in self._backup_attempted_targets
        ):
            targets.add("local")
            self._backup_attempted_targets.add(local_attempt)
        if (
            settings.google_drive_backup_folder_uri
            and settings.google_drive_backup_last_auto_key != key
            and google_attempt not in self._backup_attempted_targets
        ):
            targets.add("google")
            self._backup_attempted_targets.add(google_attempt)
        if targets:
            def completed(success: bool, _message: str) -> None:
                if not success:
                    # Le destinazioni già riuscite vengono escluse dal loro auto_key.
                    # Ritenta quelle fallite senza martellare un Drive offline.
                    for target in targets:
                        self._backup_attempted_targets.discard(f"{target}:{key}")
                    self._backup_next_check_monotonic = max(
                        self._backup_next_check_monotonic, time.monotonic() + 300
                    )

            started = self.backup_data_async(
                manual=False,
                notify=False,
                targets=targets,
                on_complete=completed,
            )
            if not started:
                for target in targets:
                    self._backup_attempted_targets.discard(f"{target}:{key}")

    def _check_scheduled_google_drive_backup(self, now: dt.datetime) -> None:
        self._check_scheduled_backup(now)

    @staticmethod
    def _validate_backup_payload(payload: object) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("Il file selezionato non contiene un oggetto JSON")
        if payload.get("backup_format") != "workbreak-guard-portable-json":
            raise ValueError("Il file non è un backup di WorkBreak Guard")
        if int(payload.get("schema_version", 0)) != 1:
            raise ValueError("Versione del backup non supportata")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise ValueError("Il backup non contiene la sezione dati")
        settings = data.get("settings.json")
        activity = data.get("activity-log.json")
        runtime = data.get("runtime-state.json")
        if not isinstance(settings, dict):
            raise ValueError("settings.json mancante o non valido")
        candidate = Settings()
        for key, value in settings.items():
            if key in Settings.__dataclass_fields__:
                setattr(candidate, key, value)
        candidate.sanitize()
        if activity is not None and (
            not isinstance(activity, dict)
            or not isinstance(activity.get("days"), dict)
        ):
            raise ValueError("activity-log.json non valido")
        if runtime is not None and not isinstance(runtime, dict):
            raise ValueError("runtime-state.json non valido")
        if activity is not None:
            archived = activity.get("archived_days", {})
            index = activity.get("archived_day_index", {})
            if (not isinstance(archived, dict) or not isinstance(index, dict)
                    or (index and not isinstance(payload, StagedBackup))):
                raise ValueError("Il backup deve contenere i dati storici, non riferimenti locali")
            if set(activity["days"]) & (set(archived) | set(index)) or set(archived) & set(index):
                raise ValueError("Giornata duplicata nello storico e nell'archivio")
            for group in (activity["days"], archived):
                for key, stats in group.items():
                    validate_backup_day(key, stats)
            for key, digest in index.items():
                dt.date.fromisoformat(key)
                archived_day_path(digest)
        return payload

    @staticmethod
    def _atomic_write_json(path: Path, payload: object) -> None:
        write_private_json(path, payload, compact=False)

    def _write_local_restore_safety_backup(self) -> Path:
        RESTORE_SAFETY_DIR.mkdir(parents=True, exist_ok=True)
        payload = self._build_backup_payload("pre-restore-safety")
        # Restore is invoked on the GTK thread: preserve the latest in-memory
        # seconds, not only the last periodic checkpoint on disk.
        payload["data"]["activity-log.json"] = clone_json_tree(self.activity_log)
        payload["data"]["runtime-state.json"] = self._runtime_state_payload()
        filename = (
            "workbreak-guard-before-restore-"
            + dt.datetime.now().strftime("%Y-%m-%d_%H%M%S_%f")
            + ".json"
        )
        path = RESTORE_SAFETY_DIR / filename
        fd, name = tempfile.mkstemp(prefix=".restore-safety-", dir=path.parent)
        temp = Path(name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                dump_portable_backup(payload, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, path)
            sync_directory(path.parent)
        finally:
            temp.unlink(missing_ok=True)
        return path

    def _apply_restored_backup(self, payload: dict) -> Path:
        if self._restored_data_pending_restart or RESTORE_JOURNAL_FILE.exists():
            raise RuntimeError("Riavvia prima di ripetere il ripristino")
        if not self._reserve_backup_slot():
            raise RuntimeError("Un backup è in corso. Riprova al termine.")
        try:
            return self._apply_restored_backup_reserved(payload)
        finally:
            self._release_backup_slot()

    def _apply_restored_backup_reserved(self, payload: dict) -> Path:
        self._validate_backup_payload(payload)
        safety_path = self._write_local_restore_safety_backup()
        current = Settings.load()
        data = payload["data"]
        restored_settings = dict(data["settings.json"])
        preserved_fields = (
            "local_backup_enabled",
            "local_backup_folder",
            "local_backup_last_success_at",
            "local_backup_last_error",
            "local_backup_last_auto_key",
            "google_drive_backup_frequency",
            "google_drive_backup_folder_uri",
            "google_drive_backup_folder_name",
            "google_drive_backup_single_file_configured",
            "google_drive_backup_last_success_at",
            "google_drive_backup_last_error",
            "google_drive_backup_last_auto_key",
        )
        for field_name in preserved_fields:
            restored_settings[field_name] = getattr(current, field_name)

        # Invalida i worker precedenti prima di sostituire i dati ripristinati.
        with self._activity_save_lock:
            self._activity_save_generation += 1
            self._activity_save_pending_payload = None
        with self._runtime_write_lock:
            self._runtime_write_generation += 1
            self._runtime_write_pending = None
        activity = data.get("activity-log.json")
        if activity is None:
            activity = {
                "schema_version": 6,
                "days": {},
                "projects": {},
                "balance_enabled_from": dt.date.today().isoformat(),
                "balance_settlements": {},
            }
        activity = materialize_activity_archive(activity)
        transaction = {"settings.json": restored_settings,
                       "activity-log.json": activity,
                       "runtime-state.json": data.get("runtime-state.json")}
        write_private_json(RESTORE_JOURNAL_FILE, transaction)
        # Keep the journal until the replacement process starts. Even if an
        # old dialog writes stale settings, startup will replay the restore.
        self._restored_data_pending_restart = True
        sync_directory(RESTORE_JOURNAL_FILE.parent)
        apply_restore_journal(transaction, clear=False)
        self.activity_log = self._load_activity_log()
        self._refresh_google_backup_settings_ui()
        return safety_path

    def _restart_after_restore(self) -> None:
        self._restart_requested = True
        self._ui_watchdog_stop.set()
        Gtk.main_quit()

    def _restore_from_gio_source(
        self,
        source: Gio.File,
        parent: Optional[Gtk.Window],
        source_label: str,
    ) -> None:
        if getattr(self, "_google_restore_busy", False) or self._restored_data_pending_restart:
            self._show_backup_message(parent, "Ripristino già in corso", "Attendi il termine del ripristino.")
            return
        self._set_google_restore_busy(parent, True)
        def worker():
            temp_path = None
            payload = None
            error = ""
            try:
                local_path = source.get_path()
                if local_path:
                    payload = read_portable_backup(Path(local_path))
                else:
                    with tempfile.NamedTemporaryFile(prefix="workbreak-guard-restore-", suffix=".json", delete=False) as handle:
                        temp_path = Path(handle.name)
                    self._copy_gio_file_to_local(source, temp_path)
                    payload = read_portable_backup(temp_path)
            except Exception as exc:
                error = str(exc) or exc.__class__.__name__
            finally:
                if temp_path is not None:
                    temp_path.unlink(missing_ok=True)
            def finish():
                try:
                    if error:
                        self._show_backup_message(parent, "Ci sono stati problemi", f"Ripristino non riuscito: {error}", error=True)
                    elif not self._restored_data_pending_restart and not getattr(self, "_quitting", False):
                        self._confirm_and_apply_restore_payload(payload, parent, source_label)
                finally:
                    self._set_google_restore_busy(parent, False)
                return False
            GLib.idle_add(finish)
        try:
            threading.Thread(target=worker, daemon=True, name="wbg-local-restore").start()
        except RuntimeError as exc:
            self._set_google_restore_busy(parent, False)
            self._show_backup_message(parent, "Ripristino non riuscito", str(exc), error=True)

    def restore_from_backup(
        self, parent: Optional[Gtk.Window] = None
    ) -> None:
        settings = Settings.load()
        dialog = Gtk.FileChooserDialog(
            title="Scegli il backup WorkBreak Guard da ripristinare",
            parent=parent,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.add_buttons(
            "Annulla",
            Gtk.ResponseType.CANCEL,
            "Ripristina questo backup",
            Gtk.ResponseType.OK,
        )
        dialog.set_local_only(True)
        local_folder = Path(settings.local_backup_folder).expanduser()
        try:
            if local_folder.exists():
                dialog.set_current_folder(str(local_folder))
        except Exception:
            pass
        file_filter = Gtk.FileFilter()
        file_filter.set_name("Backup JSON WorkBreak Guard")
        file_filter.add_pattern("workbreak-guard-backup-*.json")
        file_filter.add_pattern("*.json")
        dialog.add_filter(file_filter)
        response = dialog.run()
        selected_path = (
            dialog.get_filename() if response == Gtk.ResponseType.OK else ""
        )
        dialog.destroy()
        if not selected_path:
            return
        self._restore_from_gio_source(
            Gio.File.new_for_path(selected_path),
            parent,
            selected_path,
        )

    def _set_google_restore_busy(
        self, parent: Optional[Gtk.Window], busy: bool
    ) -> None:
        self._google_restore_busy = busy
        settings_window = parent if isinstance(parent, SettingsWindow) else None
        if settings_window is None:
            settings_window = self.settings_window
        if settings_window is None:
            return
        try:
            settings_window.google_backup_restore.set_sensitive(not busy)
            settings_window.google_backup_restore.set_label(
                "Download backup da Google Drive…"
                if busy
                else "Ripristina dal file su Google Drive"
            )
        except Exception:
            pass

    def _google_restore_worker(
        self,
        source_uri: str,
        parent: Optional[Gtk.Window],
        source_label: str,
    ) -> None:
        temp_path: Optional[Path] = None
        payload: Optional[dict] = None
        error_text = ""
        try:
            with tempfile.NamedTemporaryFile(
                prefix="workbreak-guard-restore-",
                suffix=".json",
                delete=False,
            ) as handle:
                temp_path = Path(handle.name)
            source = Gio.File.new_for_uri(source_uri)
            self._copy_gio_file_to_local(source, temp_path)
            payload = read_portable_backup(temp_path)
        except Exception as exc:
            error_text = str(exc).strip() or exc.__class__.__name__
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except Exception:
                    pass
        GLib.idle_add(
            self._finish_google_restore_worker,
            parent,
            source_label,
            payload,
            error_text,
        )

    def _finish_google_restore_worker(
        self,
        parent: Optional[Gtk.Window],
        source_label: str,
        payload: Optional[dict],
        error_text: str,
    ) -> bool:
        if error_text or payload is None:
            self._set_google_restore_busy(parent, False)
            self._show_backup_message(
                parent,
                "Backup Google Drive non trovato",
                (
                    f"Non riesco a leggere {GOOGLE_DRIVE_BACKUP_FILENAME} "
                    f"dall’account configurato: {error_text or 'file non valido'}"
                ),
                error=True,
            )
            return False

        try:
            if not self._restored_data_pending_restart and not getattr(self, "_quitting", False):
                self._confirm_and_apply_restore_payload(payload, parent, source_label)
        finally:
            self._set_google_restore_busy(parent, False)
        return False

    def _confirm_and_apply_restore_payload(
        self,
        payload: dict,
        parent: Optional[Gtk.Window],
        source_label: str,
    ) -> None:
        try:
            created_at = str(payload.get("created_at", "data sconosciuta"))
            confirm = Gtk.MessageDialog(
                transient_for=parent,
                flags=Gtk.DialogFlags.MODAL,
                message_type=Gtk.MessageType.WARNING,
                buttons=Gtk.ButtonsType.NONE,
                text="Ripristinare il backup selezionato?",
            )
            confirm.format_secondary_text(
                f"Origine: {source_label}\n"
                f"Backup creato: {created_at}\n\n"
                "Impostazioni, attività e stato salvato verranno sostituiti. "
                "Prima del ripristino sarà creato automaticamente un backup "
                "di sicurezza locale."
            )
            confirm.add_button("Annulla", Gtk.ResponseType.CANCEL)
            confirm.add_button("Ripristina", Gtk.ResponseType.OK)
            confirmed = confirm.run()
            confirm.destroy()
            if confirmed != Gtk.ResponseType.OK:
                return
            safety_path = self._apply_restored_backup(payload)
            completed = Gtk.MessageDialog(
                transient_for=parent,
                flags=Gtk.DialogFlags.MODAL,
                message_type=Gtk.MessageType.INFO,
                buttons=Gtk.ButtonsType.NONE,
                text="Ripristino completato",
            )
            completed.format_secondary_text(
                "I dati sono stati ripristinati e il timer è stato congelato per "
                "evitare di sovrascrivere lo stato recuperato.\n\n"
                f"Backup di sicurezza locale: {safety_path}"
            )
            completed.add_button("Riavvierò più tardi", Gtk.ResponseType.CANCEL)
            completed.add_button("Riavvia ora", Gtk.ResponseType.OK)
            restart_response = completed.run()
            completed.destroy()
            if restart_response == Gtk.ResponseType.OK:
                self._restart_after_restore()
        except Exception as exc:
            self._show_backup_message(
                parent,
                "Ci sono stati problemi",
                f"Ripristino non riuscito: {exc}",
                error=True,
            )

    def restore_from_google_drive_backup(
        self, parent: Optional[Gtk.Window] = None
    ) -> None:
        settings = Settings.load()
        if not settings.google_drive_backup_folder_uri:
            self._show_backup_message(
                parent,
                "Google Drive non configurato",
                "Configura prima l’account Google Drive nelle impostazioni.",
                error=True,
            )
            return
        if self._google_restore_busy:
            return

        root = Gio.File.new_for_uri(settings.google_drive_backup_folder_uri)
        source = root.get_child(GOOGLE_DRIVE_BACKUP_FILENAME)
        account = (
            settings.google_drive_backup_folder_name
            or settings.google_drive_backup_folder_uri
        )
        source_label = (
            f"Google Drive — {account}/{GOOGLE_DRIVE_BACKUP_FILENAME}"
        )
        self._set_google_restore_busy(parent, True)
        threading.Thread(
            target=self._google_restore_worker,
            args=(source.get_uri(), parent, source_label),
            daemon=True,
            name="wbg-google-restore",
        ).start()

    def restore_from_google_drive(
        self, parent: Optional[Gtk.Window] = None
    ) -> None:
        self.restore_from_google_drive_backup(parent)

    def show_day_off_manager(self) -> None:
        if self.day_off_window and self.day_off_window.get_visible():
            self.day_off_window.present()
            return
        self.day_off_window = DayOffManagerWindow(self)

    def apply_calendar_settings(self, persisted: "Settings") -> None:
        """Rende subito operative ferie, festività e giornate extra salvate su disco.

        Il calendario è l'unica impostazione strutturale che non può attendere il
        riavvio: se marco oggi come ferie devo vedere subito le ore diventare EXTRA.
        """
        self.settings.custom_days_off = [dict(item) for item in persisted.custom_days_off]
        self.calendar_settings_changed()

    def calendar_settings_changed(self) -> None:
        """Riallinea log e interfaccia dopo una modifica a caldo del calendario.

        Non azzera mai la giornata in corso: il tempo già registrato resta valido
        e viene semplicemente riclassificato come EXTRA (o come ordinario).
        """
        days = self.activity_log.get("days", {})
        changed = False
        for day_key in list(days):
            try:
                day = dt.date.fromisoformat(day_key)
            except Exception:
                continue
            if self._sync_special_workday_flag(day, days.get(day_key)):
                self._normalize_extra_allocations_for_day(day)
                changed = True
        if changed:
            self._recalculate_pause_credits()
            self._save_activity_log()
        self.update_indicator_menu()
        self._update_ui()
        if self.settings_window and self.settings_window.get_visible():
            try:
                self.settings_window.este_holiday.set_active("este" in self.settings.local_holidays)
                self.settings_window.florence_holiday.set_active("firenze" in self.settings.local_holidays)
                self.settings_window.holidays_count.set_text(
                    f"{len(self.settings.custom_days_off)} date o intervalli personalizzati"
                )
            except Exception:
                pass

    def workday_override_reason(self, day: dt.date) -> Optional[str]:
        return custom_workday_label(day, self.settings.custom_days_off)

    def _base_nonworking_reason(self, day: dt.date) -> Optional[str]:
        """Motivo per cui il giorno è normalmente non lavorativo, indipendentemente dall'override."""
        if day.weekday() not in self.settings.active_days:
            return "Giorno della settimana non lavorativo"
        national = italian_holiday_names(day.year).get(day)
        if national:
            return national
        local = local_holiday_names(day.year, self.settings.local_holidays).get(day)
        if local:
            return local
        custom = custom_day_off_label(day, self.settings.custom_days_off)
        if custom:
            return custom
        if day.isoformat() in self.settings.custom_holidays:
            return "Festività personalizzata"
        return None

    def special_workday_reason(self, day: dt.date) -> Optional[str]:
        """Descrive una giornata lavorata che, per calendario, è festiva/ferie/non lavorativa."""
        base_reason = self._base_nonworking_reason(day)
        if not base_reason:
            return None
        override = self.workday_override_reason(day)
        if override:
            return f"{override} — {base_reason}"
        # Le festività nazionali possono essere abilitate come giornate normali dalle impostazioni,
        # ma le ore svolte restano comunque EXTRA festivo.
        if italian_holiday_names(day.year).get(day) and not self.settings.skip_italian_holidays:
            return base_reason
        return None

    def day_off_reason(self, day: dt.date) -> Optional[str]:
        if self.workday_override_reason(day):
            return None
        if day.weekday() not in self.settings.active_days:
            return "Giorno della settimana non lavorativo"
        if self.settings.skip_italian_holidays:
            national = italian_holiday_names(day.year).get(day)
            if national:
                return national
        local = local_holiday_names(day.year, self.settings.local_holidays).get(day)
        if local:
            return local
        custom = custom_day_off_label(day, self.settings.custom_days_off)
        if custom:
            return custom
        if day.isoformat() in self.settings.custom_holidays:
            return "Festività personalizzata"
        return None

    def show_activity_summary(self, day: Optional[dt.date] = None, mark_shown: bool = False) -> None:
        selected_day = day or dt.date.today()
        if mark_shown:
            stats = self._stats_for(selected_day)
            stats["summary_shown"] = True
            self._save_activity_log()
        if self.summary_window and self.summary_window.get_visible():
            self.summary_window._set_day(selected_day)
            self.summary_window.present()
            return
        self.summary_window = ActivitySummaryWindow(self, selected_day)

    def show_day_markdown(self, day: Optional[dt.date] = None) -> None:
        selected_day = day or dt.date.today()
        if self.day_markdown_window and self.day_markdown_window.get_visible():
            self.day_markdown_window.destroy()
        parent: Optional[Gtk.Window] = None
        if self.summary_window and self.summary_window.get_visible():
            parent = self.summary_window
        elif self.control_window and self.control_window.get_visible():
            parent = self.control_window
        elif self.settings_window and self.settings_window.get_visible():
            parent = self.settings_window
        self.day_markdown_window = DaySummaryWindow(self, selected_day, parent)

    def toggle_enabled(self) -> None:
        if self.settings.enabled:
            self._pause_reminders()
        else:
            self._request_reminder_reactivation()

    def _hide_runtime_windows_for_reminder_pause(self) -> None:
        """Chiude gli avvisi operativi senza alterare la macchina a stati."""
        for attr in (
            "warning_window",
            "grace_choice_window",
            "stop_window",
            "return_window",
            "session_window",
            "activity_window",
            "break_window",
            "session_end_window",
            "midday_recovery_window",
            "daily_close_window",
            "compensation_window",
            "manual_pause_window",
            "regular_pause_window",
        ):
            window = getattr(self, attr, None)
            try:
                if window:
                    window.destroy()
            except Exception:
                pass
            setattr(self, attr, None)
        self.clock.hide()

    def _persist_runtime_enabled(self) -> None:
        """Salva solo lo stato attivo senza sovrascrivere opzioni in attesa di riavvio."""
        persisted = Settings.load()
        persisted.enabled = self.settings.enabled
        persisted.save()

    def _pause_reminders(self) -> None:
        """Congela il timer corrente senza azzerare fase, residui o attività."""
        if not self.settings.enabled:
            return
        self._save_activity_log()
        # Salva prima lo stato mentre è ancora attivo, poi persiste anche il flag
        # di pausa. Il payload resta valido anche con settings.enabled=False.
        self._save_runtime_state(force=True)
        self.settings.enabled = False
        self._persist_runtime_enabled()
        self._hide_runtime_windows_for_reminder_pause()
        self._save_runtime_state(force=True)
        self.update_indicator_menu()
        self._update_ui()

    def _request_reminder_reactivation(self) -> None:
        if self.settings.enabled:
            return
        if self.reminder_reactivation_window and self.reminder_reactivation_window.get_visible():
            self.reminder_reactivation_window.present()
            return

        if self.current_session is not None and self.current_session_date == dt.date.today():
            frozen = self.compact_frozen_timer_text()
            message = (
                f"Il promemoria è fermo su {frozen}. Vuoi riprendere esattamente "
                "dal punto interrotto oppure avviare un nuovo conteggio completo?"
            )
        else:
            message = (
                "Non c’è un ciclo odierno da riprendere. Puoi comunque riattivare "
                "il promemoria oppure ricominciare il conteggio nella fascia corrente."
            )

        self.reminder_reactivation_window = ChoiceAlertWindow(
            "Riattiva promemoria",
            message,
            [
                ("Continua da dove interrotto", self._continue_frozen_reminders),
                ("Ricomincia il conteggio", self._restart_reminder_count),
                ("Annulla", self._cancel_reminder_reactivation),
            ],
        )

    def _cancel_reminder_reactivation(self) -> None:
        self.reminder_reactivation_window = None

    def compact_frozen_timer_text(self) -> str:
        if self.in_break:
            return "pausa senza scadenza" if self.manual_break_indefinite else f"pausa {format_mmss(self.break_remaining)}"
        if self.waiting_return:
            return f"rientro {format_negative_countdown(self.return_overrun_seconds)}"
        if self.in_grace:
            return f"ultimatum {format_mmss(self.grace_remaining)}"
        if self.in_midday_recovery:
            value = (
                format_negative_countdown(self.midday_recovery_overrun_seconds)
                if self.midday_recovery_overrun_seconds > 0
                else format_mmss(self.midday_recovery_remaining)
            )
            return f"recupero mattutino {value}"
        if self.in_overtime:
            return f"lavoro oltre orario +{format_mmss(self.overtime_seconds)}"
        if self.compensating_daily_balance:
            return f"compensazione {format_mmss(self.compensation_remaining)}"
        return f"timer lavoro {format_mmss(self.work_remaining)}"

    def _enable_reminders_base(self) -> dt.datetime:
        self.reminder_reactivation_window = None
        self.settings.enabled = True
        self._persist_runtime_enabled()
        return dt.datetime.now()

    def _continue_frozen_reminders(self) -> None:
        """Riprende esattamente fase e residui congelati nello stesso giorno."""
        now = self._enable_reminders_base()
        if self.current_session is None or self.current_session_date != now.date():
            # Uno stato di un giorno precedente non può essere attribuito alla
            # giornata nuova: in quel caso si applica il normale avvio odierno.
            self._clear_runtime_state()
            self._reset_runtime_state()
            self.current_session = None
            self.current_session_date = None
            self._sync_session(now, force=True)
        else:
            self.resume_preserves_cycle = True
            self._save_runtime_state(force=True)
            self.update_indicator_menu()
            self._update_ui()
            GLib.idle_add(self._restore_pending_runtime_window)

    def _restart_reminder_count(self) -> None:
        """Azzera la fase congelata e avvia un nuovo ciclo di lavoro."""
        now = self._enable_reminders_base()
        previous_session = self.current_session
        previous_date = self.current_session_date
        previous_manual_override = self.manual_schedule_override
        previous_activity = self.current_activity
        previous_project = self.current_project

        scheduled_session = self.session_for(now)
        session = scheduled_session
        if session is None and previous_date == now.date() and previous_session in {"morning", "afternoon"}:
            # La scelta esplicita di ricominciare consente di ripartire anche se
            # nel frattempo si è usciti dalla fascia in cui il timer era fermo.
            session = previous_session

        self._clear_runtime_state()
        self._reset_runtime_state()
        self.current_activity = previous_activity
        self.current_project = previous_project
        self.current_session = session
        self.current_session_date = now.date() if session else None

        if session is None:
            self._sync_session(now, force=True)
            self.update_indicator_menu()
            self._update_ui()
            return

        self.manual_schedule_override = previous_manual_override or scheduled_session != session
        self.manual_open_ended_work = now >= self._session_boundary(session, now.date(), end=True)
        self.afternoon_started_early = (
            session == "afternoon"
            and now < self._session_boundary("afternoon", now.date(), end=False)
        )
        self.resume_preserves_cycle = False
        self.work_remaining = self._work_cycle_seconds_for_now(now, session)
        self.waiting_session_start = not bool(self.current_activity)
        self._mark_day_reopened(now.date())
        if self.current_activity:
            self._record_activity(self.current_activity, self.current_project)
        else:
            self._show_session_start_prompt(session)
        self._save_runtime_state(force=True)
        self.update_indicator_menu()
        self._update_ui()

    def toggle_autostart(self) -> None:
        set_autostart_enabled(not is_autostart_enabled())
        self.update_indicator_menu()
        self._update_ui()

    def reload_schedule(self) -> None:
        """Rilegge le fasce appena salvate e richiede una nuova conferma."""
        self._ensure_target_snapshot(dt.date.today(), overwrite=True)
        self._save_activity_log()
        self._clear_runtime_state()
        self.current_session = None
        self.current_session_date = None
        self._reset_runtime_state()
        self._sync_session(dt.datetime.now(), force=True)

    def reset_cycle(self, reason: str = "reset") -> None:
        self._clear_runtime_state()
        self.current_session = None
        self.current_session_date = None
        self._reset_runtime_state()
        if self.settings.enabled and self.session_for(dt.datetime.now()):
            self._sync_session(dt.datetime.now(), force=True)

    def reset_and_start_now(self) -> None:
        now = dt.datetime.now()
        session = self.session_for(now) if self.settings.enabled else None
        if (
            session is None
            and self.settings.enabled
            and self.current_session == "afternoon"
            and self.afternoon_started_early
            and self.current_session_date == now.date()
        ):
            session = "afternoon"
        if not self.settings.enabled:
            AlertWindow(
                "Promemoria disattivato",
                "Riattiva prima il promemoria, poi usa ‘Resetta e comincia adesso’.",
                "OK",
            )
            return
        if session is None:
            AlertWindow(
                "Fuori fascia",
                "Il timer può ripartire subito soltanto durante una fascia di lavoro configurata.",
                "OK",
            )
            return

        self._reset_runtime_state()
        self.current_session = session
        self.current_session_date = now.date()
        self._mark_day_reopened(now.date())
        self.work_remaining = self._work_cycle_seconds_for_now(now, session)
        if self.current_activity:
            self.waiting_session_start = False
            self._record_activity(self.current_activity, self.current_project)
        else:
            self.waiting_session_start = True
            self._show_session_start_prompt(session)
        self._save_runtime_state(force=True)
        self.update_indicator_menu()
        self._update_ui()

    def _manual_session_for_now(self, now: dt.datetime) -> str:
        morning_end = self._session_boundary("morning", now.date(), end=True)
        return "morning" if now < morning_end else "afternoon"

    def _mark_day_reopened(self, day: dt.date) -> None:
        stats = self._stats_for(day)
        self._ensure_target_snapshot(day, stats)
        stats["day_closed"] = False
        stats["close_choice"] = "Giornata riaperta manualmente"
        stats["balance_delta_seconds"] = None
        stats["summary_shown"] = False
        self._save_activity_log()

    def request_start_work_now(self) -> None:
        if not self.settings.enabled:
            AlertWindow(
                "Promemoria disattivato",
                "Riattiva prima il promemoria per iniziare a lavorare.",
                "OK",
            )
            return
        if self.in_midday_recovery:
            self.start_afternoon_from_recovery()
            return
        if self.manual_break or self.in_break or self.waiting_return:
            self.resume_work_now()
            return
        if self.waiting_session_start and self.current_session is not None:
            self._show_session_start_prompt()
            return
        if self.current_session is not None and not self.day_suspended:
            AlertWindow(
                "Giornata già in corso",
                "Il conteggio del lavoro è già attivo. Puoi cambiare attività, avviare una pausa manuale oppure terminare la giornata.",
                "OK",
            )
            return
        if self.activity_window and self.activity_window.get_visible():
            self.activity_window.present()
            return
        now = dt.datetime.now()
        self.pending_manual_session = self._manual_session_for_now(now)
        title = "Riprendiamo la giornata?" if self.day_suspended else "Inizia a lavorare adesso"
        question = (
            "Cosa stai facendo oggi?"
            if not self.day_suspended and self.pending_manual_session == "morning"
            else "Cosa stai facendo adesso?"
        )
        self.activity_window = ActivityPromptWindow(
            title,
            self.current_activity,
            self.current_project,
            self._recent_activity_options(),
            self._project_suggestions(),
            self._begin_manual_work,
            self._dismiss_activity_prompt,
            activity_question=question,
        )

    def _begin_manual_work(self, activity: str, project: str) -> None:
        # Prima azione reale al PC: è il momento previsto per recuperare la
        # descrizione di una Call chiusa d'ufficio.
        GLib.idle_add(self.show_pending_call_reports)
        now = dt.datetime.now()
        session = self.pending_manual_session or self._manual_session_for_now(now)
        self.activity_window = None
        self._reset_runtime_state()
        self.current_session = session
        self.current_session_date = now.date()
        self.manual_schedule_override = True
        self.afternoon_started_early = (
            session == "afternoon"
            and now < self._session_boundary("afternoon", now.date(), end=False)
        )
        self.manual_open_ended_work = now >= self._session_boundary(session, now.date(), end=True)
        self.work_remaining = self._work_cycle_seconds_for_now(now, session)
        self.waiting_session_start = False
        self._mark_day_reopened(now.date())
        self._record_activity(activity, project)
        self._save_runtime_state(force=True)
        self.update_indicator_menu()
        self._update_ui()

    def request_manual_pause(self) -> None:
        if self.day_suspended:
            AlertWindow(
                "Giornata terminata",
                "Riprendi prima la giornata, poi potrai avviare una pausa manuale.",
                "OK",
            )
            return
        if self.current_session is None or self.waiting_session_start:
            AlertWindow(
                "Lavoro non avviato",
                "Inizia prima a lavorare con ‘Inizia a lavorare adesso’.",
                "OK",
            )
            return
        if self.waiting_daily_close_choice or self.compensating_daily_balance or self.in_midday_recovery:
            AlertWindow(
                "Azione non disponibile",
                "Concludi prima la fase corrente, poi potrai avviare una pausa manuale.",
                "OK",
            )
            return
        if self.waiting_session_end:
            self._show_session_end_prompt()
            return
        if self.manual_break or self.in_break or self.waiting_return:
            self.resume_work_now()
            return
        if self.manual_pause_window and self.manual_pause_window.get_visible():
            self.manual_pause_window.present()
            return
        self.manual_pause_window = ManualPauseWindow(self)

    def start_manual_break(self, minutes: Optional[int]) -> None:
        if self.current_session is None or self.day_suspended:
            return
        for attr in ("grace_choice_window", "stop_window", "warning_window"):
            window = getattr(self, attr, None)
            try:
                if window:
                    window.destroy()
            except Exception:
                pass
            setattr(self, attr, None)
        self.waiting_grace_choice = False
        self.waiting_break_start = False
        self.in_grace = False
        self.in_overtime = False
        self.waiting_session_end = False
        self.in_break = True
        self.waiting_return = False
        self.manual_break = True
        self.manual_break_indefinite = minutes is None
        self.break_remaining = 0 if minutes is None else max(1, int(minutes)) * 60
        self.break_elapsed = 0
        self.regular_break_credit_remaining = 0
        self.break_credit_eligible_seconds = 0
        self.break_planned_seconds = self.break_remaining
        self.break_credited_seconds = 0
        self.return_overrun_seconds = 0
        self.break_truncated_by_day_end = False
        self._play_beep_once()
        self._save_runtime_state(force=True)
        self.update_indicator_menu()
        self._update_ui()

    def midday_break_available(self) -> bool:
        """Vero nella fascia tra fine mattina e inizio pomeriggio, straordinari inclusi."""
        if (
            self.current_session != "morning"
            or self.day_suspended
            or self.waiting_session_start
            or self.in_midday_recovery
            or self.compensating_daily_balance
            or self.waiting_daily_close_choice
            or self.slack_call_tracking_active
        ):
            return False
        day = self.current_session_date or dt.date.today()
        return dt.datetime.now() >= self._session_boundary("morning", day, end=True)

    def request_midday_break_now(self) -> None:
        """Avvia la pausa di intermezzo quando lo decide l'utente, non solo alle 13:00."""
        if not self.midday_break_available():
            AlertWindow(
                "Pausa di intermezzo non disponibile",
                "Puoi avviarla solo dopo la fine dell’orario mattutino, "
                "mentre la mattina è ancora in corso.",
                "OK",
            )
            return
        self._close_midday_break_prompt()
        self.midday_break_due_after_call = False
        self._finish_session_end(explicit=True)

    def resume_work_now(self) -> None:
        if self.day_suspended:
            self.request_start_work_now()
            return
        if not (self.manual_break or self.in_break or self.waiting_return):
            self.request_start_work_now()
            return
        self.in_break = False
        if not self.waiting_return:
            self.return_overrun_seconds = 0
        self.waiting_return = True
        self.break_remaining = 0
        self._save_runtime_state(force=True)
        self._show_return_activity_prompt()
        self.update_indicator_menu()
        self._update_ui()

    def finish_break_now(self) -> None:
        """Termina subito la pausa e apre il normale flusso di rientro."""
        if self.waiting_return:
            self._show_return_activity_prompt()
            self.update_indicator_menu()
            self._update_ui()
            return
        if not self.in_break:
            return
        self.resume_work_now()

    def request_finish_day_early(self) -> None:
        if self.compensating_daily_balance:
            self.finish_daily_compensation_now()
            return
        if self.waiting_daily_close_choice:
            self._show_daily_close_choice()
            return
        if self.in_midday_recovery:
            AlertWindow(
                "Pausa mattutina in corso",
                "Interrompi o completa prima il recupero della pausa mattutina.",
                "OK",
            )
            return
        if self.current_session is None or self.day_suspended or self.waiting_session_start:
            AlertWindow(
                "Giornata non attiva",
                "Non c’è una giornata di lavoro già avviata da terminare.",
                "OK",
            )
            return
        day = self.current_session_date or dt.date.today()
        remaining = self.balance_remaining_for_day_seconds(day)
        if self._day_participates_in_balance(day):
            balance_text = (
                f"Al momento mancano {format_signed_hours_minutes(remaining)}. "
                if remaining > 0
                else "L’obiettivo e il saldo corrente risultano coperti. "
            )
        else:
            balance_text = "Il tempo registrato resterà classificato secondo il tipo di giornata. "
        ChoiceAlertWindow(
            "Terminare la giornata adesso?",
            balance_text
            + "La giornata verrà fermata immediatamente. Potrai comunque riaprirla più tardi con ‘Riprendi la giornata adesso’.",
            [
                ("Termina la giornata", self._finish_day_early),
                ("Annulla", lambda: None),
            ],
        )

    def overtime_stop_action_label(self) -> str:
        if self.current_session == "morning":
            return "Sto per andare adesso in pausa"
        return "Confermo che ho terminato la giornata"

    def confirm_overtime_stop_now(self) -> None:
        """Conclude il lavoro oltre orario con l'azione specifica della fascia."""
        if self.current_session is None or not (
            self.in_overtime or self.waiting_session_end
        ):
            return
        self._finish_session_end(explicit=True)

    def _finish_day_early(self) -> None:
        if self.current_session is None:
            return
        day = self.current_session_date or dt.date.today()
        if self.waiting_session_end:
            pending = max(0, int(self.end_prompt_unaccounted_seconds))
            if pending:
                self._record_work_seconds(day, pending, overtime=True)
                self.overtime_seconds += pending
        for attr in (
            "grace_choice_window",
            "stop_window",
            "return_window",
            "session_window",
            "session_end_window",
            "manual_pause_window",
            "regular_pause_window",
        ):
            window = getattr(self, attr, None)
            try:
                if window:
                    window.destroy()
            except Exception:
                pass
            setattr(self, attr, None)
        self.waiting_session_start = False
        self.waiting_grace_choice = False
        self.waiting_break_start = False
        self.in_grace = False
        self.in_break = False
        self.waiting_return = False
        self.waiting_session_end = False
        self.in_overtime = False
        self.manual_break = False
        self.manual_break_indefinite = False
        self.break_remaining = 0
        self.break_elapsed = 0
        self.regular_break_credit_remaining = 0
        self.break_credit_eligible_seconds = 0
        self.break_planned_seconds = 0
        self.break_credited_seconds = 0
        self.return_overrun_seconds = 0
        self.end_prompt_wait_seconds = 0
        self.end_prompt_unaccounted_seconds = 0
        self.overtime_reminder_remaining = 0
        self.day_suspended = True
        self.manual_schedule_override = True
        self.manual_open_ended_work = False
        self._finalize_balance_day(day, "Terminata anticipatamente; giornata riapribile")
        self._save_runtime_state(force=True)
        self.show_daily_summary(day, mark_shown=True)
        self.update_indicator_menu()
        self._update_ui()

    def _manual_work_is_overtime(self, now: dt.datetime) -> bool:
        if self.current_session is None:
            return False
        return now >= self._session_boundary(self.current_session, now.date(), end=True)

    def _record_active_work_second(self, now: dt.datetime) -> None:
        self._record_work_second(
            now.date(),
            overtime=self.manual_open_ended_work or self._manual_work_is_overtime(now),
        )

    def _reset_runtime_state(self) -> None:
        self.work_remaining = self.settings.work_minutes * 60
        self.grace_remaining = 0
        self.break_remaining = 0
        self.break_elapsed = 0
        self.regular_break_credit_remaining = 0
        self.break_credit_eligible_seconds = 0
        self.break_planned_seconds = 0
        self.break_credited_seconds = 0
        self.return_overrun_seconds = 0
        self.waiting_session_start = False
        self.waiting_grace_choice = False
        self.waiting_break_start = False
        self.in_grace = False
        self.in_break = False
        self.waiting_return = False
        self.waiting_session_end = False
        self.in_overtime = False
        self.overtime_seconds = 0
        self.overtime_reminder_remaining = 0
        self.end_prompt_wait_seconds = 0
        self.end_prompt_unaccounted_seconds = 0
        self.end_prompt_is_reminder = False
        self.in_midday_recovery = False
        self.midday_recovery_remaining = 0
        self.midday_recovery_total = 0
        self.midday_recovery_overrun_seconds = 0
        self.midday_recovery_started_late = False
        self.afternoon_started_early = False
        self.waiting_daily_close_choice = False
        self.compensating_daily_balance = False
        self.compensation_remaining = 0
        self.compensation_day = None
        self.break_truncated_by_day_end = False
        self.manual_break = False
        self.manual_break_indefinite = False
        self.manual_schedule_override = False
        self.manual_open_ended_work = False
        self.day_suspended = False
        self.resume_preserves_cycle = False
        self.pending_manual_session = None
        self._cancel_post_call_pause_timeout()
        self.call_cycle_hold_active = False
        self.call_pause_due_at = None
        self.required_pause_after_call = False
        self.call_interrupted_break = False
        self._reset_call_presence_watch()
        self.midday_break_due_after_call = False
        self._close_midday_break_prompt()
        self._close_post_call_overtime_prompt()
        self._close_daily_target_prompt()
        self.daily_target_prompt_day = None
        for window in [
            self.warning_window,
            self.grace_choice_window,
            self.stop_window,
            self.return_window,
            self.session_window,
            self.activity_window,
            self.break_window,
            self.session_end_window,
            self.midday_recovery_window,
            self.daily_close_window,
            self.compensation_window,
            self.manual_pause_window,
            self.regular_pause_window,
        ]:
            try:
                if window:
                    window.destroy()
            except Exception:
                pass
        self.warning_window = None
        self.grace_choice_window = None
        self.stop_window = None
        self.return_window = None
        self.session_window = None
        self.activity_window = None
        self.break_window = None
        self.session_end_window = None
        self.midday_recovery_window = None
        self.daily_close_window = None
        self.compensation_window = None
        self.manual_pause_window = None
        self.regular_pause_window = None
        self.regular_pause_origin = "stop"
        self.clock.hide()

    def _runtime_phase(self) -> str:
        if self.day_suspended:
            return "day_suspended"
        if self.required_pause_after_call:
            return "waiting_break_start"
        if self.compensating_daily_balance:
            return "daily_compensation"
        if self.waiting_daily_close_choice:
            return "waiting_daily_close_choice"
        if self.in_midday_recovery:
            return "midday_recovery"
        if self.waiting_session_end:
            return "waiting_session_end"
        if self.in_overtime:
            return "overtime"
        if self.waiting_session_start:
            return "waiting_session_start"
        if self.waiting_grace_choice:
            return "waiting_grace_choice"
        if self.waiting_break_start:
            return "waiting_break_start"
        if self.waiting_return:
            return "waiting_return"
        if self.in_break:
            return "break"
        if self.in_grace:
            return "grace"
        return "work"

    def _runtime_state_payload(self) -> Optional[dict]:
        if self.current_session is None or self.current_session_date is None:
            return None
        return {
            "schema_version": 9,
            "reminders_paused": not self.settings.enabled,
            "saved_at": dt.datetime.now().isoformat(timespec="seconds"),
            "session": self.current_session,
            "session_date": self.current_session_date.isoformat(),
            "phase": self._runtime_phase(),
            "work_remaining": max(0, int(self.work_remaining)),
            "grace_remaining": max(0, int(self.grace_remaining)),
            "break_remaining": max(0, int(self.break_remaining)),
            "break_elapsed": max(0, int(self.break_elapsed)),
            "regular_break_credit_remaining": max(0, int(self.regular_break_credit_remaining)),
            "break_credit_eligible_seconds": max(0, int(self.break_credit_eligible_seconds)),
            "break_planned_seconds": max(0, int(self.break_planned_seconds)),
            "break_credited_seconds": max(0, int(self.break_credited_seconds)),
            "return_overrun_seconds": max(0, int(self.return_overrun_seconds)),
            "overtime_seconds": max(0, int(self.overtime_seconds)),
            "overtime_reminder_remaining": max(0, int(self.overtime_reminder_remaining)),
            "end_prompt_wait_seconds": max(0, int(self.end_prompt_wait_seconds)),
            "end_prompt_unaccounted_seconds": max(0, int(self.end_prompt_unaccounted_seconds)),
            "end_prompt_is_reminder": bool(self.end_prompt_is_reminder),
            "midday_recovery_remaining": max(0, int(self.midday_recovery_remaining)),
            "midday_recovery_total": max(0, int(self.midday_recovery_total)),
            "midday_recovery_overrun_seconds": max(
                0, int(self.midday_recovery_overrun_seconds)
            ),
            "midday_recovery_started_late": bool(self.midday_recovery_started_late),
            "afternoon_started_early": bool(self.afternoon_started_early),
            "compensation_remaining": max(0, int(self.compensation_remaining)),
            "compensation_day": self.compensation_day.isoformat() if self.compensation_day else "",
            "break_truncated_by_day_end": bool(self.break_truncated_by_day_end),
            "manual_break": bool(self.manual_break),
            "manual_break_indefinite": bool(self.manual_break_indefinite),
            "manual_schedule_override": bool(self.manual_schedule_override),
            "manual_open_ended_work": bool(self.manual_open_ended_work),
            "day_suspended": bool(self.day_suspended),
            "resume_preserves_cycle": bool(self.resume_preserves_cycle),
            "required_pause_after_call": bool(self.required_pause_after_call),
            "call_pause_due_at": (
                self.call_pause_due_at.isoformat(timespec="seconds")
                if self.call_pause_due_at
                else ""
            ),
            "call_presence_prompt_at": (
                self.call_presence_prompt_at.isoformat(timespec="seconds")
                if self.call_presence_prompt_at
                else ""
            ),
            "call_presence_next_threshold": max(
                0, int(self.call_presence_next_threshold)
            ),
            "midday_break_due_after_call": bool(self.midday_break_due_after_call),
            "daily_target_prompt_day": (
                self.daily_target_prompt_day.isoformat()
                if self.daily_target_prompt_day
                else ""
            ),
            "activity": self.current_activity,
            "project": self.current_project,
        }

    @staticmethod
    def _write_json_atomic_file(
        path: Path,
        payload: object,
        *,
        compact: bool = True,
        suffix: str = ".tmp",
    ) -> None:
        write_private_json(path, payload, compact=compact)

    def _clear_runtime_state(self) -> None:
        self.runtime_save_counter = 0
        with self._runtime_write_lock:
            self._last_committed_runtime = None
            self._runtime_write_generation += 1
            self._runtime_write_pending = None
            try:
                RUNTIME_STATE_FILE.unlink(missing_ok=True)
            except OSError:
                pass

    def _runtime_write_worker(self, generation: int, payload: dict) -> None:
        temp = RUNTIME_STATE_FILE.with_name(
            RUNTIME_STATE_FILE.name
            + f".tmp.{os.getpid()}.{threading.get_ident()}.{generation}"
        )
        try:
            RUNTIME_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            write_private_json(temp, payload)
            with self._runtime_write_lock:
                if generation == self._runtime_write_generation:
                    temp.replace(RUNTIME_STATE_FILE)
                    self._last_committed_runtime = {
                        key: value for key, value in payload.items() if key != "saved_at"
                    }
        except Exception:
            pass
        finally:
            try:
                temp.unlink(missing_ok=True)
            except Exception:
                pass
            GLib.idle_add(self._finish_runtime_write_worker, generation)

    def _finish_runtime_write_worker(self, generation: int) -> bool:
        pending: Optional[tuple[int, dict]] = None
        with self._runtime_write_lock:
            self._runtime_write_busy = False
            pending = self._runtime_write_pending
            self._runtime_write_pending = None
            if pending is not None:
                self._runtime_write_busy = True
        if pending is not None:
            next_generation, next_payload = pending
            threading.Thread(
                target=self._runtime_write_worker,
                args=(next_generation, next_payload),
                daemon=True,
                name="wbg-runtime-save",
            ).start()
        return False

    def _queue_runtime_state_write(self, generation: int, payload: dict) -> None:
        with self._runtime_write_lock:
            if self._runtime_write_busy:
                self._runtime_write_pending = (generation, payload)
                return
            self._runtime_write_busy = True
        threading.Thread(
            target=self._runtime_write_worker,
            args=(generation, payload),
            daemon=True,
            name="wbg-runtime-save",
        ).start()

    def _save_runtime_state(self, force: bool = False) -> None:
        if getattr(self, "_restored_data_pending_restart", False):
            return
        if not force:
            self.runtime_save_counter += 1
            if self.runtime_save_counter < 5:
                return
        self.runtime_save_counter = 0
        payload = self._runtime_state_payload()
        if payload is None:
            self._clear_runtime_state()
            return

        with self._runtime_write_lock:
            comparable = {key: value for key, value in payload.items() if key != "saved_at"}
            if (not force and not self._runtime_write_busy
                    and comparable == getattr(self, "_last_committed_runtime", None)
                    and RUNTIME_STATE_FILE.exists()):
                return
            self._runtime_write_generation += 1
            generation = self._runtime_write_generation
        # Anche le azioni esplicite vengono accodate: un disco lento, GVFS o una
        # home cifrata non devono mai bloccare il thread GTK e congelare le finestre.
        self._queue_runtime_state_write(generation, payload)

    def _save_runtime_state_sync_for_exit(self) -> None:
        if getattr(self, "_restored_data_pending_restart", False):
            return
        with self._runtime_write_lock:
            self._runtime_write_generation += 1
            self._runtime_write_pending = None
        payload = self._runtime_state_payload()
        if payload is None:
            try:
                RUNTIME_STATE_FILE.unlink(missing_ok=True)
            except Exception:
                pass
            return
        try:
            self._write_json_atomic_file(
                RUNTIME_STATE_FILE,
                payload,
                compact=True,
                suffix=f".tmp.{os.getpid()}.exit",
            )
        except Exception:
            pass

    @staticmethod
    def _safe_runtime_seconds(value: object, maximum: int = 86400) -> int:
        try:
            parsed = int(value)
        except Exception:
            return 0
        return max(0, min(parsed, maximum))

    def _restore_runtime_state(self, now: dt.datetime) -> bool:
        if not RUNTIME_STATE_FILE.exists():
            return False
        try:
            raw = json.loads(RUNTIME_STATE_FILE.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or int(raw.get("schema_version", 0)) not in range(1, 10):
                raise ValueError("Versione dello stato non valida")
        except (ValueError, TypeError, OverflowError):
            quarantine = RUNTIME_STATE_FILE.with_name(
                f"{RUNTIME_STATE_FILE.name}.broken.{time.time_ns()}.json"
            )
            RUNTIME_STATE_FILE.rename(quarantine)
            self._clear_runtime_state()
            return False
        except OSError:
            return False

        phase = str(raw.get("phase", "work"))
        valid_phases = {
            "work",
            "waiting_session_start",
            "waiting_grace_choice",
            "waiting_break_start",
            "grace",
            "break",
            "waiting_return",
            "waiting_session_end",
            "overtime",
            "midday_recovery",
            "waiting_daily_close_choice",
            "daily_compensation",
            "day_suspended",
        }
        if phase not in valid_phases:
            self._clear_runtime_state()
            return False

        saved_session = str(raw.get("session", ""))
        saved_date = str(raw.get("session_date", ""))
        if saved_session not in {"morning", "afternoon"} or saved_date != now.date().isoformat():
            self._clear_runtime_state()
            return False

        special_phase = phase in {
            "waiting_session_end",
            "overtime",
            "midday_recovery",
            "waiting_daily_close_choice",
            "daily_compensation",
            "day_suspended",
        }
        scheduled_session = self.session_for(now)
        restored_early_afternoon = bool(raw.get("afternoon_started_early", False))
        restored_manual_override = bool(raw.get("manual_schedule_override", False))
        restored_manual_break = bool(raw.get("manual_break", False))
        restored_preserved_cycle = bool(raw.get("resume_preserves_cycle", False))
        if (
            self.settings.enabled
            and not special_phase
            and not restored_early_afternoon
            and not restored_manual_override
            and not restored_manual_break
            and not restored_preserved_cycle
            and scheduled_session != saved_session
        ):
            # Fuori dalla stessa fascia si applica il normale nuovo avvio.
            self._clear_runtime_state()
            return False

        self.current_session = saved_session
        self.current_session_date = now.date()
        self.current_activity = str(raw.get("activity", self.current_activity)).strip()
        self.current_project = str(raw.get("project", self.current_project)).strip()
        self.work_remaining = self._safe_runtime_seconds(
            raw.get("work_remaining", self.settings.work_minutes * 60),
            max(86400, self.settings.work_minutes * 60),
        )
        self.grace_remaining = self._safe_runtime_seconds(raw.get("grace_remaining", 0))
        self.break_remaining = self._safe_runtime_seconds(raw.get("break_remaining", 0))
        self.break_elapsed = self._safe_runtime_seconds(raw.get("break_elapsed", 0), 7 * 86400)
        self.regular_break_credit_remaining = self._safe_runtime_seconds(
            raw.get("regular_break_credit_remaining", 0),
            self.regular_pause_credit_per_break_seconds(),
        )
        self.break_credit_eligible_seconds = self._safe_runtime_seconds(
            raw.get("break_credit_eligible_seconds", raw.get("break_credited_seconds", 0)),
            self.regular_pause_credit_per_break_seconds(),
        )
        self.break_planned_seconds = self._safe_runtime_seconds(
            raw.get("break_planned_seconds", self.break_elapsed + self.break_remaining),
            7 * 86400,
        )
        self.break_credited_seconds = self._safe_runtime_seconds(
            raw.get("break_credited_seconds", 0),
            7 * 86400,
        )
        self.return_overrun_seconds = self._safe_runtime_seconds(
            raw.get("return_overrun_seconds", 0),
            7 * 86400,
        )
        self.overtime_seconds = self._safe_runtime_seconds(raw.get("overtime_seconds", 0), 7 * 86400)
        self.overtime_reminder_remaining = self._safe_runtime_seconds(
            raw.get("overtime_reminder_remaining", self.settings.overtime_reminder_minutes * 60),
            86400,
        )
        self.end_prompt_wait_seconds = self._safe_runtime_seconds(
            raw.get("end_prompt_wait_seconds", 0), SESSION_END_INACTIVITY_SECONDS
        )
        self.end_prompt_unaccounted_seconds = self._safe_runtime_seconds(
            raw.get("end_prompt_unaccounted_seconds", 0), SESSION_END_INACTIVITY_SECONDS
        )
        self.end_prompt_is_reminder = bool(raw.get("end_prompt_is_reminder", False))
        self.midday_recovery_remaining = self._safe_runtime_seconds(
            raw.get("midday_recovery_remaining", 0), 7 * 86400
        )
        self.midday_recovery_total = self._safe_runtime_seconds(
            raw.get("midday_recovery_total", 0), 7 * 86400
        )
        self.midday_recovery_overrun_seconds = self._safe_runtime_seconds(
            raw.get("midday_recovery_overrun_seconds", 0), 7 * 86400
        )
        self.midday_recovery_started_late = bool(
            raw.get("midday_recovery_started_late", False)
        )
        self.afternoon_started_early = restored_early_afternoon
        self.compensation_remaining = self._safe_runtime_seconds(
            raw.get("compensation_remaining", 0), 14 * 86400
        )
        try:
            compensation_day_text = str(raw.get("compensation_day", ""))
            self.compensation_day = dt.date.fromisoformat(compensation_day_text) if compensation_day_text else None
        except Exception:
            self.compensation_day = now.date()
        self.break_truncated_by_day_end = bool(raw.get("break_truncated_by_day_end", False))
        self.manual_break = bool(raw.get("manual_break", False))
        self.manual_break_indefinite = bool(raw.get("manual_break_indefinite", False))
        if "break_credited_seconds" not in raw:
            self.break_credited_seconds = (
                0
                if self.manual_break
                else min(
                    self.break_elapsed,
                    self.regular_pause_credit_per_break_seconds(),
                )
            )
        if (
            (
                "regular_break_credit_remaining" not in raw
                or "break_credit_eligible_seconds" not in raw
            )
            and phase in {"break", "waiting_return"}
            and not self.manual_break
        ):
            # Compatibilità con uno stato salvato dalla versione precedente:
            # ricostruisce soltanto la quota residua della pausa già iniziata.
            per_break_remaining = max(
                0, self.regular_pause_credit_per_break_seconds() - self.break_elapsed
            )
            self.break_credit_eligible_seconds = min(
                self.break_elapsed, self.regular_pause_credit_per_break_seconds()
            )
            self.regular_break_credit_remaining = per_break_remaining
        self.manual_schedule_override = restored_manual_override
        self.manual_open_ended_work = bool(raw.get("manual_open_ended_work", False))
        self.day_suspended = bool(raw.get("day_suspended", phase == "day_suspended"))
        self.resume_preserves_cycle = restored_preserved_cycle
        self.required_pause_after_call = bool(
            raw.get("required_pause_after_call", False)
        )
        try:
            due_text = str(raw.get("call_pause_due_at", "")).strip()
            self.call_pause_due_at = (
                dt.datetime.fromisoformat(due_text) if due_text else None
            )
        except Exception:
            self.call_pause_due_at = None
        try:
            presence_text = str(raw.get("call_presence_prompt_at", "")).strip()
            self.call_presence_prompt_at = (
                dt.datetime.fromisoformat(presence_text) if presence_text else None
            )
        except Exception:
            self.call_presence_prompt_at = None
        self.call_presence_next_threshold = self._safe_runtime_seconds(
            raw.get(
                "call_presence_next_threshold",
                CALL_PRESENCE_CHECK_AFTER_TARGET_SECONDS,
            ),
            7 * 86400,
        ) or CALL_PRESENCE_CHECK_AFTER_TARGET_SECONDS
        self.midday_break_due_after_call = bool(
            raw.get("midday_break_due_after_call", False)
        )
        try:
            prompt_day = str(raw.get("daily_target_prompt_day", "") or "")
            self.daily_target_prompt_day = (
                dt.date.fromisoformat(prompt_day) if prompt_day else None
            )
        except Exception:
            self.daily_target_prompt_day = None

        self.waiting_session_start = phase == "waiting_session_start"
        self.waiting_grace_choice = phase == "waiting_grace_choice"
        self.waiting_break_start = phase == "waiting_break_start"
        self.in_grace = phase == "grace"
        self.in_break = phase == "break"
        self.waiting_return = phase == "waiting_return"
        self.waiting_session_end = phase == "waiting_session_end"
        self.in_overtime = phase == "overtime"
        self.in_midday_recovery = phase == "midday_recovery"
        self.waiting_daily_close_choice = phase == "waiting_daily_close_choice"
        self.compensating_daily_balance = phase == "daily_compensation"
        self.call_cycle_hold_active = False
        self.call_interrupted_break = False
        if self.required_pause_after_call:
            self.work_remaining = 0
            self.grace_remaining = 0
            self.in_grace = False
            self.waiting_grace_choice = False
            self.in_break = False
            self.waiting_return = False
            self.waiting_break_start = True
        self._cap_work_cycle_to_session_end(now)
        self._save_runtime_state(force=True)
        return True

    def _restore_pending_runtime_window(self) -> bool:
        if not self.settings.enabled:
            return False
        if self.day_suspended:
            self.update_indicator_menu()
        elif self.midday_break_due_after_call:
            self._show_skipped_midday_break_prompt(restoring=True)
        elif self.compensating_daily_balance:
            self._show_daily_compensation_window()
        elif self.waiting_daily_close_choice:
            self._show_daily_close_choice()
        elif self.in_midday_recovery:
            self._show_midday_recovery_window()
        elif self.waiting_session_end:
            self._show_session_end_prompt(restoring=True)
        elif self.waiting_session_start:
            self._show_session_start_prompt()
        elif self.waiting_grace_choice:
            self._show_grace_choice(restoring=True)
        elif self.waiting_break_start:
            if self.required_pause_after_call:
                self._show_required_pause_after_call(restoring=True)
            else:
                self._show_stop_alert(restoring=True)
        elif self.waiting_return:
            self._show_return_activity_prompt()
        return False

    def force_break_now(self) -> None:
        if self.waiting_daily_close_choice or self.compensating_daily_balance:
            return
        if self.waiting_session_end or self.in_overtime:
            self._finish_session_end(explicit=True)
            return
        if (
            self.in_midday_recovery
            or self.in_break
            or self.waiting_return
            or self.waiting_break_start
            or not self.current_session
            or self.waiting_session_start
        ):
            return
        self.waiting_grace_choice = False
        self._show_stop_alert(immediate=True)

    def _connect_sleep_monitor(self, _source, result, _data=None) -> None:
        try:
            self._sleep_bus = Gio.bus_get_finish(result)
            self._sleep_subscription = self._sleep_bus.signal_subscribe(
                "org.freedesktop.login1", "org.freedesktop.login1.Manager",
                "PrepareForSleep", "/org/freedesktop/login1", None,
                Gio.DBusSignalFlags.NONE, self._on_prepare_for_sleep, None,
            )
            self._acquire_sleep_inhibitor()
        except Exception:
            # Monotonic/wall gap detection remains the fallback.
            self._sleep_bus = None

    def _acquire_sleep_inhibitor(self) -> None:
        """Request a bounded logind delay lock without blocking GTK."""
        if (self._sleep_bus is None or self._sleep_inhibitor_fd is not None
                or self._sleep_inhibitor_pending or self._system_sleeping):
            return
        self._sleep_inhibitor_pending = True
        generation = self._sleep_inhibitor_generation
        try:
            self._sleep_bus.call_with_unix_fd_list(
                "org.freedesktop.login1", "/org/freedesktop/login1",
                "org.freedesktop.login1.Manager", "Inhibit",
                GLib.Variant("(ssss)", ("sleep", APP_NAME,
                    "Save work and timer checkpoints", "delay")),
                GLib.VariantType.new("(h)"), Gio.DBusCallFlags.NONE,
                3000, None, None, self._finish_sleep_inhibitor, generation,
            )
        except Exception as exc:
            self._sleep_inhibitor_pending = False
            print(f"Delay inhibitor non disponibile: {exc}", file=sys.stderr)

    def _finish_sleep_inhibitor(self, connection, result, generation) -> None:
        self._sleep_inhibitor_pending = False
        try:
            reply, descriptors = connection.call_with_unix_fd_list_finish(result)
            fd = descriptors.get(reply.unpack()[0])
            if (generation != self._sleep_inhibitor_generation
                    or self._system_sleeping or self._sleep_inhibitor_fd is not None
                    or self._ui_watchdog_stop.is_set()):
                os.close(fd)
                if (generation != self._sleep_inhibitor_generation
                        and not self._system_sleeping and not self._ui_watchdog_stop.is_set()):
                    self._acquire_sleep_inhibitor()
            else:
                self._sleep_inhibitor_fd = fd
        except Exception as exc:
            print(f"Delay inhibitor non disponibile: {exc}", file=sys.stderr)

    def _release_sleep_inhibitor(self) -> None:
        self._sleep_inhibitor_generation = getattr(self, "_sleep_inhibitor_generation", 0) + 1
        fd = getattr(self, "_sleep_inhibitor_fd", None)
        self._sleep_inhibitor_fd = None
        if fd is not None:
            os.close(fd)

    def _checkpoint_before_sleep(self) -> None:
        """Invalidate pending writes, then synchronously persist current state."""
        with self._activity_save_lock:
            self._activity_save_generation += 1
            self._activity_save_pending_payload = None
        with self._runtime_write_lock:
            self._runtime_write_generation += 1
            self._runtime_write_pending = None
        self._prune_activity_log_for_save()
        write_private_json(ACTIVITY_LOG_FILE, self.activity_log)
        payload = self._runtime_state_payload()
        if payload is None:
            RUNTIME_STATE_FILE.unlink(missing_ok=True)
        else:
            write_private_json(RUNTIME_STATE_FILE, payload)
        sync_directory(CONFIG_DIR)
        self._last_committed_runtime = (
            {key: value for key, value in payload.items() if key != "saved_at"}
            if payload is not None else None
        )
        self.stats_save_counter = self.runtime_save_counter = 0

    def _on_prepare_for_sleep(self, _connection, _sender, _path,
                              _interface, _signal, parameters, _data=None) -> None:
        sleeping, = parameters.unpack()
        was_sleeping = getattr(self, "_system_sleeping", False)
        self._system_sleeping = bool(sleeping)
        if sleeping and not was_sleeping:
            self._sleep_started_wall = dt.datetime.now()
        elif not sleeping and was_sleeping:
            started = getattr(self, "_sleep_started_wall", None)
            prompt_at = getattr(self, "call_presence_prompt_at", None)
            if started is not None and prompt_at is not None:
                self.call_presence_prompt_at = prompt_at + max(
                    dt.timedelta(), dt.datetime.now() - started
                )
            self._sleep_started_wall = None
        self._slack_detection_generation = getattr(self, "_slack_detection_generation", 0) + 1
        self._slack_next_detection_monotonic = 0.0
        self._tick_last_mono = time.monotonic()
        self._tick_last_wall = time.time()
        self._tick_remainder = 0.0
        if sleeping:
            try:
                if not self._restored_data_pending_restart:
                    self._checkpoint_before_sleep()
            except Exception as exc:
                print(f"Checkpoint prima della sospensione non riuscito: {exc}", file=sys.stderr)
            finally:
                self._release_sleep_inhibitor()
        else:
            self._acquire_sleep_inhibitor()
            # Absence retention must not expire solely because the machine slept.
            if self.slack_call_end_missing_since is not None:
                self.slack_call_end_missing_since = time.monotonic()
                self.slack_call_end_missing_wall_at = dt.datetime.now()

    def tick(self) -> bool:
        current_mono = time.monotonic()
        current_wall = time.time()
        steps, remainder = elapsed_tick_budget(
            self._tick_last_mono, self._tick_last_wall,
            current_mono, current_wall, self._tick_remainder,
        )
        self._tick_last_mono = current_mono
        self._tick_last_wall = current_wall
        self._tick_remainder = remainder
        if getattr(self, "_system_sleeping", False):
            self._tick_remainder = 0.0
            return True
        now = dt.datetime.fromtimestamp(current_wall)
        for index in range(steps):
            step_now = now - dt.timedelta(seconds=steps - index - 1)
            # Never backdate a sample into yesterday after a day rollover.
            if step_now.date() == now.date():
                self._tick_one_second(step_now)
        return True

    def _tick_one_second(self, now: dt.datetime) -> bool:
        if self._restored_data_pending_restart:
            self.clock.hide()
            self._update_ui()
            return True
        now_mono = time.monotonic()
        if now_mono >= self._next_balance_maintenance_monotonic:
            self._next_balance_maintenance_monotonic = now_mono + 60.0
            self._ensure_due_balance_settlements(now.date())
        self._check_scheduled_backup(now)

        if self.slack_call_tracking_active or self.call_cycle_hold_active:
            # Durante la chiamata il ciclo verso la pausa continua: la chiamata è
            # lavoro, non pausa. Quando il residuo arriva a zero resta bloccato e
            # l'avviso viene rinviato fino a 30 secondi dopo la conferma della
            # descrizione. Durante descrizione e ritardo lo stato resta sospeso.
            if (
                self.slack_call_tracking_active
                and self.slack_call_end_missing_since is None
            ):
                self._record_slack_call_independent_second(now.date())
                self._advance_cycle_during_call(now)
                self._mark_midday_break_due_during_call(now)
                self._check_call_presence(now)
            self.clock.hide()
            self._save_runtime_state()
            self._update_ui()
            return True

        if not self.settings.enabled:
            # Timer e fasi restano completamente congelati finché l'utente non
            # sceglie come riattivare il promemoria.
            self.clock.hide()
            self._save_runtime_state()
            self._update_ui()
            return True

        self._sync_session(now)
        self._cap_work_cycle_to_session_end(now)

        if self.current_session is None:
            self.clock.hide()
            self._update_ui()
            return True

        if self.day_suspended:
            self.clock.hide()
            self._save_runtime_state()
            self._update_ui()
            return True

        if self.waiting_daily_close_choice:
            self.clock.hide()
            self._save_runtime_state()
            self._update_ui()
            return True

        if self.compensating_daily_balance:
            day = self.compensation_day or self.current_session_date or now.date()
            self._record_work_second(day, overtime=True)
            self.overtime_seconds += 1
            self.compensation_remaining = self.balance_remaining_for_day_seconds(day)
            if self.compensation_window:
                self.compensation_window.update(self.compensation_remaining)
            if self.compensation_remaining <= 0:
                self._complete_daily_compensation()
                return True
            self._save_runtime_state()
            self._update_ui()
            return True

        if self.in_midday_recovery:
            # Finché non viene confermato il rientro, ogni secondo resta pausa effettiva.
            self._record_break_second(now.date())
            if self.midday_recovery_remaining > 0:
                self.midday_recovery_remaining = max(0, self.midday_recovery_remaining - 1)
            else:
                self.midday_recovery_overrun_seconds += 1
            if self.midday_recovery_window:
                self.midday_recovery_window.update(
                    self.midday_recovery_remaining,
                    self.midday_recovery_overrun_seconds,
                    self.midday_recovery_started_late,
                )
            self._save_runtime_state()
            self._update_ui()
            return True

        if self.waiting_session_end:
            self.end_prompt_wait_seconds += 1
            self.end_prompt_unaccounted_seconds += 1
            if self.end_prompt_wait_seconds >= SESSION_END_INACTIVITY_SECONDS:
                self._finish_session_end(explicit=False)
            self._save_runtime_state()
            self._update_ui()
            return True

        if self.in_overtime:
            self.overtime_seconds += 1
            self.overtime_reminder_remaining = max(0, self.overtime_reminder_remaining - 1)
            self._record_work_second(now.date(), overtime=True)
            if self.overtime_reminder_remaining <= 0:
                self._begin_session_end_confirmation(now, reminder=True)
            self._save_runtime_state()
            self._update_ui()
            return True

        if self.waiting_session_start:
            self.clock.hide()
            self._save_runtime_state()
            self._update_ui()
            return True

        if self.waiting_break_start or self.waiting_grace_choice:
            # Finché l'utente non conferma di essersi realmente fermato, il tempo
            # continua a essere lavoro effettivo attribuito all'attività corrente.
            self._record_active_work_second(now)
            self.clock.hide()
            self._save_runtime_state()
            self._update_ui()
            return True

        if self.waiting_return:
            # La pausa effettiva termina solo quando l'utente conferma il rientro.
            # Per una pausa ciclica il ritardo resta abbuonabile fino al tetto
            # della singola pausa (es. 5 minuti previsti + altri 5 concessi).
            credit_this_second = (
                not self.manual_break and self.regular_break_credit_remaining > 0
            )
            credited_now = self._record_break_second(
                now.date(), credited=credit_this_second
            )
            if credit_this_second:
                self.regular_break_credit_remaining = max(
                    0, self.regular_break_credit_remaining - 1
                )
                self.break_credit_eligible_seconds += 1
                self.break_credited_seconds += credited_now
            self.break_elapsed += 1
            self.return_overrun_seconds += 1
            self._update_return_prompt_timing()
            self._save_runtime_state()
            self._update_ui()
            return True

        if self.in_break:
            if not self.manual_break_indefinite:
                self.break_remaining = max(0, self.break_remaining - 1)
            self.break_elapsed += 1
            # Le pause manuali non sono accreditate. Per le pause cicliche
            # il massimo per singola pausa e per blocco di 2 ore è configurabile.
            credit_this_second = (
                not self.manual_break and self.regular_break_credit_remaining > 0
            )
            credited_now = self._record_break_second(
                now.date(), credited=credit_this_second
            )
            if credit_this_second:
                self.regular_break_credit_remaining = max(
                    0, self.regular_break_credit_remaining - 1
                )
                self.break_credit_eligible_seconds += 1
                self.break_credited_seconds += credited_now
            self._maybe_beep()
            if not self.manual_break_indefinite and self.break_remaining <= 0:
                self._finish_break()
            self._save_runtime_state()
            self._update_ui()
            return True

        if self.in_grace:
            self.grace_remaining = max(0, self.grace_remaining - 1)
            self._record_active_work_second(now)
            if self.grace_remaining <= 0:
                self._show_stop_alert()
            self._save_runtime_state()
            self._update_ui()
            return True

        self.work_remaining = max(0, self.work_remaining - 1)
        self._record_active_work_second(now)
        self._check_daily_target_reached(now)
        if self.work_remaining <= 0:
            self.resume_preserves_cycle = False
            self._show_grace_choice()

        self._save_runtime_state()
        self._update_ui()
        return True

    def session_for(self, now: dt.datetime) -> Optional[str]:
        s = self.settings
        today = now.date()
        override = self.workday_override_reason(today)
        if not override and now.weekday() not in s.active_days:
            return None
        if not override and self.day_off_reason(today):
            return None
        t = now.time()
        morning_start = parse_hhmm(s.morning_start)
        morning_end = parse_hhmm(s.morning_end)
        afternoon_start = parse_hhmm(s.afternoon_start)
        afternoon_end = parse_hhmm(s.afternoon_end)
        if morning_start < morning_end and morning_start <= t < morning_end:
            return "morning"
        if afternoon_start < afternoon_end and afternoon_start <= t < afternoon_end:
            return "afternoon"
        return None

    def is_active_time(self, now: dt.datetime) -> bool:
        return self.session_for(now) is not None

    def _session_boundary(self, session: str, day: dt.date, end: bool = False) -> dt.datetime:
        if session == "morning":
            value = self.settings.morning_end if end else self.settings.morning_start
        else:
            value = self.settings.afternoon_end if end else self.settings.afternoon_start
        return dt.datetime.combine(day, parse_hhmm(value))

    def _midday_break_seconds(self, day: dt.date) -> int:
        morning_end = self._session_boundary("morning", day, end=True)
        afternoon_start = self._session_boundary("afternoon", day, end=False)
        return max(0, int((afternoon_start - morning_end).total_seconds()))

    def _work_cycle_seconds_for_now(
        self, now: Optional[dt.datetime] = None, session: Optional[str] = None
    ) -> int:
        """Limita il ciclo al tempo reale rimasto prima della fine fascia.

        Se, per esempio, il ciclo configurato è 60 minuti ma mancano soltanto
        22 minuti a ``Mattina fine``, il countdown deve partire da 22 minuti.
        Fuori dall'orario di fine (lavoro manuale aperto) resta invece valido
        l'intero ciclo configurato.
        """
        current = now or dt.datetime.now()
        selected = session or self.current_session
        configured = max(1, int(self.settings.work_minutes)) * 60
        if selected not in {"morning", "afternoon"}:
            return configured

        boundary = self._session_boundary(selected, current.date(), end=True)
        seconds_to_end = int(math.ceil((boundary - current).total_seconds()))
        if seconds_to_end <= 0:
            return configured
        return max(1, min(configured, seconds_to_end))

    def _cap_work_cycle_to_session_end(self, now: Optional[dt.datetime] = None) -> None:
        """Applica il limite anche agli stati ripristinati da versioni precedenti."""
        current = now or dt.datetime.now()
        if (
            self.current_session not in {"morning", "afternoon"}
            or self.current_session_date != current.date()
            or self.manual_open_ended_work
            or self.in_overtime
            or self.waiting_session_end
            or self.compensating_daily_balance
            or self.resume_preserves_cycle
            or not self.settings.enabled
        ):
            return
        maximum = self._work_cycle_seconds_for_now(current, self.current_session)
        if self.work_remaining > maximum:
            self.work_remaining = maximum

    def _sync_session(self, now: dt.datetime, force: bool = False) -> None:
        if not self.settings.enabled:
            # Disattivare i promemoria congela la macchina a stati: non deve
            # cancellare né azzerare il timer corrente.
            return

        if self.current_session is not None and self.current_session_date == now.date():
            if self.day_suspended or self.manual_break or self.manual_open_ended_work:
                return
            if self.in_midday_recovery or self.waiting_session_end or self.in_overtime:
                return
            if self.waiting_daily_close_choice or self.compensating_daily_balance:
                return

            session_end = self._session_boundary(self.current_session, now.date(), end=True)
            if now >= session_end:
                if self.current_session == "afternoon" and (self.in_break or self.waiting_return):
                    self._finish_afternoon_while_paused(now.date())
                    return
                self._begin_session_end_confirmation(now)
                return

            if self.current_session == "afternoon" and self.afternoon_started_early:
                return

            if self.manual_schedule_override and now < session_end:
                return

            if not force and self.session_for(now) == self.current_session:
                return

        new_session = self.session_for(now)
        if (
            not force
            and new_session == self.current_session
            and (new_session is None or self.current_session_date == now.date())
        ):
            return

        old_session = self.current_session
        old_session_date = self.current_session_date
        if old_session is not None:
            self._save_activity_log()
        self._clear_runtime_state()
        self._reset_runtime_state()
        self.current_session = new_session
        self.current_session_date = now.date() if new_session is not None else None

        if old_session == "afternoon" and new_session != "afternoon":
            summary_day = old_session_date or now.date()
            summary_stats = self.activity_log.get("days", {}).get(summary_day.isoformat(), {})
            if not bool(summary_stats.get("summary_shown", False)):
                self.show_daily_summary(summary_day, mark_shown=True)

        if new_session is not None:
            self.work_remaining = self._work_cycle_seconds_for_now(now, new_session)
            self.waiting_session_start = True
            self._show_session_start_prompt(new_session)
            self._save_runtime_state(force=True)
        self.update_indicator_menu()
        self._update_ui()

    def _begin_session_end_confirmation(self, now: dt.datetime, reminder: bool = False) -> None:
        if self.current_session is None or self.current_session_date != now.date():
            return
        if self.waiting_session_end:
            self._show_session_end_prompt()
            return

        if reminder:
            elapsed = 0
        else:
            scheduled_end = self._session_boundary(self.current_session, now.date(), end=True)
            elapsed = max(0, int((now - scheduled_end).total_seconds()))

        self.in_grace = False
        self.waiting_grace_choice = False
        self.waiting_break_start = False
        self.in_break = False
        self.waiting_return = False
        self.waiting_session_start = False
        self.in_overtime = False
        self.waiting_session_end = True
        self.end_prompt_is_reminder = reminder
        self.end_prompt_wait_seconds = elapsed
        self.end_prompt_unaccounted_seconds = elapsed
        self.overtime_reminder_remaining = 0
        self.clock.hide()

        for attr in ("grace_choice_window", "stop_window", "return_window", "session_window", "break_window"):
            window = getattr(self, attr, None)
            try:
                if window:
                    window.destroy()
            except Exception:
                pass
            setattr(self, attr, None)

        if self.end_prompt_wait_seconds >= SESSION_END_INACTIVITY_SECONDS:
            self._finish_session_end(explicit=False)
            return

        self._play_timer_end_sound()
        self._show_session_end_prompt()
        self._save_runtime_state(force=True)
        self.update_indicator_menu()
        self._update_ui()

    def _show_session_end_prompt(self, restoring: bool = False) -> None:
        if self.current_session is None:
            return
        if self.session_end_window and self.session_end_window.get_visible():
            self.session_end_window.present()
            return

        morning = self.current_session == "morning"
        period = "mattutino" if morning else "pomeridiano"
        stop_label = self.overtime_stop_action_label()
        reminder_minutes = self.settings.overtime_reminder_minutes
        if self.end_prompt_is_reminder:
            title = "Stai ancora lavorando?"
            message = (
                f"Sono passati altri {reminder_minutes} minuti oltre l’orario {period}. "
                "Conferma se stai continuando oppure indica che hai terminato. "
                "Senza risposta entro 20 minuti considero come ultimo orario valido questo avviso."
            )
        else:
            title = f"Orario {period} terminato"
            message = (
                f"Stai ancora lavorando? Se continui, te lo ricorderò ogni {reminder_minutes} minuti. "
                "Senza risposta entro 20 minuti considero terminato il lavoro all’orario previsto."
            )
        self.session_end_window = ChoiceAlertWindow(
            title,
            message,
            [
                ("Sto continuando", self._continue_overtime),
                (stop_label, lambda: self._finish_session_end(explicit=True)),
            ],
        )
        if restoring:
            self.session_end_window.present()

    def _continue_overtime(self) -> None:
        pending = max(0, int(self.end_prompt_unaccounted_seconds))
        if pending:
            self._record_work_seconds(self.current_session_date or dt.date.today(), pending, overtime=True)
            self.overtime_seconds += pending
        self.session_end_window = None
        self.waiting_session_end = False
        self.in_overtime = True
        self.end_prompt_wait_seconds = 0
        self.end_prompt_unaccounted_seconds = 0
        self.end_prompt_is_reminder = False
        self.overtime_reminder_remaining = self.settings.overtime_reminder_minutes * 60
        self._save_runtime_state(force=True)
        self.update_indicator_menu()
        self._update_ui()

    def _finish_session_end(self, explicit: bool) -> None:
        if self.current_session is None:
            return
        session = self.current_session
        session_day = self.current_session_date or dt.date.today()
        break_elapsed_before_countdown = 0

        if self.waiting_session_end:
            if explicit:
                pending = max(0, int(self.end_prompt_unaccounted_seconds))
                if pending:
                    self._record_work_seconds(session_day, pending, overtime=True)
                    self.overtime_seconds += pending
            else:
                # Nessuna risposta: l’ultimo momento confermato diventa l’inizio reale della pausa.
                break_elapsed_before_countdown = max(0, int(self.end_prompt_wait_seconds))

        try:
            if self.session_end_window:
                self.session_end_window.destroy()
        except Exception:
            pass
        self.session_end_window = None
        self.waiting_session_end = False
        self.in_overtime = False
        self.end_prompt_wait_seconds = 0
        self.end_prompt_unaccounted_seconds = 0
        self.end_prompt_is_reminder = False
        self.overtime_reminder_remaining = 0
        self._save_activity_log()
        self.update_indicator_menu()

        if session == "morning":
            self._start_midday_recovery(session_day, break_elapsed_before_countdown)
            return

        self._prepare_end_of_day(session_day, explicit=explicit)

    def _finish_afternoon_while_paused(self, day: dt.date) -> None:
        if self.current_session != "afternoon":
            return
        if self.in_break and self.break_remaining > 0:
            residual = max(0, int(self.break_remaining))
            self.break_remaining = 0
            self.break_elapsed += residual
            creditable = min(residual, max(0, int(self.regular_break_credit_remaining)))
            if creditable > 0:
                credited_now = self._record_break_seconds(day, creditable, credited=True)
                self.break_credit_eligible_seconds += creditable
                self.break_credited_seconds += credited_now
            if residual > creditable:
                self._record_break_seconds(day, residual - creditable, credited=False)
            self.regular_break_credit_remaining = 0
        self.in_break = False
        self.waiting_return = False
        self.break_planned_seconds = 0
        self.break_credited_seconds = 0
        self.return_overrun_seconds = 0
        self.break_truncated_by_day_end = False
        for attr in ("return_window", "break_window"):
            window = getattr(self, attr, None)
            try:
                if window:
                    window.destroy()
            except Exception:
                pass
            setattr(self, attr, None)
        self._prepare_end_of_day(day, explicit=True)

    def _prepare_end_of_day(self, day: dt.date, explicit: bool) -> None:
        self.waiting_session_end = False
        self.in_overtime = False
        self.in_grace = False
        self.waiting_grace_choice = False
        self.waiting_break_start = False
        self.in_break = False
        self.waiting_return = False
        self.end_prompt_wait_seconds = 0
        self.end_prompt_unaccounted_seconds = 0
        self.overtime_reminder_remaining = 0
        self.break_truncated_by_day_end = False
        self.break_remaining = 0
        self.break_elapsed = 0
        self.regular_break_credit_remaining = 0
        self.break_credit_eligible_seconds = 0
        self.break_planned_seconds = 0
        self.break_credited_seconds = 0
        self.return_overrun_seconds = 0
        self.compensation_day = day
        self.clock.hide()

        for attr in (
            "session_end_window",
            "grace_choice_window",
            "stop_window",
            "return_window",
            "break_window",
        ):
            window = getattr(self, attr, None)
            try:
                if window:
                    window.destroy()
            except Exception:
                pass
            setattr(self, attr, None)

        remaining = self.balance_remaining_for_day_seconds(day)
        if remaining > 0 and explicit and self._day_participates_in_balance(day):
            self.waiting_daily_close_choice = True
            self.compensation_remaining = remaining
            self._show_daily_close_choice()
            self._save_runtime_state(force=True)
            self._update_ui()
            return

        choice = "Posticipato automaticamente" if remaining > 0 else "Giornata completata"
        self._close_day_after_balance(day, choice)

    def _show_daily_close_choice(self) -> None:
        day = self.compensation_day or self.current_session_date or dt.date.today()
        remaining = self.balance_remaining_for_day_seconds(day)
        self.compensation_remaining = remaining
        if remaining <= 0:
            self._close_day_after_balance(day, "Giornata completata")
            return
        if self.daily_close_window and self.daily_close_window.get_visible():
            self.daily_close_window.present()
            return
        missing = format_signed_hours_minutes(remaining)
        self.daily_close_window = ChoiceAlertWindow(
            f"Mancano {missing}",
            "Vuoi compensare il saldo mancante continuando a lavorare dopo la chiusura, "
            "oppure posticiparlo al prossimo giorno lavorativo? Il surplus già accumulato è stato sottratto automaticamente.",
            [
                (f"Compensa {missing} post chiusura", self._start_daily_compensation),
                ("Posticipa al prossimo giorno", self._defer_daily_balance),
            ],
        )

    def _start_daily_compensation(self) -> None:
        day = self.compensation_day or self.current_session_date or dt.date.today()
        self.daily_close_window = None
        self.waiting_daily_close_choice = False
        self.compensating_daily_balance = True
        self.compensation_day = day
        self.compensation_remaining = self.balance_remaining_for_day_seconds(day)
        self.current_session = "afternoon"
        self.current_session_date = day
        self._show_daily_compensation_window()
        self.update_indicator_menu()
        self._save_runtime_state(force=True)
        self._update_ui()

    def _show_daily_compensation_window(self) -> None:
        if self.compensation_window and self.compensation_window.get_visible():
            self.compensation_window.update(self.compensation_remaining)
            self.compensation_window.present()
            return
        self.compensation_window = DailyCompensationWindow(self)
        self.compensation_window.update(self.compensation_remaining)

    def _defer_daily_balance(self) -> None:
        day = self.compensation_day or self.current_session_date or dt.date.today()
        self.daily_close_window = None
        self.waiting_daily_close_choice = False
        self._close_day_after_balance(day, "Posticipato al prossimo giorno lavorativo")

    def finish_daily_compensation_now(self) -> None:
        if not self.compensating_daily_balance:
            return
        day = self.compensation_day or self.current_session_date or dt.date.today()
        self.compensating_daily_balance = False
        try:
            if self.compensation_window:
                self.compensation_window.destroy()
        except Exception:
            pass
        self.compensation_window = None
        self._close_day_after_balance(day, "Concluso manualmente; residuo posticipato")

    def stop_daily_compensation_and_defer(self) -> None:
        # Alias mantenuto per compatibilità con eventuali richiami di versioni precedenti.
        self.finish_daily_compensation_now()

    def _complete_daily_compensation(self) -> None:
        if not self.compensating_daily_balance:
            return
        day = self.compensation_day or self.current_session_date or dt.date.today()
        self.compensating_daily_balance = False
        try:
            if self.compensation_window:
                self.compensation_window.destroy()
        except Exception:
            pass
        self.compensation_window = None
        self._close_day_after_balance(day, "Compensato post chiusura", completed_alert=True)

    def _close_day_after_balance(self, day: dt.date, choice: str, completed_alert: bool = False) -> None:
        self._finalize_balance_day(day, choice)
        self._clear_runtime_state()
        self._reset_runtime_state()
        self.current_session = None
        self.current_session_date = None
        self.show_daily_summary(day, mark_shown=True)
        self.update_indicator_menu()
        self._update_ui()
        if completed_alert:
            AlertWindow(
                "Saldo ore compensato",
                "Il tempo mancante è stato recuperato e la giornata è stata chiusa.",
                "OK",
            )

    def _start_midday_recovery(self, day: dt.date, elapsed_break_seconds: int = 0) -> None:
        now = dt.datetime.now()
        morning_end = self._session_boundary("morning", day, end=True)
        afternoon_start = self._session_boundary("afternoon", day, end=False)
        scheduled_pause_seconds = max(
            0, int(math.ceil((afternoon_start - morning_end).total_seconds()))
        )
        elapsed = max(0, int(elapsed_break_seconds))
        # Nei timeout automatici una parte della pausa è già trascorsa prima di aprire la finestra.
        actual_pause_start = now - dt.timedelta(seconds=elapsed)
        started_late = actual_pause_start > morning_end
        if started_late:
            expected_return = actual_pause_start + dt.timedelta(
                seconds=scheduled_pause_seconds
            )
        else:
            expected_return = afternoon_start

        remaining = max(0, int(math.ceil((expected_return - now).total_seconds())))
        overrun = max(0, int(math.floor((now - expected_return).total_seconds())))
        if elapsed:
            self._record_break_seconds(day, elapsed)

        self._reset_runtime_state()
        self.current_session = "morning"
        self.current_session_date = day
        self.in_midday_recovery = True
        self.midday_recovery_total = remaining
        self.midday_recovery_remaining = remaining
        self.midday_recovery_overrun_seconds = overrun
        self.midday_recovery_started_late = started_late
        self._show_midday_recovery_window()
        self._save_runtime_state(force=True)
        self.update_indicator_menu()
        self._update_ui()

    def _show_midday_recovery_window(self) -> None:
        if self.midday_recovery_window and self.midday_recovery_window.get_visible():
            self.midday_recovery_window.update(
                self.midday_recovery_remaining,
                self.midday_recovery_overrun_seconds,
                self.midday_recovery_started_late,
            )
            self.midday_recovery_window.present()
            return
        self.midday_recovery_window = MiddayRecoveryWindow(self)
        self.midday_recovery_window.update(
            self.midday_recovery_remaining,
            self.midday_recovery_overrun_seconds,
            self.midday_recovery_started_late,
        )

    def start_afternoon_from_recovery(self) -> None:
        if not self.in_midday_recovery:
            return
        now = dt.datetime.now()
        try:
            if self.midday_recovery_window:
                self.midday_recovery_window.destroy()
        except Exception:
            pass
        self.midday_recovery_window = None
        self.in_midday_recovery = False
        self.midday_recovery_remaining = 0
        self.midday_recovery_total = 0
        self.midday_recovery_overrun_seconds = 0
        self.midday_recovery_started_late = False
        self.current_session = "afternoon"
        self.current_session_date = now.date()
        self.afternoon_started_early = now < self._session_boundary("afternoon", now.date(), end=False)
        self.work_remaining = self._work_cycle_seconds_for_now(now, "afternoon")
        self.waiting_session_start = False
        if self.current_activity:
            self._record_activity(self.current_activity, self.current_project)
        self._save_runtime_state(force=True)
        self.update_indicator_menu()
        self._update_ui()

    def _session_name(self, session: Optional[str] = None) -> str:
        selected = session or self.current_session
        return "mattina" if selected == "morning" else "pomeriggio"

    def _show_session_start_prompt(self, session: Optional[str] = None) -> None:
        selected = session or self.current_session
        if selected is None:
            return
        if self.session_window and self.session_window.get_visible():
            self.session_window.present()
            return
        self.waiting_session_start = True
        self.session_window = ActivityPromptWindow(
            f"Possiamo iniziare la {self._session_name(selected)}?",
            self.current_activity,
            self.current_project,
            self._recent_activity_options(),
            self._project_suggestions(),
            self._begin_session,
            self._defer_session_start,
            activity_question=(
                "Cosa stai facendo oggi?"
                if selected == "morning"
                else "Cosa stai facendo adesso?"
            ),
        )

    def _defer_session_start(self) -> None:
        self.session_window = None
        self.waiting_session_start = True
        self._save_runtime_state(force=True)
        self._update_ui()

    def _begin_session(self, activity: str, project: str) -> None:
        GLib.idle_add(self.show_pending_call_reports)
        self.session_window = None
        self.waiting_session_start = False
        self.manual_schedule_override = False
        self.manual_open_ended_work = False
        self.day_suspended = False
        self.work_remaining = self._work_cycle_seconds_for_now(
            dt.datetime.now(), self.current_session
        )
        self._record_activity(activity, project)
        self._save_runtime_state(force=True)
        self._update_ui()

    def request_activity_prompt(self) -> None:
        if self.waiting_daily_close_choice:
            self._show_daily_close_choice()
            return
        if self.in_midday_recovery:
            AlertWindow(
                "Pausa mattutina in corso",
                "Interrompi prima il recupero della pausa per indicare una nuova attività.",
                "OK",
            )
            return
        if self.waiting_session_end:
            self._show_session_end_prompt()
            return
        if self.waiting_session_start:
            self._show_session_start_prompt()
            return
        if self.waiting_return:
            self._show_return_activity_prompt()
            return
        if self.current_session is None:
            AlertWindow(
                "Fuori fascia",
                "Il promemoria attività sarà disponibile quando inizierà la prossima fascia di lavoro.",
                "OK",
            )
            return
        if self.activity_window and self.activity_window.get_visible():
            self.activity_window.present()
            return
        self.activity_window = ActivityPromptWindow(
            "Cosa stai facendo adesso?",
            self.current_activity,
            self.current_project,
            self._recent_activity_options(),
            self._project_suggestions(),
            self._update_current_activity,
            self._dismiss_activity_prompt,
        )

    def _dismiss_activity_prompt(self) -> None:
        self.activity_window = None

    def _update_current_activity(self, activity: str, project: str) -> None:
        self.activity_window = None
        self._record_activity(activity, project)
        self._update_ui()

    def _show_grace_choice(self, restoring: bool = False) -> None:
        if not restoring and (self.waiting_grace_choice or self.in_grace):
            return
        self.waiting_grace_choice = True
        self.work_remaining = 0
        if not restoring:
            self._play_timer_end_sound()
        default_seconds = self.settings.warning_seconds
        default_label = f"Predefinito: {format_mmss(default_seconds)}"
        self.grace_choice_window = ChoiceAlertWindow(
            "Quanto tempo ti serve per concludere?",
            "Scegli l'ultimatum. Dopo la scelta il conto alla rovescia resta soltanto vicino all'icona nella barra di sistema.",
            [
                (default_label, lambda: self._start_grace(default_seconds)),
                ("5 minuti", lambda: self._start_grace(5 * 60)),
                ("10 minuti", lambda: self._start_grace(10 * 60)),
                ("Inizia subito la pausa…", self._start_break_immediately),
                ("Salta pausa e continua il lavoro", self._skip_regular_break),
            ],
        )
        self._save_runtime_state(force=True)

    def _start_grace(self, seconds: int) -> None:
        self.grace_choice_window = None
        self.waiting_grace_choice = False
        self.in_grace = True
        self.grace_remaining = max(1, int(seconds))
        self.clock.hide()
        self._save_runtime_state(force=True)
        self._update_ui()

    def _start_break_immediately(self) -> None:
        """Salta l’ultimatum e chiede subito la durata della pausa ciclica."""
        self.grace_choice_window = None
        self.in_grace = False
        self.grace_remaining = 0
        # Manteniamo waiting_grace_choice finché la durata non viene confermata:
        # il lavoro continua quindi a essere conteggiato durante la scelta.
        self._request_regular_pause_duration("grace")

    def _show_stop_alert(self, immediate: bool = False, restoring: bool = False) -> None:
        if self.required_pause_after_call:
            self._show_required_pause_after_call(restoring=restoring)
            return
        self.in_grace = False
        self.waiting_grace_choice = False
        self.waiting_break_start = True
        self.grace_remaining = 0
        self.clock.hide()
        if not restoring:
            self._play_timer_end_sound()
        try:
            if self.warning_window:
                self.warning_window.destroy()
            if self.grace_choice_window:
                self.grace_choice_window.destroy()
        except Exception:
            pass
        self.warning_window = None
        self.grace_choice_window = None
        if self.stop_window:
            try:
                self.stop_window.destroy()
            except Exception:
                pass
        prefix = "Pausa avviata manualmente." if immediate else "Il tempo scelto è terminato."
        self.stop_window = ChoiceAlertWindow(
            "Fermati subito!",
            f"{prefix}\nIl lavoro continua finché non scegli la durata e avvii realmente la pausa.",
            [
                ("Scegli durata pausa", lambda: self._request_regular_pause_duration("stop")),
                ("Salta pausa e continua il lavoro", self._skip_regular_break),
            ],
        )
        self._save_runtime_state(force=True)

    def _request_regular_pause_duration(self, origin: str) -> None:
        if self.regular_pause_window and self.regular_pause_window.get_visible():
            self.regular_pause_window.present()
            return
        self.regular_pause_origin = origin if origin in {"grace", "stop"} else "stop"
        self.stop_window = None
        self.regular_pause_window = RegularPauseWindow(self)
        self._save_runtime_state(force=True)

    def _cancel_regular_pause_choice(self) -> bool:
        origin = self.regular_pause_origin
        self.regular_pause_origin = "stop"
        if self.required_pause_after_call:
            self.waiting_grace_choice = False
            self.waiting_break_start = True
            self._show_required_pause_after_call(restoring=True)
            self._save_runtime_state(force=True)
            self._update_ui()
            return False
        if origin == "grace":
            self.waiting_grace_choice = True
            self.waiting_break_start = False
            self._show_grace_choice(restoring=True)
        else:
            self.waiting_grace_choice = False
            self.waiting_break_start = True
            self._show_stop_alert(restoring=True)
        self._save_runtime_state(force=True)
        self._update_ui()
        return False

    def _skip_regular_break(self) -> None:
        """Ignora la pausa ciclica e avvia subito un nuovo blocco di lavoro."""
        if self.required_pause_after_call:
            self._show_required_pause_after_call(restoring=True)
            return
        for attr in ("grace_choice_window", "stop_window", "regular_pause_window"):
            window = getattr(self, attr, None)
            try:
                if window:
                    window.destroy()
            except Exception:
                pass
            setattr(self, attr, None)

        self.waiting_grace_choice = False
        self.waiting_break_start = False
        self.in_grace = False
        self.grace_remaining = 0
        self.regular_pause_origin = "stop"
        self.resume_preserves_cycle = False
        self.work_remaining = self._work_cycle_seconds_for_now(
            dt.datetime.now(), self.current_session
        )
        self.clock.hide()
        self._save_runtime_state(force=True)
        self._update_ui()

    def start_break(self) -> None:
        """Compatibilità: apre la scelta della durata della pausa ciclica."""
        origin = "grace" if self.waiting_grace_choice else "stop"
        self._request_regular_pause_duration(origin)

    def _begin_regular_break(self, minutes: int) -> None:
        # La pausa parte solo dopo la scelta esplicita della durata.
        self.required_pause_after_call = False
        self.call_pause_due_at = None
        self.call_interrupted_break = False
        self.call_cycle_hold_active = False
        self._cancel_post_call_pause_timeout()
        self.waiting_grace_choice = False
        self.waiting_break_start = False
        self.in_grace = False
        self.grace_remaining = 0
        self.grace_choice_window = None
        self.regular_pause_window = None
        self.regular_pause_origin = "stop"
        self.in_break = True
        self.manual_break = False
        self.manual_break_indefinite = False
        configured_break = max(1, int(minutes)) * 60
        self.break_truncated_by_day_end = False
        if self.current_session == "afternoon" and self.current_session_date == dt.date.today():
            seconds_to_close = max(
                0,
                int(
                    math.ceil(
                        (
                            self._session_boundary("afternoon", dt.date.today(), end=True)
                            - dt.datetime.now()
                        ).total_seconds()
                    )
                ),
            )
            if seconds_to_close < configured_break:
                self.break_truncated_by_day_end = True
                self.break_remaining = seconds_to_close
            else:
                self.break_remaining = configured_break
        else:
            self.break_remaining = configured_break
        self.break_elapsed = 0
        self.break_planned_seconds = self.break_remaining
        self.break_credited_seconds = 0
        self.break_credit_eligible_seconds = 0
        self.return_overrun_seconds = 0
        # Il tetto della singola pausa resta disponibile anche dopo la durata
        # scelta: per esempio una pausa prevista da 5 minuti può abbuonare altri
        # 5 minuti di ritardo, fino al massimo configurato di 10 minuti.
        self.regular_break_credit_remaining = self.regular_pause_credit_per_break_seconds()
        try:
            if self.stop_window:
                self.stop_window.destroy()
        except Exception:
            pass
        self.stop_window = None
        # Nessuna finestra countdown: il tempo resta sempre accanto all’icona.
        self.break_window = None
        self._play_beep_once()
        if self.break_remaining <= 0 and self.current_session == "afternoon":
            self.in_break = False
            self._prepare_end_of_day(self.current_session_date or dt.date.today(), explicit=True)
            return
        self._save_runtime_state(force=True)
        self.update_indicator_menu()
        self._update_ui()

    def _finish_break(self) -> None:
        if self.break_truncated_by_day_end and self.current_session == "afternoon":
            self.in_break = False
            self.break_remaining = 0
            self.regular_break_credit_remaining = 0
            self._prepare_end_of_day(self.current_session_date or dt.date.today(), explicit=True)
            return
        self.in_break = False
        self.waiting_return = True
        self.break_remaining = 0
        # La quota residua della singola pausa resta disponibile durante il
        # messaggio di rientro, così un piccolo ritardo può essere abbuonato.
        self.return_overrun_seconds = 0
        self._play_timer_end_sound()
        self._save_runtime_state(force=True)
        self._show_return_activity_prompt()
        self.update_indicator_menu()
        self._update_ui()

    def _return_break_info_lines(self) -> list[str]:
        elapsed = max(0, int(self.break_elapsed))
        planned = max(0, int(self.break_planned_seconds))
        credited = max(0, min(int(self.break_credited_seconds), elapsed))
        overrun = max(0, int(self.return_overrun_seconds))
        non_credited = max(0, elapsed - credited)

        planned_text = "senza scadenza" if self.manual_break_indefinite else format_mmss(planned)
        lines = [f"Pausa prevista: {planned_text} · effettiva finora: {format_mmss(elapsed)}"]
        if self.manual_break:
            lines.extend(
                [
                    f"Pausa terminata da: {format_negative_countdown(overrun)}",
                    "Pausa manuale: nessun minuto è abbuonato nell’obiettivo giornaliero.",
                    f"Tempo da recuperare per questa pausa: {format_negative_countdown(non_credited)}",
                ]
            )
        else:
            lines.extend(
                [
                    f"Quota abbuonata utilizzata: {format_mmss(credited)}",
                    f"Pausa terminata da: {format_negative_countdown(overrun)}",
                    (
                        f"Sforamento oltre i {format_mmss(credited)} abbuonati: "
                        f"{format_negative_countdown(non_credited)}"
                    ),
                ]
            )
        return lines

    def _update_return_prompt_timing(self) -> None:
        if isinstance(self.return_window, ActivityPromptWindow):
            self.return_window.update_info_lines(self._return_break_info_lines())

    def _show_return_activity_prompt(self) -> None:
        if self.return_window and self.return_window.get_visible():
            self._update_return_prompt_timing()
            self.return_window.present()
            return
        self.return_window = ActivityPromptWindow(
            "Pausa finita — cosa stai facendo?",
            self.current_activity,
            self.current_project,
            self._recent_activity_options(),
            self._project_suggestions(),
            self.returned_from_break,
            self._defer_return,
            info_lines=self._return_break_info_lines(),
        )

    def _defer_return(self) -> None:
        self.return_window = None
        self.waiting_return = True
        self._save_runtime_state(force=True)
        self._update_ui()

    def returned_from_break(self, activity: str, project: str) -> None:
        was_manual_break = self.manual_break
        now = dt.datetime.now()
        self.waiting_return = False
        self.in_break = False
        self.manual_break = False
        self.manual_break_indefinite = False
        if was_manual_break:
            self.current_session = self._manual_session_for_now(now)
            self.current_session_date = now.date()
            self.manual_schedule_override = True
            self.afternoon_started_early = (
                self.current_session == "afternoon"
                and now < self._session_boundary("afternoon", now.date(), end=False)
            )
            self.manual_open_ended_work = now >= self._session_boundary(
                self.current_session, now.date(), end=True
            )
            self._mark_day_reopened(now.date())
        self.work_remaining = self._work_cycle_seconds_for_now(now, self.current_session)
        self.break_elapsed = 0
        self.regular_break_credit_remaining = 0
        self.break_credit_eligible_seconds = 0
        self.break_planned_seconds = 0
        self.break_credited_seconds = 0
        self.return_overrun_seconds = 0
        try:
            if self.return_window:
                self.return_window.destroy()
        except Exception:
            pass
        self.return_window = None
        self._record_activity(activity, project)
        self._save_runtime_state(force=True)
        self.update_indicator_menu()
        self._update_ui()

    def _maybe_beep(self) -> None:
        s = self.settings
        if not s.audio_enabled or s.beep_count <= 0:
            return
        if self.break_elapsed <= 0:
            return
        if self.break_elapsed % s.beep_interval_seconds == 0:
            beep_index = self.break_elapsed // s.beep_interval_seconds
            if beep_index < s.beep_count:
                self._play_beep_once()

    def _build_sound_file(self, sound_key: str) -> Path:
        sound_key = sound_key if sound_key in TIMER_END_SOUND_OPTIONS else "soft"
        cache_key = f"{sound_key}-{int(self.settings.beep_volume * 100)}"
        cached = self.sound_files.get(cache_key) if hasattr(self, "sound_files") else None
        if cached and cached.exists():
            return cached

        path = Path(tempfile.gettempdir()) / f"{APP_ID}-{cache_key}.wav"
        rate = 44100
        amplitude = max(0.01, min(self.settings.beep_volume, 0.30))

        if sound_key == "double":
            segments = [(760.0, 0.15), (0.0, 0.10), (900.0, 0.18)]
        elif sound_key == "chime":
            segments = [(660.0, 0.20), (880.0, 0.24), (1100.0, 0.30)]
        else:
            segments = [(740.0, 0.18)]

        frames = bytearray()
        for frequency, duration in segments:
            samples = max(1, int(rate * duration))
            for i in range(samples):
                if frequency <= 0:
                    value = 0
                else:
                    fade_in = min(1.0, i / max(1, int(rate * 0.020)))
                    fade_out = min(1.0, (samples - i) / max(1, int(rate * 0.045)))
                    env = max(0.0, min(fade_in, fade_out))
                    if sound_key == "chime":
                        tone = (
                            math.sin(2 * math.pi * frequency * i / rate)
                            + 0.35 * math.sin(2 * math.pi * frequency * 2 * i / rate)
                        ) / 1.35
                    else:
                        tone = math.sin(2 * math.pi * frequency * i / rate)
                    value = int(32767 * amplitude * env * tone)
                frames.extend(value.to_bytes(2, byteorder="little", signed=True))

        with wave.open(str(path), "w") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(rate)
            wav.writeframes(bytes(frames))
        if hasattr(self, "sound_files"):
            self.sound_files[cache_key] = path
        return path

    def _play_sound(self, sound_key: str) -> None:
        if not self.settings.audio_enabled or sound_key == "none":
            return
        sound_file = self._build_sound_file(sound_key)
        player = shutil.which("paplay") or shutil.which("aplay")
        if player:
            try:
                subprocess.Popen(
                    [player, str(sound_file)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    env=self._clean_subprocess_env(),
                )
                return
            except Exception:
                pass
        try:
            Gdk.beep()
        except Exception:
            pass

    def _play_timer_end_sound(self) -> None:
        self._play_sound(self.settings.timer_end_sound)

    def _build_beep_file(self) -> Path:
        # Alias mantenuto per compatibilità interna con versioni precedenti.
        return self._build_sound_file("soft")

    def _play_beep_once(self) -> None:
        # I beep periodici della pausa restano volutamente morbidi.
        self.beep_file = self._build_sound_file("soft")
        self._play_sound("soft")

    def _load_activity_log(self) -> dict:
        raw: dict = {
            "schema_version": 6,
            "days": {},
            "projects": {},
            "balance_enabled_from": dt.date.today().isoformat(),
            "balance_settlements": {},
        }
        try:
            loaded = json.loads(ACTIVITY_LOG_FILE.read_text(encoding="utf-8"))
            if not isinstance(loaded, dict) or not isinstance(loaded.get("days", {}), dict):
                raise ValueError("Storico attività non valido")
            raw = loaded
        except FileNotFoundError:
            pass
        except (ValueError, UnicodeError):
            # Conserva il file originale per un recupero manuale.
            quarantine = ACTIVITY_LOG_FILE.with_name(
                f"{ACTIVITY_LOG_FILE.name}.broken.{time.time_ns()}.json"
            )
            ACTIVITY_LOG_FILE.rename(quarantine)

        try:
            previous_schema = int(raw.get("schema_version", 0) or 0)
        except Exception:
            previous_schema = 0
        raw["schema_version"] = 6
        raw.setdefault("days", {})
        if not isinstance(raw.get("archived_day_index"), dict):
            raw["archived_day_index"] = {}
        if not isinstance(raw.get("archived_balance_deltas"), dict):
            raw["archived_balance_deltas"] = {}
        if not isinstance(raw.get("pending_call_reports"), list):
            raw["pending_call_reports"] = []
        if not isinstance(raw.get("balance_settlements"), dict):
            raw["balance_settlements"] = {}
        try:
            dt.date.fromisoformat(str(raw.get("balance_enabled_from", "")))
        except Exception:
            raw["balance_enabled_from"] = dt.date.today().isoformat()
        projects = raw.get("projects", {})
        if isinstance(projects, list):
            projects = {
                str(name).strip().casefold(): {"name": str(name).strip(), "last_used": ""}
                for name in projects
                if str(name).strip()
            }
        if not isinstance(projects, dict):
            projects = {}
        raw["projects"] = projects

        for day_key, stats in list(raw["days"].items()):
            if not isinstance(stats, dict):
                raw["days"].pop(day_key, None)
                continue
            stats.setdefault("work_seconds", 0)
            stats.setdefault("break_seconds", 0)
            stats.setdefault("credited_break_seconds", 0)
            if "regular_break_eligible_seconds" not in stats:
                legacy_credited = max(0, int(stats.get("credited_break_seconds", 0)))
                legacy_eligible = legacy_credited
                # Le versioni precedenti non conservavano i secondi regolari eccedenti.
                # Solo per la giornata corrente ancora aperta recuperiamo, in modo
                # prudente, fino all'abbuono extra giornaliero configurato.
                try:
                    legacy_day = dt.date.fromisoformat(day_key)
                except Exception:
                    legacy_day = None
                if (
                    previous_schema < 6
                    and legacy_day == dt.date.today()
                    and not bool(stats.get("day_closed", False))
                ):
                    unclassified_break = max(
                        0, int(stats.get("break_seconds", 0)) - legacy_credited
                    )
                    legacy_eligible += min(
                        unclassified_break,
                        max(0, int(self.settings.daily_pause_extra_credit_minutes)) * 60,
                    )
                stats["regular_break_eligible_seconds"] = legacy_eligible
            stats.setdefault("overtime_seconds", 0)
            stats.setdefault("special_workday", False)
            stats.setdefault("special_workday_label", "")
            stats.setdefault("activities", [])
            stats.setdefault("activity_totals", [])
            stats.setdefault("unclassified_extra_seconds", 0)
            stats.setdefault("time_transfers", [])
            stats.setdefault("summary_shown", False)
            stats.setdefault("day_closed", False)
            stats.setdefault("close_choice", "")
            stats.setdefault("balance_delta_seconds", None)
            if not isinstance(stats["activities"], list):
                stats["activities"] = []
            if not isinstance(stats["activity_totals"], list):
                stats["activity_totals"] = []
            if not isinstance(stats["time_transfers"], list):
                stats["time_transfers"] = []
            for entry in stats["activities"]:
                if isinstance(entry, dict):
                    entry.setdefault("project", "")
                    project = str(entry.get("project", "")).strip()
                    if project:
                        key = project.casefold()
                        current = projects.get(key, {}) if isinstance(projects.get(key), dict) else {}
                        projects[key] = {
                            "name": project,
                            "last_used": max(str(current.get("last_used", "")), str(entry.get("time", ""))),
                        }
            for item in stats["activity_totals"]:
                if isinstance(item, dict):
                    item.setdefault("project", "")
                    item.setdefault("text", "")
                    item.setdefault("work_seconds", 0)
                    item.setdefault("extra_seconds", 0)
                    item.setdefault("last_used", "")
                    project = str(item.get("project", "")).strip()
                    if project:
                        key = project.casefold()
                        current = projects.get(key, {}) if isinstance(projects.get(key), dict) else {}
                        projects[key] = {
                            "name": project,
                            "last_used": max(str(current.get("last_used", "")), str(item.get("last_used", ""))),
                        }
            classified_work = sum(
                max(0, int(item.get("work_seconds", 0)))
                for item in stats.get("activity_totals", [])
                if isinstance(item, dict)
            )
            stats["work_seconds"] = max(
                max(0, int(stats.get("work_seconds", 0))),
                max(0, int(stats.get("overtime_seconds", 0))),
                classified_work,
            )
        return raw

    def _prune_activity_log_for_save(self) -> None:
        days = self.activity_log.setdefault("days", {})
        # Conserva due anni di attività e progetti: memoria utile per molti mesi
        # senza crescita illimitata.
        if len(days) > 730:
            archived = self.activity_log.setdefault("archived_balance_deltas", {})
            for key in sorted(days)[:-730]:
                try:
                    day = dt.date.fromisoformat(key)
                except ValueError:
                    continue
                stats = days[key]
                # Never discard an unclosed day whose balance is not finalized.
                if not isinstance(stats, dict) or not stats.get("day_closed"):
                    continue
                try:
                    digest = store_archived_day(stats)
                except (OSError, ValueError, TypeError) as exc:
                    print(f"Archivio storico non salvato: {exc}", file=sys.stderr)
                    continue
                self.activity_log.setdefault("archived_day_index", {})[key] = digest
                archived[key] = self._stored_balance_delta(day)
                days.pop(key)
        # Do not truncate event details; old closed days move to disk.

    def _write_activity_generation(self, generation: int) -> None:
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            temp = self._activity_generation_file.with_name(
                self._activity_generation_file.name + ".tmp"
            )
            temp.write_text(str(generation), encoding="utf-8")
            temp.replace(self._activity_generation_file)
        except Exception:
            pass

    def _activity_log_save_worker(self, generation: int, payload: object) -> None:
        temp = ACTIVITY_LOG_FILE.with_name(
            ACTIVITY_LOG_FILE.name
            + f".tmp.{os.getpid()}.{threading.get_ident()}.{generation}"
        )
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            write_private_json(temp, payload)
            try:
                current_generation = int(
                    self._activity_generation_file.read_text(
                        encoding="utf-8"
                    ).strip()
                )
            except Exception:
                current_generation = generation
            with self._activity_save_lock:
                if (current_generation == generation
                        and self._activity_save_generation == generation):
                    temp.replace(ACTIVITY_LOG_FILE)
        except Exception:
            pass
        finally:
            try:
                temp.unlink(missing_ok=True)
            except Exception:
                pass
            GLib.idle_add(self._finish_activity_log_save_worker, generation)

    def _finish_activity_log_save_worker(self, generation: int) -> bool:
        pending: Optional[tuple[int, object]] = None
        with self._activity_save_lock:
            self._activity_save_busy = False
            self._activity_save_pid = 0
            pending = self._activity_save_pending_payload
            self._activity_save_pending_payload = None
            self._activity_save_pending = False
            if pending is not None:
                self._activity_save_busy = True
                self._activity_save_pid = -1
        if pending is not None:
            next_generation, next_payload = pending
            threading.Thread(
                target=self._activity_log_save_worker,
                args=(next_generation, next_payload),
                daemon=True,
                name="wbg-activity-save",
            ).start()
        return False

    def _activity_log_snapshot(self) -> object:
        self._prune_activity_log_for_save()
        # Il worker deve ricevere una fotografia indipendente dal main loop.
        return clone_json_tree(self.activity_log)

    def _start_activity_log_save_process(self) -> None:
        # os.fork() in un processo GTK già multithread può restare bloccato negli
        # handler at-fork di GLib/Python. Era la causa più probabile dei freeze
        # irreversibili che comparivano dopo alcuni cicli di salvataggio.
        if getattr(self, "_restored_data_pending_restart", False):
            return
        self.stats_save_counter = 0
        self._activity_save_generation += 1
        generation = self._activity_save_generation
        self._write_activity_generation(generation)
        payload = self._activity_log_snapshot()
        with self._activity_save_lock:
            if self._activity_save_busy:
                self._activity_save_pending = True
                self._activity_save_pending_payload = (generation, payload)
                return
            self._activity_save_busy = True
            self._activity_save_pid = -1
        threading.Thread(
            target=self._activity_log_save_worker,
            args=(generation, payload),
            daemon=True,
            name="wbg-activity-save",
        ).start()

    def _save_activity_log(self) -> None:
        """Accoda il salvataggio senza bloccare il thread grafico."""
        self._start_activity_log_save_process()

    def _save_activity_log_sync_for_exit(self) -> None:
        if getattr(self, "_restored_data_pending_restart", False):
            return
        self._prune_activity_log_for_save()
        with self._activity_save_lock:
            self._activity_save_generation += 1
            generation = self._activity_save_generation
            self._activity_save_pending_payload = None
        self._write_activity_generation(generation)
        try:
            self._write_json_atomic_file(
                ACTIVITY_LOG_FILE,
                self.activity_log,
                compact=True,
                suffix=f".tmp.{os.getpid()}.exit",
            )
            self.stats_save_counter = 0
        except Exception:
            pass

    def _stats_for(self, day: dt.date) -> dict:
        days = self.activity_log.setdefault("days", {})
        key = day.isoformat()
        index = self.activity_log.get("archived_day_index", {})
        if key not in days and key in index:
            # Promote only the day being modified; a later save archives it again.
            days[key] = load_archived_day(index[key])
            index.pop(key)
            self.activity_log.get("archived_balance_deltas", {}).pop(key, None)
        stats = days.setdefault(
            key,
            {
                "work_seconds": 0,
                "break_seconds": 0,
                "credited_break_seconds": 0,
                "overtime_seconds": 0,
                "special_workday": False,
                "special_workday_label": "",
                "activities": [],
                "activity_totals": [],
                "time_transfers": [],
                "summary_shown": False,
                "day_closed": False,
                "close_choice": "",
                "balance_delta_seconds": None,
            },
        )
        stats.setdefault("work_seconds", 0)
        stats.setdefault("break_seconds", 0)
        stats.setdefault("credited_break_seconds", 0)
        stats.setdefault(
            "regular_break_eligible_seconds",
            max(0, int(stats.get("credited_break_seconds", 0))),
        )
        stats.setdefault("overtime_seconds", 0)
        stats.setdefault("special_workday", False)
        stats.setdefault("special_workday_label", "")
        stats.setdefault("activities", [])
        stats.setdefault("activity_totals", [])
        stats.setdefault("unclassified_extra_seconds", 0)
        stats.setdefault("time_transfers", [])
        stats.setdefault("summary_shown", False)
        stats.setdefault("day_closed", False)
        stats.setdefault("close_choice", "")
        stats.setdefault("balance_delta_seconds", None)
        # Do not let later calendar changes relabel a finalized historical day.
        if not (stats.get("day_closed") and day < dt.date.today()):
            special_reason = self.special_workday_reason(day)
            if special_reason:
                stats["special_workday"] = True
                stats["special_workday_label"] = special_reason
        return stats

    def _ensure_target_snapshot(self, day: dt.date, stats: Optional[dict] = None, overwrite: bool = False) -> dict:
        stats = stats or self._stats_for(day)
        daily_target = self.settings.daily_target_hours * 3600
        weekly_target = daily_target * len(self.settings.active_days)
        if overwrite or "daily_target_seconds" not in stats:
            stats["daily_target_seconds"] = daily_target
        if overwrite or "weekly_target_seconds" not in stats:
            stats["weekly_target_seconds"] = weekly_target
        if overwrite or "active_days_snapshot" not in stats:
            stats["active_days_snapshot"] = list(self.settings.active_days)
        if overwrite or not (stats.get("day_closed") and day < dt.date.today()):
            for key, value in (
                ("regular_pause_credit_minutes_snapshot", self.settings.regular_pause_credit_minutes),
                ("daily_pause_extra_credit_minutes_snapshot", self.settings.daily_pause_extra_credit_minutes),
            ):
                if overwrite or key not in stats:
                    stats[key] = value
        return stats

    def _history_day_keys(self) -> set[str]:
        return set(self.activity_log.get("days", {})) | set(self.activity_log.get("archived_day_index", {}))

    def _history_day_stats(self, day: dt.date) -> dict:
        key = day.isoformat()
        days = self.activity_log.get("days", {})
        if key in days:
            return days[key]
        digest = self.activity_log.get("archived_day_index", {}).get(key)
        return load_archived_day(digest) if digest is not None else {}

    def _daily_target_seconds_for(self, day: dt.date) -> int:
        stats = self._history_day_stats(day)
        try:
            value = int(stats.get("daily_target_seconds", self.settings.daily_target_hours * 3600))
        except Exception:
            value = self.settings.daily_target_hours * 3600
        return max(0, value)

    def _weekly_target_seconds_for(self, day: dt.date) -> int:
        stats = self._history_day_stats(day)
        default = self.settings.daily_target_hours * 3600 * len(self.settings.active_days)
        try:
            value = int(stats.get("weekly_target_seconds", default))
        except Exception:
            value = default
        return max(0, value)

    def _is_special_workday(self, day: dt.date, stats: Optional[dict] = None) -> bool:
        stats = stats or self._history_day_stats(day)
        if stats.get("day_closed") and day < dt.date.today() and "regular_target_at_close" in stats:
            return not bool(stats["regular_target_at_close"]) and int(stats.get("work_seconds", 0)) > 0
        if bool(stats.get("special_workday", False)):
            return True
        return bool(self._base_nonworking_reason(day)) and int(stats.get("work_seconds", 0)) > 0

    def _special_workday_label(self, day: dt.date, stats: Optional[dict] = None) -> str:
        stats = stats or self._history_day_stats(day)
        stored = str(stats.get("special_workday_label", "")).strip()
        if stored:
            return stored
        return self._base_nonworking_reason(day) or "Giornata non lavorativa"

    def _sync_special_workday_flag(
        self,
        day: dt.date,
        stats: Optional[dict] = None,
        has_work: Optional[bool] = None,
    ) -> bool:
        """Fissa nel log la natura EXTRA di una giornata lavorata fuori calendario.

        Senza questo salvataggio la classificazione resterebbe derivata dalle
        impostazioni correnti e cambiare ferie o giorni attivi riscriverebbe
        retroattivamente il passato.
        """
        if stats is None:
            stats = self.activity_log.get("days", {}).get(day.isoformat())
        if not isinstance(stats, dict):
            return False
        if stats.get("day_closed") and day < dt.date.today():
            return False
        worked = (
            bool(has_work)
            if has_work is not None
            else max(0, int(stats.get("work_seconds", 0))) > 0
        )
        reason = self.special_workday_reason(day) or self._base_nonworking_reason(day)
        marked = bool(stats.get("special_workday", False))
        if not worked or not reason:
            # Giornata tornata ordinaria (o mai lavorata): la marcatura non vale più.
            if marked and not reason:
                stats["special_workday"] = False
                stats["special_workday_label"] = ""
                return True
            return False
        label = str(stats.get("special_workday_label", "")).strip()
        if marked and label:
            return False
        stats["special_workday"] = True
        stats["special_workday_label"] = reason
        return True

    def regular_pause_credit_per_break_seconds(self) -> int:
        """Massimo configurato che una singola pausa ciclica può abbuonare."""
        return max(0, int(self.settings.regular_pause_credit_minutes)) * 60

    def regular_pause_base_credit_limit_seconds(
        self, day: dt.date, stats: Optional[dict] = None
    ) -> int:
        """Quota ordinaria maturata: valore configurato per ogni blocco iniziato di 2 ore."""
        stats = stats or self._history_day_stats(day)
        work = max(0, int(stats.get("work_seconds", 0)))
        credit_per_block = 60 * clamp_int(
            stats.get("regular_pause_credit_minutes_snapshot", self.settings.regular_pause_credit_minutes), 0, 60
        )
        if work <= 0 or credit_per_block <= 0:
            return 0
        blocks = max(
            1,
            (work + REGULAR_PAUSE_WORK_BLOCK_SECONDS - 1)
            // REGULAR_PAUSE_WORK_BLOCK_SECONDS,
        )
        return blocks * credit_per_block

    def regular_pause_credit_limit_seconds(
        self, day: dt.date, stats: Optional[dict] = None
    ) -> int:
        """Tetto giornaliero: quota ordinaria maturata + abbuono extra giornaliero."""
        stats = stats or self._history_day_stats(day)
        work = max(0, int(stats.get("work_seconds", 0)))
        if work <= 0:
            return 0
        base = self.regular_pause_base_credit_limit_seconds(day, stats)
        extra = 60 * clamp_int(
            stats.get("daily_pause_extra_credit_minutes_snapshot", self.settings.daily_pause_extra_credit_minutes), 0, 240
        )
        return base + extra

    def credited_break_for_day_seconds(
        self, day: dt.date, stats: Optional[dict] = None
    ) -> int:
        stats = stats or self._history_day_stats(day)
        stored = max(0, int(stats.get("credited_break_seconds", 0)))
        # Legacy closed days lack the historical rate. Do not invent it or
        # silently recalculate the credit with today's settings.
        if (stats.get("day_closed") and day < dt.date.today()
                and "regular_pause_credit_minutes_snapshot" not in stats):
            return stored
        eligible = max(
            stored,
            max(0, int(stats.get("regular_break_eligible_seconds", stored))),
        )
        credited = min(eligible, self.regular_pause_credit_limit_seconds(day, stats))
        if isinstance(stats, dict):
            stats["regular_break_eligible_seconds"] = eligible
            stats["credited_break_seconds"] = credited
        return credited

    def regular_pause_credit_available_seconds(self, day: dt.date) -> int:
        stats = self.activity_log.get("days", {}).get(day.isoformat(), {})
        return max(
            0,
            self.regular_pause_credit_limit_seconds(day, stats)
            - self.credited_break_for_day_seconds(day, stats),
        )

    def _recalculate_pause_credits(self) -> None:
        changed = False
        for day_key, stats in self.activity_log.get("days", {}).items():
            if not isinstance(stats, dict):
                continue
            try:
                day = dt.date.fromisoformat(day_key)
            except Exception:
                continue
            if stats.get("day_closed") and day < dt.date.today():
                continue
            before = max(0, int(stats.get("credited_break_seconds", 0)))
            after = self.credited_break_for_day_seconds(day, stats)
            if before != after:
                changed = True
            self._refresh_closed_balance_delta(day)
        if changed:
            self._save_activity_log()

    def daily_counted_seconds(self, day: dt.date) -> int:
        """Tempo utile per l'obiettivo: lavoro + sola pausa terminata entro il countdown."""
        stats = self._history_day_stats(day)
        work = max(0, int(stats.get("work_seconds", 0)))
        credited_break = self.credited_break_for_day_seconds(day, stats)
        return work + credited_break

    def _balance_activation_day(self) -> dt.date:
        try:
            return dt.date.fromisoformat(str(self.activity_log.get("balance_enabled_from", "")))
        except Exception:
            today = dt.date.today()
            self.activity_log["balance_enabled_from"] = today.isoformat()
            return today

    def _day_participates_in_balance(self, day: dt.date) -> bool:
        return day >= self._balance_activation_day() and self.day_has_regular_target(day)

    def _daily_balance_delta_now(self, day: dt.date) -> int:
        if not self._day_participates_in_balance(day):
            return 0
        return self.daily_counted_seconds(day) - self._daily_target_seconds_for(day)

    def _stored_balance_delta(self, day: dt.date) -> int:
        stats = self.activity_log.get("days", {}).get(day.isoformat(), {})
        if not bool(stats.get("day_closed", False)):
            return 0
        try:
            value = stats.get("balance_delta_seconds")
            if value is None:
                return self._daily_balance_delta_now(day)
            return int(value)
        except Exception:
            return self._daily_balance_delta_now(day)

    def _extra_closure_date(self, year: int, month: int) -> dt.date:
        base = dt.date(year, month, self.settings.extra_closure_day)
        offset = (self.settings.extra_closure_weekday - base.weekday()) % 7
        return base + dt.timedelta(days=offset)

    @staticmethod
    def _iter_months(start: dt.date, end: dt.date):
        year, month = start.year, start.month
        while (year, month) <= (end.year, end.month):
            yield year, month
            if month == 12:
                year += 1
                month = 1
            else:
                month += 1

    def _settled_balance_seconds_through(self, day: dt.date) -> int:
        total = 0
        settlements = self.activity_log.get("balance_settlements", {})
        if not isinstance(settlements, dict):
            return 0
        for settlement in settlements.values():
            if not isinstance(settlement, dict):
                continue
            try:
                closure_day = dt.date.fromisoformat(str(settlement.get("closure_date", "")))
            except Exception:
                continue
            if closure_day <= day:
                try:
                    total += max(0, int(settlement.get("closed_extra_seconds", 0)))
                except (ValueError, TypeError, OverflowError):
                    continue
        return total

    def _archived_balance_through(self, day: dt.date, *, inclusive: bool) -> int:
        days = self.activity_log.get("days", {})
        archived = self.activity_log.get("archived_balance_deltas", {})
        if not isinstance(archived, dict):
            return 0
        total = 0
        for key, value in archived.items():
            if key in days:
                continue
            try:
                archived_day = dt.date.fromisoformat(key)
                if archived_day < day or (inclusive and archived_day == day):
                    total += int(value)
            except (ValueError, TypeError, OverflowError):
                continue
        return total

    def active_time_balance_seconds(self, through_day: Optional[dt.date] = None) -> int:
        through = through_day or dt.date.today()
        total = self._archived_balance_through(through, inclusive=True)
        for day_key in self.activity_log.get("days", {}):
            try:
                day = dt.date.fromisoformat(day_key)
            except Exception:
                continue
            if day > through:
                continue
            total += self._stored_balance_delta(day)
        return total - self._settled_balance_seconds_through(through)

    def time_balance_before_day_seconds(self, day: dt.date) -> int:
        total = self._archived_balance_through(day, inclusive=False)
        for day_key in self.activity_log.get("days", {}):
            try:
                stored_day = dt.date.fromisoformat(day_key)
            except Exception:
                continue
            if stored_day < day:
                total += self._stored_balance_delta(stored_day)
        # Una chiusura programmata per l'inizio di questa giornata deve essere
        # già applicata al saldo disponibile prima di iniziare a lavorare.
        return total - self._settled_balance_seconds_through(day)

    def projected_time_balance_for_day_seconds(self, day: dt.date) -> int:
        return self.time_balance_before_day_seconds(day) + self._daily_balance_delta_now(day)

    def balance_remaining_for_day_seconds(self, day: dt.date) -> int:
        if not self._day_participates_in_balance(day):
            return 0
        return max(0, -self.projected_time_balance_for_day_seconds(day))

    def closed_balance_extra_seconds(self, year: int, month: int) -> int:
        settlement = self.activity_log.get("balance_settlements", {}).get(f"{year:04d}-{month:02d}", {})
        if not isinstance(settlement, dict):
            return 0
        return max(0, int(settlement.get("closed_extra_seconds", 0)))

    def _ensure_due_balance_settlements(self, today: Optional[dt.date] = None) -> None:
        today = today or dt.date.today()
        activation = self._balance_activation_day()
        settlements = self.activity_log.setdefault("balance_settlements", {})
        changed = False
        for year, month in self._iter_months(activation, today):
            period_key = f"{year:04d}-{month:02d}"
            if period_key in settlements:
                continue
            closure_day = self._extra_closure_date(year, month)
            if closure_day > today or closure_day < activation:
                continue
            balance_before_closure = self.active_time_balance_seconds(
                closure_day - dt.timedelta(days=1)
            )
            settlements[period_key] = {
                "closure_date": closure_day.isoformat(),
                "closed_extra_seconds": max(0, balance_before_closure),
                "weekday": self.settings.extra_closure_weekday,
                "base_day": self.settings.extra_closure_day,
            }
            changed = True
        if changed:
            self._save_activity_log()

    def _finalize_balance_day(self, day: dt.date, choice: str) -> None:
        stats = self._stats_for(day)
        self._ensure_target_snapshot(day, stats)
        stats["regular_target_at_close"] = self.day_has_regular_target(day)
        stats["day_closed"] = True
        stats["close_choice"] = choice
        stats["balance_delta_seconds"] = self._daily_balance_delta_now(day)
        stats["summary_shown"] = False
        self._save_activity_log()
        self._ensure_due_balance_settlements(day)

    def _refresh_closed_balance_delta(self, day: dt.date) -> None:
        stats = self.activity_log.get("days", {}).get(day.isoformat(), {})
        if not isinstance(stats, dict) or not bool(stats.get("day_closed", False)):
            return
        stats["balance_delta_seconds"] = self._daily_balance_delta_now(day)

    def _finalize_unclosed_past_days(self, today: Optional[dt.date] = None) -> None:
        today = today or dt.date.today()
        changed = False
        for day_key, stats in self.activity_log.get("days", {}).items():
            if not isinstance(stats, dict):
                continue
            try:
                day = dt.date.fromisoformat(day_key)
            except Exception:
                continue
            if day >= today or not self._day_participates_in_balance(day):
                continue
            has_data = int(stats.get("work_seconds", 0)) + int(stats.get("break_seconds", 0)) > 0
            if has_data and not bool(stats.get("day_closed", False)):
                self._ensure_target_snapshot(day, stats)
                stats["regular_target_at_close"] = self.day_has_regular_target(day)
                stats["day_closed"] = True
                stats["close_choice"] = "Chiusura automatica al riavvio"
                stats["balance_delta_seconds"] = self._daily_balance_delta_now(day)
                changed = True
        if changed:
            self._save_activity_log()

    def day_has_regular_target(self, day: dt.date) -> bool:
        stats = self._history_day_stats(day)
        if stats.get("day_closed") and day < dt.date.today() and "regular_target_at_close" in stats:
            return bool(stats["regular_target_at_close"])
        return day.weekday() in self.settings.active_days and self._base_nonworking_reason(day) is None

    def daily_remaining_seconds(self, day: dt.date) -> int:
        if not self.day_has_regular_target(day):
            return 0
        if self._day_participates_in_balance(day):
            return self.balance_remaining_for_day_seconds(day)
        return max(0, self._daily_target_seconds_for(day) - self.daily_counted_seconds(day))

    @staticmethod
    def _week_start(day: dt.date) -> dt.date:
        return day - dt.timedelta(days=day.weekday())

    def regular_week_counted_seconds(self, day: dt.date, through_day: Optional[dt.date] = None) -> int:
        start = self._week_start(day)
        end = start + dt.timedelta(days=6)
        if through_day is not None:
            end = min(end, through_day)
        total = 0
        cursor = start
        while cursor <= end:
            stats = self._history_day_stats(cursor)
            if not self._is_special_workday(cursor, stats):
                total += max(0, int(stats.get("work_seconds", 0)))
                total += self.credited_break_for_day_seconds(cursor, stats)
            cursor += dt.timedelta(days=1)
        return total

    def weekly_extra_seconds(self, day: dt.date) -> int:
        """Compatibilità: somma degli EXTRA giornalieri maturati nella settimana."""
        start = self._week_start(day)
        return sum(
            self.total_extra_for_day_seconds(start + dt.timedelta(days=offset))
            for offset in range(7)
        )

    def weekly_extra_for_day_seconds(self, day: dt.date) -> int:
        """Compatibilità: l'EXTRA non nasce più dal superamento settimanale."""
        return self.regular_day_extra_seconds(day)

    def regular_day_extra_seconds(self, day: dt.date) -> int:
        """Lavoro effettivo oltre l'obiettivo della singola giornata ordinaria."""
        stats = self._history_day_stats(day)
        if self._is_special_workday(day, stats) or not self.day_has_regular_target(day):
            return 0
        work = max(0, int(stats.get("work_seconds", 0)))
        return max(0, work - self._daily_target_seconds_for(day))

    def special_day_extra_seconds(self, day: dt.date) -> int:
        stats = self._history_day_stats(day)
        if not self._is_special_workday(day, stats):
            return 0
        return max(0, int(stats.get("work_seconds", 0)))

    def total_extra_for_day_seconds(self, day: dt.date) -> int:
        return self.special_day_extra_seconds(day) + self.regular_day_extra_seconds(day)

    def month_extra_seconds(self, year: int, month: int) -> int:
        total = 0
        for day_key in self._history_day_keys():
            try:
                day = dt.date.fromisoformat(day_key)
            except Exception:
                continue
            if day.year == year and day.month == month:
                total += self.total_extra_for_day_seconds(day)
        return total

    def month_special_extra_seconds(self, year: int, month: int) -> int:
        total = 0
        for day_key in self._history_day_keys():
            try:
                day = dt.date.fromisoformat(day_key)
            except Exception:
                continue
            if day.year == year and day.month == month:
                total += self.special_day_extra_seconds(day)
        return total

    def month_regular_extra_seconds(self, year: int, month: int) -> int:
        total = 0
        for day_key in self._history_day_keys():
            try:
                day = dt.date.fromisoformat(day_key)
            except Exception:
                continue
            if day.year == year and day.month == month:
                total += self.regular_day_extra_seconds(day)
        return total

    def month_weekly_extra_seconds(self, year: int, month: int) -> int:
        """Compatibilità: totale mensile degli EXTRA oltre obiettivo giornaliero."""
        total = 0
        for day_key in self._history_day_keys():
            try:
                day = dt.date.fromisoformat(day_key)
            except Exception:
                continue
            if day.year == year and day.month == month:
                total += self.regular_day_extra_seconds(day)
        return total

    @staticmethod
    def _activity_display_name(project: str, activity: str) -> str:
        project_name = str(project).strip() or "Senza progetto"
        activity_name = str(activity).strip() or "Tempo non classificato"
        return f"{project_name} - {activity_name}"

    def extra_activity_rows_for_day(self, day: dt.date) -> list[dict]:
        """Elenca i lavori ai quali sono stati attribuiti secondi EXTRA reali."""
        total_extra = self.total_extra_for_day_seconds(day)
        if total_extra <= 0:
            return []
        stats = self._history_day_stats(day)
        self._normalize_extra_allocations_for_day(day, stats)
        rows = self._activity_totals_for(day, include_unclassified=True, stats=stats)
        result = []
        for item in rows:
            attributed = max(0, int(item.get("extra_seconds", 0)))
            if attributed <= 0:
                continue
            result.append({**item, "extra_seconds": attributed})
        result.sort(
            key=lambda item: (
                int(item.get("extra_seconds", 0)),
                str(item.get("last_used", "")),
            ),
            reverse=True,
        )
        return result

    def daily_progress_text(self, day: dt.date) -> str:
        stats = self.activity_log.get("days", {}).get(day.isoformat(), {})
        if self._is_special_workday(day, stats):
            extra = self.special_day_extra_seconds(day)
            return (
                f"Giornata EXTRA ({self._special_workday_label(day, stats)}): "
                f"{self._format_effective_minutes(extra)}"
            )
        if not self.day_has_regular_target(day):
            return ""
        counted = self.daily_counted_seconds(day)
        target = self._daily_target_seconds_for(day)
        remaining = max(0, target - counted)
        balance_before = self.time_balance_before_day_seconds(day)
        balance_after = self.projected_time_balance_for_day_seconds(day)
        balance_remaining = self.balance_remaining_for_day_seconds(day)
        if balance_remaining > 0:
            return (
                f"Obiettivo giornaliero: {self._format_effective_minutes(counted)} di "
                f"{self._format_effective_minutes(target)} — saldo iniziale "
                f"{format_signed_hours_minutes(balance_before)} — mancano "
                f"{format_signed_hours_minutes(balance_remaining)}"
            )
        if balance_after > 0:
            return (
                "Obiettivo giornaliero completato — saldo disponibile "
                f"{format_signed_hours_minutes(balance_after)}"
            )
        return "Obiettivo giornaliero completato"

    @staticmethod
    def _same_activity(item: dict, activity: str, project: str) -> bool:
        return (
            str(item.get("text", "")).strip().casefold() == activity.strip().casefold()
            and str(item.get("project", "")).strip().casefold() == project.strip().casefold()
        )

    def _activity_total_entry(self, stats: dict, activity: str, project: str, create: bool = True) -> Optional[dict]:
        activity = activity.strip()
        project = project.strip()
        totals = stats.setdefault("activity_totals", [])
        for item in totals:
            if isinstance(item, dict) and self._same_activity(item, activity, project):
                item.setdefault("extra_seconds", 0)
                return item
        if not create or not activity:
            return None
        item = {
            "text": activity,
            "project": project,
            "work_seconds": 0,
            "extra_seconds": 0,
            "last_used": dt.datetime.now().isoformat(timespec="seconds"),
        }
        totals.append(item)
        return item

    def _touch_stats(self) -> None:
        self.stats_save_counter += 1
        if self.stats_save_counter >= 30 and not self._activity_save_idle_id:
            # La serializzazione dello storico può diventare costosa dopo mesi
            # di utilizzo. Eseguirla come idle evita che parta nel mezzo di uno
            # scroll, di un clic o della digitazione in una finestra.
            self._activity_save_idle_id = GLib.idle_add(
                self._save_activity_log_idle
            )

    def _save_activity_log_idle(self) -> bool:
        self._activity_save_idle_id = 0
        self._start_activity_log_save_process()
        return False

    def _incremental_extra_seconds(
        self,
        day: dt.date,
        stats: dict,
        before_work: int,
        after_work: int,
    ) -> int:
        if self._is_special_workday(day, stats):
            return max(0, after_work - before_work)
        if not self.day_has_regular_target(day):
            return 0
        target = self._daily_target_seconds_for(day)
        return max(0, after_work - target) - max(0, before_work - target)

    def _normalize_extra_allocations_for_day(self, day: dt.date, stats: Optional[dict] = None) -> None:
        """Mantiene la somma EXTRA dei lavori uguale all'EXTRA reale del giorno.

        I secondi nuovi vengono attribuiti esattamente mentre sono registrati.
        Per lo storico precedente alla patch, o dopo modifiche manuali, l'eventuale
        differenza residua viene ricostruita partendo dai lavori più recenti.
        """
        if stats is None:
            stats = self.activity_log.get("days", {}).get(day.isoformat(), {})
        if not isinstance(stats, dict):
            return
        totals = [item for item in stats.get("activity_totals", []) if isinstance(item, dict)]
        unclassified_work = self.unclassified_time_seconds(day)
        total_extra = self.total_extra_for_day_seconds(day)
        if self._is_special_workday(day, stats):
            for item in totals:
                item["extra_seconds"] = max(0, int(item.get("work_seconds", 0)))
            stats["unclassified_extra_seconds"] = unclassified_work
            return

        for item in totals:
            work = max(0, int(item.get("work_seconds", 0)))
            item["extra_seconds"] = min(
                work,
                max(0, int(item.get("extra_seconds", 0))),
            )
        stats["unclassified_extra_seconds"] = min(
            unclassified_work,
            max(0, int(stats.get("unclassified_extra_seconds", 0))),
        )
        allocated = sum(int(item.get("extra_seconds", 0)) for item in totals)
        allocated += int(stats.get("unclassified_extra_seconds", 0))

        if allocated > total_extra:
            excess = allocated - total_extra
            # Togli prima dalle attività meno recenti, preservando quelle che
            # hanno effettivamente occupato la parte finale della giornata.
            ordered = sorted(totals, key=lambda item: str(item.get("last_used", "")))
            for item in ordered:
                if excess <= 0:
                    break
                current = max(0, int(item.get("extra_seconds", 0)))
                removed = min(current, excess)
                item["extra_seconds"] = current - removed
                excess -= removed
            if excess > 0:
                current = max(0, int(stats.get("unclassified_extra_seconds", 0)))
                removed = min(current, excess)
                stats["unclassified_extra_seconds"] = current - removed
            return

        missing = total_extra - allocated
        if missing <= 0:
            return
        ordered = sorted(
            totals,
            key=lambda item: str(item.get("last_used", "")),
            reverse=True,
        )
        for item in ordered:
            if missing <= 0:
                break
            work = max(0, int(item.get("work_seconds", 0)))
            current = max(0, int(item.get("extra_seconds", 0)))
            added = min(max(0, work - current), missing)
            item["extra_seconds"] = current + added
            missing -= added
        if missing > 0 and unclassified_work > 0:
            current = max(0, int(stats.get("unclassified_extra_seconds", 0)))
            added = min(max(0, unclassified_work - current), missing)
            stats["unclassified_extra_seconds"] = current + added

    def _record_work_second(self, day: dt.date, overtime: bool = False) -> None:
        self._record_work_seconds(day, 1, overtime=overtime)

    def _record_work_seconds(self, day: dt.date, seconds: int, overtime: bool = False) -> None:
        seconds = max(0, int(seconds))
        if seconds <= 0:
            return
        stats = self._stats_for(day)
        self._ensure_target_snapshot(day, stats)
        # La natura EXTRA va fissata prima di calcolare l'incremento, altrimenti
        # il primo secondo di un giorno festivo verrebbe attribuito come ordinario.
        self._sync_special_workday_flag(day, stats, has_work=True)
        before_work = max(0, int(stats.get("work_seconds", 0)))
        after_work = before_work + seconds
        extra_added = self._incremental_extra_seconds(
            day, stats, before_work, after_work
        )
        stats["work_seconds"] = after_work
        if overtime:
            stats["overtime_seconds"] = int(stats.get("overtime_seconds", 0)) + seconds
        # Aumentando il lavoro possono maturare nuovi blocchi di pausa: eventuali
        # secondi regolari già idonei vengono abbuonati retroattivamente fino al
        # nuovo tetto giornaliero.
        stats["credited_break_seconds"] = self.credited_break_for_day_seconds(day, stats)
        stats["summary_shown"] = False
        record_activity, record_project = self._recording_activity()
        if record_activity:
            item = self._activity_total_entry(
                stats, record_activity, record_project
            )
            if item is not None:
                item["work_seconds"] = int(item.get("work_seconds", 0)) + seconds
                item["extra_seconds"] = max(
                    0, int(item.get("extra_seconds", 0))
                ) + extra_added
                item["last_used"] = dt.datetime.now().isoformat(timespec="seconds")
            if (
                self.slack_call_tracking_active
                and record_activity == self.slack_call_temp_activity
                and record_project == self.slack_call_project
            ):
                day_key = day.isoformat()
                self.slack_call_allocations[day_key] = (
                    max(
                        0,
                        int(self.slack_call_allocations.get(day_key, 0)),
                    )
                    + seconds
                )
        elif extra_added > 0:
            stats["unclassified_extra_seconds"] = max(
                0, int(stats.get("unclassified_extra_seconds", 0))
            ) + extra_added
        self._refresh_closed_balance_delta(day)
        if seconds == 1:
            self._touch_stats()
        else:
            self._save_activity_log()

    def _record_break_second(self, day: dt.date, credited: bool = False) -> int:
        return self._record_break_seconds(day, 1, credited=credited)

    def _record_break_seconds(
        self, day: dt.date, seconds: int, credited: bool = False
    ) -> int:
        """Registra la pausa e restituisce quanti secondi sono diventati utili all'obiettivo.

        ``credited`` indica che i secondi appartengono a una pausa ciclica ancora
        entro il tetto della singola pausa. Vengono conservati come idonei anche
        se il tetto giornaliero è momentaneamente esaurito: lavorando ancora, la
        quota ordinaria può maturare e accreditarli successivamente.
        """
        seconds = max(0, int(seconds))
        if seconds <= 0:
            return 0
        stats = self._stats_for(day)
        self._ensure_target_snapshot(day, stats)
        before_credit = self.credited_break_for_day_seconds(day, stats)
        stats["break_seconds"] = int(stats.get("break_seconds", 0)) + seconds
        if credited:
            stats["regular_break_eligible_seconds"] = max(
                0, int(stats.get("regular_break_eligible_seconds", 0))
            ) + seconds
        after_credit = self.credited_break_for_day_seconds(day, stats)
        stats["credited_break_seconds"] = after_credit
        stats["summary_shown"] = False
        self._refresh_closed_balance_delta(day)
        if seconds == 1:
            self._touch_stats()
        else:
            self._save_activity_log()
        return max(0, after_credit - before_credit)

    def _remember_project(self, project: str) -> None:
        project = project.strip()
        if not project:
            return
        projects = self.activity_log.setdefault("projects", {})
        projects[project.casefold()] = {
            "name": project,
            "last_used": dt.datetime.now().isoformat(timespec="seconds"),
        }

    def _record_activity(self, activity: str, project: str = "") -> None:
        activity = activity.strip()
        project = project.strip()
        if not activity:
            return
        self.current_activity = activity
        self.current_project = project
        self._remember_project(project)
        stats = self._stats_for(dt.date.today())
        activities = stats.setdefault("activities", [])
        stats["summary_shown"] = False
        now_text = dt.datetime.now().isoformat(timespec="seconds")
        entry = {"time": now_text, "text": activity, "project": project}
        if (
            not activities
            or str(activities[-1].get("text", "")).strip().casefold() != activity.casefold()
            or str(activities[-1].get("project", "")).strip().casefold() != project.casefold()
        ):
            activities.append(entry)
        total = self._activity_total_entry(stats, activity, project)
        if total is not None:
            total["last_used"] = now_text
        self._save_activity_log()
        self._save_runtime_state(force=True)
        if self.summary_window and self.summary_window.get_visible():
            self.summary_window.refresh()

    @staticmethod
    def _manual_event_time(day: dt.date) -> str:
        now = dt.datetime.now()
        if day == now.date():
            return now.isoformat(timespec="seconds")
        return dt.datetime.combine(day, dt.time(12, 0)).isoformat(timespec="seconds")

    def add_manual_activity(self, day: dt.date, activity: str, project: str, seconds: int) -> None:
        activity = activity.strip()
        project = project.strip()
        seconds = max(0, int(seconds))
        if not activity:
            return
        stats = self._stats_for(day)
        self._ensure_target_snapshot(day, stats)
        item = self._activity_total_entry(stats, activity, project)
        if item is None:
            return
        before_work = max(0, int(stats.get("work_seconds", 0)))
        after_work = before_work + seconds
        extra_added = self._incremental_extra_seconds(
            day, stats, before_work, after_work
        )
        item["work_seconds"] = max(0, int(item.get("work_seconds", 0))) + seconds
        item["extra_seconds"] = max(
            0, int(item.get("extra_seconds", 0))
        ) + extra_added
        event_time = self._manual_event_time(day)
        item["last_used"] = event_time
        stats["work_seconds"] = after_work
        stats["summary_shown"] = False
        self._refresh_closed_balance_delta(day)
        stats.setdefault("activities", []).append(
            {
                "time": event_time,
                "text": activity,
                "project": project,
                "manual": True,
            }
        )
        self._remember_project(project)
        self._save_activity_log()

    @staticmethod
    def _allocated_activity_seconds(stats: dict) -> int:
        total = 0
        for item in stats.get("activity_totals", []):
            if isinstance(item, dict):
                total += max(0, int(item.get("work_seconds", 0)))
        return total

    def unclassified_time_seconds(self, day: dt.date) -> int:
        stats = self._history_day_stats(day)
        if not isinstance(stats, dict):
            return 0
        total_work = max(0, int(stats.get("work_seconds", 0)))
        return max(0, total_work - self._allocated_activity_seconds(stats))

    def update_unclassified_time(
        self,
        day: dt.date,
        activity: str,
        project: str,
        seconds: int,
    ) -> bool:
        activity = activity.strip()
        project = project.strip()
        seconds = max(0, int(seconds))
        stats = self._stats_for(day)
        self._ensure_target_snapshot(day, stats)
        old_unclassified = self.unclassified_time_seconds(day)
        if old_unclassified <= 0:
            return False

        allocated_before = self._allocated_activity_seconds(stats)
        event_time = self._manual_event_time(day)
        if activity and seconds > 0:
            item = self._activity_total_entry(stats, activity, project)
            if item is None:
                return False
            item["work_seconds"] = max(0, int(item.get("work_seconds", 0))) + seconds
            item["last_used"] = event_time
            stats.setdefault("activities", []).append(
                {
                    "time": event_time,
                    "text": activity,
                    "project": project,
                    "manual": True,
                    "classified_from_previous": True,
                }
            )
            self._remember_project(project)
            stats["work_seconds"] = allocated_before + seconds
        else:
            # Attività vuota: modifica soltanto la quantità ancora non classificata.
            stats["work_seconds"] = allocated_before + seconds

        stats["overtime_seconds"] = min(
            max(0, int(stats.get("overtime_seconds", 0))),
            max(0, int(stats.get("work_seconds", 0))),
        )
        stats["summary_shown"] = False
        self._refresh_closed_balance_delta(day)
        self._normalize_extra_allocations_for_day(day)
        self._save_activity_log()
        return True

    def delete_unclassified_time(self, day: dt.date) -> bool:
        stats = self._stats_for(day)
        self._ensure_target_snapshot(day, stats)
        unclassified = self.unclassified_time_seconds(day)
        if unclassified <= 0:
            return False
        stats["work_seconds"] = self._allocated_activity_seconds(stats)
        stats["overtime_seconds"] = min(
            max(0, int(stats.get("overtime_seconds", 0))),
            max(0, int(stats.get("work_seconds", 0))),
        )
        stats["summary_shown"] = False
        self._refresh_closed_balance_delta(day)
        self._normalize_extra_allocations_for_day(day)
        self._save_activity_log()
        return True

    def edit_manual_activity(
        self,
        day: dt.date,
        old_activity: str,
        old_project: str,
        new_activity: str,
        new_project: str,
        new_seconds: int,
    ) -> bool:
        old_activity = old_activity.strip()
        old_project = old_project.strip()
        new_activity = new_activity.strip()
        new_project = new_project.strip()
        new_seconds = max(0, int(new_seconds))
        if not new_activity:
            return False
        stats = self._stats_for(day)
        self._ensure_target_snapshot(day, stats)
        totals = stats.setdefault("activity_totals", [])
        source_index = next(
            (
                index
                for index, item in enumerate(totals)
                if isinstance(item, dict) and self._same_activity(item, old_activity, old_project)
            ),
            None,
        )
        if source_index is None:
            return False

        source = totals[source_index]
        old_seconds = max(0, int(source.get("work_seconds", 0)))
        event_time = self._manual_event_time(day)
        same_key = (
            old_activity.casefold() == new_activity.casefold()
            and old_project.casefold() == new_project.casefold()
        )

        if same_key:
            source["text"] = new_activity
            source["project"] = new_project
            source["work_seconds"] = new_seconds
            source["last_used"] = event_time
        else:
            target = next(
                (
                    item
                    for index, item in enumerate(totals)
                    if index != source_index
                    and isinstance(item, dict)
                    and self._same_activity(item, new_activity, new_project)
                ),
                None,
            )
            if target is not None:
                target["work_seconds"] = max(0, int(target.get("work_seconds", 0))) + new_seconds
                target["last_used"] = event_time
                totals.pop(source_index)
            else:
                source["text"] = new_activity
                source["project"] = new_project
                source["work_seconds"] = new_seconds
                source["last_used"] = event_time

        for event in stats.get("activities", []):
            if isinstance(event, dict) and self._same_activity(event, old_activity, old_project):
                event["text"] = new_activity
                event["project"] = new_project

        stats["work_seconds"] = max(
            0,
            int(stats.get("work_seconds", 0)) + new_seconds - old_seconds,
        )
        stats["summary_shown"] = False
        self._refresh_closed_balance_delta(day)
        self._normalize_extra_allocations_for_day(day)
        self._remember_project(new_project)
        self._save_activity_log()
        if day == dt.date.today() and self._same_activity(
            {"text": self.current_activity, "project": self.current_project},
            old_activity,
            old_project,
        ):
            self.current_activity = new_activity
            self.current_project = new_project
            self._save_runtime_state(force=True)
        return True

    def transfer_activity_time(
        self,
        day: dt.date,
        source_activity: str,
        source_project: str,
        target_activity: str,
        target_project: str,
        seconds: int,
    ) -> bool:
        source_activity = source_activity.strip()
        source_project = source_project.strip()
        target_activity = target_activity.strip()
        target_project = target_project.strip()
        seconds = max(0, int(seconds))
        if (
            not source_activity
            or not target_activity
            or seconds <= 0
            or (
                source_activity.casefold() == target_activity.casefold()
                and source_project.casefold() == target_project.casefold()
            )
        ):
            return False

        stats = self._stats_for(day)
        totals = stats.setdefault("activity_totals", [])
        source_index = next(
            (
                index
                for index, item in enumerate(totals)
                if isinstance(item, dict)
                and self._same_activity(item, source_activity, source_project)
            ),
            None,
        )
        target = next(
            (
                item
                for item in totals
                if isinstance(item, dict)
                and self._same_activity(item, target_activity, target_project)
            ),
            None,
        )
        if source_index is None or target is None:
            return False

        source = totals[source_index]
        available = max(0, int(source.get("work_seconds", 0)))
        if seconds > available:
            return False

        event_time = self._manual_event_time(day)
        source["work_seconds"] = available - seconds
        target["work_seconds"] = max(0, int(target.get("work_seconds", 0))) + seconds
        target["last_used"] = event_time
        if int(source.get("work_seconds", 0)) <= 0:
            totals.pop(source_index)

        stats.setdefault("time_transfers", []).append(
            {
                "time": event_time,
                "seconds": seconds,
                "source": {
                    "text": source_activity,
                    "project": source_project,
                },
                "target": {
                    "text": target_activity,
                    "project": target_project,
                },
            }
        )
        stats["time_transfers"] = stats["time_transfers"][-500:]
        stats["summary_shown"] = False
        self._normalize_extra_allocations_for_day(day)
        self._remember_project(target_project)
        self._save_activity_log()
        return True

    def delete_manual_activity(self, day: dt.date, activity: str, project: str) -> bool:
        activity = activity.strip()
        project = project.strip()
        stats = self._stats_for(day)
        self._ensure_target_snapshot(day, stats)
        totals = stats.setdefault("activity_totals", [])
        source_index = next(
            (
                index
                for index, item in enumerate(totals)
                if isinstance(item, dict) and self._same_activity(item, activity, project)
            ),
            None,
        )
        if source_index is None:
            return False
        removed = totals.pop(source_index)
        removed_seconds = max(0, int(removed.get("work_seconds", 0)))
        stats["work_seconds"] = max(0, int(stats.get("work_seconds", 0)) - removed_seconds)
        stats["activities"] = [
            event
            for event in stats.get("activities", [])
            if not (isinstance(event, dict) and self._same_activity(event, activity, project))
        ]
        stats["summary_shown"] = False
        self._refresh_closed_balance_delta(day)
        self._normalize_extra_allocations_for_day(day)
        self._save_activity_log()
        if day == dt.date.today() and self._same_activity(
            {"text": self.current_activity, "project": self.current_project},
            activity,
            project,
        ):
            self.current_activity = ""
            self.current_project = ""
            self._save_runtime_state(force=True)
        return True

    @staticmethod
    def previous_month(year: int, month: int) -> tuple[int, int]:
        if month <= 1:
            return year - 1, 12
        return year, month - 1

    def month_overtime_seconds(self, year: int, month: int) -> int:
        total = 0
        for day_key in self._history_day_keys():
            try:
                day = dt.date.fromisoformat(day_key)
            except ValueError:
                continue
            if day.year == year and day.month == month:
                total += max(0, int(self._history_day_stats(day).get("overtime_seconds", 0)))
        return total

    @staticmethod
    def _markdown_escape(value: str) -> str:
        escaped = str(value).replace("\\", "\\\\")
        for char in ("*", "_", "[", "]", "`"):
            escaped = escaped.replace(char, f"\\{char}")
        return escaped

    def build_day_task_list(self, day: dt.date) -> str:
        """Restituisce soltanto i lavori del giorno, uno per riga e senza formattazione."""
        stats = self._history_day_stats(day)
        rows = self._activity_totals_for(day, include_unclassified=False)
        names: list[str] = []
        seen: set[tuple[str, str]] = set()

        def add(project: object, activity: object) -> None:
            project_name = str(project or "").strip()
            activity_name = str(activity or "").strip()
            if not activity_name:
                return
            key = (project_name.casefold(), activity_name.casefold())
            if key in seen:
                return
            seen.add(key)
            names.append(self._activity_display_name(project_name, activity_name))

        if isinstance(stats, dict):
            for event in stats.get("activities", []):
                if isinstance(event, dict):
                    add(event.get("project", ""), event.get("text", ""))

        # Completa la lista con eventuali attività aggregate non più presenti
        # nella cronologia, mantenendo il testo finale privo di orari e simboli.
        for item in rows:
            add(item.get("project", ""), item.get("text", ""))

        return "\n".join(names)

    def build_day_plain_text(self, day: dt.date) -> str:
        """Genera un riepilogo testuale con le stesse regole del Markdown."""
        stats = self._history_day_stats(day)
        rows = self._activity_totals_for(day, include_unclassified=True)
        extra_rows = self.extra_activity_rows_for_day(day)
        lines = [
            "RIEPILOGO GIORNALIERO",
            format_italian_markdown_date(day),
            "",
            "LAVORI",
        ]

        if rows:
            names = [
                self._activity_display_name(item.get("project", ""), item.get("text", ""))
                for item in rows
            ]
            if self.settings.markdown_include_task_times:
                width = max(len("Lavoro"), min(72, max(len(name) for name in names)))
                lines.append(f"{'Lavoro':<{width}} | Orari")
                lines.append(f"{'-' * width}-+----------------")
                for item, name in zip(rows, names):
                    duration = self._format_effective_minutes(
                        int(item.get("work_seconds", 0))
                    )
                    lines.append(f"{name:<{width}} | {duration}")
            else:
                lines.extend(names)
        else:
            lines.append("Nessuna attività registrata.")

        work_seconds = max(0, int(stats.get("work_seconds", 0)))
        break_seconds = max(0, int(stats.get("break_seconds", 0)))
        credited_break_seconds = max(
            0, int(self.credited_break_for_day_seconds(day, stats))
        )
        recoverable_break_seconds = max(0, break_seconds - credited_break_seconds)
        counted_seconds = max(0, int(self.daily_counted_seconds(day)))
        target_seconds = max(0, int(self._daily_target_seconds_for(day)))
        remaining_seconds = max(0, int(self.daily_remaining_seconds(day)))
        balance_before_seconds = int(self.time_balance_before_day_seconds(day))
        if bool(stats.get("day_closed", False)):
            balance_after_seconds = int(self.active_time_balance_seconds(day))
        else:
            balance_after_seconds = int(self.projected_time_balance_for_day_seconds(day))

        lines.extend(
            [
                "",
                "TEMPI DELLA GIORNATA",
                f"Lavoro effettivo: {self._format_effective_minutes(work_seconds)}",
                f"Pause totali: {self._format_effective_minutes(break_seconds)}",
                (
                    "Pausa conteggiata nell’obiettivo: "
                    f"{self._format_effective_minutes(credited_break_seconds)}"
                ),
                (
                    "Pausa da recuperare: "
                    f"{self._format_effective_minutes(recoverable_break_seconds)}"
                ),
            ]
        )

        if self._is_special_workday(day, stats):
            lines.extend(
                [
                    "",
                    "OBIETTIVO E SALDO",
                    f"Giornata EXTRA: {self._special_workday_label(day, stats)}",
                    "Tutto il lavoro effettivo della giornata viene conteggiato come EXTRA.",
                ]
            )
        elif self.day_has_regular_target(day):
            lines.extend(
                [
                    "",
                    "OBIETTIVO E SALDO",
                    (
                        "Avanzamento: "
                        f"{self._format_effective_minutes(counted_seconds)} su "
                        f"{self._format_effective_minutes(target_seconds)}"
                    ),
                    (
                        "Tempo ancora da fare: "
                        f"{self._format_effective_minutes(remaining_seconds)}"
                    ),
                    f"Saldo iniziale: {format_signed_hours_minutes(balance_before_seconds)}",
                    f"Saldo dopo la giornata: {format_signed_hours_minutes(balance_after_seconds)}",
                    (
                        "Scelta di chiusura: "
                        f"{str(stats.get('close_choice', '')).strip() or 'non ancora effettuata'}"
                    ),
                ]
            )
        else:
            lines.extend(["", "OBIETTIVO E SALDO", "Obiettivo giornaliero: non previsto"])

        current_month_label = f"{ITALIAN_MONTH_NAMES[day.month - 1]} {day.year}"
        previous_year, previous_month = self.previous_month(day.year, day.month)
        previous_month_label = f"{ITALIAN_MONTH_NAMES[previous_month - 1]} {previous_year}"
        day_overtime = max(0, int(stats.get("overtime_seconds", 0)))
        regular_extra = self.regular_day_extra_seconds(day)
        special_extra = self.special_day_extra_seconds(day)
        total_extra = self.total_extra_for_day_seconds(day)
        month_regular_extra = self.month_regular_extra_seconds(day.year, day.month)
        month_special_extra = self.month_special_extra_seconds(day.year, day.month)
        lines.extend(
            [
                "",
                "STRAORDINARI ED EXTRA",
                (
                    "Regola EXTRA: nei giorni ordinari conta soltanto il lavoro effettivo "
                    f"oltre {self._format_effective_minutes(target_seconds)}; nei giorni festivi, "
                    "di ferie o non lavorativi conta tutto il lavoro svolto."
                ),
                (
                    "Lavoro oltre fascia oraria: "
                    f"{self._format_effective_minutes(day_overtime)} "
                    "(dato informativo, non viene sommato separatamente agli EXTRA)"
                ),
                (
                    "EXTRA oltre obiettivo giornaliero: "
                    f"{self._format_effective_minutes(regular_extra)}"
                ),
                (
                    "EXTRA per giornata festiva/non lavorativa: "
                    f"{self._format_effective_minutes(special_extra)}"
                ),
                f"EXTRA totale del giorno: {self._format_effective_minutes(total_extra)}",
                f"EXTRA {current_month_label}: {self._format_effective_minutes(self.month_extra_seconds(day.year, day.month))}",
                f"Di cui oltre obiettivo giornaliero: {self._format_effective_minutes(month_regular_extra)}",
                f"Di cui festivi/ferie/non lavorativi: {self._format_effective_minutes(month_special_extra)}",
                (
                    f"EXTRA {previous_month_label} (solo confronto): "
                    f"{self._format_effective_minutes(self.month_extra_seconds(previous_year, previous_month))}"
                ),
                f"Saldo ore attivo: {format_signed_hours_minutes(self.active_time_balance_seconds())}",
                (
                    "Credito del saldo ore chiuso nel mese: "
                    f"{self._format_effective_minutes(self.closed_balance_extra_seconds(day.year, day.month))} "
                    "(non sommato agli EXTRA giornalieri)"
                ),
            ]
        )

        lines.extend(["", "LAVORI CHE HANNO MATURATO EXTRA (ATTRIBUZIONE PER ATTIVITÀ)"])
        if extra_rows:
            extra_names = [
                self._activity_display_name(item.get("project", ""), item.get("text", ""))
                for item in extra_rows
            ]
            if self.settings.markdown_include_task_times:
                width = max(len("Lavoro"), min(72, max(len(name) for name in extra_names)))
                lines.append(f"{'Lavoro':<{width}} | Orari EXTRA")
                lines.append(f"{'-' * width}-+----------------")
                for item, name in zip(extra_rows, extra_names):
                    lines.append(
                        f"{name:<{width}} | "
                        f"{self._format_effective_minutes(int(item.get('extra_seconds', 0)))}"
                    )
            else:
                lines.extend(extra_names)
        else:
            lines.append("Nessun lavoro ha maturato ore EXTRA in questa giornata.")
        return "\n".join(lines)

    def build_day_markdown(self, day: dt.date) -> str:
        stats = self._history_day_stats(day)
        rows = self._activity_totals_for(day, include_unclassified=True)
        extra_rows = self.extra_activity_rows_for_day(day)
        lines = [f"# {format_italian_markdown_date(day)}", "", "## Lavori", ""]
        if rows:
            if self.settings.markdown_include_task_times:
                lines.extend(["| Lavoro | Orari |", "|---|---:|"])
                for item in rows:
                    name = self._activity_display_name(
                        item.get("project", ""), item.get("text", "")
                    )
                    duration = self._format_effective_minutes(
                        int(item.get("work_seconds", 0))
                    )
                    lines.append(
                        f"| {self._markdown_escape(name)} | {self._markdown_escape(duration)} |"
                    )
            else:
                for item in rows:
                    name = self._activity_display_name(
                        item.get("project", ""), item.get("text", "")
                    )
                    lines.append(f"- {self._markdown_escape(name)}")
        else:
            lines.append("Nessuna attività registrata.")

        work_seconds = max(0, int(stats.get("work_seconds", 0)))
        break_seconds = max(0, int(stats.get("break_seconds", 0)))
        credited_break_seconds = max(
            0, int(self.credited_break_for_day_seconds(day, stats))
        )
        recoverable_break_seconds = max(0, break_seconds - credited_break_seconds)
        counted_seconds = max(0, int(self.daily_counted_seconds(day)))
        target_seconds = max(0, int(self._daily_target_seconds_for(day)))
        remaining_seconds = max(0, int(self.daily_remaining_seconds(day)))
        balance_before_seconds = int(self.time_balance_before_day_seconds(day))
        if bool(stats.get("day_closed", False)):
            balance_after_seconds = int(self.active_time_balance_seconds(day))
        else:
            balance_after_seconds = int(self.projected_time_balance_for_day_seconds(day))

        lines.extend(
            [
                "",
                "## Tempi della giornata",
                "",
                f"- **Lavoro effettivo:** {self._markdown_escape(self._format_effective_minutes(work_seconds))}",
                f"- **Pause totali:** {self._markdown_escape(self._format_effective_minutes(break_seconds))}",
                f"- **Pausa conteggiata nell’obiettivo:** {self._markdown_escape(self._format_effective_minutes(credited_break_seconds))}",
                f"- **Pausa da recuperare:** {self._markdown_escape(self._format_effective_minutes(recoverable_break_seconds))}",
                "",
                "## Obiettivo e saldo",
                "",
            ]
        )
        if self._is_special_workday(day, stats):
            lines.extend(
                [
                    f"- **Giornata EXTRA:** {self._markdown_escape(self._special_workday_label(day, stats))}",
                    "- Tutto il lavoro effettivo della giornata viene conteggiato come EXTRA.",
                ]
            )
        elif self.day_has_regular_target(day):
            lines.extend(
                [
                    f"- **Avanzamento:** {self._markdown_escape(self._format_effective_minutes(counted_seconds))} / {self._markdown_escape(self._format_effective_minutes(target_seconds))}",
                    f"- **Tempo ancora da fare:** {self._markdown_escape(self._format_effective_minutes(remaining_seconds))}",
                    f"- **Saldo iniziale:** {self._markdown_escape(format_signed_hours_minutes(balance_before_seconds))}",
                    f"- **Saldo dopo la giornata:** {self._markdown_escape(format_signed_hours_minutes(balance_after_seconds))}",
                    f"- **Scelta di chiusura:** {self._markdown_escape(str(stats.get('close_choice', '')).strip() or 'non ancora effettuata')}",
                ]
            )
        else:
            lines.append("- **Obiettivo giornaliero:** non previsto")

        current_month_label = f"{ITALIAN_MONTH_NAMES[day.month - 1]} {day.year}"
        previous_year, previous_month = self.previous_month(day.year, day.month)
        previous_month_label = f"{ITALIAN_MONTH_NAMES[previous_month - 1]} {previous_year}"
        day_overtime = max(0, int(stats.get("overtime_seconds", 0)))
        regular_extra = self.regular_day_extra_seconds(day)
        special_extra = self.special_day_extra_seconds(day)
        total_extra = self.total_extra_for_day_seconds(day)
        lines.extend(
            [
                "",
                "## Straordinari ed EXTRA",
                "",
                (
                    "La regola EXTRA considera, nei giorni ordinari, soltanto il lavoro "
                    f"effettivo oltre {self._markdown_escape(self._format_effective_minutes(target_seconds))}; "
                    "nei giorni festivi, di ferie o non lavorativi considera tutto il lavoro svolto."
                ),
                "",
                f"- **Lavoro oltre fascia oraria:** {self._markdown_escape(self._format_effective_minutes(day_overtime))} _(dato informativo, non sommato separatamente agli EXTRA)_",
                f"- **EXTRA oltre obiettivo giornaliero:** {self._markdown_escape(self._format_effective_minutes(regular_extra))}",
                f"- **EXTRA per giornata festiva/non lavorativa:** {self._markdown_escape(self._format_effective_minutes(special_extra))}",
                f"- **EXTRA totale del giorno:** {self._markdown_escape(self._format_effective_minutes(total_extra))}",
                f"- **EXTRA {self._markdown_escape(current_month_label)}:** {self._markdown_escape(self._format_effective_minutes(self.month_extra_seconds(day.year, day.month)))}",
                f"- **Di cui oltre obiettivo giornaliero:** {self._markdown_escape(self._format_effective_minutes(self.month_regular_extra_seconds(day.year, day.month)))}",
                f"- **Di cui festivi/ferie/non lavorativi:** {self._markdown_escape(self._format_effective_minutes(self.month_special_extra_seconds(day.year, day.month)))}",
                f"- **EXTRA {self._markdown_escape(previous_month_label)} (solo confronto):** {self._markdown_escape(self._format_effective_minutes(self.month_extra_seconds(previous_year, previous_month)))}",
                f"- **Saldo ore attivo:** {self._markdown_escape(format_signed_hours_minutes(self.active_time_balance_seconds()))}",
                f"- **Credito del saldo ore chiuso nel mese:** {self._markdown_escape(self._format_effective_minutes(self.closed_balance_extra_seconds(day.year, day.month)))} _(non sommato agli EXTRA giornalieri)_",
                "",
                "### Lavori che hanno maturato EXTRA (attribuzione per attività)",
                "",
            ]
        )
        if extra_rows:
            if self.settings.markdown_include_task_times:
                lines.extend(["| Lavoro | Orari EXTRA |", "|---|---:|"])
                for item in extra_rows:
                    name = self._activity_display_name(
                        item.get("project", ""), item.get("text", "")
                    )
                    duration = self._format_effective_minutes(
                        int(item.get("extra_seconds", 0))
                    )
                    lines.append(
                        f"| {self._markdown_escape(name)} | {self._markdown_escape(duration)} |"
                    )
            else:
                for item in extra_rows:
                    name = self._activity_display_name(
                        item.get("project", ""), item.get("text", "")
                    )
                    lines.append(f"- {self._markdown_escape(name)}")
        else:
            lines.append("Nessun lavoro ha maturato ore EXTRA in questa giornata.")
        return "\n".join(lines)

    def build_month_overtime_markdown(self, year: int, month: int) -> str:
        month_label = f"{ITALIAN_MONTH_NAMES[month - 1]} {year}"
        lines = [
            f"# Straordinari ed EXTRA {month_label}",
            "",
            (
                "Gli EXTRA sono calcolati giornata per giornata: nei giorni ordinari "
                "conta il lavoro effettivo oltre l’obiettivo giornaliero; nei giorni "
                "festivi, di ferie o non lavorativi conta tutto il lavoro svolto."
            ),
            "",
        ]
        overtime_total = 0
        extra_total = 0
        special_total = 0
        regular_total = 0
        rows: list[tuple[dt.date, int, int, int]] = []
        for day_key in self._history_day_keys():
            try:
                day = dt.date.fromisoformat(day_key)
            except ValueError:
                continue
            if day.year != year or day.month != month:
                continue
            stats = self._history_day_stats(day)
            if not isinstance(stats, dict):
                continue
            overtime = max(0, int(stats.get("overtime_seconds", 0)))
            regular_extra = self.regular_day_extra_seconds(day)
            special_extra = self.special_day_extra_seconds(day)
            total_extra = regular_extra + special_extra
            if overtime <= 0 and total_extra <= 0:
                continue
            rows.append((day, overtime, regular_extra, special_extra))
            overtime_total += overtime
            regular_total += regular_extra
            special_total += special_extra
            extra_total += total_extra

        rows.sort(key=lambda item: item[0])
        if rows:
            for day, overtime, regular_extra, special_extra in rows:
                lines.extend([f"## {format_italian_markdown_date(day)}", ""])
                lines.append(
                    f"- **Lavoro oltre fascia oraria:** {self._markdown_escape(self._format_effective_minutes(overtime))} _(dato informativo)_"
                )
                lines.append(
                    f"- **EXTRA oltre obiettivo giornaliero:** {self._markdown_escape(self._format_effective_minutes(regular_extra))}"
                )
                if special_extra:
                    lines.append(
                        f"- **EXTRA giornata festiva/non lavorativa:** {self._markdown_escape(self._format_effective_minutes(special_extra))} ({self._markdown_escape(self._special_workday_label(day))})"
                    )
                extra_rows = self.extra_activity_rows_for_day(day)
                if extra_rows:
                    lines.append("")
                    if self.settings.markdown_include_task_times:
                        lines.extend(["| Lavoro | Orari EXTRA |", "|---|---:|"])
                        for item in extra_rows:
                            name = self._activity_display_name(
                                item.get("project", ""), item.get("text", "")
                            )
                            duration = self._format_effective_minutes(
                                int(item.get("extra_seconds", 0))
                            )
                            lines.append(
                                f"| {self._markdown_escape(name)} | {self._markdown_escape(duration)} |"
                            )
                    else:
                        for item in extra_rows:
                            name = self._activity_display_name(
                                item.get("project", ""), item.get("text", "")
                            )
                            lines.append(f"- {self._markdown_escape(name)}")
                lines.append("")
        else:
            lines.append("Nessuno straordinario o EXTRA registrato nel mese.")
            lines.append("")

        previous_year, previous_month = self.previous_month(year, month)
        previous_label = f"{ITALIAN_MONTH_NAMES[previous_month - 1]} {previous_year}"
        lines.extend(
            [
                "## Totali",
                "",
                f"- **Totale lavoro oltre fascia {self._markdown_escape(month_label)}:** {self._markdown_escape(self._format_effective_minutes(overtime_total))} _(dato informativo, non sommato separatamente agli EXTRA)_",
                f"- **Totale EXTRA {self._markdown_escape(month_label)}:** {self._markdown_escape(self._format_effective_minutes(extra_total))}",
                f"- **Di cui oltre obiettivo giornaliero:** {self._markdown_escape(self._format_effective_minutes(regular_total))}",
                f"- **Di cui festivi/ferie/non lavorativi:** {self._markdown_escape(self._format_effective_minutes(special_total))}",
                f"- **EXTRA {self._markdown_escape(previous_label)} (solo confronto):** {self._markdown_escape(self._format_effective_minutes(self.month_extra_seconds(previous_year, previous_month)))}",
                f"- **Credito del saldo ore chiuso nel mese:** {self._markdown_escape(self._format_effective_minutes(self.closed_balance_extra_seconds(year, month)))} _(non sommato agli EXTRA giornalieri)_",
                f"- **Saldo ore attivo attuale:** {self._markdown_escape(format_signed_hours_minutes(self.active_time_balance_seconds()))}",
            ]
        )
        return "\n".join(lines)

    def _restore_latest_activity(self) -> None:
        days = self.activity_log.get("days", {})
        today = dt.date.today()
        # Per riprendere rapidamente vengono proposte soltanto oggi e ieri.
        for day in (today, today - dt.timedelta(days=1)):
            activities = days.get(day.isoformat(), {}).get("activities", [])
            if activities:
                latest = activities[-1]
                text = str(latest.get("text", "")).strip()
                if text:
                    self.current_activity = text
                    self.current_project = str(latest.get("project", "")).strip()
                    return

    def _project_suggestions(self) -> list[str]:
        projects = self.activity_log.setdefault("projects", {})
        values = []
        for data in projects.values():
            if not isinstance(data, dict):
                continue
            name = str(data.get("name", "")).strip()
            if name:
                values.append((str(data.get("last_used", "")), name))
        values.sort(key=lambda item: (item[0], item[1].casefold()), reverse=True)
        return [name for _last_used, name in values]

    def _activity_totals_for(self, day: dt.date, include_unclassified: bool = False,
                             stats: Optional[dict] = None) -> list[dict]:
        if stats is None:
            stats = self._history_day_stats(day)
        if not isinstance(stats, dict):
            return []
        rows = []
        allocated = 0
        for item in stats.get("activity_totals", []):
            if not isinstance(item, dict):
                continue
            seconds = max(0, int(item.get("work_seconds", 0)))
            allocated += seconds
            rows.append(
                {
                    "text": str(item.get("text", "")).strip(),
                    "project": str(item.get("project", "")).strip(),
                    "work_seconds": seconds,
                    "extra_seconds": min(
                        seconds, max(0, int(item.get("extra_seconds", 0)))
                    ),
                    "last_used": str(item.get("last_used", "")),
                }
            )
        total_work = max(0, int(stats.get("work_seconds", 0)))
        if include_unclassified and total_work > allocated:
            rows.append(
                {
                    "text": "Tempo precedente non classificato",
                    "project": "",
                    "work_seconds": total_work - allocated,
                    "extra_seconds": min(
                        total_work - allocated,
                        max(0, int(stats.get("unclassified_extra_seconds", 0))),
                    ),
                    "last_used": "",
                    "unclassified": True,
                }
            )
        rows.sort(key=lambda item: (int(item.get("work_seconds", 0)), str(item.get("last_used", ""))), reverse=True)
        return rows

    def _recent_activity_options(self) -> list[dict]:
        today = dt.date.today()
        seen: set[tuple[str, str]] = set()
        options: list[dict] = []
        for day, day_name in ((today, "oggi"), (today - dt.timedelta(days=1), "ieri")):
            stats = self.activity_log.get("days", {}).get(day.isoformat(), {})
            totals = self._activity_totals_for(day)
            totals_by_key = {
                (str(item.get("project", "")).casefold(), str(item.get("text", "")).casefold()): item
                for item in totals
            }
            activities = stats.get("activities", []) if isinstance(stats, dict) else []
            ordered: list[dict] = []
            for event in reversed(activities):
                if not isinstance(event, dict):
                    continue
                text = str(event.get("text", "")).strip()
                project = str(event.get("project", "")).strip()
                if not text:
                    continue
                total = totals_by_key.get((project.casefold(), text.casefold()), {})
                ordered.append(
                    {
                        "text": text,
                        "project": project,
                        "work_seconds": int(total.get("work_seconds", 0)),
                        "last_used": str(event.get("time", "")),
                    }
                )
            ordered.extend(totals)
            for item in ordered:
                text = str(item.get("text", "")).strip()
                project = str(item.get("project", "")).strip()
                key = (project.casefold(), text.casefold())
                if not text or key in seen:
                    continue
                seen.add(key)
                display = self._activity_display_name(project, text)
                duration = self._format_effective_minutes(int(item.get("work_seconds", 0)))
                options.append(
                    {
                        "text": text,
                        "project": project,
                        "label": f"{display} · {duration} · {day_name}",
                        "last_used": str(item.get("last_used", "")),
                    }
                )
        return options

    @staticmethod
    def _format_effective_minutes(seconds: int) -> str:
        seconds = max(0, int(seconds))
        hours, remainder = divmod(seconds, 3600)
        minutes, secs = divmod(remainder, 60)
        if hours:
            return f"{hours} h {minutes:02d} min" if secs == 0 else f"{hours} h {minutes:02d} min {secs:02d} sec"
        if secs == 0:
            return f"{minutes} min"
        return f"{minutes} min {secs:02d} sec"

    def show_daily_summary(self, day: Optional[dt.date] = None, mark_shown: bool = False) -> None:
        self.show_activity_summary(day, mark_shown)

    def _show_pending_summary_if_needed(self) -> bool:
        now = dt.datetime.now()
        afternoon_end = parse_hhmm(self.settings.afternoon_end)
        for day_key in sorted(self.activity_log.get("days", {}), reverse=True):
            try:
                day = dt.date.fromisoformat(day_key)
            except Exception:
                continue
            if day > now.date():
                continue
            stats = self.activity_log.get("days", {}).get(day_key, {})
            if stats.get("summary_shown"):
                continue
            has_time = int(stats.get("work_seconds", 0)) + int(stats.get("break_seconds", 0)) > 0
            if day == now.date() and self.current_session is not None and not self.day_suspended:
                continue
            day_is_finished = day < now.date() or now.time() >= afternoon_end
            if has_time and day_is_finished:
                self.show_daily_summary(day, mark_shown=True)
                break
        return False

    def compact_indicator_label(self) -> str:
        # Il tempo resta sempre accanto all'icona quando il pannello lo supporta.
        if self.slack_call_tracking_active:
            elapsed = sum(
                max(0, int(value))
                for value in self.slack_call_allocations.values()
            )
            if self.required_pause_after_call:
                pause_state = (
                    f"pausa +{format_compact_time(self._call_pause_overdue_seconds())}"
                )
            elif self.in_break:
                pause_state = f"pausa sospesa {format_compact_time(self.break_remaining)}"
            elif self.in_grace:
                pause_state = f"pausa tra {format_compact_time(self.grace_remaining)}"
            else:
                pause_state = f"pausa tra {format_compact_time(self.work_remaining)}"
            return f"☎ {format_compact_time(elapsed)} · {pause_state}"
        if self.call_cycle_hold_active:
            if self.required_pause_after_call:
                return (
                    "☎ chiusura · pausa +"
                    f"{format_compact_time(self._call_pause_overdue_seconds())}"
                )
            return "☎ chiusura Call"
        if not self.settings.enabled:
            return "OFF"
        elif self.day_suspended:
            base = "FINE"
        elif self.current_session is None:
            base = "Zz"
        elif self.compensating_daily_balance:
            base = f"↥ {format_mmss(self.compensation_remaining)}"
        elif self.waiting_daily_close_choice:
            base = "Saldo?"
        elif self.in_midday_recovery:
            recovery_time = (
                format_negative_countdown(self.midday_recovery_overrun_seconds)
                if self.midday_recovery_overrun_seconds > 0
                else format_mmss(self.midday_recovery_remaining)
            )
            base = f"↻ {recovery_time}"
        elif self.waiting_session_end:
            base = "Fine?"
        elif self.in_overtime:
            base = f"+ {format_mmss(self.overtime_seconds)}"
        elif self.waiting_session_start:
            base = "START"
        elif self.waiting_grace_choice:
            base = "Scegli"
        elif self.waiting_break_start:
            base = "STOP"
        elif self.waiting_return:
            base = f"Rientro {format_negative_countdown(self.return_overrun_seconds)}"
        elif self.in_break and self.manual_break_indefinite:
            base = "☕ ∞"
        elif self.in_break:
            base = f"☕ {format_mmss(self.break_remaining)}"
        elif self.in_grace:
            base = f"! {format_mmss(self.grace_remaining)}"
        else:
            base = format_compact_time(self.work_remaining)

        today = dt.date.today()
        now_mono = time.monotonic()
        if (
            self._cached_indicator_suffix_day != today
            or now_mono >= self._next_indicator_suffix_refresh_monotonic
        ):
            suffix = ""
            stats = self.activity_log.get("days", {}).get(today.isoformat(), {})
            if self._is_special_workday(today, stats):
                special = self.special_day_extra_seconds(today)
                if special > 0:
                    suffix = f" · EXTRA {format_compact_time(special)}"
            elif self.day_has_regular_target(today):
                remaining = self.daily_remaining_seconds(today)
                if remaining > 0:
                    suffix = f" · {format_compact_time(remaining)} da fare"
                else:
                    balance = self.projected_time_balance_for_day_seconds(today)
                    if balance > 0:
                        suffix = f" · saldo {format_signed_hours_minutes(balance)}"
                    else:
                        suffix = " · giornata ✓"
            self._cached_indicator_suffix_day = today
            self._cached_indicator_suffix = suffix
            self._next_indicator_suffix_refresh_monotonic = now_mono + 5.0
        return base + self._cached_indicator_suffix

    def _update_indicator_label(self) -> None:
        if self.indicator is None:
            return
        label = self.compact_indicator_label()
        if getattr(self, "_last_indicator_label", None) == (self.indicator, label):
            return
        try:
            if hasattr(self.indicator, "set_label"):
                self.indicator.set_label(label, "88m88 · 88h88 da fare")
                self._last_indicator_label = (self.indicator, label)
        except Exception:
            pass

    def status_text(self) -> str:
        if self.slack_call_tracking_active:
            elapsed = sum(
                max(0, int(value))
                for value in self.slack_call_allocations.values()
            )
            project = (
                self.slack_call_project
                or self.settings.slack_call_default_project
            )
            call_title = (
                "Modalità Call"
                if self.slack_call_manual_mode
                else "Call Slack"
            )
            caller = (
                f" con {self.slack_call_caller_name}"
                if self.slack_call_caller_name
                else ""
            )
            retention = ""
            if (
                not self.slack_call_manual_mode
                and self.slack_call_end_missing_since is not None
            ):
                configured = max(
                    0,
                    int(self.settings.slack_call_end_retention_seconds),
                )
                passed = max(
                    0,
                    int(
                        time.monotonic()
                        - self.slack_call_end_missing_since
                    ),
                )
                retention = (
                    f" — chiusura tra {max(0, configured - passed)} s"
                )
            previous = ""
            if self.current_activity:
                previous_name = (
                    self._activity_display_name(self.current_project, self.current_activity)
                )
                previous = f" — poi riprende: {previous_name}"
            if self.required_pause_after_call:
                pause_state = (
                    " — pausa scaduta da "
                    f"{format_hhmmss(self._call_pause_overdue_seconds())}"
                )
            elif self.in_break:
                pause_state = (
                    " — pausa sospesa, residuo "
                    f"{format_hhmmss(self.break_remaining)}"
                )
            elif self.in_grace:
                pause_state = (
                    " — pausa tra "
                    f"{format_hhmmss(self.grace_remaining)}"
                )
            else:
                pause_state = (
                    " — pausa tra "
                    f"{format_hhmmss(self.work_remaining)}"
                )
            return (
                f"{call_title}{caller} · {project} · {format_hhmmss(elapsed)}"
                f"{retention}{pause_state}{previous}"
            )
        if self.call_cycle_hold_active:
            if self.required_pause_after_call:
                return (
                    "Call conclusa: attendo la descrizione o il ritardo di 30 secondi. "
                    "La pausa è scaduta da "
                    f"{format_hhmmss(self._call_pause_overdue_seconds())}."
                )
            return (
                "Call conclusa: attendo la descrizione prima di riprendere il timer."
            )
        if not self.settings.enabled:
            return "Promemoria disattivato — timer congelato"
        if self.day_suspended:
            remaining = self.balance_remaining_for_day_seconds(
                self.current_session_date or dt.date.today()
            )
            if remaining > 0:
                return (
                    "Giornata terminata anticipatamente — deficit corrente "
                    f"{format_signed_hours_minutes(remaining)}. Puoi riprenderla più tardi."
                )
            return "Giornata terminata anticipatamente — puoi riprenderla più tardi"
        if self.current_session is None:
            reason = self.day_off_reason(dt.date.today())
            if reason:
                return f"Giornata esclusa: {reason}"
            return "Fuori fascia: timer fermo — puoi iniziare manualmente"
        if self.compensating_daily_balance:
            return (
                "Compensazione post chiusura: mancano "
                f"{format_signed_hours_minutes(self.compensation_remaining)}"
            )
        if self.waiting_daily_close_choice:
            return (
                "Fine giornata: scegli se compensare o posticipare "
                f"{format_signed_hours_minutes(self.compensation_remaining)}"
            )
        if self.in_midday_recovery:
            if self.midday_recovery_overrun_seconds > 0:
                return (
                    "Pausa mattutina oltre il rientro da "
                    f"{format_mmss(self.midday_recovery_overrun_seconds)}: conferma il rientro"
                )
            if self.midday_recovery_remaining <= 0:
                return "Pausa mattutina terminata: il prossimo secondo sarà conteggiato in negativo"
            return f"Recupero pausa mattutina: {format_mmss(self.midday_recovery_remaining)}"
        if self.waiting_session_end:
            remaining = max(0, SESSION_END_INACTIVITY_SECONDS - self.end_prompt_wait_seconds)
            return f"Fine {self._session_name()}: attendendo conferma ({format_mmss(remaining)})"
        if self.in_overtime:
            return (
                f"Lavoro oltre orario: +{format_mmss(self.overtime_seconds)} — "
                f"prossimo promemoria tra {format_mmss(self.overtime_reminder_remaining)}"
            )
        if self.waiting_session_start:
            return f"In attesa di iniziare il {self._session_name()}"
        if self.waiting_grace_choice:
            return "Scegli quanto tempo usare per concludere: il lavoro continua a essere conteggiato"
        if self.waiting_break_start:
            return "In attesa della pausa: il lavoro continua a essere conteggiato"
        if self.waiting_return:
            non_credited = max(
                0,
                int(self.break_elapsed) - int(self.break_credited_seconds),
            )
            if self.manual_break:
                return (
                    "Pausa manuale conclusa da "
                    f"{format_negative_countdown(self.return_overrun_seconds)} — "
                    "tempo non abbuonato "
                    f"{format_negative_countdown(non_credited)}. Conferma quando riprendi il lavoro."
                )
            return (
                "Pausa terminata da "
                f"{format_negative_countdown(self.return_overrun_seconds)} — "
                f"oltre i {format_mmss(self.break_credited_seconds)} abbuonati: "
                f"{format_negative_countdown(non_credited)}. "
                "Il ritardo non viene conteggiato come lavoro."
            )
        if self.in_break and self.manual_break_indefinite:
            return "Pausa manuale senza scadenza: riprendi quando vuoi"
        if self.in_break and self.manual_break:
            return f"Pausa manuale: {format_mmss(self.break_remaining)}"
        if self.in_break:
            return f"Pausa: {format_mmss(self.break_remaining)}"
        if self.in_grace:
            return f"Fermati tra: {format_mmss(self.grace_remaining)}"
        activity = ""
        if self.current_activity:
            current = self._activity_display_name(self.current_project, self.current_activity)
            activity = f" — {current}"
        return f"Prossima pausa: {format_mmss(self.work_remaining)}{activity}"

    def _update_ui(self) -> None:
        text = self.status_text()
        today = dt.date.today()
        now_mono = time.monotonic()
        if (
            self._cached_daily_progress_day != today
            or now_mono >= self._next_daily_progress_refresh_monotonic
        ):
            self._cached_daily_progress_day = today
            self._cached_daily_progress_text = self.daily_progress_text(today)
            self._next_daily_progress_refresh_monotonic = now_mono + 5.0
        progress = self._cached_daily_progress_text
        if progress:
            text = f"{text}\n{progress}"
        self._update_indicator_label()
        if self.indicator_status_item and self.indicator_status_item.get_label() != text:
            self.indicator_status_item.set_label(text)
        if self.indicator_toggle_item:
            toggle = "Disattiva Promemoria" if self.settings.enabled else "Riattiva promemoria"
            if self.indicator_toggle_item.get_label() != toggle:
                self.indicator_toggle_item.set_label(toggle)
        if self.control_window:
            self.control_window.update(text, self.settings.enabled)
        if self.settings_window and self.settings_window.get_visible():
            try:
                if self.settings_window.enabled.get_active() != self.settings.enabled:
                    self.settings_window.enabled.set_active(self.settings.enabled)
            except Exception:
                pass

    def quit(self) -> None:
        if getattr(self, "_quitting", False):
            return
        self._quitting = True
        self._ui_watchdog_stop.set()
        if self._sleep_bus is not None and self._sleep_subscription:
            self._sleep_bus.signal_unsubscribe(self._sleep_subscription)
            self._sleep_subscription = 0
        if self._restored_data_pending_restart:
            self._stop_slack_notification_monitor()
            self._release_sleep_inhibitor()
            self._remove_pid_file()
            Gtk.main_quit()
            return
        with self._activity_save_lock:
            self._activity_save_generation += 1
            self._activity_save_pending_payload = None
        self._write_activity_generation(self._activity_save_generation)
        self._stop_slack_notification_monitor()
        for dialog in list(self._message_dialogs):
            try:
                dialog.destroy()
            except Exception:
                pass
        self._message_dialogs.clear()
        if self.slack_call_tracking_active:
            # In chiusura non lasciare attività temporanee: consolida la chiamata
            # con il nome generico, perché la finestra descrizione non potrebbe
            # essere completata dopo l'uscita dal ciclo GTK.
            self._finish_slack_call_tracking(ask_description=False)
        self._save_activity_log_sync_for_exit()
        self._save_runtime_state_sync_for_exit()
        self._clean_shutdown = True
        self._release_sleep_inhibitor()
        self._remove_pid_file()
        Gtk.main_quit()

    def run(self) -> None:
        Gtk.main()

def acquire_instance_lock() -> Optional[int]:
    """Hold one advisory lock per configuration directory for the process lifetime."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    inherited = os.environ.pop("WBG_RESTART_LOCK_FD", "")
    if inherited:
        try:
            fd = int(inherited)
            descriptor = os.fstat(fd)
            target = INSTANCE_LOCK_FILE.stat()
            if (descriptor.st_dev, descriptor.st_ino) == (target.st_dev, target.st_ino):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                os.set_inheritable(fd, False)
                return fd
        except (ValueError, OSError):
            pass
    fd = os.open(INSTANCE_LOCK_FILE, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    except BaseException:
        os.close(fd)
        raise
    return fd


def request_change_activity_from_running_instance() -> bool:
    if not hasattr(signal, "SIGUSR1"):
        return False
    try:
        pid = int(PID_FILE.read_text(encoding="utf-8").strip())
        if pid <= 1 or pid == os.getpid():
            return False
        os.kill(pid, 0)
        proc_cmdline = Path(f"/proc/{pid}/cmdline")
        if proc_cmdline.exists():
            command = proc_cmdline.read_bytes().replace(b"\x00", b" ").decode("utf-8", errors="ignore")
            if APP_ID not in command and "workbreak_guard.py" not in command:
                raise ProcessLookupError(f"Il PID {pid} non appartiene a {APP_ID}")
        os.kill(pid, signal.SIGUSR1)
        return True
    except (FileNotFoundError, ValueError, ProcessLookupError, PermissionError, OSError):
        # Only the owning process removes its PID file; a startup may be concurrent.
        return False


def main() -> int:
    if "--enable-autostart" in sys.argv:
        set_autostart_enabled(True)
        print(f"Autostart abilitato: {AUTOSTART_FILE}")
        return 0
    if "--disable-autostart" in sys.argv:
        set_autostart_enabled(False)
        print("Autostart disabilitato")
        return 0
    if "--status-autostart" in sys.argv:
        print("enabled" if is_autostart_enabled() else "disabled")
        return 0
    if "--archive-status" in sys.argv or "--archive-cleanup" in sys.argv:
        fd = None
        try:
            fd = acquire_instance_lock()
            if fd is None:
                raise RuntimeError("Chiudi WorkBreak Guard prima della manutenzione")
            cleanup = "--archive-cleanup" in sys.argv and "--apply" in sys.argv
            print(json.dumps(archive_space_status(cleanup=cleanup), indent=2))
            return 0
        except (OSError, ValueError, RuntimeError, TypeError) as exc:
            print(f"Manutenzione archivio non riuscita: {exc}", file=sys.stderr)
            return 1
        finally:
            if fd is not None:
                os.close(fd)
    if "--export-archived-day" in sys.argv:
        try:
            key = sys.argv[sys.argv.index("--export-archived-day") + 1]
            dt.date.fromisoformat(key)
            log = json.loads(ACTIVITY_LOG_FILE.read_text(encoding="utf-8"))
            stats = log.get("days", {}).get(key)
            if stats is None:
                stats = load_archived_day(log.get("archived_day_index", {})[key])
            print(json.dumps(stats, ensure_ascii=False, indent=2))
            return 0
        except (IndexError, KeyError, OSError, ValueError) as exc:
            print(f"Giornata non disponibile: {exc}", file=sys.stderr)
            return 1
    change_activity_requested = "--change-activity" in sys.argv
    if change_activity_requested and request_change_activity_from_running_instance():
        return 0
    # Acquire before loading or replaying any persistent state.
    try:
        lock_fd = acquire_instance_lock()
    except OSError as exc:
        print(f"Impossibile acquisire il lock: {exc}", file=sys.stderr)
        return 1
    if lock_fd is None:
        print("WorkBreak Guard è già in esecuzione.", file=sys.stderr)
        return 0
    try:
        try:
            recover_pending_restore()
        except Exception as exc:
            print(f"Ripristino interrotto: {exc}. Journal conservato.", file=sys.stderr)
            return 1
        app = WorkBreakApp()
        if change_activity_requested:
            GLib.idle_add(app.request_activity_prompt)
        app.run()
        if (not getattr(app, "_restored_data_pending_restart", False)
                and not getattr(app, "_clean_shutdown", False)):
            app._save_activity_log_sync_for_exit()
            app._save_runtime_state_sync_for_exit()
        # A restore restart is executed only after the old GTK loop stops.
        if getattr(app, "_restart_requested", False):
            app._release_sleep_inhibitor()
            app._stop_slack_notification_monitor()
            app._remove_pid_file()
            os.set_inheritable(lock_fd, True)
            env = dict(app._clean_subprocess_env(), WBG_RESTART_LOCK_FD=str(lock_fd))
            try:
                os.execve(sys.executable, [sys.executable, "-I", str(Path(__file__).resolve()), "--autostart"], env)
            except OSError as exc:
                os.set_inheritable(lock_fd, False)
                print(f"Riavvio non riuscito: {exc}. Ripristino conservato.", file=sys.stderr)
                return 1
        return 0
    finally:
        # Unregister callbacks that could otherwise write after lock release.
        if "app" in locals():
            atexit.unregister(app._save_runtime_state_sync_for_exit)
            atexit.unregister(app._remove_pid_file)
            app._remove_pid_file()
        os.close(lock_fd)


if __name__ == "__main__":
    raise SystemExit(main())
