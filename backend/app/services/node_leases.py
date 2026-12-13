"""Authenticated loopback lease pulses, batched by the owning Windows node."""
from __future__ import annotations

from dataclasses import dataclass
import errno
import json
import secrets
import socket
import threading
import time
import uuid

from app.services.execution_queue import LeaseRenewal

MAX_PACKET = 4096


@dataclass(frozen=True)
class _Registration:
    job_id: str
    version: int
    alive: object


class NodeLeaseServer:
    def __init__(self, execution_queue, node_id, node_instance, *, flush_seconds=.025):
        self.queue, self.node_id, self.node_instance = execution_queue, node_id, node_instance
        self.flush_seconds = max(.001, min(.1, flush_seconds))
        self._guard = threading.Lock()
        self._registrations = {}
        self._cache = {}
        self._stop = threading.Event()
        self._socket = self.thread = None
        self.address = None
        self.last_error = ""
        self.batches = self.renewed = 0

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self._stop.clear()
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._socket.bind(("127.0.0.1", 0))
        self.address = self._socket.getsockname()
        self._socket.settimeout(.05)
        self.thread = threading.Thread(target=self._run, name="node-lease-batches", daemon=True)
        self.thread.start()

    def register(self, job_id, version, alive):
        ticket = secrets.token_hex(32)
        with self._guard:
            self._registrations[ticket] = _Registration(job_id, int(version), alive)
        return ticket

    def unregister(self, ticket):
        with self._guard:
            self._registrations.pop(ticket, None)

    def _receive(self):
        try:
            body, address = self._socket.recvfrom(MAX_PACKET + 1)
        except OSError as exc:
            # WSAEMSGSIZE is a truncated datagram. WSAECONNRESET is an advisory
            # ICMP reply after we send to a child that already closed its UDP
            # socket (e.g. a timed-out pulse). Neither ends this shared service.
            if (exc.errno in {errno.EMSGSIZE, 10040, errno.ECONNRESET, 10054}
                    or getattr(exc, "winerror", None) in {10040, 10054}):
                return None
            raise
        if address[0] != "127.0.0.1" or len(body) > MAX_PACKET:
            return None
        try:
            payload = json.loads(body)
            if (not isinstance(payload, dict) or not isinstance(payload.get("request_id"), str)
                    or len(payload["request_id"]) != 32 or not isinstance(payload.get("ticket"), str)
                    or len(payload["ticket"]) != 64):
                return None
            if any(not isinstance(payload.get(key), str) or not 1 <= len(payload[key]) <= 255
                   for key in ("job_id", "worker_id")):
                return None
            if any(type(payload.get(key)) is not int or not 0 <= payload[key] <= 2**63 - 1
                   for key in ("fencing_token", "assignment_version")):
                return None
            renewal = LeaseRenewal(payload["job_id"], payload["worker_id"], payload["fencing_token"], payload["assignment_version"])
            return payload["request_id"], payload["ticket"], renewal, address
        except (ValueError, TypeError, UnicodeError):
            return None

    def _authorized(self, ticket, renewal):
        with self._guard:
            registration = self._registrations.get(ticket)
        if registration is None or registration.job_id != renewal.job_id or registration.version != renewal.assignment_version:
            return False
        try:
            return bool(registration.alive())
        except Exception:
            return False

    def _serve(self, packets):
        now = time.monotonic()
        self._cache = {key: value for key, value in self._cache.items() if value[0] > now}
        replies, pending = [], []
        for request_id, ticket, renewal, address in packets:
            cached = self._cache.get((address, request_id))
            if not self._authorized(ticket, renewal):
                replies.append((request_id, False, address))
            elif cached and cached[1:3] == (ticket, renewal):
                replies.append((request_id, cached[3], address))
            else:
                pending.append((request_id, ticket, renewal, address))
        if pending:
            # Recheck local liveness at submission. A completed process is not
            # kept alive merely because its previous heartbeat was successful.
            eligible = {item[2] for item in pending if self._authorized(item[1], item[2])}
            try:
                accepted = self.queue.heartbeat_many(eligible, node_id=self.node_id, node_instance=self.node_instance)
                self.last_error = ""
                self.batches += 1
                self.renewed += len(accepted)
            except Exception as exc:
                accepted = set()
                self.last_error = type(exc).__name__
            for request_id, ticket, renewal, address in pending:
                success = renewal in accepted
                if len(self._cache) >= 1024:
                    self._cache.pop(next(iter(self._cache)))
                self._cache[(address, request_id)] = (time.monotonic() + 3, ticket, renewal, success)
                replies.append((request_id, success, address))
        for request_id, renewed, address in replies:
            try:
                self._socket.sendto(json.dumps(dict(request_id=request_id, renewed=renewed)).encode(), address)
            except OSError:
                pass  # A stopped child cannot consume its result; no lease is transferred.

    def _run(self):
        try:
            while not self._stop.is_set():
                self._socket.settimeout(.05)
                try:
                    first = self._receive()
                except socket.timeout:
                    continue
                if first is None:
                    continue
                packets = [first]
                deadline = time.monotonic() + self.flush_seconds
                while len(packets) < 128 and not self._stop.is_set():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._socket.settimeout(remaining)
                    try:
                        packet = self._receive()
                        if packet is not None:
                            packets.append(packet)
                    except socket.timeout:
                        break
                if not self._stop.is_set():
                    self._serve(packets)
        except OSError as exc:
            if not self._stop.is_set():
                self.last_error = type(exc).__name__
        except Exception as exc:
            self.last_error = type(exc).__name__

    def status(self):
        with self._guard:
            registered = len(self._registrations)
        return dict(mode="node", healthy=bool(self.thread and self.thread.is_alive() and not self._stop.is_set()),
            registered=registered, batches=self.batches, renewed=self.renewed, last_error=self.last_error)

    def stop(self):
        self._stop.set()
        if self._socket:
            self._socket.close()
        if self.thread:
            self.thread.join(timeout=35)
            if self.thread.is_alive():
                raise RuntimeError("Node lease batch service has not stopped")
        with self._guard:
            self._registrations.clear()
        self._cache.clear()


class NodeLeaseClient:
    def __init__(self, address, ticket, version, *, timeout=3):
        host, port = address.rsplit(":", 1)
        if host != "127.0.0.1" or not 1 <= int(port) <= 65535 or len(ticket) != 64:
            raise ValueError("Invalid local lease service configuration")
        self.address, self.ticket, self.version = (host, int(port)), ticket, int(version)
        self.timeout = min(5.0, max(.1, timeout))

    def renew(self, job_id, worker_id, fencing_token):
        request_id = uuid.uuid4().hex
        body = json.dumps(dict(request_id=request_id, ticket=self.ticket, job_id=job_id, worker_id=worker_id,
            fencing_token=fencing_token, assignment_version=self.version)).encode()
        deadline = time.monotonic() + self.timeout
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.bind(("127.0.0.1", 0))
            while time.monotonic() < deadline:
                try:
                    client.sendto(body, self.address)
                    attempt_end = min(deadline, time.monotonic() + .5)
                    while time.monotonic() < attempt_end:
                        client.settimeout(max(.001, attempt_end - time.monotonic()))
                        response, address = client.recvfrom(MAX_PACKET + 1)
                        if address != self.address or len(response) > MAX_PACKET:
                            continue
                        data = json.loads(response)
                        if isinstance(data, dict) and data.get("request_id") == request_id:
                            return data.get("renewed") is True
                except socket.timeout:
                    continue
                except (OSError, ValueError, UnicodeError):
                    return False
        return False
