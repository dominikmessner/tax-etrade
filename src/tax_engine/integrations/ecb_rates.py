"""
ECB Exchange Rate Fetcher.

Fetches USD/EUR exchange rates from the European Central Bank
Statistical Data Warehouse API.
"""

import ssl
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

import certifi

from ..domain.models import InputDataError, StockEvent

RateProvider = Callable[[list[date]], dict[date, Decimal]]


class RateQuotes(dict[date, Decimal]):
    def __init__(self) -> None:
        super().__init__()
        self.provisional_dates: set[date] = set()


class ECBRateFetcher:
    """
    Fetches USD/EUR exchange rates from the European Central Bank.

    Uses the ECB Statistical Data Warehouse API to get official daily rates.
    These are the rates accepted by the Austrian Finanzamt.
    """

    # ECB API endpoint for USD/EUR daily exchange rates
    ECB_API_URL = (
        "https://data-api.ecb.europa.eu/service/data/EXR/D.USD.EUR.SP00.A"
        "?startPeriod={start}&endPeriod={end}&format=structurespecificdata"
    )

    # The ECB publishes rates on TARGET business days only. The longest real
    # gap is a few days (Christmas/New Year), so this window comfortably covers
    # any weekend or holiday when looking for the most recent rate before a date.
    LOOKBACK_DAYS = 14

    # Cache for rates (date -> rate)
    _rate_cache: dict[date, Decimal] = {}

    @classmethod
    def _fetch_rates_for_period(cls, start_date: date, end_date: date) -> dict[date, Decimal]:
        """Fetch rates from ECB API for a date range."""
        url = cls.ECB_API_URL.format(start=start_date.isoformat(), end=end_date.isoformat())

        try:
            ssl_context = ssl.create_default_context(cafile=certifi.where())
            with urllib.request.urlopen(url, timeout=30, context=ssl_context) as response:
                xml_data = response.read()
        except Exception as e:
            raise RuntimeError(f"Failed to fetch ECB rates: {e}") from e

        # Parse the XML response
        root = ET.fromstring(xml_data)

        # ECB uses namespaces in their XML

        rates = {}

        # Find all Obs (observation) elements
        for obs in root.iter():
            if obs.tag.endswith("}Obs") or obs.tag == "Obs":
                time_period = obs.get("TIME_PERIOD")
                obs_value = obs.get("OBS_VALUE")

                if time_period and obs_value:
                    rate_date = date.fromisoformat(time_period)
                    # ECB publishes EUR/USD, we need USD/EUR (inverse)
                    eur_usd_rate = Decimal(obs_value)
                    usd_eur_rate = (Decimal("1") / eur_usd_rate).quantize(
                        Decimal("0.0001"), ROUND_HALF_UP
                    )
                    rates[rate_date] = usd_eur_rate

        return rates

    @classmethod
    def get_rate(cls, target_date: date) -> Decimal:
        """
        Get the USD/EUR exchange rate for a specific date.

        If the target date is a weekend or holiday (no rate published),
        returns the most recent available rate before that date.
        """
        # Check cache first
        if target_date in cls._rate_cache:
            return cls._rate_cache[target_date]

        start_date = target_date - timedelta(days=cls.LOOKBACK_DAYS)
        end_date = target_date

        rates = cls._fetch_rates_for_period(start_date, end_date)
        cls._rate_cache.update(rates)

        # Find the rate for target date or most recent before it
        if target_date in rates:
            return rates[target_date]

        # Find the most recent rate before target date
        available_dates = sorted([d for d in rates if d <= target_date], reverse=True)
        if available_dates:
            closest_date = available_dates[0]
            return rates[closest_date]

        raise ValueError(f"No ECB rate available for or before {target_date}")

    @classmethod
    def get_rates_bulk(cls, dates: list[date], *, check_publication: bool = False) -> RateQuotes:
        """
        Fetch rates for multiple dates efficiently in a single API call.

        With check_publication, flag requested dates newer than the latest
        observation, looking ahead to distinguish historical holidays.
        """
        result = RateQuotes()
        if not dates:
            return result

        min_date = min(dates) - timedelta(days=cls.LOOKBACK_DAYS)
        max_date = max(dates)
        if check_publication:
            lookahead = max(0, min(cls.LOOKBACK_DAYS, (date.today() - max_date).days))
            max_date += timedelta(days=lookahead)

        # Fetch all rates in range
        rates = cls._fetch_rates_for_period(min_date, max_date)
        cls._rate_cache.update(rates)

        # Map each requested date to its rate (or nearest previous)
        sorted_available = sorted(rates.keys())

        for target_date in dates:
            if target_date in rates:
                result[target_date] = rates[target_date]
            else:
                # Find nearest previous date
                for d in reversed(sorted_available):
                    if d <= target_date:
                        result[target_date] = rates[d]
                        if check_publication and target_date > sorted_available[-1]:
                            result.provisional_dates.add(target_date)
                        break
                else:
                    raise ValueError(f"No ECB rate available for or before {target_date}")

        return result

    @classmethod
    def clear_cache(cls) -> None:
        """Clear the rate cache."""
        cls._rate_cache.clear()


def resolve_fx_rates(
    events: list[StockEvent],
    rate_provider: RateProvider | None = None,
) -> list[StockEvent]:
    """Return priced copies without changing the imported transactions."""
    dates = sorted({e.event_date for e in events if e.fx_rate is None})
    rates = (rate_provider or ECBRateFetcher.get_rates_bulk)(dates) if dates else {}
    priced = []
    for event in events:
        rate = event.fx_rate if event.fx_rate is not None else rates.get(event.event_date)
        if rate is None:
            raise InputDataError(f"Missing FX rate for {event.event_date}")
        priced.append(replace(event, fx_rate=rate))
    return priced


def prefetch_ecb_rates(events: list[StockEvent]) -> None:
    """
    Resolve ECB rates for all events that don't have fx_rate specified.

    Makes a single API call for the entire date range and pins the resolved
    rate on each event, so later access to ``price_eur`` never touches the
    network.
    """
    for event, priced in zip(events, resolve_fx_rates(events), strict=True):
        event.set_resolved_fx_rate(priced.resolved_fx_rate)
