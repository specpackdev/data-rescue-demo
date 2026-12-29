#!/usr/bin/env python3
"""Enquiries dedupe + approval-binding proof (Python standard library only).

Why this exists: the "incoming business enquiries" build posted in
community.n8n.io topic 342484 depends on two guarantees that are easy to state
and easy to get wrong:

  1. two submissions in the same second must not create two leads;
  2. an approval must be bound to the exact text it approves, and a timeout
     must mean "no send"; a retry must not double-send.

Two keys, deliberately:

  leads.contact_key  = normalised phone (E.164-ish) or lowercased/trimmed email
  events UNIQUE(contact_key, source, external_id)

One lead per person; one event per submission. A retry of the same submission
is blocked by the event key; a second channel for the same person adds an event
to the same lead instead of creating a new one. That is the correction to the
one-line key in the forum post: the lead is one per contact, and the insert
guard is per (contact, source, external_id).

Run: python3 enquiries_proof.py     (exit 0 = all scenarios pass)
"""

import hashlib
import os
import re
import sqlite3
import tempfile
import threading
from datetime import datetime, timedelta, timezone

SCHEMA = """
CREATE TABLE leads (
    id           INTEGER PRIMARY KEY,
    contact_key  TEXT NOT NULL UNIQUE,
    first_seen   TEXT NOT NULL,
    sources      TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE events (
    id           INTEGER PRIMARY KEY,
    contact_key  TEXT NOT NULL,
    source       TEXT NOT NULL,
    external_id  TEXT NOT NULL,
    received_at  TEXT NOT NULL,
    payload      TEXT NOT NULL,
    UNIQUE (contact_key, source, external_id)
);

CREATE TABLE approvals (
    id          INTEGER PRIMARY KEY,
    event_id    INTEGER NOT NULL,
    text_hash   TEXT NOT NULL,
    approved    INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    FOREIGN KEY (event_id) REFERENCES events(id)
);

CREATE TABLE send_claims (
    event_id    INTEGER NOT NULL,
    approval_id INTEGER NOT NULL,
    claimed_at  TEXT NOT NULL,
    UNIQUE (event_id, approval_id)
);
"""

TIMEOUT_MIN = 5


def normalize_phone(raw):
    """Stub normaliser: digits only, 7/10-digit US numbers get +1.

    Production would use libphonenumber; the invariant under test is the unique
    key, not the formatting rules.
    """
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    if len(digits) in (7, 10):
        return "+1" + digits
    return "+" + digits


def normalize_contact(phone=None, email=None):
    if email and email.strip():
        return "email:" + email.strip().lower()
    if phone and phone.strip():
        return "phone:" + normalize_phone(phone)
    return None


