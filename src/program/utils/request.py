from __future__ import annotations

import json
import random
import ssl
import threading
import time
from collections.abc import Generator, Mapping
from contextlib import closing
from datetime import datetime
from email.utils import parsedate_to_datetime
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import urlparse

import httpx
import requests
from loguru import logger
from lxml import etree


class TokenBucket:
    """
    Token bucket for rate limiting (thread-safe).

    Attributes:
        name (str|None): Optional identifier (e.g., host) for trace logging.
        rate (float): Tokens per second.
        capacity (float): Maximum number of tokens in the bucket.
        tokens (float): Current number of tokens (float for precision).
        last_refill (float): Timestamp of last refill (monotonic seconds).
    """

    def __init__(
        self,
        rate: float,
        capacity: float,
        name: str | None = None,
        parent: TokenBucket | None = None,
        parent_min_reserve: float = 0.0,
    ):
        """Initialize the token bucket."""

        self.name = name
        self.rate: float = float(rate)
        self.capacity: float = float(capacity)
        self.tokens: float = float(capacity)
        self.last_refill: float = time.monotonic()
        self._blocked_until: float = 0.0
        self._parent = parent
        self._parent_min_reserve = max(0.0, float(parent_min_reserve))
        self._lock = threading.Lock()

    def _refill(self, now: float | None = None) -> None:
        """Refill tokens based on elapsed time. Caller must hold the lock."""

        if now is None:
            now = time.monotonic()

        if now <= self._blocked_until:
            return

        effective_start = max(self.last_refill, self._blocked_until)
        elapsed = now - effective_start

        if elapsed <= 0:
            return

        self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
        self.last_refill = now

    def penalize(self, delay_seconds: float) -> None:
        """Drain burst tokens and pause token issuance after an upstream 429."""
        delay = max(0.0, float(delay_seconds))

        with self._lock:
            now = time.monotonic()
            if delay > 0.0:
                blocked_until = now + delay
                self._blocked_until = max(self._blocked_until, blocked_until)
                self.last_refill = max(self.last_refill, self._blocked_until)
            else:
                self.last_refill = max(self.last_refill, now)
            self.tokens = 0.0

    def consume(self, tokens: int = 1) -> bool:
        """Attempt to consume tokens atomically; returns True if successful."""

        need = float(tokens)

        with self._lock:
            now = time.monotonic()
            if now < self._blocked_until:
                return False

            self._refill(now)

            if self.tokens >= need:
                self.tokens -= need

                return True

            return False

    def refund(self, tokens: int = 1) -> None:
        """Refund previously acquired tokens, capped at bucket capacity."""
        amount = max(0.0, float(tokens))
        if amount == 0:
            return

        with self._lock:
            now = time.monotonic()
            if now < self._blocked_until:
                return
            self._refill(now)
            self.tokens = min(self.capacity, self.tokens + amount)

    def wait(
        self,
        tokens: int = 1,
        deadline: float | None = None,
        reserve: float = 0.0,
    ) -> bool:
        """
        Block until enough tokens are available (respecting optional reserve and parent
        shared quota), or until deadline expires. Uses precise sleep based on deficit/rate,
        releasing the lock during sleep so other threads can progress.

        Returns:
            True if tokens were acquired, False if deadline expired.
        """

        if self._parent is not None:
            if not self._parent.wait(
                tokens=tokens,
                deadline=deadline,
                reserve=self._parent_min_reserve,
            ):
                return False
            if not self._wait_local(tokens=tokens, deadline=deadline, reserve=reserve):
                self._parent.refund(tokens)
                return False
            return True

        return self._wait_local(tokens=tokens, deadline=deadline, reserve=reserve)

    def _wait_local(
        self,
        tokens: int = 1,
        deadline: float | None = None,
        reserve: float = 0.0,
    ) -> bool:
        need = float(tokens)
        required_floor = max(0.0, float(reserve)) + need

        while True:
            with self._lock:
                now = time.monotonic()
                if deadline is not None and now >= deadline:
                    return False

                if now < self._blocked_until:
                    sleep_for = self._blocked_until - now
                else:
                    self._refill(now)

                    # Tolerance of 1e-9 absorbs float rounding noise (e.g. 0.9999999999999432 vs 1.0)
                    if self.tokens >= required_floor - 1e-9:
                        self.tokens = max(0.0, self.tokens - need)
                        return True

                    # Compute exact time to wait for next available tokens above reserve
                    deficit = max(0.0, required_floor - self.tokens)
                    sleep_for = deficit / self.rate if self.rate > 0 else 0.05
                    # Ensure minimum sleep duration to prevent sub-microsecond busy-wait loops from float rounding
                    sleep_for = max(sleep_for, 0.001)

                if deadline is not None:
                    remaining = deadline - now
                    if remaining <= 0:
                        return False
                    sleep_for = min(sleep_for, remaining)

                if self.name:
                    logger.trace(
                        "Rate limit sleep: host={} sleep={:.3f}s deficit={:.3f} rate={:.3f} tokens={:.3f}/{:.0f}",
                        self.name,
                        sleep_for,
                        max(0.0, required_floor - self.tokens),
                        self.rate,
                        self.tokens,
                        self.capacity,
                    )

            # Release lock while sleeping to allow other threads to make progress
            time.sleep(sleep_for)
            if deadline is not None and time.monotonic() >= deadline:
                with self._lock:
                    now = time.monotonic()
                    if now < self._blocked_until:
                        return False
                    self._refill(now)
                    if self.tokens >= required_floor - 1e-9:
                        self.tokens = max(0.0, self.tokens - need)
                        return True
                    return False


