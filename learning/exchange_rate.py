from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from SkillHub.config import AppOptions

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ExchangeRate:
    currency_code: str
    rate: Decimal


@dataclass(frozen=True)
class ExchangeRateLookup:
    rate: ExchangeRate | None
    should_cache: bool


class InMemoryExchangeCache:
    def __init__(self, max_size: int = 100):
        self._max_size = max_size
        self._entries = {}
        self._lock = threading.Lock()

    def get(self, key: str):
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return False, None
            expires_at, value = entry
            if expires_at <= now:
                del self._entries[key]
                return False, None
            return True, value

    def set(self, key: str, value, ttl_seconds: float) -> None:
        expires_at = time.monotonic() + ttl_seconds
        with self._lock:
            if key not in self._entries and len(self._entries) >= self._max_size:
                oldest_key = next(iter(self._entries))
                del self._entries[oldest_key]
            self._entries[key] = (expires_at, value)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


class NbuExchangeRateClient:
    def __init__(
        self,
        base_url: str | None = None,
        timeout_seconds: float | None = None,
        cache: InMemoryExchangeCache | None = None,
        positive_ttl_minutes: int | None = None,
        negative_ttl_minutes: int | None = None,
    ):
        self.base_url = (base_url or AppOptions.EXCHANGE_API_BASE_URL).rstrip("/")
        self.timeout_seconds = (
            timeout_seconds if timeout_seconds is not None else AppOptions.EXCHANGE_API_TIMEOUT_SECONDS
        )
        self.cache = cache if cache is not None else InMemoryExchangeCache(max_size=AppOptions.EXCHANGE_CACHE_SIZE)
        self.positive_ttl_minutes = (
            positive_ttl_minutes if positive_ttl_minutes is not None else AppOptions.EXCHANGE_CACHE_MINUTES
        )
        self.negative_ttl_minutes = (
            negative_ttl_minutes if negative_ttl_minutes is not None else AppOptions.EXCHANGE_NEGATIVE_CACHE_MINUTES
        )

    @staticmethod
    def normalize_code(currency_code: str | None) -> str:
        return (currency_code or "").strip().upper()

    def get_rate(self, currency_code: str = "USD") -> ExchangeRate | None:
        normalized = self.normalize_code(currency_code)
        if not normalized:
            return None

        found, cached_value = self.cache.get(normalized)
        if found:
            return cached_value

        lookup = self._request_rate(normalized)
        if lookup.should_cache:
            ttl_minutes = self.positive_ttl_minutes if lookup.rate is not None else self.negative_ttl_minutes
            self.cache.set(normalized, lookup.rate, ttl_minutes * 60)
        return lookup.rate

    def _build_request_url(self, currency_code: str) -> str:
        query = urllib.parse.urlencode({"valcode": currency_code})
        return f"{self.base_url}/NBUStatService/v1/statdirectory/exchange?{query}&json"

    def _request_rate(self, currency_code: str) -> ExchangeRateLookup:
        req = urllib.request.Request(
            self._build_request_url(currency_code),
            headers={"User-Agent": "SkillHub/1.0", "Accept": "application/json"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                raw_body = resp.read().decode("utf-8")
                payload = json.loads(raw_body)
        except urllib.error.HTTPError as exc:
            logger.warning("NBU exchange rate API returned HTTP %s.", exc.code)
            return ExchangeRateLookup(None, False)
        except (urllib.error.URLError, TimeoutError, OSError):
            logger.warning("NBU exchange rate request failed because the remote service was unavailable.")
            return ExchangeRateLookup(None, False)
        except (ValueError, json.JSONDecodeError):
            logger.warning("NBU exchange rate API returned an invalid response.")
            return ExchangeRateLookup(None, False)

        if not isinstance(payload, list):
            return ExchangeRateLookup(None, False)

        if len(payload) == 0:
            return ExchangeRateLookup(None, True)

        first = payload[0]
        if not isinstance(first, dict) or first.get("rate") is None:
            return ExchangeRateLookup(None, False)

        try:
            rate_value = Decimal(str(first["rate"]))
        except (InvalidOperation, ValueError):
            return ExchangeRateLookup(None, False)

        if rate_value <= 0:
            return ExchangeRateLookup(None, False)

        return ExchangeRateLookup(ExchangeRate(currency_code=currency_code, rate=rate_value), True)


exchange_rate_client = NbuExchangeRateClient()
