"""Launch SoHBat's long-polling process on hosts such as Render workers.

The hosting service keeps this process running; this file does not implement a
web server or an external self-ping loop.
"""

from sohbat.__main__ import main


if __name__ == "__main__":
    main()
