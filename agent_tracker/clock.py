"""The one clock. Every behaviour clock read must use now(); time.time() is for the three real-clock reads only
(log-line stamps, the hook's seq_ns, the .archive collision suffix, R-STO-78)."""
import time
from datetime import datetime

from . import testmode


def real_now():
    """The real wall clock, epoch seconds (use only where the spec says the clock stays real, R-STO-78)."""
    return time.time()


def now():
    """The tracker's clock: `<test dir>/now` in test mode (when readable), else the real clock (R-STO-71/72)."""
    fake = testmode.read_fake_now()
    return real_now() if fake is None else fake


def local_datetime(epoch):
    """A naive datetime in the machine's local zone (`TZ` when set) for an epoch time."""
    return datetime.fromtimestamp(epoch)


def iso_local(epoch):
    """`2026-03-03T05:00:00-05:00`: local ISO 8601 to the second with the zone's offset (R-STO-83)."""
    return datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="seconds")
