from .integrations.etrade.download_options import OUTPUT_DIR, download_options_confirmations, main

__all__ = ["OUTPUT_DIR", "download_options_confirmations", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
