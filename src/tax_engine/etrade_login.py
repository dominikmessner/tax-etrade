from .integrations.etrade.login import LOGIN_TIMEOUT_MS, TARGET_URL, login, main

__all__ = ["TARGET_URL", "LOGIN_TIMEOUT_MS", "login", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
