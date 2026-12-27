"""Generate iCalendar corpus + expected occurrences using Django's pinned libraries
(icalendar + recurring_ical_events), matching apps/calendars/agenda.py events_between."""
import datetime as dt, json, os, zoneinfo
import icalendar, recurring_ical_events

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "calendar_corpus")
DEN = zoneinfo.ZoneInfo("America/Denver")

def as_datetime(value, tz):
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=tz)
        return value.astimezone(tz), False
    return dt.datetime.combine(value, dt.time.min, tzinfo=tz), True

def events_between(data, start, end, tz):
    cal = icalendar.Calendar.from_ical(data)
    cutoff = end + dt.timedelta(days=2)
    out, seen = [], 0
    for comp in recurring_ical_events.of(cal).after(start):
        s, all_day = as_datetime(comp.decoded("DTSTART"), tz)
        if s >= cutoff:
            break
        seen += 1
        if seen > 5000:
            raise ValueError("too many events")
        if str(comp.get("STATUS", "")).upper() == "CANCELLED":
            continue
        if "DTEND" in comp:
            e, _ = as_datetime(comp.decoded("DTEND"), tz)
        elif "DURATION" in comp:
            e = s + comp.decoded("DURATION")
        else:
            e = s + (dt.timedelta(days=1) if all_day else dt.timedelta(0))
        if (s < end and e > start) or (s == e and start <= s < end):
            out.append((str(comp.get("SUMMARY", "")).strip() or "(no title)", int(s.timestamp()), int(e.timestamp()), all_day))
    return out

def dt_epoch(y, mo, d, h=0, mi=0, s=0, tz=DEN):
    return int(dt.datetime(y, mo, d, h, mi, s, tzinfo=tz).timestamp())

CASES = {}

CASES["basic"] = (DEN, dt_epoch(2026,11,24), dt_epoch(2026,11,29), b"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VEVENT
UID:1
DTSTART;TZID=America/Denver:20261125T090000
DTEND;TZID=America/Denver:20261125T100000
SUMMARY:Dentist
END:VEVENT
BEGIN:VEVENT
UID:2
DTSTART;TZID=America/Denver:20261111T190000
DTEND;TZID=America/Denver:20261111T200000
RRULE:FREQ=WEEKLY
SUMMARY:Choir
END:VEVENT
BEGIN:VEVENT
UID:3
DTSTART;VALUE=DATE:20261126
DTEND;VALUE=DATE:20261127
SUMMARY:Thanksgiving
END:VEVENT
BEGIN:VEVENT
UID:4
DTSTART:20261126T150000Z
DTEND:20261126T160000Z
SUMMARY:Call (UTC)
END:VEVENT
BEGIN:VEVENT
UID:5
DTSTART;TZID=America/Denver:20261125T200000
DTEND;TZID=America/Denver:20261125T210000
STATUS:CANCELLED
SUMMARY:Cancelled thing
END:VEVENT
END:VCALENDAR
""")

CASES["dst_spring"] = (DEN, dt_epoch(2026,2,28), dt_epoch(2026,3,14), b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:spring
DTSTART;TZID=America/Denver:20260220T090000
DTEND;TZID=America/Denver:20260220T100000
RRULE:FREQ=WEEKLY;COUNT=5
SUMMARY:Spring weekly
END:VEVENT
BEGIN:VEVENT
UID:daily-dst
DTSTART;TZID=America/Denver:20260307T233000
DTEND;TZID=America/Denver:20260308T003000
RRULE:FREQ=DAILY;COUNT=3
SUMMARY:Late daily
END:VEVENT
END:VCALENDAR
""")

CASES["dst_fall"] = (DEN, dt_epoch(2026,10,30), dt_epoch(2026,11,8), b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:fall
DTSTART;TZID=America/Denver:20261025T090000
DTEND;TZID=America/Denver:20261025T100000
RRULE:FREQ=WEEKLY;COUNT=4
SUMMARY:Fall weekly
END:VEVENT
END:VCALENDAR
""")

CASES["exdate_override"] = (DEN, dt_epoch(2026,11,24), dt_epoch(2026,12,2), b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:m
DTSTART;TZID=America/Denver:20261125T090000
DTEND;TZID=America/Denver:20261125T100000
RRULE:FREQ=DAILY;COUNT=5
EXDATE;TZID=America/Denver:20261126T090000,20261128T090000
SUMMARY:Master
END:VEVENT
BEGIN:VEVENT
UID:m
RECURRENCE-ID;TZID=America/Denver:20261127T090000
DTSTART;TZID=America/Denver:20261127T110000
DTEND;TZID=America/Denver:20261127T120000
SUMMARY:Moved occurrence
END:VEVENT
BEGIN:VEVENT
UID:m
RECURRENCE-ID;TZID=America/Denver:20261129T090000
DTSTART;TZID=America/Denver:20261129T090000
DTEND;TZID=America/Denver:20261129T100000
STATUS:CANCELLED
SUMMARY:Cancelled override
END:VEVENT
END:VCALENDAR
""")

