"""Unit test Phase 2: atomic budget reservation & settlement."""

import unittest

from fastapi import HTTPException

from rbac import ROLE_POLICIES, AuthenticatedActor
from tenants import TenantManager


class FakeRedis:
    def __init__(self):
        self.store: dict[str, int] = {}
        self.expires: dict[str, int] = {}

    async def get(self, key):
        return str(self.store.get(key, 0))

    async def incrby(self, key, amount):
        self.store[key] = self.store.get(key, 0) + int(amount)
        return self.store[key]

    async def decrby(self, key, amount):
        self.store[key] = self.store.get(key, 0) - int(amount)
        return self.store[key]

    async def expire(self, key, ttl):
        self.expires[key] = ttl
        return True


def make_actor(budget: int = 1000) -> AuthenticatedActor:
    return AuthenticatedActor(
        user_id="alice",
        display_name="Alice",
        role="qa",
        policy=ROLE_POLICIES["qa"],
        rpm_limit=20,
        daily_token_budget=budget,
        source="db",
    )


class BudgetReservationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.redis = FakeRedis()
        self.tm = TenantManager("admin-key")
        self.tm.bind(None, self.redis)

    async def test_reserve_within_budget(self):
        actor = make_actor(1000)
        reserved = await self.tm.reserve_tokens(actor, 500)
        self.assertEqual(reserved, 500)
        self.assertEqual(await self.tm.get_tokens_used_today("alice"), 500)

    async def test_settle_releases_unused_reservation(self):
        actor = make_actor(1000)
        await self.tm.reserve_tokens(actor, 500)
        status = await self.tm.settle_tokens(actor, 500, 120)
        self.assertEqual(status["used"], 120)
        self.assertEqual(status["remaining"], 880)

    async def test_settle_charges_overage(self):
        actor = make_actor(1000)
        await self.tm.reserve_tokens(actor, 200)
        status = await self.tm.settle_tokens(actor, 200, 350)
        self.assertEqual(status["used"], 350)

    async def test_settle_none_keeps_reservation_burned(self):
        actor = make_actor(1000)
        await self.tm.reserve_tokens(actor, 400)
        status = await self.tm.settle_tokens(actor, 400, None)
        self.assertEqual(status["used"], 400)

    async def test_reserve_rejects_when_exhausted_and_rolls_back(self):
        actor = make_actor(100)
        # Reservasi besar dicapping ke sisa budget (100), tetap diakui.
        reserved = await self.tm.reserve_tokens(actor, 500)
        self.assertEqual(reserved, 100)
        self.assertEqual(await self.tm.get_tokens_used_today("alice"), 100)
        # Reservasi berikutnya ditolak karena budget sudah habis.
        with self.assertRaises(HTTPException) as ctx:
            await self.tm.reserve_tokens(actor, 500)
        self.assertEqual(ctx.exception.status_code, 429)
        # Tidak ada token tambahan tercatat dari reservasi yang gagal.
        self.assertEqual(await self.tm.get_tokens_used_today("alice"), 100)

    async def test_unlimited_budget_reserves_zero(self):
        actor = make_actor(0)
        reserved = await self.tm.reserve_tokens(actor, 5000)
        self.assertEqual(reserved, 0)

    async def test_parallel_reservation_capped_to_budget(self):
        actor = make_actor(300)
        r1 = await self.tm.reserve_tokens(actor, 200)
        r2 = await self.tm.reserve_tokens(actor, 200)  # dicapping ke sisa 100
        with self.assertRaises(HTTPException):
            await self.tm.reserve_tokens(actor, 200)  # budget habis
        self.assertEqual((r1, r2), (200, 100))
        self.assertEqual(await self.tm.get_tokens_used_today("alice"), 300)


if __name__ == "__main__":
    unittest.main()