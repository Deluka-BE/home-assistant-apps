"""Offline-only Takeout reader and local analysis. This module has no API dependency."""
import hashlib
import io
import os
import re
import secrets
import sqlite3
import stat
import subprocess
import sys
import zipfile
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, urlsplit

from .core import Problem, canonical, decode, identifier, text
from .store import private_directory

MAX_UPLOAD = 8 * 1024 * 1024
MAX_EXPANDED = 24 * 1024 * 1024
MAX_EVENTS = 30000
from .profile_worker import DISCLOSURE
HISTORY = {
    "watch-history": "watch", "kijkgeschiedenis": "watch", "historique-des-videos-regardees": "watch",
    "wiedergabeverlauf": "watch", "search-history": "search", "zoekgeschiedenis": "search",
    "historique-des-recherches": "search", "suchverlauf": "search",
}
TITLE = {
    "watch": ("watched ", "bekeken ", "vous avez regardé ", "angesehen: ", "wiedergabe von: "),
    "search": ("searched for ", "gezocht naar ", "vous avez recherché ", "gesucht nach: "),
}
TIME_ZONES = {"UTC": "+00:00", "GMT": "+00:00", "CET": "+01:00", "CEST": "+02:00",
              "PST": "-08:00", "PDT": "-07:00"}


def youtube_url(value):
    if not isinstance(value, str) or len(value) > 2048:
        return None, None
    try:
        url = urlsplit(value)
        if url.scheme != "https" or url.netloc not in {"www.youtube.com", "youtube.com", "m.youtube.com"}:
            return None, None
        if url.path == "/watch":
            values = parse_qs(url.query, max_num_fields=16).get("v", [])
            return ("video", identifier(values[0])) if len(values) == 1 else (None, None)
        if url.path.startswith("/channel/"):
            return "channel", identifier(url.path.removeprefix("/channel/"))
        if url.path.startswith("/shorts/"):
            return "video", identifier(url.path.removeprefix("/shorts/"))
    except (ValueError, Problem):
        pass
    return None, None


MONTHS = (
    "jan januari january janv januar",
    "feb februari february févr februar",
    "mar mrt maart march märz mars",
    "apr april avr",
    "may mei mai",
    "jun juni june juin",
    "jul juli july juil",
    "aug augustus august août",
    "sep sept september septembre",
    "oct okt october oktober octobre",
    "nov november novembre",
    "dec december déc dez décembre dezember",
)
MONTH_NUMBERS = {alias: idx for idx, aliases in enumerate(MONTHS, 1) for alias in aliases.split()}
MONTH_WORD = r"[^\W\d_]+"
HOUR_MIN_SEC = r"(?P<hour>\d{1,2}):(?P<minute>\d{2}):(?P<second>\d{2})"
MONTH_FIRST = re.compile(rf"(?P<month>{MONTH_WORD})\.? (?P<day>\d{{1,2}}), (?P<year>\d{{4}}), {HOUR_MIN_SEC} (?P<ampm>AM|PM)", re.I)
DAY_FIRST = re.compile(rf"(?P<day>\d{{1,2}})\.? (?P<month>{MONTH_WORD})\.? (?P<year>\d{{4}}),? {HOUR_MIN_SEC}")
OFFSET = re.compile(r"(?:[+-]\d{2}:?\d{2}|Z)$")


def timestamp_fields(value):
    if not isinstance(value, str) or not value.strip():
        return None, None, "missing_timestamp"
    value = value.strip()
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo:
            zone = OFFSET.search(value)
            return parsed.astimezone(timezone.utc).isoformat(), zone[0] if zone else parsed.tzname(), "parsed"
        return None, None, "unknown_timezone"
    except (ValueError, OverflowError):
        pass
    body, _, original_zone = value.rpartition(" ")
    offset = TIME_ZONES.get(original_zone.upper())
    if not offset and OFFSET.fullmatch(original_zone):
        offset = original_zone
    if not offset:
        if ":" in value and any(char.isdigit() for char in value):
            return None, None, "unknown_timezone"
        return None, None, "unsupported_timestamp"
    body = " ".join(body.replace(" à ", ", ").replace(" um ", ", ").split())
    match = DAY_FIRST.fullmatch(body) or MONTH_FIRST.fullmatch(body)
    if not match or (month := MONTH_NUMBERS.get(match["month"].casefold())) is None:
        return None, original_zone, "unsupported_timestamp"
    hour = int(match["hour"])
    ampm = match.groupdict().get("ampm")
    if ampm:
        if not 1 <= hour <= 12:
            return None, original_zone, "unsupported_timestamp"
        hour = hour % 12 + (12 if ampm.upper() == "PM" else 0)
    try:
        stamp = f'{int(match["year"]):04d}-{month:02d}-{int(match["day"]):02d}T{hour:02d}:{match["minute"]}:{match["second"]}{offset}'
        return datetime.fromisoformat(stamp).astimezone(timezone.utc).isoformat(), original_zone, "parsed"
    except (ValueError, OverflowError):
        return None, original_zone, "unsupported_timestamp"


