from .integrations.etrade.download_rsu import OUTPUT_DIR, download_rsu_confirmations, main

__all__ = ["OUTPUT_DIR", "download_rsu_confirmations", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
