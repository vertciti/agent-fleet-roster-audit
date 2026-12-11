# Agent fleet roster audit

A read-only check for the spreadsheet nobody wants to open: who is actually
on your agent roster, what compute each seat is drawing, and who takes over
when a seat goes quiet.

One Python file, standard library only, two CSVs in and a plain-text or JSON
report out.

## Why this exists

Run more than a handful of agents and the roster starts to drift away from
reality in three specific ways.

**Paper seats.** A role gets created in a planning doc, given a level and a
quota, and never actually staffed. Months later it is still in the budget.
Its neighbours are just as common: a seat that was retired but never came
out of the ledger, a ledger row for a seat that no longer exists, the same
seat entered twice under slightly different names, a working seat that was
never added to the ledger at all. None of these show up if you only read the
total at the bottom, because the total was typed by hand too.

**Single points of failure wearing a backup label.** Most rosters have a
backup column. Fewer have backups. The column says "covered" when the named
seat retired in October, when the arrangement was temporary and lapsed,
when a deputy was appointed and never once did the job, or when one
dependable agent is the named backup for four other seats and has nobody
behind it. That last one is the dangerous shape: everything looks covered
until one seat stops, and then five functions stop.

**Quota arithmetic that no longer adds up.** A performance factor agreed in
a meeting and never applied to the issued figure. A level raised in one file
and not the other. A group subtotal carried forward from last quarter. The
published total is a claim, not a fact, and it should be checked like one.

This tool checks those three things and nothing else. It does not judge
whether a seat should exist, whether the quota is generous, or whether the
work is any good.

## How it decides

Two rules do most of the work.

**Totals are recomputed from rows.** A ledger row counts if `issued_units`
holds a number; a row without one is a note, and is listed as a note rather
than quietly skipped. Counted rows are checked individually
(`base x factor = issued`, `issued x price = amount`), then added up, then
compared with the total, row count and group subtotals you published. Every
difference is reported with its size and the line it came from. Seats at the
same level with different base figures are flagged too — sometimes that is a
documented exception, and sometimes nobody remembers deciding it.

**A backup counts only if it would work today.** Coverage is not "the column
is filled in". A seat has usable cover when the backup is named, is on the
roster, is active, is not the seat itself, and then:

- formal and activated: there is evidence on record — a drill, a real
  handover, a shadow run. "Activated" with nothing written down is a claim.
- temporary: the review date has not passed. Temporary cover with no date
  is flagged, because it will never be revisited.
- formal but pending, explicitly none, or blank: no cover. These are counted
  separately, because they need different responses. "None, stated out loud"
  is a decision someone made. Blank is a question nobody asked.

That strict reading is the point. On the example data, ten of seventeen
active seats name a backup and four have cover
that would hold. Report the second number to whoever asks how resilient the
fleet is.

## Running it

```bash
python3 fleet_roster_audit.py \
  --config examples/config.json \
  --roster examples/roster.csv \
  --ledger examples/quota_ledger.csv
```

`--format json` gives the same report as data. `--fail-on-anomaly` exits 1
when anything is flagged, which is how you put it in CI or a scheduled job.
Exit 2 means the input could not be read. The tool never writes to your
files.

The `examples/` directory is a fictional fleet with one of everything wrong
with it, and `examples/expected-output.txt` is what it should print.

Tests:

```bash
python3 -m unittest discover -s tests -v
```

## Input

`roster.csv` — one row per seat. Only `seat_id` and `status` are required;
leave out what you do not track and the related checks stay quiet.

| Column | Meaning |
|---|---|
| `seat_id` | stable identifier, used to join the two files |
| `name`, `team` | for your benefit; not audited |
| `level` | grade or band, compared against the ledger |
| `quota_units` | what the roster says the seat draws |
| `status` | `active`, `retired`, whatever you use — see `active_statuses` |
| `criticality` | `critical` seats without cover are called out separately |
| `backup_type` | `formal`, `temporary`, `none`, or blank |
| `backup_activated` | `yes` once a formal backup has actually taken the seat |
| `backup_seat_id` | who covers |
| `backup_evidence` | the drill or handover, with a date |
| `backup_review_by` | ISO date for temporary cover |

`quota_ledger.csv` — one row per seat you are paying for.

| Column | Meaning |
|---|---|
| `seat_id`, `level` | as above |
| `base_units` | the band figure before adjustments |
| `performance_factor` | multiplier, `1.0` if you do not use one |
| `issued_units` | what was actually issued; blank means note-only |
| `amount` | money, checked against `amount_per_unit` |
| `group` | subtotal bucket |
| `note` | free text |

Units are yours to define: millions of tokens a quarter, dollars a month,
GPU hours, seats on a plan. `config.json` carries the label, the price per
unit, which statuses count as active, the date to audit as of, how many
seats one backup may cover before it is called concentration, and the
totals you published. Everything in the config is optional.

If your roster lives in Markdown tables, a wiki, or an HR system, export two
CSVs. That export is usually where the first surprise turns up.

## What it cannot see

- **Whether a seat does any work.** A staffed, funded, backed-up seat that
  has produced nothing since March passes every check here. Pair this with
  whatever you already use to see output.
- **Whether the evidence is real.** `backup_evidence` is checked for
  presence, not truth. Someone determined to fill in the column can fill in
  the column. Read the drills yourself, at least on a sample.
- **Arrangements that live outside the roster.** Cover agreed in a chat
  thread counts as blank. That is deliberate — if it is not on the roster,
  the next person to need it will not find it — but it does mean a first run
  usually looks worse than reality. Fix the roster, not the tool.
- **Skill fit.** A named, active, evidenced backup who cannot do the job is
  still counted. The drill is supposed to catch that; insist the drill is
  the real work, not a login test.
- **Time.** This is a snapshot. The value is in running it on a schedule and
  watching coverage and the anomaly count move, especially after a
  reorganisation, when both tend to get worse before anyone notices.

One more caution, learned the ordinary way: when coverage is low, the
tempting fix is to name backups quickly. That raises the number and changes
nothing. Name fewer, drill them, write it down.

## Provenance

Built at vertciti, where the roster got large enough that reading it by eye
stopped working. The method came out of auditing our own fleet; the code and
the example data here are generic and carry none of it.

Jiahui Miao, vertciti

## Licence

MIT. See `LICENSE`. Copyright (c) 2026 VERTCITY LLC.

---

Jiahui Miao — Participates in 3GPP working on 6G core network standards; founder of vertciti, building [N=1 personal AI infrastructure](https://vertciti.com/en/answers/n1-personal-ai/).