CASES["until_count_monthly"] = (DEN, dt_epoch(2026,1,1), dt_epoch(2026,12,31), b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:daily-count
DTSTART;TZID=America/Denver:20260105T080000
DURATION:PT45M
RRULE:FREQ=DAILY;COUNT=3
SUMMARY:Daily count
END:VEVENT
BEGIN:VEVENT
UID:weekly-until
DTSTART;TZID=America/Denver:20260106T170000
DTEND;TZID=America/Denver:20260106T180000
RRULE:FREQ=WEEKLY;UNTIL=20260120T235959Z
SUMMARY:Weekly until
END:VEVENT
BEGIN:VEVENT
UID:monthly31
DTSTART;TZID=America/Denver:20260131T090000
DTEND;TZID=America/Denver:20260131T100000
RRULE:FREQ=MONTHLY;COUNT=4
SUMMARY:Month end
END:VEVENT
BEGIN:VEVENT
UID:monthlybyday
DTSTART;TZID=America/Denver:20260115T130000
DTEND;TZID=America/Denver:20260115T140000
RRULE:FREQ=MONTHLY;BYMONTHDAY=1,15;COUNT=5
SUMMARY:Fifteenth plus
END:VEVENT
BEGIN:VEVENT
UID:leap
DTSTART;TZID=America/Denver:20240229T100000
DTEND;TZID=America/Denver:20240229T110000
RRULE:FREQ=YEARLY;COUNT=2
SUMMARY:Leap day
END:VEVENT
END:VCALENDAR
""")

CASES["floating_unknown"] = (DEN, dt_epoch(2026,11,24), dt_epoch(2026,11,29), b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:f
DTSTART:20261125T090000
DURATION:PT1H
SUMMARY:Floating
END:VEVENT
BEGIN:VEVENT
UID:u
DTSTART;TZID=No/Such:20261125T100000
DTEND;TZID=No/Such:20261125T110000
RRULE:FREQ=DAILY;COUNT=2
SUMMARY:Unknown zone
END:VEVENT
BEGIN:VEVENT
UID:n
DTSTART;TZID=America/New_York:20261125T120000
DTEND;TZID=America/New_York:20261125T130000
SUMMARY:New York
END:VEVENT
BEGIN:VEVENT
UID:all
DTSTART;VALUE=DATE:20261124
DTEND;VALUE=DATE:20261127
SUMMARY:Multi day
END:VEVENT
END:VCALENDAR
""")

CASES["neverending"] = (DEN, dt_epoch(2026,11,24), dt_epoch(2026,12,8), b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:never
DTSTART;TZID=America/Denver:20261102T070000
DTEND;TZID=America/Denver:20261102T073000
RRULE:FREQ=WEEKLY
SUMMARY:Never ending weekly
END:VEVENT
BEGIN:VEVENT
UID:every2
DTSTART;TZID=America/Denver:20261031T180000
DTEND;TZID=America/Denver:20261031T190000
RRULE:FREQ=DAILY;INTERVAL=2
SUMMARY:Every other day
END:VEVENT
BEGIN:VEVENT
UID:byday
DTSTART;TZID=America/Denver:20261125T150000
DTEND;TZID=America/Denver:20261125T160000
RRULE:FREQ=WEEKLY;BYDAY=MO,WE
SUMMARY:Mon Wed
END:VEVENT
BEGIN:VEVENT
UID:rdate
DTSTART;TZID=America/Denver:20261125T080000
DTEND;TZID=America/Denver:20261125T090000
RDATE;TZID=America/Denver:20261127T083000
SUMMARY:With rdate
END:VEVENT
END:VCALENDAR
""")

# Large file: many single events, still within CPU limits.
def large_ics(n=1200):
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0"]
    for i in range(n):
        day = 1 + (i % 27)
        hour = 8 + (i % 10)
        lines += ["BEGIN:VEVENT", f"UID:large-{i}", f"DTSTART;TZID=America/Denver:202611{day:02d}T{hour:02d}0000",
                  f"DTEND;TZID=America/Denver:202611{day:02d}T{hour:02d}3000", f"SUMMARY:Event {i}", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return ("\n".join(lines) + "\n").encode()
CASES["large"] = (DEN, dt_epoch(2026,11,24), dt_epoch(2026,11,29), large_ics())

os.makedirs(OUT, exist_ok=True)
for name, (tz, start, end, ics) in CASES.items():
    data = events_between(ics, dt.datetime.fromtimestamp(start, tz), dt.datetime.fromtimestamp(end, tz), tz)
    # sort same deterministic order our parser produces (start, title, end)
    data.sort(key=lambda e: (e[1], e[0], e[2]))
    open(os.path.join(OUT, name + ".ics"), "wb").write(ics)
    json.dump({"tz": getattr(tz, "key", "America/Denver"), "start": start, "end": end, "events": data}, open(os.path.join(OUT, name + ".json"), "w"), indent=1)
    print(name, len(ics), len(data))
