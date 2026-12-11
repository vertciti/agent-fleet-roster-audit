#!/usr/bin/env python3
"""Audit an agent-fleet roster against its quota ledger and backup claims.

The tool is deliberately read-only. It recomputes totals from the rows you
give it, compares them with the totals you published, and checks whether a
named backup is actually usable: the seat exists, is active, is not the seat
itself, and -- for an activated formal backup -- has evidence on record.

It does not fix anything and it does not tune parameters to make the numbers
agree. A difference is reported with the row that caused it.

Standard library only. See README.md for the input schema.

Exit codes: 0 = audit ran; 1 = audit ran and --fail-on-anomaly was set and
anomalies were found; 2 = the input could not be read.
"""

import argparse
import csv
import json
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

ROSTER_COLUMNS = {"seat_id", "status"}
LEDGER_COLUMNS = {"seat_id"}
BACKUP_TYPES = {"formal", "temporary", "none", ""}


def die(message):
    print(f"input error: {message}", file=sys.stderr)
    sys.exit(2)


def read_csv(path, required):
    if not path.is_file():
        die(f"no such file: {path}")
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            die(f"{path} has no header row")
        missing = required - {name.strip() for name in reader.fieldnames}
        if missing:
            die(f"{path} is missing column(s): {', '.join(sorted(missing))}")
        rows = []
        for number, raw in enumerate(reader, start=2):  # line 1 is the header
            row = {(k or "").strip(): (v or "").strip() for k, v in raw.items()}
            if not any(row.values()):
                continue
            row["_line"] = number
            rows.append(row)
    return rows


def read_config(path):
    if path is None:
        return {}
    if not path.is_file():
        die(f"no such file: {path}")
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        die(f"{path} is not valid JSON: {exc}")
    if not isinstance(config, dict):
        die(f"{path} must contain a JSON object")
    return config


def number(text):
    """Return a float, or None for a blank. Raise ValueError for garbage."""
    text = (text or "").strip().replace(",", "")
    if not text:
        return None
    return float(text)


def parse_date(text):
    text = (text or "").strip()
    if not text:
        return None
    return date.fromisoformat(text)


def truthy(text):
    return (text or "").strip().lower() in {"yes", "y", "true", "1", "activated"}


