import os

if os.environ.get("VERCEL") == "1":
    from .vercel import *
else:
    from .base import *

    if DEBUG:
        from .local import *
    else:
        from .production import *
