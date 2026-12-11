"""``python -m logsage.demo <batch|stream|list> ...`` (same as ``python -m logsage.demo.generator``)."""

import sys

from logsage.demo.generator import main

sys.exit(main())