class OperationDeadlineExceeded(requests.exceptions.Timeout):
    """Raised when an operation exceeds its configured end-to-end deadline."""

    def __init__(self, message: str = "Operation deadline exceeded"):
        super().__init__(message)


class CircuitBreakerOpen(RuntimeError):
    """Raised when a circuit breaker is OPEN and requests should fail fast."""

    def __init__(self, name: str, retry_after_seconds: float | None = None):
        super().__init__(f"Circuit breaker OPEN for {name}")
        self.name = name
        self.retry_after_seconds = retry_after_seconds


class CircuitBreaker:
    """Thread-safe per-domain circuit breaker with a single half-open probe."""

    def __init__(
        self,
        failure_threshold: int = 5,
        recovery_time: int = 30,
        name: str = "unknown",
        failure_window: float | None = None,
    ):
        self.failure_threshold = failure_threshold
        self.recovery_time = recovery_time
        self.failure_window = (
            float(failure_window)
            if failure_window is not None
            else max(60.0, float(recovery_time) * 2.0)
        )
        self.failures = 0
        self.last_failure_time: float | None = None
        self.state = "CLOSED"
        self.name = name
        self._lock = threading.Lock()
        self._generation = 0
        self._probe_active = False
        self._closed_successes = 0

    def check_available(self) -> None:
        """Fail fast for unavailable states without reserving a probe permit."""
        blocked = False
        retry_after: float | None = None
        with self._lock:
            if self.state == "OPEN":
                elapsed = (
                    time.monotonic() - self.last_failure_time
                    if self.last_failure_time is not None
                    else self.recovery_time + 1
                )
                if elapsed <= self.recovery_time:
                    blocked = True
                    retry_after = max(0.0, self.recovery_time - elapsed)
            elif self.state == "HALF_OPEN" and self._probe_active:
                blocked = True

        if blocked:
            logger.debug(f"Breaker for {self.name} OPEN (fail-fast)")
            raise CircuitBreakerOpen(self.name, retry_after_seconds=retry_after)

    def before_request(self) -> tuple[int, bool]:
        """Atomically return a generation permit, or fail fast while OPEN/probing."""
        log_message: str | None = None
        blocked = False
        retry_after: float | None = None
        permit: tuple[int, bool] | None = None
        with self._lock:
            if self.state == "OPEN":
                elapsed = (
                    time.monotonic() - self.last_failure_time
                    if self.last_failure_time is not None
                    else self.recovery_time + 1
                )
                if elapsed <= self.recovery_time:
                    blocked = True
                    retry_after = max(0.0, self.recovery_time - elapsed)
                else:
                    self.state = "HALF_OPEN"
                    self._generation += 1
                    self._probe_active = True
                    log_message = "probe"
                    permit = (self._generation, True)
            elif self.state == "HALF_OPEN":
                if self._probe_active:
                    # Keep the existing no-retry-after contract; callers use their
                    # established fallback cooldown when another probe is in flight.
                    blocked = True
                else:
                    self._probe_active = True
                    permit = (self._generation, True)
            else:
                permit = (self._generation, False)

        if log_message == "probe":
            logger.debug(f"Breaker for {self.name} HALF_OPEN (probe)")
        if blocked:
            logger.debug(f"Breaker for {self.name} OPEN (fail-fast)")
            raise CircuitBreakerOpen(self.name, retry_after_seconds=retry_after)
        assert permit is not None
        return permit

    def after_request(
        self, success: bool, permit: tuple[int, bool] | None = None
    ) -> None:
        """Record a terminal outcome, ignoring results from stale generations."""
        opened = False
        reset = False
        with self._lock:
            now = time.monotonic()
            if permit is not None:
                generation, is_probe = permit
                if generation != self._generation:
                    return
                if is_probe:
                    if not self._probe_active or self.state != "HALF_OPEN":
                        return
                    self._probe_active = False
                    if success:
                        self._reset_locked()
                        reset = True
                    else:
                        self.failures = max(self.failure_threshold, self.failures + 1)
                        self.last_failure_time = now
                        self._closed_successes = 0
                        self.state = "OPEN"
                        self._generation += 1
                        opened = True
                elif self.state != "CLOSED":
                    return
                else:
                    opened = self._record_closed_outcome_locked(success, now)
            elif success:
                # Preserve legacy direct-call behavior for callers without permits.
                if self.state in ("HALF_OPEN", "OPEN"):
                    self._reset_locked()
                    reset = True
                elif self.state == "CLOSED":
                    self._record_closed_outcome_locked(True, now)
            elif self.state == "CLOSED":
                opened = self._record_closed_outcome_locked(False, now)
            else:
                self.failures += 1
                self.last_failure_time = now
                self._closed_successes = 0
                if self.failures >= self.failure_threshold:
                    self.state = "OPEN"
                    self._generation += 1
                    opened = True

        if opened:
            logger.warning(f"Circuit breaker tripped to OPEN for {self.name}")
        elif reset:
            logger.info(f"Circuit breaker reset to CLOSED for {self.name}")

    def _record_closed_outcome_locked(self, success: bool, now: float) -> bool:
        """Update CLOSED failure window/streak counters. Caller must hold _lock."""
        if not success:
            if (
                self.last_failure_time is not None
                and (now - self.last_failure_time) > self.failure_window
            ):
                self.failures = 0
            self._closed_successes = 0
            self.failures += 1
            self.last_failure_time = now
            if self.failures >= self.failure_threshold:
                self.state = "OPEN"
                self._generation += 1
                return True
            return False

        if self.failures > 0:
            if (
                self.last_failure_time is not None
                and (now - self.last_failure_time) > self.failure_window
            ):
                self.failures = 0
                self.last_failure_time = None
                self._closed_successes = 0
            else:
                self._closed_successes += 1
                if self._closed_successes >= self.failure_threshold:
                    self.failures = 0
                    self.last_failure_time = None
                    self._closed_successes = 0
        return False

    def _reset_locked(self) -> None:
        self.failures = 0
        self.state = "CLOSED"
        self.last_failure_time = None
        self._probe_active = False
        self._closed_successes = 0
        self._generation += 1


