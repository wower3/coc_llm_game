"""Retry only transport-confirmed TCP/TLS failures before any HTTP send."""
import socket
import ssl
from time import monotonic, sleep

import httpx

from src_test.domain.game.director import DirectorModelError


MAX_ATTEMPTS = 3
BACKOFF_SECONDS = (0.25, 0.5)
CONNECT_TIMEOUT_CAP = 5.0
_PRE_SEND_FAILURES = {'connection.connect_tcp.failed', 'connection.start_tls.failed'}


class AttemptTrace:
    def __init__(self):
        self.phase = 'unknown'
        self.send_started = False
        self.pre_send_failure = False

    def __call__(self, event, info):
        # The info dictionary can contain headers/body/SSL objects; never retain it.
        if event.startswith('connection.connect_tcp.'):
            self.phase = 'tcp'
        elif event.startswith('connection.start_tls.'):
            self.phase = 'tls'
        elif '.send_request_' in event:
            self.phase = 'request'
            self.send_started = True
        elif '.receive_response_' in event:
            self.phase = 'response'
            self.send_started = True
        self.pre_send_failure = event in _PRE_SEND_FAILURES and not self.send_started


def transport_cause(error):
    seen = set()
    pending = [error]
    for _ in range(16):
        if not pending:
            break
        error = pending.pop(0)
        if error is None or id(error) in seen:
            continue
        seen.add(id(error))
        if isinstance(error, ssl.SSLCertVerificationError):
            return 'certificate'
        if isinstance(error, ssl.SSLEOFError):
            return 'ssl_eof'
        if isinstance(error, ssl.SSLError):
            return 'ssl_protocol'
        if isinstance(error, socket.gaierror):
            return 'dns_temporary' if error.errno == socket.EAI_AGAIN else 'dns_permanent'
        if isinstance(error, ConnectionResetError):
            return 'connection_reset'
        if isinstance(error, ConnectionRefusedError):
            return 'connection_refused'
        if isinstance(error, TimeoutError):
            return 'timeout'
        # HTTPcore may suppress __cause__ when re-raising, while preserving the
        # original exception object in args. Never parse its private text.
        pending.extend(value for value in (error.__cause__,error.__context__,*error.args)
            if isinstance(value,BaseException))
    return 'unknown'


def transport_error_type(error):
    for kind in (httpx.ConnectTimeout, httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout,
                 httpx.ConnectError, httpx.ReadError, httpx.WriteError, httpx.CloseError,
                 httpx.RemoteProtocolError, httpx.LocalProtocolError, httpx.ProxyError):
        if isinstance(error, kind):
            return kind.__name__
    return 'RequestError'


def post_with_connection_retry(client, url, *, headers, content, timeout_seconds, observe):
    """One logical/model-budget call, at most one HTTP request reaching the API.

    Admission to another connection attempt shares the original timeout window.
    HTTPX read/write/pool timeouts remain phase timeouts, not a wall-clock kill.
    No transport override is installed, preserving HTTPX's normal proxy selection.
    """
    deadline = monotonic() + timeout_seconds
    metadata = {}
    for attempt in range(1, MAX_ATTEMPTS + 1):
        remaining = deadline - monotonic()
        if remaining <= 0:
            metadata.update(retry_stop='window_exhausted')
            observe(metadata)
            raise DirectorModelError(code='provider_timeout', diagnostics=metadata) from None
        trace = AttemptTrace()
        metadata = {'transport_attempts':attempt, 'connection_retries':attempt-1}
        try:
            response = client.post(url, headers=headers, content=content,
                timeout=httpx.Timeout(remaining, connect=min(CONNECT_TIMEOUT_CAP, remaining)),
                follow_redirects=False, extensions={'trace':trace})
        except httpx.RequestError as error:
            cause = transport_cause(error)
            before_send = trace.pre_send_failure and not trace.send_started
            metadata.update(transport_phase=trace.phase, transport_error_type=transport_error_type(error),
                transport_cause=cause, request_send_state='started' if trace.send_started else
                    ('not_started' if before_send else 'unknown'))
            if cause in ('certificate', 'ssl_protocol', 'dns_permanent'):
                stop = 'permanent_error'
            elif not isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout)):
                stop = 'not_connect_error'
            elif not before_send:
                stop = 'after_send_or_unknown'
            elif attempt == MAX_ATTEMPTS:
                stop = 'attempt_limit'
            elif deadline - monotonic() <= BACKOFF_SECONDS[attempt-1]:
                stop = 'window_exhausted'
            else:
                metadata['retry_stop'] = 'retrying_connection'
                observe(metadata)
                sleep(BACKOFF_SECONDS[attempt-1])
                continue
            metadata['retry_stop'] = stop
            observe(metadata)
            code = 'provider_timeout' if isinstance(error, httpx.TimeoutException) else 'provider_connection_failed'
            raise DirectorModelError(code=code, diagnostics=metadata) from None
        metadata.update(transport_phase='response', request_send_state='started', retry_stop='response')
        observe(metadata)
        return response
