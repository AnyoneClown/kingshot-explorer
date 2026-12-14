"""Business logic, one module per service.

Import from the module itself (``from services.gift_code_service import GiftCodeService``):
this package imports nothing, so the web API and the worker load only the services they
use, not the chat models' SDKs.
"""
