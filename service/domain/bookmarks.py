"""Freeze a name-search ranking into durable, day-safe paging bookmarks.

A bookmark captures the holdings that matched an initial search and the rank
they held at that moment.  Turning a new page re-checks each frozen holding
against the loan conditions in force for the requested day: holdings that can
no longer be borrowed are skipped, later holdings fill the page, and paging
stops once the frozen ranking is exhausted.

Turning the same page twice (a concurrent open or a retry after a dropped
connection) yields that page again and never advances the cursor.  Re-reading
an already turned page renders it in place: a position whose holding can no
longer be borrowed stays blank, later holdings are never pulled back to fill
it, and the next page still continues from the cursor the turn left behind.
"""
import json
import secrets

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import loan_terms as constraints
from . import name_resolution as recall
from . import taxonomy as policy


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS loan_bookmark(
            bookmark TEXT PRIMARY KEY,
            channel TEXT NOT NULL,
            client TEXT NOT NULL,
            client_ref TEXT NOT NULL,
            input_digest TEXT NOT NULL,
            created_on TEXT NOT NULL,
            criteria TEXT NOT NULL,
            page_size INTEGER NOT NULL,
            total INTEGER NOT NULL,
            ranking TEXT NOT NULL,
            cursor INTEGER NOT NULL,
            last_page INTEGER NOT NULL DEFAULT 0,
            done INTEGER NOT NULL DEFAULT 0 CHECK(done IN (0,1)),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(channel, client, client_ref)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS loan_bookmark_page(
            bookmark TEXT NOT NULL,
            page INTEGER NOT NULL,
            turned_on TEXT NOT NULL,
            positions TEXT NOT NULL,
            cursor_after INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(bookmark, page),
            FOREIGN KEY(bookmark) REFERENCES loan_bookmark(bookmark)
        )
    """)


def _bookmark(db, channel, bookmark):
    row = db.execute(
        "SELECT * FROM loan_bookmark WHERE channel=? AND bookmark=?",
        (channel, bookmark),
    ).fetchone()
    if row is None:
        raise ServiceError(404, "bookmark_unknown", "No bookmark for this channel")
    return row


def _stored_page(db, bookmark, page):
    return db.execute(
        "SELECT * FROM loan_bookmark_page WHERE bookmark=? AND page=?",
        (bookmark, page),
    ).fetchone()


def _turned_pages(db, bookmark):
    return [row["page"] for row in db.execute(
        "SELECT page FROM loan_bookmark_page WHERE bookmark=? ORDER BY page",
        (bookmark,),
    )]


def _describe(db, book, replayed=False):
    done = bool(book["done"])
    return {
        "bookmark": book["bookmark"], "channel": book["channel"],
        "client": book["client"], "client_ref": book["client_ref"],
        "created_on": book["created_on"], "criteria": json.loads(book["criteria"]),
        "page_size": book["page_size"], "total": book["total"],
        "cursor": book["cursor"], "last_page": book["last_page"],
        "next_page": None if done else book["last_page"] + 1,
        "pages": _turned_pages(db, book["bookmark"]), "done": done,
        "replayed": replayed,
    }


def open(db, data):
    """Freeze the full hit ranking of one initial search into a bookmark."""
    channel = policy.channel_of(data)
    day = policy.day_of(data["day"])
    client = policy.version_of(data["client"])
    client_ref = policy.version_of(data["client_ref"])
    raw = data["criteria"]
    if not isinstance(raw, dict):
        raise ValueError("criteria must be an object")
    page_size = constraints.integer(
        data.get("page_size", data.get("limit", 25)), "page_size", 1, 200,
    )
    criteria = {
        "name": policy.scientific_name(raw["name"]),
        "group": policy.channel_of({"channel": raw["group"]}),
        "quantity": constraints.integer(raw["quantity"], "quantity", 1, 10000),
    }
    evaluation = recall.evaluate(db, {"channel": channel, "day": day,
                                      "criteria": criteria})
    ranking = [{"key": hit["key"], "rank": position, "score": hit["score"]}
               for position, hit in enumerate(evaluation.hits, 1)]
    digest = payload_hash({
        "channel": channel, "client": client, "client_ref": client_ref,
        "day": day, "criteria": criteria, "page_size": page_size,
    })
    existing = db.execute(
        "SELECT * FROM loan_bookmark WHERE channel=? AND client=? AND client_ref=?",
        (channel, client, client_ref),
    ).fetchone()
    if existing is not None:
        if existing["input_digest"] != digest:
            raise ServiceError(
                409, "bookmark_conflict",
                "Client reference already describes another bookmark",
            )
        return _describe(db, existing, replayed=True)
    token = secrets.token_hex(16)
    db.execute(
        "INSERT INTO loan_bookmark(bookmark,channel,client,client_ref,input_digest,"
        "created_on,criteria,page_size,total,ranking,cursor,last_page,done) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (token, channel, client, client_ref, digest, day, encode(criteria),
         page_size, len(ranking), encode(ranking), 0, 0, int(not ranking)),
    )
    return _describe(db, _bookmark(db, channel, token))


def status(db, data):
    channel = policy.channel_of(data)
    return _describe(db, _bookmark(db, channel, policy.version_of(data["bookmark"])))


def _requested_page(data):
    page = data.get("page")
    after = data.get("after")
    if page is not None and after is not None:
        raise ValueError("supply either page or after, not both")
    if page is not None:
        return constraints.integer(page, "page", 1, 1_000_000)
    if after is not None:
        return constraints.integer(after, "after", 0, 999_999) + 1
    raise ValueError("page or after is required")


def _day_criteria(book, day):
    return {"day": day, "criteria": json.loads(book["criteria"])}


def _candidate(db, channel, entry, criteria_data):
    """Re-check one frozen position against the day's policy and loan controls."""
    try:
        report = recall.evaluate(db, criteria_data | {"channel": channel}, entry["key"])
    except ValueError:
        # A retired synonym or facet can make the frozen position unborrowable.
        return None
    if not report.hits:
        return None
    hit = report.hits[0]
    return {
        "key": hit["key"], "revision": hit["revision"], "rank": entry["rank"],
        "score": entry["score"], "policy_version": hit["policy_version"],
        "activation": hit["activation"], "control_version": hit["control_version"],
        "proof": hit["proof"], "token": hit["token"],
    }


def _page_view(db, channel, book, stored, day, replayed):
    """Render a page whose positions are fixed, blanking closed holdings."""
    criteria_data = _day_criteria(book, day)
    positions = json.loads(stored["positions"])
    slots = []
    blanked = 0
    for position in positions:
        candidate = _candidate(db, channel, position, criteria_data)
        if candidate is None:
            blanked += 1
        slots.append(candidate)
    previous = _stored_page(db, book["bookmark"], stored["page"] - 1)
    start = previous["cursor_after"] if previous is not None else 0
    skipped = stored["cursor_after"] - start - len(positions)
    done = bool(book["done"])
    return {
        "bookmark": book["bookmark"], "page": stored["page"], "day": day,
        "turned_on": stored["turned_on"], "page_size": book["page_size"],
        "slots": slots, "ranks": [position["rank"] for position in positions],
        "count": len(positions) - blanked, "blanked": blanked, "skipped": skipped,
        "cursor": book["cursor"], "last_page": book["last_page"],
        "next_page": None if done else book["last_page"] + 1,
        "end": done, "done": done, "replayed": replayed,
    }


def turn(db, data):
    """Advance a bookmark by exactly one page under the requested day's controls."""
    channel = policy.channel_of(data)
    book = _bookmark(db, channel, policy.version_of(data["bookmark"]))
    day = policy.day_of(data["day"])
    if day < book["created_on"]:
        raise ValueError("day cannot precede the bookmark date")
    page = _requested_page(data)
    stored = _stored_page(db, book["bookmark"], page)
    if stored is not None:
        # A concurrent open or a dropped-connection retry: same page, no advance.
        return _page_view(db, channel, book, stored, day, replayed=True)
    if page != book["last_page"] + 1:
        raise ServiceError(409, "page_out_of_order", "Request the next page in sequence")
    if book["done"]:
        return _ended(book, page, day)
    criteria_data = _day_criteria(book, day)
    ranking = json.loads(book["ranking"])
    cursor = book["cursor"]
    slots = []
    positions = []
    skipped = 0
    while cursor < len(ranking) and len(slots) < book["page_size"]:
        entry = ranking[cursor]
        cursor += 1
        candidate = _candidate(db, channel, entry, criteria_data)
        if candidate is None:
            skipped += 1
            continue
        slots.append(candidate)
        positions.append({"key": entry["key"], "rank": entry["rank"],
                          "score": entry["score"]})
    end = cursor >= len(ranking)
    result = {
        "bookmark": book["bookmark"], "page": page, "day": day, "turned_on": day,
        "page_size": book["page_size"], "slots": slots,
        "ranks": [entry["rank"] for entry in positions], "count": len(slots),
        "blanked": 0, "skipped": skipped, "cursor": cursor, "last_page": page,
        "next_page": None if end else page + 1, "end": end, "done": end,
        "replayed": False,
    }
    db.execute(
        "INSERT INTO loan_bookmark_page(bookmark,page,turned_on,positions,cursor_after) "
        "VALUES(?,?,?,?,?)",
        (book["bookmark"], page, day, encode(positions), cursor),
    )
    db.execute(
        "UPDATE loan_bookmark SET cursor=?, last_page=?, done=? WHERE bookmark=?",
        (cursor, page, int(end), book["bookmark"]),
    )
    return result


def read(db, data):
    """Re-read a turned page in place; closed positions stay blank."""
    channel = policy.channel_of(data)
    book = _bookmark(db, channel, policy.version_of(data["bookmark"]))
    day = policy.day_of(data["day"])
    if day < book["created_on"]:
        raise ValueError("day cannot precede the bookmark date")
    page = constraints.integer(data["page"], "page", 1, 1_000_000)
    stored = _stored_page(db, book["bookmark"], page)
    if stored is None:
        raise ServiceError(404, "page_unknown", "No such page was turned")
    return _page_view(db, channel, book, stored, day, replayed=False)


def _ended(book, page, day):
    # The frozen ranking is exhausted: stop, and never invent a further page.
    return {
        "bookmark": book["bookmark"], "page": page, "day": day, "turned_on": None,
        "page_size": book["page_size"], "slots": [], "ranks": [], "count": 0,
        "blanked": 0, "cursor": book["cursor"], "last_page": book["last_page"],
        "next_page": None, "end": True, "done": True, "replayed": False,
    }