def parse_time(value):
    return timestamp_fields(value)[0]


def event(kind, title, url, timestamp, channel=None, channel_url=None):
    if not isinstance(title, str) or not title.strip():
        return None
    title = title.strip()
    for prefix in TITLE[kind]:
        if title.casefold().startswith(prefix):
            title = title[len(prefix):]
            break
    resource, ref = youtube_url(url)
    channel_resource, channel_id = youtube_url(channel_url)
    instant, zone, status = timestamp_fields(timestamp)
    return {"kind": kind, "title": title[:500], "time": instant, "source_timezone": zone, "timestamp_status": status,
            "video_id": ref if resource == "video" else None,
            "channel_id": channel_id if channel_resource == "channel" else None,
            "channel": channel.strip()[:200] if isinstance(channel, str) else None}


class ActivityHTML(HTMLParser):
    def __init__(self, kind):
        super().__init__(convert_charrefs=True)
        self.kind = kind
        self.depth = 0
        self.block_depth = None
        self.links = []
        self.line = []
        self.lines = []
        self.href = None
        self.anchor = []
        self.ignored = None
        self.events = []

    def handle_decl(self, decl):
        if decl.strip().lower() != "doctype html":
            raise Problem("unsafe_html")

    def unknown_decl(self, data):
        raise Problem("unsafe_html")

    def handle_pi(self, data):
        raise Problem("unsafe_html")

    def handle_starttag(self, tag, attrs):
        if self.ignored is not None:
            return
        if tag in {"script", "style", "iframe", "object", "svg", "template"}:
            self.ignored = tag
            return
        attrs = dict(attrs)
        if tag == "div":
            self.depth += 1
            if self.depth > 128:
                raise Problem("unsafe_html")
            if self.block_depth is None and "content-cell" in (attrs.get("class") or "").split():
                self.block_depth = self.depth
        if self.block_depth is not None and tag == "a":
            self.href = attrs.get("href") or ""
            self.anchor = []
        if tag == "br" and self.block_depth is not None:
            self.lines.append("".join(self.line).strip())
            self.line = []

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag != "br":
            self.handle_endtag(tag)

    def handle_data(self, data):
        if self.ignored is None and self.block_depth is not None:
            self.line.append(data)
            if self.href is not None:
                self.anchor.append(data)

    def handle_endtag(self, tag):
        if self.ignored is not None:
            if tag == self.ignored:
                self.ignored = None
            return
        if tag == "a" and self.href is not None:
            self.links.append(("".join(self.anchor), self.href))
            self.href = None
        if tag != "div":
            return
        if self.block_depth == self.depth:
            lines = [*self.lines, "".join(self.line).strip()]
            valid = next((line for line in lines if parse_time(line)), None)
            candidate_date = valid or next((line for line in lines if re.search(r"\b\d{1,2}:\d{2}:\d{2}\b", line)), None)
            activity = next((line for line in lines if any(line.casefold().startswith(p) for p in TITLE[self.kind])), None)
            title, url = self.links[0] if self.links else (activity, None)
            channel, channel_url = next(((name, link) for name, link in self.links if youtube_url(link)[0] == "channel"),
                                        (None, None))
            if title and (activity or candidate_date):
                row = event(self.kind, title, url, candidate_date, channel, channel_url)
                if row:
                    self.events.append(row)
                    if len(self.events) > MAX_EVENTS:
                        raise Problem("takeout_event_limit")
            self.links, self.lines, self.line = [], [], []
            self.href = self.block_depth = None
        self.depth = max(0, self.depth-1)