class SmartResponse(requests.Response):
    """
    SmartResponse automatically parses JSON/XML/RSS responses into dot-notation objects.

    Attributes:
        _cached_data: Cached parsed data.
    """

    _cached_data: SimpleNamespace | dict[str, Any] | None = None

    @property
    def data(self):
        """
        Lazily parse the response content into a SimpleNamespace object.

        Returns:
            "SimpleNamespace" or dict: Parsed response data.
        """

        if self._cached_data is not None:
            return self._cached_data

        content_type = self.headers.get("Content-Type", "")

        if not content_type or self.content == b"":
            self._cached_data = {}

            return self._cached_data

        try:
            if "application/json" in content_type:
                self._cached_data = json.loads(
                    self.content, object_hook=lambda d: SimpleNamespace(**d)
                )
            elif (
                "application/xml" in content_type
                or "text/xml" in content_type
                or "application/rss+xml" in content_type
                or "application/atom+xml" in content_type
            ):
                self._cached_data = self._xml_to_simplenamespace(
                    self.content.decode("utf-8")
                )
            else:
                self._cached_data = {}
        except Exception as e:
            logger.error(f"Failed to parse response content: {e}", exc_info=True)
            self._cached_data = {}

        return self._cached_data

    def _xml_to_simplenamespace(self, xml_string: str) -> SimpleNamespace:
        """
        Convert XML string to SimpleNamespace object.

        Args:
            xml_string (str): XML content.

        Returns:
            SimpleNamespace: Parsed XML.
        """

        from io import BytesIO

        # Use an event-driven parser to prevent loading the entire DOM into memory
        context = etree.iterparse(
            BytesIO(xml_string.encode("utf-8")), events=("start", "end")
        )
        _, root_elem = next(context)  # Get the root element

        # Push the root element onto the stack so it collects its children
        stack: list[tuple[Any, dict[str, Any]]] = [(root_elem, {})]

        ns: SimpleNamespace | None = None
        for event, elem in context:
            if event == "start":
                stack.append((elem, {}))
            elif event == "end":
                elem_tag = str(elem.tag)
                elem_text = elem.text
                elem_attrib = {k: v for k, v in elem.attrib.items()}

                # Pop the current element's tracking state
                _, current_children = stack.pop() if stack else (elem, {})

                # Create the namespace for the current element
                ns = SimpleNamespace(
                    {
                        **elem_attrib,
                        **current_children,
                    },
                    text=elem_text,
                )

                if stack:
                    # Attach to parent
                    _, parent_children = stack[-1]
                    parent_children[elem_tag] = ns

                # Free memory: clear the Element tree references
                elem.clear()

                # Also eliminate empty references from preceding siblings
                parent = elem.getparent()
                if parent is not None:
                    while elem.getprevious() is not None:
                        del parent[0]

        # Build the root namespace from whatever children were collected
        if stack:
            root_elem_ref, root_children = stack[0]
            root_attrib = (
                {k: v for k, v in root_elem_ref.attrib.items()}
                if root_elem_ref.attrib
                else {}
            )
            return SimpleNamespace(
                {**root_attrib, **root_children},
                text=root_elem_ref.text,
            )
        return ns if ns is not None else SimpleNamespace()


