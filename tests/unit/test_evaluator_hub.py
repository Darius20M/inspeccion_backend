import asyncio
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.roles.evaluator.realtime import RealtimeHub


def test_wakeups_are_bounded_isolated_and_removed_on_disconnect():
    async def exercise():
        hub = RealtimeHub()
        first, second = uuid4(), uuid4()
        async with hub.subscribe(first) as one, hub.subscribe(second) as two:
            for _ in range(50):
                hub.publish(first)
            assert one.is_set() and not two.is_set()
            one.clear()
            hub.publish()
            assert one.is_set() and two.is_set()
            async with hub.subscribe(first), hub.subscribe(first):
                with pytest.raises(HTTPException) as rejected:
                    async with hub.subscribe(first):
                        pass
                assert rejected.value.status_code == 429
        assert not hub.events
    asyncio.run(exercise())