def parse_document(data, kind, ext):
    try:
        if ext == ".html":
            parser = ActivityHTML(kind)
            parser.feed(data.decode("utf-8-sig"))
            parser.close()
            return parser.events
        raw = decode(data.decode("utf-8-sig"))
        if not isinstance(raw, list) or len(raw) > MAX_EVENTS:
            raise Problem("invalid_takeout_json")
        rows = []
        for record in raw:
            if not isinstance(record, dict):
                raise Problem("invalid_takeout_json")
            subtitles = record.get("subtitles", record.get("ondertitels", record.get("sousTitres", [])))
            subtitle = subtitles[0] if isinstance(subtitles, list) and subtitles and isinstance(subtitles[0], dict) else {}
            row = event(kind, record.get("title", record.get("titel", record.get("titre"))),
                        record.get("titleUrl", record.get("titelUrl", record.get("urlTitre"))),
                        record.get("time", record.get("tijd", record.get("heure"))),
                        subtitle.get("name", subtitle.get("naam", subtitle.get("nom"))), subtitle.get("url"))
            if row:
                rows.append(row)
        return rows
    except (ValueError, RecursionError):
        raise Problem("invalid_takeout_document") from None


def parse_upload(data, kind=None):
    if not data or len(data) > MAX_UPLOAD:
        raise Problem("takeout_size")
    if kind not in {None, "watch", "search"}:
        raise Problem("invalid_takeout_kind")
    if not data.startswith(b"PK"):
        if not kind:
            raise Problem("takeout_kind_required")
        ext = ".html" if data.decode("utf-8", errors="ignore").lstrip("\ufeff \n\t\r").startswith("<") else ".json"
        rows = parse_document(data, kind, ext)
    else:
        rows = []
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                files = archive.infolist()
                if len(files) > 256 or sum(info.file_size for info in files) > MAX_EXPANDED:
                    raise Problem("unsafe_archive")
                paths = set()
                for info in files:
                    name = info.orig_filename
                    path = PurePosixPath(name)
                    if (path.is_absolute() or "\\" in name or "\x00" in name or ":" in name or ".." in path.parts
                        or str(path) in paths or (info.flag_bits & 1)
                        or stat.S_IFMT(info.external_attr >> 16) not in {0, stat.S_IFREG, stat.S_IFDIR}
                        or info.file_size > MAX_UPLOAD
                        or info.file_size > max(1, info.compress_size) * 100
                        or path.suffix.casefold() in {".zip", ".gz", ".tar", ".bz2", ".7z", ".rar", ".xz"}):
                        raise Problem("unsafe_archive")
                    paths.add(str(path))
                    if info.is_dir():
                        continue
                    ext = path.suffix.casefold()
                    with archive.open(info) as member:
                        header = member.read(8)
                        if header.startswith((b"PK\x03\x04", b"PK\x05\x06", b"\x1f\x8b", b"7z\xbc\xaf\x27\x1c", b"Rar!")):
                            raise Problem("unsafe_archive")
                        mode = HISTORY.get(path.stem.casefold())
                        if mode and ext in {".json", ".html"}:
                            body = header + member.read(MAX_UPLOAD + 1 - len(header))
                            if len(body) != info.file_size:
                                raise Problem("unsafe_archive")
                            rows.extend(parse_document(body, mode, ext))
                            if len(rows) > MAX_EVENTS:
                                raise Problem("takeout_event_limit")
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError):
            raise Problem("unsafe_archive") from None
    if not rows:
        raise Problem("data_required")
    return rows


