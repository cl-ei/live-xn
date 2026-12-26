import logging
import sys

import uvicorn

from src.config import APP_PORT

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)

if __name__ == "__main__":
    uvicorn.run("src.main:app", host="0.0.0.0", port=APP_PORT, workers=1, reload=False)