# Cap Retry-After / backoff sleeps so a hostile or misconfigured upstream
# cannot park a ThreadPoolExecutor worker for minutes.
MAX_RETRY_AFTER_SECONDS = 30.0


class SmartSession:
    """
    SmartSession adds automatic SmartResponse wrapping, rate limiting, circuit breaker, proxies, and retries.

    Attributes:
        base_url (str): Optional base URL; relative request URLs will be resolved against this.
        rate_limits (dict): Optional per-domain rate limits, e.g., {"api.example.com": {"rate": 1, "capacity": 5}}.
        proxies (dict): Optional dictionary of HTTP/HTTPS proxies.
        retries (int): Number of retries for failed requests.
        backoff_factor (float): Backoff factor for retries.
        response_class (type): Response class to wrap requests.
        limiters (dict): Per-domain TokenBucket instances.
        breakers (dict): Per-domain CircuitBreaker instances.
        headers (dict): Default headers applied to all requests (requests-compatible attribute).
    """

    response_class = SmartResponse

    def __init__(
        self,
        base_url: str | None = None,
        rate_limits: Mapping[str, Mapping[str, float | int]] | None = None,
        proxies: dict[str, str] | None = None,
        retries: int = 3,
        backoff_factor: float = 0.3,
        pace_retries: bool = False,
    ):
        """
        Initialize SmartSession.

        Args:
            base_url (str): Optional base URL; relative request URLs will be resolved against this.
            rate_limits (dict): Optional per-domain rate limits, e.g., {"api.example.com": {"rate": 1, "capacity": 5}}.
            proxies (dict): Optional dictionary of HTTP/HTTPS proxies.
            retries (int): Number of retries for failed requests.
            backoff_factor (float): Backoff factor for retries.
        """

        # Tuned for higher concurrency and longer keep-alive to reduce reconnect overhead
        self._limits = httpx.Limits(
            max_connections=200,
            max_keepalive_connections=100,
            keepalive_expiry=60.0,
        )

        self._timeout = httpx.Timeout(
            connect=5.0,
            read=30.0,
            write=10.0,
            pool=5.0,
        )

        # Reuse a single SSLContext per session to enable TLS session resumption and avoid repeated CA setup
        self._ssl_context = ssl.create_default_context()

        mounts = None

        if proxies:
            http_proxy = (
                proxies.get("http") or proxies.get("all") or proxies.get("all://")
            )
            https_proxy = proxies.get("https") or http_proxy
            transports = dict[str, Any]()

            if http_proxy:
                transports["http://"] = httpx.HTTPTransport(proxy=http_proxy)

            if https_proxy:
                transports["https://"] = httpx.HTTPTransport(proxy=https_proxy)

            if transports:
                mounts = transports

        self._client = httpx.Client(
            http2=True,
            limits=self._limits,
            timeout=self._timeout,
            verify=self._ssl_context,
            cert=None,
            mounts=mounts or None,
        )

        self.base_url = base_url.rstrip("/") if base_url else None
        self.limiters = dict[str, TokenBucket]()
        self.breakers = dict[str, CircuitBreaker]()
        self.retries = int(retries)
        self.backoff_factor = float(backoff_factor)
        self._pace_retries = bool(pace_retries)

        # requests-compatible attributes that callers may set
        self.proxies = proxies or {}
        self.headers = dict[str, str]()
        self.auth = None
        self.cookies = None

        if rate_limits:
            for domain, cfg in rate_limits.items():
                self.limiters[domain] = TokenBucket(
                    rate=cfg.get("rate", 1),
                    capacity=cfg.get("capacity", 5),
                    name=domain,
                )
                self.breakers[domain] = CircuitBreaker(name=domain)

    # --- public API ---
    def request(
        self,
        method: str,
        url: str,
        operation_deadline: float | None = None,
        **kwargs: Any,
    ) -> SmartResponse:
        """
        Make a request with automatic SmartResponse, rate limiting, and circuit breaker.

        Args:
            method (str): HTTP method.
            url (str): Request URL (relative or absolute).
            operation_deadline (float | None): Optional monotonic timestamp representing
                the outer end-to-end deadline. If expired, raises OperationDeadlineExceeded.
            **kwargs: Additional requests-compatible parameters.

        Returns:
            SmartResponse: Parsed response object.
        """

        if operation_deadline is not None and time.monotonic() >= operation_deadline:
            raise OperationDeadlineExceeded(
                "Operation deadline exceeded prior to request dispatch"
            )

        if self.base_url and not url.lower().startswith(("http://", "https://")):
            url = f"{self.base_url}/{url.lstrip('/')}"

        parsed = urlparse(url)
        domain = parsed.hostname.lower() if parsed.hostname else ""

        breaker = self.breakers.get(domain)
        if breaker:
            breaker.check_available()
        limiter = self.limiters.get(domain)
        limiter_token_acquired = False

        if limiter:
            if operation_deadline is not None:
                limiter_token_acquired = limiter.wait(deadline=operation_deadline)
                if not limiter_token_acquired:
                    raise OperationDeadlineExceeded(
                        f"Operation deadline exceeded waiting for rate limiter token for {domain}"
                    )
            else:
                limiter.wait()
                limiter_token_acquired = True

        base_headers = dict(self.headers)
        req_headers = kwargs.pop("headers", {})

        if req_headers:
            base_headers.update(req_headers)

        headers = base_headers
        kwargs["headers"] = headers

        # Redirect behavior: requests follows redirects by default on GET; emulate broadly
        follow_redirects = kwargs.pop("allow_redirects", True)

        # Streaming: if stream=True, defer reading content; propagate to httpx
        stream = bool(kwargs.pop("stream", False))

        # Timeout mapping (requests allows float/tuple). httpx accepts Timeout or float seconds.
        timeout_kw = kwargs.pop("timeout", None)

        if isinstance(timeout_kw, (int, float)):
            req_timeout = httpx.Timeout(timeout_kw)
        elif isinstance(timeout_kw, httpx.Timeout):
            req_timeout = timeout_kw
        else:
            req_timeout = self._client.timeout

        # Security/auth params (per-request verify/cert not supported by httpx; use client-level)
        kwargs.pop("verify", None)
        kwargs.pop("cert", None)

        auth = kwargs.pop("auth", self.auth)
        cookies = kwargs.pop("cookies", self.cookies)

        # Per-request proxies: requests supports this, httpx (version here) does not on request(); emulate via a temporary Client
        per_request_proxies = kwargs.pop("proxies", None)

        # Choose client: default to session client; build a temporary client if per-request proxies specified
        client = self._client
        per_request_client_factory = None
        tmp_client = None

        if per_request_proxies:
            mounts = None

            try:
                http_proxy = (
                    per_request_proxies.get("http")
                    or per_request_proxies.get("all")
                    or per_request_proxies.get("all://")
                )
                https_proxy = per_request_proxies.get("https") or http_proxy
                transports = dict[str, Any]()

                if http_proxy:
                    transports["http://"] = httpx.HTTPTransport(proxy=http_proxy)

                if https_proxy:
                    transports["https://"] = httpx.HTTPTransport(proxy=https_proxy)

                if transports:
                    mounts = transports
            except Exception:
                mounts = None

            # Prefer context manager when not streaming; for streaming we will hand off client closure to resp.close
            if not stream:

                def _make_client():
                    return httpx.Client(
                        http2=True,
                        limits=self._limits,
                        timeout=self._timeout,
                        verify=self._ssl_context,
                        cert=None,
                        mounts=mounts or None,
                    )

                per_request_client_factory = _make_client
            else:
                tmp_client = httpx.Client(
                    http2=True,
                    limits=self._limits,
                    timeout=self._timeout,
                    verify=self._ssl_context,
                    cert=None,
                    mounts=mounts or None,
                )
                client = tmp_client

        # Helper to run the request attempt loop with a given client
        permit: tuple[int, bool] | None = None
        permit_recorded = False

        def finish(success: bool) -> None:
            nonlocal permit_recorded
            if breaker and not permit_recorded and permit is not None:
                breaker.after_request(success, permit)
                permit_recorded = True

        def _run_with_client(active_client: httpx.Client) -> SmartResponse:
            nonlocal permit, tmp_client, limiter_token_acquired
            try:
                permit = breaker.before_request() if breaker else None
            except CircuitBreakerOpen:
                if limiter and limiter_token_acquired:
                    limiter.refund()
                    limiter_token_acquired = False
                raise
            attempt = 0

            while True:
                attempt += 1
                if attempt > 1 and self._pace_retries and limiter is not None:
                    if operation_deadline is not None:
                        if not limiter.wait(deadline=operation_deadline):
                            finish(False)
                            raise OperationDeadlineExceeded(
                                f"Operation deadline exceeded waiting for retry rate limiter token for {domain}"
                            )
                    else:
                        limiter.wait()

                if operation_deadline is not None:
                    remaining_time = operation_deadline - time.monotonic()
                    if remaining_time <= 0:
                        finish(False)
                        raise OperationDeadlineExceeded(
                            "Operation deadline exceeded during retry loop"
                        )
                else:
                    remaining_time = None

                # Clamp request timeout so this attempt cannot block past the parent budget
                if remaining_time is not None:
                    effective_timeout = httpx.Timeout(
                        connect=min(
                            req_timeout.connect or 5.0, max(0.001, remaining_time)
                        ),
                        read=min(req_timeout.read or 30.0, max(0.001, remaining_time)),
                        write=min(
                            req_timeout.write or 10.0, max(0.001, remaining_time)
                        ),
                        pool=min(req_timeout.pool or 5.0, max(0.001, remaining_time)),
                    )
                else:
                    effective_timeout = req_timeout

                try:
                    if stream:
                        # For streaming, build request and send with stream=True to avoid pre-reading body
                        # Ensure cookies are represented via header if provided
                        if cookies:
                            headers.setdefault(
                                "Cookie",
                                "; ".join(f"{k}={v}" for k, v in cookies.items()),
                            )

                        req = active_client.build_request(
                            method.upper(),
                            url,
                            headers=headers,
                            params=kwargs.get("params"),
                            data=kwargs.get("data"),
                            json=kwargs.get("json"),
                            files=kwargs.get("files"),
                            content=kwargs.get("content"),
                            timeout=effective_timeout,
                        )

                        hx_resp = active_client.send(
                            req,
                            stream=True,
                            auth=auth,
                            follow_redirects=follow_redirects,
                        )
                    else:
                        hx_resp = active_client.request(
                            method.upper(),
                            url,
                            follow_redirects=follow_redirects,
                            timeout=effective_timeout,
                            auth=auth,
                            cookies=cookies,
                            **{k: v for k, v in kwargs.items()},
                        )

                    # Retry on status codes
                    if hx_resp.status_code == 429 or 500 <= hx_resp.status_code < 600:
                        delay = self._compute_retry_delay(hx_resp, attempt)
                        if hx_resp.status_code == 429 and limiter is not None:
                            limiter.penalize(delay)

                        if attempt <= self.retries:
                            try:
                                if operation_deadline is not None:
                                    remaining_sleep = (
                                        operation_deadline - time.monotonic()
                                    )
                                    if remaining_sleep <= 0:
                                        finish(False)
                                        raise OperationDeadlineExceeded(
                                            f"Operation deadline exceeded before status retry sleep (delay={delay:.2f}s)"
                                        )
                                    if delay > remaining_sleep:
                                        time.sleep(remaining_sleep)
                                        finish(False)
                                        raise OperationDeadlineExceeded(
                                            f"Operation deadline exceeded during status retry sleep (needed={delay:.2f}s, remaining={remaining_sleep:.2f}s)"
                                        )
                                time.sleep(delay)
                            finally:
                                hx_resp.close()
                            continue

                    response = self._to_smart_response(hx_resp, url, stream=stream)

                    # If we used a temporary client for per-request proxies, ensure it closes appropriately
                    if tmp_client is not None:
                        if stream:
                            orig_close = hx_resp.close
                            owned_client = tmp_client

                            def _close():
                                try:
                                    orig_close()
                                finally:
                                    try:
                                        owned_client.close()
                                    except Exception:
                                        pass

                            response.close = _close

                            # Prevent outer finally from closing the client prematurely
                            tmp_client = None
                        else:
                            # Non-streaming: active content is read; defer closing to outer finally or context manager
                            pass

                    success_for_breaker = not (
                        response.status_code == 429 or 500 <= response.status_code < 600
                    )
                    finish(success_for_breaker)
                    return response

                except httpx.TimeoutException as e:
                    if (
                        operation_deadline is not None
                        and time.monotonic() >= operation_deadline
                    ):
                        finish(False)
                        raise OperationDeadlineExceeded(
                            "Operation deadline exceeded on timeout"
                        ) from e

                    if attempt <= self.retries:
                        backoff = self._backoff(attempt)
                        if operation_deadline is not None:
                            rem = operation_deadline - time.monotonic()
                            if rem <= 0:
                                finish(False)
                                raise OperationDeadlineExceeded(
                                    "Operation deadline exceeded before backoff sleep"
                                ) from e
                            if backoff > rem:
                                time.sleep(rem)
                                finish(False)
                                raise OperationDeadlineExceeded(
                                    "Operation deadline exceeded during backoff sleep"
                                ) from e
                        time.sleep(backoff)
                        continue

                    finish(False)
                    self._raise_requests_timeout(e)
                except httpx.RequestError as e:
                    if (
                        operation_deadline is not None
                        and time.monotonic() >= operation_deadline
                    ):
                        finish(False)
                        raise OperationDeadlineExceeded(
                            "Operation deadline exceeded on request error"
                        ) from e

                    if attempt <= self.retries:
                        backoff = self._backoff(attempt)
                        if operation_deadline is not None:
                            rem = operation_deadline - time.monotonic()
                            if rem <= 0:
                                finish(False)
                                raise OperationDeadlineExceeded(
                                    "Operation deadline exceeded before backoff sleep"
                                ) from e
                            if backoff > rem:
                                time.sleep(rem)
                                finish(False)
                                raise OperationDeadlineExceeded(
                                    "Operation deadline exceeded during backoff sleep"
                                ) from e
                        time.sleep(backoff)
                        continue

                    finish(False)
                    self._raise_requests_connection(e)
                except Exception:
                    finish(False)
                    raise

        try:
            if per_request_client_factory is not None:
                # Use context manager so the client is always closed
                with closing(per_request_client_factory()) as pr_client:
                    return _run_with_client(pr_client)
            elif tmp_client is not None:
                try:
                    return _run_with_client(tmp_client)
                finally:
                    # Close tmp_client if still owned here (not handed off for streaming)
                    try:
                        tmp_client.close()
                    except Exception:
                        pass
            else:
                return _run_with_client(client)
        except BaseException:
            finish(False)
            raise

    def get(
        self, url: str, operation_deadline: float | None = None, **kwargs: Any
    ) -> SmartResponse:
        return self.request("GET", url, operation_deadline=operation_deadline, **kwargs)

    def post(
        self, url: str, operation_deadline: float | None = None, **kwargs: Any
    ) -> SmartResponse:
        return self.request(
            "POST", url, operation_deadline=operation_deadline, **kwargs
        )

    def put(
        self, url: str, operation_deadline: float | None = None, **kwargs: Any
    ) -> SmartResponse:
        return self.request("PUT", url, operation_deadline=operation_deadline, **kwargs)

    def delete(
        self, url: str, operation_deadline: float | None = None, **kwargs: Any
    ) -> SmartResponse:
        return self.request(
            "DELETE", url, operation_deadline=operation_deadline, **kwargs
        )

    def patch(
        self, url: str, operation_deadline: float | None = None, **kwargs: Any
    ) -> SmartResponse:
        return self.request(
            "PATCH", url, operation_deadline=operation_deadline, **kwargs
        )

    def head(
        self, url: str, operation_deadline: float | None = None, **kwargs: Any
    ) -> SmartResponse:
        return self.request(
            "HEAD", url, operation_deadline=operation_deadline, **kwargs
        )

    def options(
        self, url: str, operation_deadline: float | None = None, **kwargs: Any
    ) -> SmartResponse:
        return self.request(
            "OPTIONS", url, operation_deadline=operation_deadline, **kwargs
        )

    def close(self):
        try:
            self._client.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any):
        self.close()

    # --- helpers ---
    def _to_smart_response(
        self,
        httpx_response: httpx.Response,
        url: str,
        stream: bool = False,
    ) -> SmartResponse:
        """
        Convert httpx.Response to a SmartResponse (requests.Response subclass).

        If stream is True, avoid pre-reading content and provide lazy access via .content/.iter_content.
        """

        r = requests.Response()
        r.status_code = httpx_response.status_code

        if stream:
            # Do not pre-read body; let .content or .iter_content consume it on demand
            r._content = None  # type: ignore[attr-defined] # pyright: ignore[reportPrivateUsage] # requests will read from r.raw when content accessed

            class _RawAdapter:
                def __init__(self, resp: httpx.Response):
                    self._resp = resp

                def read(self, *args: tuple[Any, ...], **kwargs: dict[str, Any]):
                    # Read full body on-demand; httpx buffers efficiently
                    return self._resp.read()

                def close(self):
                    try:
                        self._resp.close()
                    except Exception:
                        pass

            r.raw = _RawAdapter(httpx_response)

            # Provide iter_content similar to requests
            def _iter_content(
                chunk_size: int | None = 8192,
                decode_unicode: bool = False,
            ) -> Generator[bytes]:
                yield from httpx_response.iter_bytes(chunk_size=chunk_size)

            r.iter_content = _iter_content

            # Ensure context manager closes underlying response
            r.close = httpx_response.close
        else:
            # Non-streaming: read content now and release the connection promptly.
            # Extract ALL needed values before closing/deleting to free httpx's
            # internal decoder buffers (ByteChunkedDecoder._buffer) which otherwise
            # hold a second copy of every response body in memory.
            content = httpx_response.content or b""
            headers = dict(httpx_response.headers)
            req_url = str(httpx_response.request.url)
            reason = httpx_response.reason_phrase
            encoding = httpx_response.encoding

            try:
                httpx_response.close()
            except Exception:
                pass

            # Break all references to httpx internals so GC can free decoder buffers
            del httpx_response

            r._content = content  # type: ignore[attr-defined] # pyright: ignore[reportPrivateUsage]

            try:
                r.headers.update(headers)
            except Exception:
                pass

            r.url = req_url
            r.reason = reason

            if encoding:
                r.encoding = encoding

            r.__class__ = SmartResponse

            return cast(SmartResponse, r)

        # Streaming path: extract metadata while httpx_response is still alive
        try:
            r.headers.update(dict(httpx_response.headers))
        except Exception:
            pass

        r.url = str(httpx_response.request.url)
        r.reason = httpx_response.reason_phrase

        if httpx_response.encoding:
            r.encoding = httpx_response.encoding

        r.__class__ = SmartResponse

        return cast(SmartResponse, r)

    def _compute_retry_delay(
        self, httpx_response: httpx.Response, attempt: int
    ) -> float:
        # Honour Retry-After if present (capped to protect worker threads)

        try:
            ra = httpx_response.headers.get("Retry-After")
        except Exception:
            ra = None

        delay: float | None = None
        if ra:
            try:
                delay = max(0.0, float(int(ra)))
            except Exception:
                try:
                    parsed_raw = cast(Any, parsedate_to_datetime(ra))
                    retry_ts = float(cast(datetime, parsed_raw).timestamp())
                    delay = max(0.0, float(int(round(retry_ts - time.time()))))
                except Exception:
                    delay = None

        if delay is None:
            delay = self._backoff(attempt)

        return min(delay, MAX_RETRY_AFTER_SECONDS)

    def _backoff(self, attempt: int) -> float:
        """
        Exponential backoff with equal jitter to reduce thundering herds.

        See: https://aws.amazon.com/blogs/architecture/exponential-backoff-and-jitter/
        """

        base = float(self.backoff_factor) * (2 ** (max(0, attempt - 1)))
        # Equal jitter: random between 50% and 100% of the backoff window
        return min(
            base * (0.5 + 0.5 * random.random()),
            MAX_RETRY_AFTER_SECONDS,
        )

    def _raise_requests_timeout(self, e: httpx.TimeoutException):
        # Map to requests.exceptions.Timeout
        raise requests.exceptions.Timeout(str(e)) from e

    def _raise_requests_connection(self, e: httpx.RequestError):
        # Map to requests.exceptions.ConnectionError (base RequestException)
        raise requests.exceptions.ConnectionError(str(e)) from e


def get_hostname_from_url(url: str) -> str:
    """
    Extract the hostname from a URL.

    Args:
        url (str): URL string.

    Returns:
        str: Lowercase hostname.
    """

    parsed = urlparse(url)

    return parsed.hostname.lower() if parsed.hostname else ""
