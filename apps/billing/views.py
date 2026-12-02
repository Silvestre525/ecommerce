"""Billing has no public routes.

Explicit emission/reconciliation currently use admin-authorized internal services.
Do not wire these operations to checkout, signals, or an unauthenticated endpoint.
"""
