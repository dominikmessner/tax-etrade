from .integrations.etrade.login import LOGIN_TIMEOUT_SECONDS, TARGET_URL, login, main

__all__ = ["TARGET_URL", "LOGIN_TIMEOUT_SECONDS", "login", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
