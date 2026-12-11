"""``python -m error_log_analyzer.demo <batch|stream|list> ...`` (same as ``python -m error_log_analyzer.demo.generator``)."""

import sys

from error_log_analyzer.demo.generator import main

sys.exit(main())