class Audit:
    def __init__(self, config):
        self.config = config
        self.anomalies = []
        self.notes = []
        self.active_statuses = {
            s.lower() for s in config.get("active_statuses", ["active"])
        }
        self.unit = config.get("unit_label", "units")
        self.currency = config.get("currency", "USD")
        self.amount_per_unit = config.get("amount_per_unit")
        self.threshold = int(config.get("concentration_threshold", 3))
        try:
            self.as_of = parse_date(config.get("as_of", "")) or date.today()
        except ValueError:
            die("config as_of must be an ISO date, e.g. 2026-01-15")

    def flag(self, code, seat_id, detail, source=""):
        self.anomalies.append(
            {"code": code, "seat_id": seat_id or "-", "detail": detail, "source": source}
        )

    def is_active(self, row):
        return row.get("status", "").strip().lower() in self.active_statuses

    # -- shared parsing ----------------------------------------------------

    def numeric(self, row, field, source):
        try:
            return number(row.get(field, ""))
        except ValueError:
            self.flag(
                "unreadable-number",
                row.get("seat_id"),
                f"{field} is {row.get(field)!r}, which is not a number",
                f"{source} line {row['_line']}",
            )
            return None

    def index(self, rows, source):
        """First row per seat_id wins; repeats are flagged, never merged."""
        by_id, seen = {}, Counter()
        for row in rows:
            seat = row.get("seat_id", "")
            if not seat:
                self.flag("missing-seat-id", "-", "row has no seat_id",
                          f"{source} line {row['_line']}")
                continue
            seen[seat] += 1
            if seen[seat] > 1:
                self.flag("duplicate-seat-id", seat,
                          f"appears {seen[seat]} times; only the first row is audited",
                          f"{source} line {row['_line']}")
                continue
            by_id[seat] = row
        return by_id

    # -- quota -------------------------------------------------------------

    def audit_quota(self, roster_rows, roster, ledger_rows, ledger):
        counted, noted = [], []
        for seat, row in ledger.items():
            row["_issued"] = self.numeric(row, "issued_units", "ledger")
            row["_base"] = self.numeric(row, "base_units", "ledger")
            row["_amount"] = self.numeric(row, "amount", "ledger")
            (counted if row["_issued"] is not None else noted).append(row)

        total = sum(r["_issued"] for r in counted)
        for row in counted:
            seat, where = row["seat_id"], f"ledger line {row['_line']}"
            factor = self.numeric(row, "performance_factor", "ledger")
            if row["_base"] is None:
                self.flag("counted-without-base", seat,
                          "counted in the total but has no base_units", where)
            elif factor is not None and abs(row["_base"] * factor - row["_issued"]) > 1e-9:
                self.flag("row-arithmetic", seat,
                          f"base {row['_base']:g} x factor {factor:g} = "
                          f"{row['_base'] * factor:g}, but issued_units says "
                          f"{row['_issued']:g}", where)
            if self.amount_per_unit is not None and row["_amount"] is not None:
                expected = row["_issued"] * self.amount_per_unit
                if abs(row["_amount"] - expected) > 0.005:
                    self.flag("amount-mismatch", seat,
                              f"{row['_issued']:g} {self.unit} at "
                              f"{self.amount_per_unit:g} each is {expected:,.2f} "
                              f"{self.currency}, ledger says {row['_amount']:,.2f}", where)

        bands = defaultdict(set)
        for row in counted:
            if row.get("level") and row["_base"] is not None:
                bands[row["level"]].add(row["_base"])
        for level, values in sorted(bands.items()):
            if len(values) > 1:
                seats = ", ".join(
                    f"{r['seat_id']} ({r['_base']:g})" for r in counted
                    if r.get("level") == level)
                self.flag("level-band-spread", "-",
                          f"level {level} has base values {sorted(values)}: {seats}. "
                          "Either the band is wrong or an exception is undocumented")

        groups = defaultdict(float)
        group_rows = Counter()
        for row in counted:
            groups[row.get("group") or "(ungrouped)"] += row["_issued"]
            group_rows[row.get("group") or "(ungrouped)"] += 1

        published_total = self.config.get("published_total_units")
        published_rows = self.config.get("published_counted_rows")
        if published_total is not None and abs(total - published_total) > 1e-9:
            self.flag("published-total-differs", "-",
                      f"rows add up to {total:g} {self.unit}, published total is "
                      f"{published_total:g} (difference {total - published_total:+g})")
        if published_rows is not None and len(counted) != published_rows:
            self.flag("published-row-count-differs", "-",
                      f"{len(counted)} counted rows, published count is {published_rows}")
        for name, published in sorted((self.config.get("published_groups") or {}).items()):
            if abs(groups.get(name, 0.0) - published) > 1e-9:
                self.flag("published-group-differs", "-",
                          f"group {name!r} adds up to {groups.get(name, 0.0):g}, "
                          f"published {published:g} "
                          f"(difference {groups.get(name, 0.0) - published:+g})")

        counted_ids = {r["seat_id"] for r in counted}
        orphans = [r for r in ledger.values() if r["seat_id"] not in roster]
        for row in orphans:
            self.flag("ledger-orphan", row["seat_id"],
                      "has a ledger row but no roster seat",
                      f"ledger line {row['_line']}")

        for row in counted:
            seat = roster.get(row["seat_id"])
            if seat is None:
                continue
            if not self.is_active(seat):
                self.flag("inactive-seat-counted", row["seat_id"],
                          f"counted at {row['_issued']:g} {self.unit} while the roster "
                          f"says {seat.get('status')!r}",
                          f"ledger line {row['_line']}, roster line {seat['_line']}")
            roster_units = self.numeric(seat, "quota_units", "roster")
            if roster_units is not None and abs(roster_units - row["_issued"]) > 1e-9:
                self.flag("quota-disagrees", row["seat_id"],
                          f"ledger {row['_issued']:g}, roster {roster_units:g}",
                          f"ledger line {row['_line']}, roster line {seat['_line']}")
            if row.get("level") and seat.get("level") and row["level"] != seat["level"]:
                self.flag("level-disagrees", row["seat_id"],
                          f"ledger {row['level']}, roster {seat['level']}",
                          f"ledger line {row['_line']}, roster line {seat['_line']}")

        active = [r for r in roster.values() if self.is_active(r)]
        missing, ungraded = [], []
        for seat in active:
            if seat["seat_id"] in counted_ids:
                continue
            units = self.numeric(seat, "quota_units", "roster")
            (missing if units is not None else ungraded).append(seat)
        for seat in missing:
            where = "a note-only ledger row" if seat["seat_id"] in ledger else "no ledger row"
            self.flag("active-seat-not-counted", seat["seat_id"],
                      f"active with quota_units {seat.get('quota_units')} but has {where}",
                      f"roster line {seat['_line']}")
        archived = [r for r in roster.values()
                    if not self.is_active(r)
                    and self.numeric(r, "quota_units", "roster") is not None
                    and r["seat_id"] not in counted_ids]
        if archived:
            self.notes.append(
                f"{len(archived)} inactive seat(s) still carry a quota figure for the "
                f"record and are correctly left out of the total: "
                + ", ".join(r["seat_id"] for r in archived))

        return {
            "ledger_rows": len(ledger_rows),
            "counted_rows": len(counted),
            "note_only_rows": len(noted),
            "note_only_seats": [r["seat_id"] for r in noted],
            "recomputed_total_units": total,
            "recomputed_amount": (total * self.amount_per_unit
                                  if self.amount_per_unit is not None else None),
            "published_total_units": published_total,
            "published_counted_rows": published_rows,
            "groups": {name: {"units": groups[name], "rows": group_rows[name]}
                       for name in sorted(groups)},
            "level_bands": {k: sorted(v) for k, v in sorted(bands.items())},
            "orphans": [r["seat_id"] for r in orphans],
            "active_not_counted": [r["seat_id"] for r in missing],
            "active_without_quota": [r["seat_id"] for r in ungraded],
        }

    # -- backups -----------------------------------------------------------

    def audit_backups(self, roster):
        active = {sid: r for sid, r in roster.items() if self.is_active(r)}
        seats, covers = {}, defaultdict(list)

        for seat_id, row in active.items():
            kind = (row.get("backup_type") or "").strip().lower()
            target = (row.get("backup_seat_id") or "").strip()
            evidence = (row.get("backup_evidence") or "").strip()
            activated = truthy(row.get("backup_activated", ""))
            where = f"roster line {row['_line']}"
            if kind not in BACKUP_TYPES:
                self.flag("unknown-backup-type", seat_id,
                          f"backup_type is {kind!r}; expected formal, temporary, "
                          "none, or blank", where)
                kind = ""
            category = {"": "empty", "none": "explicit_none", "temporary": "temporary"}.get(
                kind, "formal_activated" if activated else "formal_pending")
            usable, reason = False, ""

            if kind in ("formal", "temporary"):
                if not target:
                    reason = "a backup is claimed but nobody is named"
                    self.flag("backup-unnamed", seat_id, reason, where)
                elif target == seat_id:
                    reason = "the seat is its own backup"
                    self.flag("backup-is-self", seat_id, reason, where)
                elif target not in roster:
                    reason = f"backup {target} is not on the roster"
                    self.flag("backup-not-on-roster", seat_id, reason, where)
                elif target not in active:
                    reason = (f"backup {target} is "
                              f"{roster[target].get('status')!r}, not active")
                    self.flag("backup-inactive", seat_id, reason, where)
                else:
                    covers[target].append(seat_id)
                    if category == "formal_pending":
                        reason = "named, but never activated"
                    elif category == "formal_activated" and not evidence:
                        reason = "marked activated with no evidence on record"
                        self.flag("activated-without-evidence", seat_id,
                                  "activation is a claim until a drill or a real "
                                  "handover is written down", where)
                    elif kind == "temporary":
                        try:
                            review_by = parse_date(row.get("backup_review_by", ""))
                        except ValueError:
                            review_by = None
                            self.flag("unreadable-date", seat_id,
                                      f"backup_review_by is "
                                      f"{row.get('backup_review_by')!r}", where)
                        if review_by and review_by < self.as_of:
                            reason = f"temporary cover lapsed on {review_by}"
                            self.flag("temporary-backup-lapsed", seat_id,
                                      f"review date {review_by} is before "
                                      f"{self.as_of}; confirm it or replace it", where)
                        else:
                            usable = True
                            reason = "temporary, named and in date"
                            if review_by is None:
                                self.flag("temporary-without-review-date", seat_id,
                                          "temporary cover with no date to revisit it",
                                          where)
                    else:
                        usable, reason = True, "formal, activated, evidence on record"
            elif kind == "none":
                reason = "no backup, stated out loud"
            else:
                reason = "nothing recorded"

            seats[seat_id] = {
                "team": row.get("team", ""), "criticality": row.get("criticality", ""),
                "category": category, "backup_seat_id": target,
                "usable": usable, "reason": reason,
            }

        concentration = []
        for target, covered in sorted(covers.items()):
            if len(covered) >= self.threshold:
                exposed = not seats.get(target, {}).get("usable")
                concentration.append({"seat_id": target, "covers": sorted(covered),
                                      "own_backup_usable": not exposed})
                self.flag("backup-concentration", target,
                          f"is the named backup for {len(covered)} seats "
                          f"({', '.join(sorted(covered))})"
                          + (" and has no usable backup of its own" if exposed else ""))

        counts = Counter(s["category"] for s in seats.values())
        usable = [sid for sid, s in seats.items() if s["usable"]]
        critical_exposed = [sid for sid, s in seats.items()
                            if s["criticality"].lower() == "critical" and not s["usable"]]
        return {
            "active_seats": len(active),
            "by_category": {name: counts.get(name, 0) for name in
                            ("formal_activated", "formal_pending", "temporary",
                             "explicit_none", "empty")},
            "usable_backups": len(usable),
            "usable_seats": sorted(usable),
            "coverage": (len(usable) / len(active)) if active else None,
            "critical_without_usable_backup": sorted(critical_exposed),
            "concentration": concentration,
            "seats": seats,
        }


