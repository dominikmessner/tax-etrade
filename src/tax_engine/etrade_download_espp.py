from .integrations.etrade.download_espp import (
    DOWNLOAD_DIR,
    TARGET_FILENAME,
    backup_existing_file,
    download_benefit_history,
    main,
)

__all__ = [
    "DOWNLOAD_DIR",
    "TARGET_FILENAME",
    "backup_existing_file",
    "download_benefit_history",
    "main",
]

if __name__ == "__main__":
    raise SystemExit(main())
