"""World time, always relative to T0 = the real run start (plan §6.1).

Timestamps fall in plausible working hours, never on round minutes, and never cluster on the
same second, because each of those is a tell that the world was generated.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import random

DAY = 86400


class WorldClock:
    def __init__(self, t0: int, r: random.Random, tz_offset_h: int = -5):
        self.t0 = int(t0)
        self.r = r
        self.tz = dt.timezone(dt.timedelta(hours=tz_offset_h))
        self._used: set[int] = set()

    def local(self, ts: int) -> dt.datetime:
        return dt.datetime.fromtimestamp(ts, self.tz)

    def at(self, days_ago: float, *, business: bool = True, not_after: int | None = None) -> int:
        """A timestamp about `days_ago` days before T0, in working hours, unique to the second."""
        limit = min(not_after or self.t0, self.t0) - 60
        for _ in range(50):
            day = self.local(self.t0 - int(days_ago * DAY))
            if business and day.weekday() >= 5:
                day -= dt.timedelta(days=day.weekday() - 4)  # move weekends back to Friday
            if business:
                hour = self.r.choices(range(7, 19), weights=[1, 4, 6, 6, 5, 3, 5, 6, 5, 4, 2, 1])[0]
            else:
                hour = self.r.randint(6, 22)
            minute = self.r.randint(0, 59)
            second = self.r.randint(1, 59)
            if second == 0 or (minute % 15 == 0 and self.r.random() < 0.7):
                minute = (minute + self.r.randint(1, 13)) % 60
            ts = int(day.replace(hour=hour, minute=minute, second=second, microsecond=0).timestamp())
            if ts > limit:
                ts = limit - self.r.randint(120, 5400)
            if ts not in self._used:
                self._used.add(ts)
                return ts
        ts = limit - self.r.randint(10_000, 50_000)
        self._used.add(ts)
        return ts

    def after(self, ts: int, min_minutes: int = 4, max_minutes: int = 300) -> int:
        """A later timestamp (a reply), capped before T0."""
        out = ts + self.r.randint(min_minutes * 60, max_minutes * 60) + self.r.randint(1, 59)
        out = min(out, self.t0 - self.r.randint(90, 900))
        while out in self._used:
            out += 1
        self._used.add(out)
        return out

    def rfc2822(self, ts: int) -> str:
        return email.utils.format_datetime(self.local(ts))

    def iso(self, ts: int) -> str:
        return self.local(ts).isoformat(timespec="seconds")

    def date_words(self, ts: int) -> str:
        d = self.local(ts)
        return f"{d.strftime('%A')}, {d.strftime('%B')} {d.day}"

    def short_date(self, ts: int) -> str:
        d = self.local(ts)
        return f"{d.strftime('%b')} {d.day}, {d.year}"
