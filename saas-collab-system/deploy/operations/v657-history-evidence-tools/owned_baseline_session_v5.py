"""V5 start-send cutoff and progress-frame guard; original sessions stay intact."""
import datetime
from owned_baseline_session import OwnedBaselineSession as OriginalSession
from native_session import NativeSessionError

def source_start_window(now=None):
    tz=datetime.timezone(datetime.timedelta(hours=8));value=now or datetime.datetime.now(tz)
    if value.tzinfo is None or value.utcoffset()is None:return False
    local=value.astimezone(tz).time()
    return local>=datetime.time(21,15)or local<datetime.time(4,40)

class OwnedBaselineSession(OriginalSession):
    def transport_guard(self):
        # ExecStream calls this immediately before its sole start POST. It is
        # not a drain check: started work keeps the original05:00 end guard.
        return super().transport_guard()is True and source_start_window()is True

    def read_result(self):
        original=self.stream.readline
        def checked_read(limit):
            def check():
                if self.guard()is not True:
                    error=NativeSessionError('source_parent_guard_lost')
                    error.diagnostic=dict(kind='parent_guard_lost',guard_domains=['host_memory','locks','night_window'],read_only=True)
                    raise error
            check();raw=original(limit);check();return raw
        self.stream.readline=checked_read
        try:return super().read_result()
        finally:self.stream.readline=original
