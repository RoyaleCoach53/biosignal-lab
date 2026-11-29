"""Source wrapper for the installable dataset CLI; no data are downloaded by default."""

from biosignal_lab.datasets.cli import main


if __name__ == "__main__":
    raise SystemExit(main())
