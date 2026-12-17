"""Run the SoHBat bot builder with: python -m sohbat"""

import asyncio
import logging

from .app import SoHBatApp
from .config import load_settings


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = load_settings()
    app = SoHBatApp(settings)

    async def run_app() -> None:
        await app.run()

    asyncio.run(run_app())


if __name__ == "__main__":
    main()