def text_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_ts(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def now_iso(offset_minutes=0):
    return (datetime.now(timezone.utc) + timedelta(minutes=offset_minutes)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def contact_key(phone=None, email=None):
    """Public helper: raw phone/email -> the natural key used in the tables."""
    return normalize_contact(phone=phone, email=email)


def init_db(path):
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    conn.close()


def open_db(path):
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


def upsert_submission(conn, contact, source, external_id, received_at, payload):
    """Insert one lead (per contact) and one event (per submission).

    Returns (lead_id, event_id, created_event).
    """
    cur = conn.execute(
        "INSERT INTO leads (contact_key, first_seen, sources) VALUES (?, ?, '[]') "
        "ON CONFLICT(contact_key) DO NOTHING",
        (contact, received_at),
    )
    lead_id = conn.execute(
        "SELECT id FROM leads WHERE contact_key = ?", (contact,)
    ).fetchone()[0]

    cur = conn.execute(
        "INSERT INTO events (contact_key, source, external_id, received_at, payload) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT(contact_key, source, external_id) DO NOTHING",
        (contact, source, external_id, received_at, payload),
    )
    created = cur.rowcount == 1
    event_id = None
    if created:
        event_id = conn.execute(
            "SELECT id FROM events WHERE contact_key = ? AND source = ? AND external_id = ?",
            (contact, source, external_id),
        ).fetchone()[0]
    else:
        event_id = conn.execute(
            "SELECT id FROM events WHERE contact_key = ? AND source = ? AND external_id = ?",
            (contact, source, external_id),
        ).fetchone()[0]

    # keep the lead's source list fresh (idempotent: set semantics)
    sources = json_loads(conn.execute("SELECT sources FROM leads WHERE id = ?", (lead_id,)).fetchone()[0])
    if source not in sources:
        sources.append(source)
        conn.execute("UPDATE leads SET sources = ? WHERE id = ?", (json_dumps(sources), lead_id))
    return lead_id, event_id, created


def json_loads(value):
    import json

    return json.loads(value)


def json_dumps(value):
    import json

    return json.dumps(value, separators=(",", ":"))


def add_approval(conn, event_id, text, created_at, approved=True):
    cur = conn.execute(
        "INSERT INTO approvals (event_id, text_hash, approved, created_at) VALUES (?, ?, ?, ?)",
        (event_id, text_hash(text), 1 if approved else 0, created_at),
    )
    return cur.lastrowid


def decide_send(conn, event_id, text, at_iso, claim=True):
    """Return (decision, reason). Decisions: send / reject_hash_mismatch /
    reject_unapproved / rejected_by_owner / reject_timeout / reject_claimed.
    """
    row = conn.execute(
        "SELECT id, text_hash, approved, created_at FROM approvals "
        "WHERE event_id = ? ORDER BY id DESC LIMIT 1",
        (event_id,),
    ).fetchone()
    if row is None:
        return "reject_unapproved", "no approval for this event"
    approval_id, digest, approved, created_at = row
    if not approved:
        return "rejected_by_owner", "approval not granted"
    if text_hash(text) != digest:
        return "reject_hash_mismatch", "text changed after approval"
    if parse_ts(at_iso) - parse_ts(created_at) > timedelta(minutes=TIMEOUT_MIN):
        return "reject_timeout", "approval expired (timeout = no send)"
    if claim:
        cur = conn.execute(
            "INSERT INTO send_claims (event_id, approval_id, claimed_at) VALUES (?, ?, ?) "
            "ON CONFLICT(event_id, approval_id) DO NOTHING",
            (event_id, approval_id, at_iso),
        )
        if cur.rowcount == 0:
            return "reject_claimed", "this approval already claimed for a send"
    return "send", "approved text, within timeout, claim taken"


def scenario_concurrent_same_submission(db):
    init_db(db)
    barrier = threading.Barrier(4)
    results = []
    lock = threading.Lock()

    def worker(idx):
        conn = open_db(db)
        try:
            barrier.wait(timeout=10)
            lead_id, event_id, created = upsert_submission(
                conn,
                "phone:+15550100999",
                "website",
                "ext-0001",
                "2026-12-29T22:30:00Z",
                '{"name":"Test Person","message":"same second"}',
            )
            with lock:
                results.append((lead_id, event_id, created))
        finally:
            conn.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)

    conn = open_db(db)
    leads = conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
    events = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    created_count = sum(1 for _, _, c in results if c)
    assert len(results) == 4, f"workers did not finish: {len(results)}"
    assert leads == 1, f"expected 1 lead, got {leads}"
    assert events == 1, f"expected 1 event, got {events}"
    assert created_count == 1, f"expected 1 insert, got {created_count}"
    conn.close()
    return f"4 threads, same (contact, source, external_id) -> 1 lead, 1 event, 1 insert, 3 blocked"


def scenario_cross_channel_same_person(db):
    init_db(db)
    conn = open_db(db)
    _, e1, c1 = upsert_submission(
        conn,
        contact_key(phone="  +1 (555) 010-0111 "),
        "website",
        "w-1",
        "2026-12-29T22:00:00Z",
        '{"msg":"hi"}',
    )
    _, e2, c2 = upsert_submission(
        conn,
        contact_key(phone="+1 555 010 0111"),
        "whatsapp",
        "wa-1",
        "2026-12-29T22:01:00Z",
        '{"msg":"hi again"}',
    )
    leads = conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
    events = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    sources = conn.execute("SELECT sources FROM leads").fetchone()[0]
    conn.close()
    assert c1 and c2, "both submissions should be new events"
    assert leads == 1, f"expected 1 lead across channels, got {leads}"
    assert events == 2, f"expected 2 events (one per channel), got {events}"
    assert json_loads(sources) == ["website", "whatsapp"], sources
    return "same person, website + whatsapp -> 1 lead, 2 events, one lead record"


def scenario_different_people(db):
    init_db(db)
    conn = open_db(db)
    upsert_submission(conn, "phone:+15550100222", "email", "e-1", "2026-12-29T22:00:00Z", "{}")
    upsert_submission(conn, "email:bob@example.com", "website", "w-2", "2026-12-29T22:01:00Z", "{}")
    leads = conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
    events = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    conn.close()
    assert leads == 2 and events == 2, f"expected 2/2, got {leads}/{events}"
    return "two different people -> 2 leads, 2 events"


def scenario_approval_binding(db):
    init_db(db)
    conn = open_db(db)
    _, event_id, _ = upsert_submission(
        conn, "phone:+15550100333", "website", "w-3", "2026-12-29T22:00:00Z", "{}"
    )
    text = "Hi, confirming your slot tomorrow at 10:00."
    add_approval(conn, event_id, text, "2026-12-29T22:00:30Z", approved=True)

    d1, r1 = decide_send(conn, event_id, text, "2026-12-29T22:02:00Z")
    d2, r2 = decide_send(conn, event_id, text + " ", "2026-12-29T22:02:10Z")
    d3, r3 = decide_send(conn, event_id, text, "2026-12-29T22:20:00Z")

    # re-approval of an edited text is a new approval, not an extension
    edited = text + " (rescheduled)"
    add_approval(conn, event_id, edited, "2026-12-29T22:21:00Z", approved=True)
    d4, r4 = decide_send(conn, event_id, text, "2026-12-29T22:22:00Z")
    d5, r5 = decide_send(conn, event_id, edited, "2026-12-29T22:22:10Z")

    assert d1 == "send", (d1, r1)
    assert d2 == "reject_hash_mismatch", (d2, r2)
    assert d3 == "reject_timeout", (d3, r3)
    assert d4 == "reject_hash_mismatch", (d4, r4)
    assert d5 == "send", (d5, r5)
    conn.close()
    return "tampered text -> no send; stale approval -> no send; edited text needs its own approval"


def scenario_retry_no_double_send(db):
    init_db(db)
    conn = open_db(db)
    _, event_id, _ = upsert_submission(
        conn, "phone:+15550100444", "email", "e-4", "2026-12-29T22:00:00Z", "{}"
    )
    text = "Your enquiry received, we will reply within one hour."
    add_approval(conn, event_id, text, "2026-12-29T22:00:30Z", approved=True)
    first, _ = decide_send(conn, event_id, text, "2026-12-29T22:02:00Z")
    second, reason = decide_send(conn, event_id, text, "2026-12-29T22:02:30Z")
    claims = conn.execute("SELECT COUNT(*) FROM send_claims").fetchone()[0]
    events = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    conn.close()
    assert first == "send", first
    assert second == "reject_claimed", second
    assert claims == 1 and events == 1, (claims, events)
    return "retry after a successful send -> claimed, no second send, 1 event"


SCENARIOS = [
    scenario_concurrent_same_submission,
    scenario_cross_channel_same_person,
    scenario_different_people,
    scenario_approval_binding,
    scenario_retry_no_double_send,
]


def main():
    failures = 0
    with tempfile.TemporaryDirectory(prefix="enquiries-proof-") as tmp:
        for index, scenario in enumerate(SCENARIOS, start=1):
            db = os.path.join(tmp, f"proof-{index}.db")
            try:
                detail = scenario(db)
                print(f"PASS  {scenario.__name__}: {detail}")
            except AssertionError as exc:
                failures += 1
                print(f"FAIL  {scenario.__name__}: {exc}")
            except Exception as exc:  # noqa: BLE001 - report any failure
                failures += 1
                print(f"ERROR {scenario.__name__}: {type(exc).__name__}: {exc}")
    total = len(SCENARIOS)
    print(f"\n{total - failures}/{total} scenarios passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())