def render(report):
    quota, backup = report["quota"], report["backups"]
    out = [f"Agent fleet roster audit  (as of {report['as_of']})", ""]
    out.append("Quota")
    out.append(f"  ledger rows {quota['ledger_rows']} = {quota['counted_rows']} counted "
               f"+ {quota['note_only_rows']} note-only"
               + (f" ({', '.join(quota['note_only_seats'])})" if quota["note_only_seats"] else ""))
    line = f"  rows add up to {quota['recomputed_total_units']:g} {report['unit_label']}"
    if quota["recomputed_amount"] is not None:
        line += f" = {quota['recomputed_amount']:,.2f} {report['currency']}"
    if quota["published_total_units"] is not None:
        line += (f"; published {quota['published_total_units']:g} "
                 f"(difference {quota['recomputed_total_units'] - quota['published_total_units']:+g})")
    out.append(line)
    for name, group in quota["groups"].items():
        out.append(f"    {name}: {group['units']:g} across {group['rows']} rows")
    out.append("  level bands: " + ("; ".join(
        f"{k} {v}" for k, v in quota["level_bands"].items()) or "no levels recorded"))
    out.append(f"  active seats with a quota but no counted row: "
               f"{', '.join(quota['active_not_counted']) or 'none'}")
    out.append(f"  active seats with no quota at all: "
               f"{', '.join(quota['active_without_quota']) or 'none'}")
    out += ["", "Backups"]
    out.append(f"  {backup['active_seats']} active seats: " + ", ".join(
        f"{name.replace('_', ' ')} {count}" for name, count in backup["by_category"].items()))
    coverage = backup["coverage"]
    out.append(f"  usable backup: {backup['usable_backups']}/{backup['active_seats']}"
               + (f" = {coverage:.1%}" if coverage is not None else "")
               + "  (named, active, in date, and evidenced where activation is claimed)")
    out.append(f"  critical seats without one: "
               f"{', '.join(backup['critical_without_usable_backup']) or 'none'}")
    for item in backup["concentration"]:
        out.append(f"  concentration: {item['seat_id']} covers "
                   f"{', '.join(item['covers'])}"
                   + ("" if item["own_backup_usable"] else "; its own backup is not usable"))
    out += ["", f"Anomalies ({len(report['anomalies'])})"]
    if report["anomalies"]:
        for item in report["anomalies"]:
            where = f"  [{item['source']}]" if item["source"] else ""
            out.append(f"  ! {item['code']}  {item['seat_id']}: {item['detail']}{where}")
    else:
        out.append("  none")
    if report["notes"]:
        out += ["", "Notes"] + [f"  - {note}" for note in report["notes"]]
    out += ["", "Seat by seat"]
    for seat_id in sorted(backup["seats"]):
        seat = backup["seats"][seat_id]
        mark = "ok " if seat["usable"] else "gap"
        out.append(f"  {mark} {seat_id:<22} {seat['category']:<18} "
                   f"{seat['backup_seat_id'] or '-':<22} {seat['reason']}")
    return "\n".join(out) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Read-only audit of an agent-fleet roster, quota ledger and backups.")
    parser.add_argument("--roster", type=Path, required=True, help="roster CSV")
    parser.add_argument("--ledger", type=Path, required=True, help="quota ledger CSV")
    parser.add_argument("--config", type=Path, help="optional JSON config")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--fail-on-anomaly", action="store_true",
                        help="exit 1 if anything is flagged (useful in CI)")
    args = parser.parse_args(argv)

    audit = Audit(read_config(args.config))
    roster_rows = read_csv(args.roster, ROSTER_COLUMNS)
    ledger_rows = read_csv(args.ledger, LEDGER_COLUMNS)
    roster = audit.index(roster_rows, "roster")
    ledger = audit.index(ledger_rows, "ledger")
    report = {
        "as_of": audit.as_of.isoformat(),
        "unit_label": audit.unit,
        "currency": audit.currency,
        "roster_rows": len(roster_rows),
        "roster_seats": len(roster),
        "quota": audit.audit_quota(roster_rows, roster, ledger_rows, ledger),
        "backups": audit.audit_backups(roster),
        "anomalies": audit.anomalies,
        "notes": audit.notes,
    }
    print(json.dumps(report, indent=2) if args.format == "json" else render(report),
          end="" if args.format == "text" else "\n")
    return 1 if (args.fail_on_anomaly and audit.anomalies) else 0


if __name__ == "__main__":
    sys.exit(main())
