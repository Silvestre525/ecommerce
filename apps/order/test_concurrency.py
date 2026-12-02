"""Row-lock contracts: run with core.test_postgres_settings and disposable TEST_DB_*.

SQLite deliberately skips these tests; it cannot prove select_for_update behavior.
"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest import skipUnless
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import close_old_connections, connection
from django.test import TransactionTestCase
from django.urls import reverse
from rest_framework.test import APIClient

from . import tests as fixtures
from .models import DetailOrder, NotificationOutbox, Order, OrderEvent


@pytest.mark.postgres
@skipUnless(connection.vendor == "postgresql", "PostgreSQL required to verify checkout row locks")
class OrderConcurrencyTests(TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.data = fixtures.make_checkout_data()
        self.data.product.stock = 5
        self.data.product.save(update_fields=["stock", "update_date"])
        broker = patch("apps.order.tasks.deliver_order_confirmation.delay")
        self.enqueue = broker.start()
        self.addCleanup(broker.stop)

    def race(self, operations):
        ready = Barrier(len(operations) + 1)
        start = Event()

        def run(operation):
            close_old_connections()
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '5s'")
                    cursor.execute("SET statement_timeout = '10s'")
                # Synchronize before entering the service. Waiting after its user
                # lock would deadlock legitimate same-actor idempotency requests.
                ready.wait(timeout=10)
                if not start.wait(timeout=10):
                    raise TimeoutError("Concurrent checkout start was not released")
                return operation()
            finally:
                close_old_connections()
                connection.close()

        with ThreadPoolExecutor(max_workers=len(operations)) as executor:
            futures = [executor.submit(run, operation) for operation in operations]
            try:
                ready.wait(timeout=10)
            finally:
                start.set()
            # Unexpected DB errors and deadlocks must fail, not count as conflicts.
            return [future.result(timeout=20) for future in futures]

    def checkout(self, actor_id, *, key="concurrent", quantity=4):
        actor = get_user_model().objects.get(pk=actor_id)
        client = APIClient()
        client.force_authenticate(actor)
        response = client.post(reverse("order_list_create"), {
            "items": [{"product": self.data.product.pk, "quantity": quantity}],
        }, format="json", HTTP_IDEMPOTENCY_KEY=key)
        return response.status_code, response.data, response.get("Idempotency-Replayed")

    def cancel(self, order_id):
        actor = get_user_model().objects.get(pk=self.data.buyer.pk)
        client = APIClient()
        client.force_authenticate(actor)
        response = client.post(reverse("order_cancel", kwargs={"pk": order_id}), {}, format="json")
        return response.status_code, response.data

    def test_two_buyers_requesting_four_of_five_units_only_one_checkout_succeeds(self):
        results = self.race([
            lambda: self.checkout(self.data.buyer.pk, key="buyer"),
            lambda: self.checkout(self.data.other.pk, key="other"),
        ])
        self.assertEqual(sorted(status for status, _, _ in results), [201, 409], results)
        self.data.product.refresh_from_db()
        self.assertEqual(self.data.product.stock, 1)
        order = Order.objects.get()
        self.assertEqual(order.status, "PENDING")
        self.assertEqual(order.total, self.data.product.price * 4)
        self.assertEqual(DetailOrder.objects.get().quantity, 4)
        self.assertEqual(OrderEvent.objects.count(), 1)
        self.assertEqual(NotificationOutbox.objects.count(), 1)
        self.enqueue.assert_called_once_with(order.confirmation.pk)

    def test_same_actor_and_key_replay_reserves_once_without_user_lock_deadlock(self):
        results = self.race([
            lambda: self.checkout(self.data.buyer.pk),
            lambda: self.checkout(self.data.buyer.pk),
        ])
        self.assertEqual(sorted(status for status, _, _ in results), [200, 201], results)
        self.assertEqual(len({body["id"] for _, body, _ in results}), 1)
        self.assertEqual(sorted(replayed for _, _, replayed in results), ["false", "true"])
        self.assertEqual(results[0][1], results[1][1])
        self.data.product.refresh_from_db()
        self.assertEqual(self.data.product.stock, 1)
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(DetailOrder.objects.count(), 1)
        self.assertEqual(OrderEvent.objects.count(), 1)
        self.assertEqual(NotificationOutbox.objects.count(), 1)
        self.enqueue.assert_called_once()

    def test_same_key_with_different_concurrent_payloads_conflicts_without_second_reservation(self):
        results = self.race([
            lambda: self.checkout(self.data.buyer.pk, quantity=2),
            lambda: self.checkout(self.data.buyer.pk, quantity=4),
        ])
        self.assertEqual(sorted(status for status, _, _ in results), [201, 409], results)
        self.assertEqual(Order.objects.count(), 1)
        line = DetailOrder.objects.get()
        self.assertIn(line.quantity, [2, 4])
        self.data.product.refresh_from_db()
        self.assertEqual(self.data.product.stock, 5 - line.quantity)
        self.assertEqual(OrderEvent.objects.count(), 1)
        self.assertEqual(NotificationOutbox.objects.count(), 1)
        self.enqueue.assert_called_once()

    def test_double_cancellation_releases_reservation_and_audits_only_once(self):
        order = fixtures.create_order(self.data, items=[{"product": self.data.product.pk, "quantity": 4}])
        results = self.race([lambda: self.cancel(order.pk), lambda: self.cancel(order.pk)])
        self.assertEqual([status for status, _ in results], [200, 200], results)
        self.assertEqual({body["status"] for _, body in results}, {"CANCELLED"})
        self.assertEqual(results[0][1]["inventory_released_at"], results[1][1]["inventory_released_at"])
        order.refresh_from_db()
        self.data.product.refresh_from_db()
        self.assertEqual(order.status, "CANCELLED")
        self.assertIsNotNone(order.inventory_released_at)
        self.assertEqual(self.data.product.stock, 5)
        self.assertEqual(order.events.filter(to_status="CANCELLED").count(), 1)
        self.assertEqual(order.events.count(), 2)
        self.assertEqual(DetailOrder.objects.count(), 1)
        self.assertEqual(NotificationOutbox.objects.count(), 1)
