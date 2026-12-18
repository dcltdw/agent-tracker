"""tracker.log: the tracker's messages on standard output, one per line (R-STO-83, Formats "tracker.log").

Each message is printed as `<local time as YYYY-MM-DDTHH:MM:SS> <message>`. The stamp is the real clock even in test mode
(R-STO-78). A message is one line, except `poll failed`, whose traceback follows on further lines.
"""
import sys
import time


def log(message):
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
    try:
        sys.stdout.write("%s %s\n" % (stamp, message.rstrip("\n")))
        sys.stdout.flush()
    except OSError:      # a closed or full log must never end the poll loop
        pass
