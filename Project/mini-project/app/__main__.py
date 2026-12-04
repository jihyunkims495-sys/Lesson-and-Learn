"""Start the local application with a PostgreSQL-compatible event loop."""

import argparse

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8015)
    args = parser.parse_args()
    uvicorn.run("app.main:app", host="127.0.0.1", port=args.port, loop="app.runtime:loop_factory")


if __name__ == "__main__":
    main()
