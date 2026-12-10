"""Per-session compilation, with bounded waits on the HTTP path."""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from .rules import CompiledRuleset, empty_ruleset

Compiler = Callable[[dict], Awaitable[CompiledRuleset]]
COMPILE_ACK_SECONDS = 6.0
logger = logging.getLogger(__name__)


class ActiveRules:
    def __init__(self, ruleset: dict, compiler: Compiler):
        self.compiler = compiler
        self.compiled = empty_ruleset(ruleset)
        self.active_seq = 0
        self.pending: dict[int, asyncio.Task] = {}

    async def _compile(self, seq: int, ruleset: dict) -> None:
        try:
            compiled = await self.compiler(ruleset)
            if seq > self.active_seq:
                self.compiled = compiled
                self.active_seq = seq
        except Exception as error:
            # The originating event ACKs. Keep the newest successful ruleset.
            logger.warning("Ruleset at seq %s failed to compile (%s)", seq, type(error).__name__)
        finally:
            self.pending.pop(seq, None)

    async def replace(self, seq: int, ruleset: dict, deadline: float) -> None:
        task = asyncio.create_task(self._compile(seq, ruleset))
        self.pending[seq] = task
        remaining = max(0.0, deadline - asyncio.get_running_loop().time())
        # Unlike wait_for, wait leaves compilation running after the ACK deadline.
        await asyncio.wait([task], timeout=min(COMPILE_ACK_SECONDS, remaining))

    async def for_payment(self, deadline: float) -> CompiledRuleset:
        # A failed update may leave an earlier compilation in flight. Try the
        # newest first. A late older result cannot replace a newer success.
        while self.pending:
            seq = max(self.pending)
            remaining = deadline - asyncio.get_running_loop().time()
            if seq <= self.active_seq or remaining <= 0:
                break
            done, _ = await asyncio.wait([self.pending[seq]], timeout=remaining)
            if not done:
                break
        return self.compiled

    def close(self) -> None:
        for task in self.pending.values():
            task.cancel()
