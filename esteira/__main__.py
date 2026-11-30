"""Sobe a API da esteira: `uv run python -m esteira` (http://localhost:8000)."""

import uvicorn

from . import config


def main() -> None:
    uvicorn.run("esteira.api:app", host=config.API_HOST, port=config.API_PORTA)


if __name__ == "__main__":
    main()