class Takeout:
    def __init__(self, path, *, now):
        self.path = private_directory(Path(path)) / "takeout.sqlite3"
        self.now = now
        with self.db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS owners(id TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS takeout_raw(id TEXT PRIMARY KEY, account TEXT, sha TEXT, count INTEGER, warnings TEXT);
            CREATE TABLE IF NOT EXISTS staged(id TEXT, data TEXT);
            CREATE TABLE IF NOT EXISTS takeout_events(account TEXT, hash TEXT, data TEXT, PRIMARY KEY(account,hash));
            CREATE TABLE IF NOT EXISTS local_profiles(account TEXT PRIMARY KEY, preferences TEXT);
            """)
        self.path.chmod(0o600)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE")
            with db:
                yield db
        finally:
            db.close()

    def new_profile(self):
        uid = secrets.token_hex(16)
        with self.db() as db:
            if db.execute("SELECT COUNT(*) FROM owners").fetchone()[0] >= 32:
                raise Problem("profile_limit")
            db.execute("INSERT INTO owners VALUES(?)", (uid,))
        return {"profile_id": uid}

    def owners(self):
        with self.db() as db:
            return [row[0] for row in db.execute("SELECT id FROM owners ORDER BY id")]

    def stage(self, account, data, kind=None):
        rows = parse_upload(data, kind)
        uid = secrets.token_hex(16)
        warnings = dict(Counter(row["timestamp_status"] for row in rows if row["timestamp_status"] != "parsed"))
        with self.db() as db:
            if db.execute("SELECT COUNT(*) FROM takeout_raw WHERE account=?", (account,)).fetchone()[0] >= 12:
                raise Problem("takeout_import_limit")
            db.execute("INSERT OR IGNORE INTO owners VALUES(?)", (account,))
            db.execute("INSERT INTO takeout_raw VALUES(?,?,?,?,?)",
                       (uid, account, hashlib.sha256(data).hexdigest(), len(rows), canonical(warnings)))
            db.executemany("INSERT INTO staged VALUES(?,?)", ((uid,canonical(row)) for row in rows))
        return {"import_id": uid, "event_count": len(rows), "timestamp_warnings": warnings, "provenance": "takeout"}

    def process(self, uid, *, apply=False):
        identifier(uid)
        with self.db() as db:
            meta = db.execute("SELECT account,count,warnings FROM takeout_raw WHERE id=?", (uid,)).fetchone()
            if not meta:
                raise Problem("data_required")
            if apply:
                rows = db.execute("SELECT data FROM staged WHERE id=?", (uid,)).fetchall()
                db.executemany("INSERT OR IGNORE INTO takeout_events VALUES(?,?,?)",
                               ((meta[0], hashlib.sha256(doc.encode()).hexdigest(),doc) for (doc,) in rows))
                if db.execute("SELECT COUNT(*) FROM takeout_events WHERE account=?", (meta[0],)).fetchone()[0] > MAX_EVENTS:
                    raise Problem("takeout_event_limit")
                db.execute("DELETE FROM staged WHERE id=?", (uid,))
        return {"import_id": uid, "event_count": meta[1], "timestamp_warnings": decode(meta[2]),
                "status": "imported" if apply else "valid",
                "provenance": "takeout"}

    def preferences(self, account, terms):
        if not isinstance(terms, list) or len(terms) > 20:
            raise Problem("invalid_preferences")
        terms = list(dict.fromkeys(text(term, 80) for term in terms))
        with self.db() as db:
            db.execute("INSERT OR IGNORE INTO owners VALUES(?)", (account,))
            db.execute("INSERT OR REPLACE INTO local_profiles VALUES(?,?)", (account,canonical(terms)))
        return {"preferences": terms, "provenance": "user_preferences"}

    def forget(self, account):
        with self.db() as db:
            db.execute("DELETE FROM staged WHERE id IN (SELECT id FROM takeout_raw WHERE account=?)", (account,))
            db.execute("DELETE FROM takeout_raw WHERE account=?", (account,))
            db.execute("DELETE FROM takeout_events WHERE account=?", (account,))
            db.execute("DELETE FROM local_profiles WHERE account=?", (account,))
            db.execute("DELETE FROM owners WHERE id=?", (account,))

    def profile(self, account, *, days=None, kind=None):
        with self.db() as db:
            events = [decode(data) for (data,) in db.execute("SELECT data FROM takeout_events WHERE account=?", (account,))]
            preference = db.execute("SELECT preferences FROM local_profiles WHERE account=?", (account,)).fetchone()
        if not events:
            raise Problem("data_required")
        if kind is not None and not any(row["kind"] == kind for row in events):
            raise Problem("data_required")
        data = {"events": events, "preferences": decode(preference[0]) if preference else [],
                "now": self.now(), "days": days, "kind": kind}
        # In HAOS, /data and provider modules are root-only. The worker receives only
        # normalized Takeout rows and explicit preferences through a private pipe.
        privileges = {"user": 65534, "group": 65534, "extra_groups": ()} if os.geteuid() == 0 else {}
        try:
            completed = subprocess.run([sys.executable, "-I", "-S", str(Path(__file__).with_name("profile_worker.py"))],
                                       input=canonical(data).encode(), stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, timeout=12, check=True,
                                       env={}, cwd="/tmp", **privileges)
            return decode(completed.stdout)
        except (OSError, ValueError, subprocess.SubprocessError):
            raise Problem("local_analysis_unavailable") from None
