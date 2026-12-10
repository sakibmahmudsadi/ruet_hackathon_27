"""Single-writer event ordering and duplicate replay for one session."""

import asyncio
from dataclasses import dataclass

from .active_rules import ActiveRules, Compiler
from .ledger import Ledger
from .validate import EventError

# Leave time for JSON encoding and returning the response under the 8 s limit.
RESPONSE_BUDGET = 7.5


@dataclass
class Delivery:
    event: dict
    arrival: float
    result: asyncio.Future


def same_payload(first: dict, second: dict) -> bool:
    # received_at is delivery metadata. Unknown wire fields were discarded by validation.
    return first == second or (
        first.keys() == second.keys()
        and all(first[key] == second[key] for key in first if key != "received_at")
    )


class Session:
    def __init__(self, config: dict, compiler: Compiler):
        self.ledger = Ledger(config)
        self.rules = ActiveRules(config["rules"], compiler)
        self.next_seq = 1
        self.gap_seconds = config["gap_timeout_ms"] / 1000
        self.deliveries: dict[int, Delivery] = {}
        self.waiting: set[int] = set()
        self.arrival_signal = asyncio.Event()
        self.worker: asyncio.Task | None = None

    async def submit(self, event: dict, arrival: float) -> dict:
        seq = event["seq"]
        if seq in self.deliveries:
            original = self.deliveries[seq]
            if not same_payload(original.event, event):
                raise EventError("PAYLOAD_MISMATCH", 409)
            return await asyncio.shield(original.result)
        if seq < self.next_seq:
            raise EventError("STALE_SEQ", 409)

        self.ledger.validate_accounts(event)
        result = asyncio.get_running_loop().create_future()
        # Admission has no await. In one ASGI worker a duplicate cannot register
        # a second delivery before the first has published its shared future.
        self.deliveries[seq] = Delivery(event, arrival, result)
        self.waiting.add(seq)
        self.arrival_signal.set()
        if self.worker is None or self.worker.done():
            self.worker = asyncio.create_task(self._drain())
        return await asyncio.shield(result)

    async def _drain(self) -> None:
        loop = asyncio.get_running_loop()
        while self.waiting:
            seq = min(self.waiting)
            if seq > self.next_seq:
                oldest = min(self.deliveries[n].arrival for n in self.waiting)
                remaining = oldest + self.gap_seconds - loop.time()
                if remaining > 0:
                    self.arrival_signal.clear()
                    try:
                        await asyncio.wait_for(self.arrival_signal.wait(), remaining)
                    except asyncio.TimeoutError:
                        pass
                    continue
                # Everything up to the first buffered seq was missing for a full gap.
                self.next_seq = seq

            delivery = self.deliveries[seq]
            event = delivery.event
            deadline = delivery.arrival + RESPONSE_BUDGET
            try:
                if event["type"] == "SESSION_START":
                    await self.rules.replace(seq, event["config"]["rules"], deadline)
                elif event["type"] == "RULES_UPDATE":
                    await self.rules.replace(seq, event["rules"], deadline)
                body = await self.ledger.apply(event, self.rules, deadline)
            except Exception as error:
                # Release all callers of a failed delivery and leave its slot retryable.
                del self.deliveries[seq]
                delivery.result.set_exception(error)
            else:
                self.next_seq = seq + 1
                delivery.result.set_result(body)
            self.waiting.remove(seq)

    def close(self) -> None:
        self.rules.close()
        if self.worker is not None:
            self.worker.cancel()
        for seq in self.waiting:
            self.deliveries[seq].result.cancel()
